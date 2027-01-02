from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from cryptography.fernet import InvalidToken

from .audit import audit
from .models import DatabaseBackupRequest, SSHBackupRequest
from .ssh_service import SSHServiceError, _fernet, _open_store


class BackupQueueFull(Exception):
    pass


class JobStoreError(Exception):
    """Safe error for persistent backup job storage."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _open_job_store() -> sqlite3.Connection:
    connection = _open_store()
    try:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS backup_jobs (
                queue_order INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL UNIQUE,
                source TEXT NOT NULL,
                type TEXT NOT NULL CHECK (type IN ('database', 'ssh')),
                status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'completed', 'failed', 'expired')),
                storage_type TEXT NOT NULL DEFAULT 'local',
                schedule_id TEXT,
                schedule_name TEXT,
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                size INTEGER,
                filename TEXT,
                output_path TEXT,
                drive_file_id TEXT,
                error TEXT,
                progress TEXT NOT NULL DEFAULT 'Queued for processing',
                progress_log_json TEXT NOT NULL DEFAULT '[]',
                payload_ciphertext BLOB,
                schedule_frequency TEXT NOT NULL DEFAULT 'daily',
                retention_period INTEGER NOT NULL DEFAULT 7,
                destination_folder TEXT,
                destination_folder_id TEXT
            )"""
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS ix_backup_jobs_queue ON backup_jobs(status, queue_order)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS ix_backup_jobs_schedule_active ON backup_jobs(schedule_id, status)"
        )
        connection.commit()
        return connection
    except sqlite3.Error as exc:
        connection.close()
        raise SSHServiceError("Backup job storage is not available.") from exc


def initialize_job_store() -> None:
    connection = _open_job_store()
    connection.close()


def encrypt_backup_payload(request: DatabaseBackupRequest | SSHBackupRequest) -> bytes:
    try:
        serialized = json.dumps(request.model_dump(mode="json", by_alias=True), separators=(",", ":")).encode("utf-8")
        return _fernet().encrypt(serialized)
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise SSHServiceError("Could not protect the queued backup configuration.") from exc


def decrypt_backup_payload(ciphertext: bytes) -> DatabaseBackupRequest | SSHBackupRequest:
    try:
        payload = json.loads(_fernet().decrypt(ciphertext).decode("utf-8"))
        if payload.get("kind") == "database":
            return DatabaseBackupRequest.model_validate(payload)
        if payload.get("kind") == "ssh":
            return SSHBackupRequest.model_validate(payload)
    except (InvalidToken, ValueError, TypeError, UnicodeDecodeError) as exc:
        raise JobStoreError("Queued backup configuration cannot be decrypted or validated.") from exc
    raise JobStoreError("Queued backup configuration is invalid.")


