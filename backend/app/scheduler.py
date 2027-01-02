from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from .audit import audit
from .jobs import create_job, get_job, run_backup
from .models import DatabaseBackupRequest, SSHBackupRequest
from .schedule_store import (
    ScheduleServiceError,
    claim_due_schedules,
    decrypt_schedule_backup,
    list_schedules,
    record_schedule_run,
)


_log = logging.getLogger("backup_manager.scheduler")
_poll_seconds = 10
_lifecycle_lock = threading.Lock()
_in_flight_lock = threading.Lock()
_in_flight: set[str] = set()
_stop_event: threading.Event | None = None
_scheduler_thread: threading.Thread | None = None
_executor: ThreadPoolExecutor | None = None


def _execute_schedule(schedule: dict[str, Any]) -> None:
    schedule_id = str(schedule["id"])
    try:
        request = decrypt_schedule_backup(schedule["payload_ciphertext"])
        if not isinstance(request, (DatabaseBackupRequest, SSHBackupRequest)):
            raise ScheduleServiceError("Saved backup configuration is invalid.")
        storage_type = str(schedule.get("storage_type", "local"))
        job = create_job(request, schedule_id=schedule_id, storage_type=storage_type)
        record_schedule_run(schedule_id, job.id, "running", None)
        audit("scheduled_backup_started", schedule_id=schedule_id, job_id=job.id)
        run_backup(
            job.id,
            request,
            schedule_id=schedule_id,
            schedule_name=str(schedule["name"]),
            schedule_frequency=str(schedule["frequency"]),
            retention_period=int(schedule["retention_period"]),
            destination_folder=str(schedule["destination_folder"]),
            destination_folder_id=schedule.get("destination_folder_id"),
            storage_type=storage_type,
        )
        completed = get_job(job.id)
        if completed is None:
            record_schedule_run(schedule_id, job.id, "failed", "Scheduled backup failed. Check server logs.")
            audit("scheduled_backup_failed", schedule_id=schedule_id, job_id=job.id)
            return
        succeeded = completed.status == "completed"
        status = "completed" if succeeded else "failed"
        # Do not expose database or SSH tool error text through the schedule API.
        error = None if succeeded else "Scheduled backup failed. Check server logs and connection settings."
        record_schedule_run(schedule_id, job.id, status, error)
        audit("scheduled_backup_completed" if succeeded else "scheduled_backup_failed", schedule_id=schedule_id, job_id=job.id)
    except Exception:
        try:
            record_schedule_run(
                schedule_id,
                schedule.get("last_job_id"),
                "failed",
                "Scheduled backup failed. Check server logs and connection settings.",
            )
        except Exception:
            _log.exception("Failed to record scheduled backup failure")
        audit("scheduled_backup_failed", schedule_id=schedule_id)
        _log.exception("Scheduled backup execution failed for schedule_id=%s", schedule_id)
    finally:
        with _in_flight_lock:
            _in_flight.discard(schedule_id)


def _run_scheduler(stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        try:
            due_schedules = claim_due_schedules()
            with _lifecycle_lock:
                executor = _executor
            if executor is not None:
                for schedule in due_schedules:
                    schedule_id = str(schedule["id"])
                    with _in_flight_lock:
                        if schedule_id in _in_flight:
                            continue
                        _in_flight.add(schedule_id)
                    try:
                        executor.submit(_execute_schedule, schedule)
                    except RuntimeError:
                        with _in_flight_lock:
                            _in_flight.discard(schedule_id)
                        _log.exception("Could not queue due schedule_id=%s", schedule["id"])
        except Exception:
            _log.exception("Backup schedule polling failed")
        stop_event.wait(_poll_seconds)


def start_scheduler() -> None:
    global _stop_event, _scheduler_thread, _executor
    with _lifecycle_lock:
        if _scheduler_thread is not None and _scheduler_thread.is_alive():
            return
        # Touch storage during startup so schema or permission errors surface early.
        list_schedules()
        _stop_event = threading.Event()
        _executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="backup-schedule")
        _scheduler_thread = threading.Thread(
            target=_run_scheduler,
            args=(_stop_event,),
            name="backup-scheduler",
            daemon=True,
        )
        _scheduler_thread.start()


def stop_scheduler() -> None:
    global _stop_event, _scheduler_thread, _executor
    with _lifecycle_lock:
        stop_event = _stop_event
        thread = _scheduler_thread
        executor = _executor
        _stop_event = None
        _scheduler_thread = None
        _executor = None
    if stop_event is not None:
        stop_event.set()
    if thread is not None and thread.is_alive():
        thread.join(timeout=2)
    if executor is not None:
        executor.shutdown(wait=False, cancel_futures=True)
