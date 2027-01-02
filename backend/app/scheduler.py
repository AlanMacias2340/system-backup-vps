from __future__ import annotations

import logging
import threading
from typing import Any

from . import config
from .audit import audit
from .job_store import (
    JobStoreError,
    claim_next_job,
    decrypt_backup_payload,
    enqueue_due_schedules,
    initialize_job_store,
    recover_interrupted_jobs,
)
from .jobs import fail_job, get_job, run_backup
from .schedule_store import ScheduleServiceError, list_schedules, record_schedule_run


_log = logging.getLogger("backup_manager.scheduler")
_poll_seconds = 10
_worker_idle_seconds = 0.5
_lifecycle_lock = threading.Lock()
_stop_event: threading.Event | None = None
_scheduler_thread: threading.Thread | None = None
_worker_threads: list[threading.Thread] = []


def _record_schedule_result(schedule_id: str, job_id: str, succeeded: bool) -> None:
    status = "completed" if succeeded else "failed"
    error = None if succeeded else "Scheduled backup failed. Check server logs and connection settings."
    record_schedule_run(schedule_id, job_id, status, error)
    audit("scheduled_backup_completed" if succeeded else "scheduled_backup_failed", schedule_id=schedule_id, job_id=job_id)


def _execute_job(row: dict[str, Any]) -> None:
    job_id = str(row["job_id"])
    schedule_id_value = row.get("schedule_id")
    schedule_id = str(schedule_id_value) if schedule_id_value else None
    try:
        job = get_job(job_id)
        if job is None:
            raise JobStoreError("Queued backup job record was not found.")
        if schedule_id is not None:
            record_schedule_run(schedule_id, job_id, "running", None)
            audit("scheduled_backup_started", schedule_id=schedule_id, job_id=job_id)

        payload_ciphertext = row.get("payload_ciphertext")
        if not isinstance(payload_ciphertext, (bytes, bytearray)) or not payload_ciphertext:
            raise JobStoreError("Queued backup payload is unavailable.")
        request = decrypt_backup_payload(bytes(payload_ciphertext))
        run_backup(
            job_id,
            request,
            schedule_id=schedule_id,
            schedule_name=row.get("schedule_name"),
            schedule_frequency=str(row.get("schedule_frequency") or "daily"),
            retention_period=int(row.get("retention_period") or 7),
            destination_folder=row.get("destination_folder"),
            destination_folder_id=row.get("destination_folder_id"),
            storage_type=str(row.get("storage_type") or "local"),
        )
    except Exception:
        _log.exception("Backup worker failed for job_id=%s", job_id)
        try:
            fail_job(job_id, "Backup failed. Check server logs and connection settings.")
        except Exception:
            _log.exception("Could not mark backup job failed for job_id=%s", job_id)
        if schedule_id is not None:
            try:
                _record_schedule_result(schedule_id, job_id, False)
            except Exception:
                _log.exception("Could not record schedule failure for schedule_id=%s", schedule_id)
        return

    completed = get_job(job_id)
    if completed is None:
        _log.error("Backup job disappeared after execution job_id=%s", job_id)
        if schedule_id is not None:
            try:
                _record_schedule_result(schedule_id, job_id, False)
            except Exception:
                _log.exception("Could not record missing backup result for schedule_id=%s", schedule_id)
        return
    if schedule_id is not None:
        try:
            _record_schedule_result(schedule_id, job_id, completed.status == "completed")
        except Exception:
            _log.exception("Could not record schedule result for schedule_id=%s", schedule_id)


def _job_worker(stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        try:
            row = claim_next_job(config.BACKUP_WORKERS)
        except Exception:
            _log.exception("Backup queue worker could not claim a job")
            stop_event.wait(_worker_idle_seconds)
            continue
        if row is None:
            stop_event.wait(_worker_idle_seconds)
            continue
        _execute_job(row)


def _run_scheduler(stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        try:
            queued_ids = enqueue_due_schedules(config.BACKUP_QUEUE_LIMIT)
            if queued_ids:
                _log.info("Queued %s due scheduled backup(s)", len(queued_ids))
        except Exception:
            _log.exception("Backup schedule polling failed")
        stop_event.wait(_poll_seconds)


def start_scheduler() -> None:
    global _stop_event, _scheduler_thread, _worker_threads
    with _lifecycle_lock:
        if _scheduler_thread is not None and _scheduler_thread.is_alive():
            return
        config.validate_backup_queue_configuration()
        # Initialize persistent schedule and queue tables before accepting work.
        list_schedules()
        initialize_job_store()
        interrupted_jobs = recover_interrupted_jobs()
        for interrupted in interrupted_jobs:
            schedule_id = interrupted.get("schedule_id")
            if schedule_id:
                try:
                    record_schedule_run(
                        str(schedule_id),
                        str(interrupted["job_id"]),
                        "failed",
                        "Scheduled backup was interrupted by a server restart. Submit it again if needed.",
                    )
                except Exception:
                    _log.exception("Could not record interrupted schedule_id=%s", schedule_id)
            audit("backup_job_interrupted", job_id=interrupted["job_id"])

        _stop_event = threading.Event()
        _worker_threads = [
            threading.Thread(
                target=_job_worker,
                args=(_stop_event,),
                name=f"backup-worker-{index + 1}",
                daemon=True,
            )
            for index in range(config.BACKUP_WORKERS)
        ]
        for worker in _worker_threads:
            worker.start()
        _scheduler_thread = threading.Thread(
            target=_run_scheduler,
            args=(_stop_event,),
            name="backup-scheduler",
            daemon=True,
        )
        _scheduler_thread.start()
        audit("backup_queue_started", workers=config.BACKUP_WORKERS, queue_limit=config.BACKUP_QUEUE_LIMIT)


def stop_scheduler() -> None:
    global _stop_event, _scheduler_thread, _worker_threads
    with _lifecycle_lock:
        stop_event = _stop_event
        scheduler_thread = _scheduler_thread
        workers = list(_worker_threads)
        _stop_event = None
        _scheduler_thread = None
        _worker_threads = []
    if stop_event is not None:
        stop_event.set()
    if scheduler_thread is not None and scheduler_thread.is_alive():
        scheduler_thread.join(timeout=2)
    for worker in workers:
        if worker.is_alive():
            worker.join(timeout=2)