def _insert_queued_job(
    connection: sqlite3.Connection,
    job: dict[str, Any],
    payload_ciphertext: bytes,
    *,
    schedule_name: str | None,
    schedule_frequency: str,
    retention_period: int,
    destination_folder: str | None,
    destination_folder_id: str | None,
) -> None:
    connection.execute(
        """INSERT INTO backup_jobs
           (job_id, source, type, status, storage_type, schedule_id, schedule_name,
            created_at, filename, error, progress, progress_log_json, payload_ciphertext,
            schedule_frequency, retention_period, destination_folder, destination_folder_id)
           VALUES (?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            str(job["id"]),
            str(job["source"]),
            str(job["type"]),
            str(job.get("storage_type", "local")),
            job.get("schedule_id"),
            schedule_name,
            str(job.get("created_at") or _now()),
            job.get("filename"),
            job.get("error"),
            str(job.get("progress") or "Queued for processing"),
            json.dumps(job.get("progress_log", []), separators=(",", ":")),
            payload_ciphertext,
            schedule_frequency,
            retention_period,
            destination_folder,
            destination_folder_id,
        ),
    )


def enqueue_job(
    job: dict[str, Any],
    payload_ciphertext: bytes,
    *,
    queue_limit: int,
    schedule_name: str | None = None,
    schedule_frequency: str = "daily",
    retention_period: int = 7,
    destination_folder: str | None = None,
    destination_folder_id: str | None = None,
) -> None:
    connection = _open_job_store()
    try:
        connection.execute("BEGIN IMMEDIATE")
        queued_count = connection.execute(
            "SELECT COUNT(*) FROM backup_jobs WHERE status = 'queued'"
        ).fetchone()[0]
        if queued_count >= queue_limit:
            connection.rollback()
            raise BackupQueueFull("Backup queue is full. Try again after a queued job starts.")
        _insert_queued_job(
            connection,
            job,
            payload_ciphertext,
            schedule_name=schedule_name,
            schedule_frequency=schedule_frequency,
            retention_period=retention_period,
            destination_folder=destination_folder,
            destination_folder_id=destination_folder_id,
        )
        connection.commit()
    except BackupQueueFull:
        raise
    except sqlite3.Error as exc:
        connection.rollback()
        raise SSHServiceError("Could not add the backup to the job queue.") from exc
    finally:
        connection.close()


def enqueue_due_schedules(queue_limit: int) -> list[str]:
    from .schedule_store import _next_occurrence, _utc_iso

    now = datetime.now(timezone.utc)
    now_iso = _utc_iso(now)
    connection = _open_job_store()
    queued_jobs: list[tuple[str, str]] = []
    try:
        connection.execute("BEGIN IMMEDIATE")
        queued_count = int(
            connection.execute("SELECT COUNT(*) FROM backup_jobs WHERE status = 'queued'").fetchone()[0]
        )
        due_rows = connection.execute(
            """SELECT * FROM backup_schedules
               WHERE enabled = 1 AND next_run_at <= ?
               ORDER BY next_run_at, id""",
            (now_iso,),
        ).fetchall()
        for schedule in due_rows:
            active_job = connection.execute(
                """SELECT 1 FROM backup_jobs
                   WHERE schedule_id = ? AND status IN ('queued', 'running')
                   LIMIT 1""",
                (schedule["id"],),
            ).fetchone()
            if active_job is not None:
                continue
            if queued_count >= queue_limit:
                break

            job_id = uuid4().hex
            job_data = {
                "id": job_id,
                "source": str(schedule["name"]),
                "type": str(schedule["kind"]),
                "status": "queued",
                "storage_type": str(schedule["storage_type"]),
                "schedule_id": str(schedule["id"]),
                "created_at": now_iso,
                "progress": "Queued for processing",
                "progress_log": [],
            }
            _insert_queued_job(
                connection,
                job_data,
                bytes(schedule["payload_ciphertext"]),
                schedule_name=str(schedule["name"]),
                schedule_frequency=str(schedule["frequency"]),
                retention_period=int(schedule["retention_period"]),
                destination_folder=str(schedule["destination_folder"]),
                destination_folder_id=schedule["destination_folder_id"],
            )
            next_run = _next_occurrence(datetime.fromisoformat(schedule["next_run_at"]), str(schedule["frequency"]), now)
            connection.execute(
                """UPDATE backup_schedules
                   SET next_run_at = ?, last_run_at = ?, last_job_id = ?,
                       last_status = 'queued', last_error = NULL
                   WHERE id = ? AND enabled = 1""",
                (_utc_iso(next_run), now_iso, job_id, schedule["id"]),
            )
            queued_count += 1
            queued_jobs.append((job_id, str(schedule["id"])))
        connection.commit()
    except sqlite3.Error as exc:
        connection.rollback()
        raise SSHServiceError("Could not add due schedules to the job queue.") from exc
    finally:
        connection.close()

    for job_id, schedule_id in queued_jobs:
        audit("scheduled_backup_queued", schedule_id=schedule_id, job_id=job_id)
    return [job_id for job_id, _ in queued_jobs]


def claim_next_job(worker_limit: int) -> dict[str, Any] | None:
    now = _now()
    connection = _open_job_store()
    try:
        connection.execute("BEGIN IMMEDIATE")
        active_count = int(
            connection.execute("SELECT COUNT(*) FROM backup_jobs WHERE status = 'running'").fetchone()[0]
        )
        if active_count >= worker_limit:
            connection.commit()
            return None
        row = connection.execute(
            "SELECT * FROM backup_jobs WHERE status = 'queued' ORDER BY queue_order LIMIT 1"
        ).fetchone()
        if row is None:
            connection.commit()
            return None
        connection.execute(
            """UPDATE backup_jobs SET status = 'running', started_at = ?, progress = 'Starting backup'
               WHERE job_id = ? AND status = 'queued'""",
            (now, row["job_id"]),
        )
        connection.commit()
        claimed = dict(row)
        claimed["status"] = "running"
        claimed["started_at"] = now
        claimed["progress"] = "Starting backup"
        return claimed
    except sqlite3.Error as exc:
        connection.rollback()
        raise SSHServiceError("Could not claim the next backup job.") from exc
    finally:
        connection.close()


def _public_from_row(row: sqlite3.Row) -> dict[str, Any]:
    try:
        progress_log = json.loads(row["progress_log_json"] or "[]")
    except (TypeError, ValueError):
        progress_log = []
    return {
        "id": str(row["job_id"]),
        "source": row["source"],
        "type": row["type"],
        "status": row["status"],
        "storage_type": row["storage_type"],
        "schedule_id": row["schedule_id"],
        "created_at": row["created_at"],
        "finished_at": row["finished_at"],
        "size": row["size"],
        "filename": row["filename"],
        "error": row["error"],
        "progress": row["progress"],
        "progress_log": progress_log if isinstance(progress_log, list) else [],
        "drive_file_id": row["drive_file_id"],
        "output_path": row["output_path"],
    }


def get_job(job_id: str) -> dict[str, Any] | None:
    connection = _open_job_store()
    try:
        row = connection.execute("SELECT * FROM backup_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return _public_from_row(row) if row is not None else None
    except sqlite3.Error as exc:
        raise SSHServiceError("Could not read the backup job.") from exc
    finally:
        connection.close()


def list_jobs(limit: int = 100) -> list[dict[str, Any]]:
    connection = _open_job_store()
    try:
        rows = connection.execute(
            "SELECT * FROM backup_jobs ORDER BY queue_order DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [_public_from_row(row) for row in rows]
    except sqlite3.Error as exc:
        raise SSHServiceError("Could not list backup jobs.") from exc
    finally:
        connection.close()


def update_job(job: dict[str, Any], *, drive_file_id: str | None, output_path: str | None, clear_payload: bool = False) -> None:
    connection = _open_job_store()
    try:
        if clear_payload:
            cursor = connection.execute(
                """UPDATE backup_jobs
                   SET status = ?, finished_at = ?, size = ?, filename = ?, error = ?, progress = ?,
                       progress_log_json = ?, drive_file_id = ?, output_path = ?, payload_ciphertext = NULL
                   WHERE job_id = ?""",
                (
                    job["status"], job.get("finished_at"), job.get("size"), job.get("filename"), job.get("error"),
                    job.get("progress", ""), json.dumps(job.get("progress_log", []), separators=(",", ":")),
                    drive_file_id, output_path, str(job["id"]),
                ),
            )
        else:
            cursor = connection.execute(
                """UPDATE backup_jobs
                   SET status = ?, finished_at = ?, size = ?, filename = ?, error = ?, progress = ?,
                       progress_log_json = ?, drive_file_id = ?, output_path = ?
                   WHERE job_id = ?""",
                (
                    job["status"], job.get("finished_at"), job.get("size"), job.get("filename"), job.get("error"),
                    job.get("progress", ""), json.dumps(job.get("progress_log", []), separators=(",", ":")),
                    drive_file_id, output_path, str(job["id"]),
                ),
            )
        if cursor.rowcount == 0:
            connection.rollback()
            raise SSHServiceError("Backup job record was not found.")
        connection.commit()
    except (sqlite3.Error, TypeError, ValueError) as exc:
        connection.rollback()
        raise SSHServiceError("Could not save backup job progress.") from exc
    finally:
        connection.close()


def recover_interrupted_jobs() -> list[dict[str, Any]]:
    now = _now()
    interrupted: list[dict[str, Any]] = []
    connection = _open_job_store()
    try:
        connection.execute("BEGIN IMMEDIATE")
        rows = connection.execute(
            "SELECT job_id, schedule_id, progress_log_json FROM backup_jobs WHERE status = 'running'"
        ).fetchall()
        for row in rows:
            try:
                progress_log = json.loads(row["progress_log_json"] or "[]")
            except (TypeError, ValueError):
                progress_log = []
            if not isinstance(progress_log, list):
                progress_log = []
            progress_log = [*progress_log[-7:], {"at": now, "message": "Backup interrupted by server restart"}]
            connection.execute(
                """UPDATE backup_jobs
                   SET status = 'failed', finished_at = ?, error = ?, progress = ?,
                       progress_log_json = ?, payload_ciphertext = NULL
                   WHERE job_id = ? AND status = 'running'""",
                (
                    now,
                    "Backup was interrupted by a server restart. Submit it again if needed.",
                    "Backup interrupted by server restart",
                    json.dumps(progress_log, separators=(",", ":")),
                    row["job_id"],
                ),
            )
            interrupted.append({"job_id": str(row["job_id"]), "schedule_id": row["schedule_id"]})
        connection.commit()
        return interrupted
    except sqlite3.Error as exc:
        connection.rollback()
        raise SSHServiceError("Could not recover interrupted backup jobs.") from exc
    finally:
        connection.close()
