from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

from cryptography.fernet import InvalidToken

from . import config
from .audit import audit
from .models import BackupScheduleCreateRequest, DatabaseBackupRequest, SSHBackupRequest
from .storage_service import (
    GoogleDriveServiceError,
    delete_google_drive_file,
    ensure_google_drive_access,
    ensure_google_drive_folder_access,
)
from .ssh_service import SSHProfileNotFound, SSHServiceError, _fernet, _open_store, get_profile_public


class ScheduleNotFound(Exception):
    pass


class ScheduleServiceError(Exception):
    """Safe, user-facing schedule operation failure."""


def _open_schedule_store() -> sqlite3.Connection:
    connection = _open_store()
    try:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS backup_schedules (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                kind TEXT NOT NULL,
                ssh_connection_id TEXT,
                payload_ciphertext BLOB NOT NULL,
                storage_type TEXT NOT NULL DEFAULT 'local',
                destination_folder TEXT NOT NULL DEFAULT 'scheduled',
                destination_folder_id TEXT,
                frequency TEXT NOT NULL CHECK (frequency IN ('hourly', 'daily')),
                start_at TEXT NOT NULL,
                next_run_at TEXT NOT NULL,
                retention_period INTEGER NOT NULL CHECK (retention_period BETWEEN 1 AND 720),
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                last_run_at TEXT,
                last_job_id TEXT,
                last_status TEXT,
                last_error TEXT,
                successful_runs INTEGER NOT NULL DEFAULT 0,
                failed_runs INTEGER NOT NULL DEFAULT 0
            )"""
        )
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(backup_schedules)")}
        if "destination_folder" not in columns:
            connection.execute(
                """ALTER TABLE backup_schedules
                   ADD COLUMN destination_folder TEXT NOT NULL DEFAULT 'scheduled'"""
            )
            columns.add("destination_folder")
        if "destination_folder_id" not in columns:
            connection.execute(
                "ALTER TABLE backup_schedules ADD COLUMN destination_folder_id TEXT"
            )
            columns.add("destination_folder_id")
        if "storage_type" not in columns:
            connection.execute(
                "ALTER TABLE backup_schedules ADD COLUMN storage_type TEXT NOT NULL DEFAULT 'local'"
            )
        if "retention_period" not in columns:
            connection.execute(
                """ALTER TABLE backup_schedules
                   ADD COLUMN retention_period INTEGER NOT NULL DEFAULT 4
                   CHECK (retention_period BETWEEN 1 AND 720)"""
            )
            if "retention_count" in columns:
                # Existing count-based limits map naturally to a duration because
                # those schedules run once per hour or once per day.
                connection.execute(
                    "UPDATE backup_schedules SET retention_period = retention_count"
                )
        if "successful_runs" not in columns:
            connection.execute(
                "ALTER TABLE backup_schedules ADD COLUMN successful_runs INTEGER NOT NULL DEFAULT 0"
            )
        if "failed_runs" not in columns:
            connection.execute(
                "ALTER TABLE backup_schedules ADD COLUMN failed_runs INTEGER NOT NULL DEFAULT 0"
            )
        connection.execute(
            """UPDATE backup_schedules
               SET retention_period = CASE frequency
                   WHEN 'hourly' THEN MIN(retention_period, 12)
                   ELSE MIN(retention_period, 7)
               END
               WHERE (frequency = 'hourly' AND retention_period > 12)
                  OR (frequency = 'daily' AND retention_period > 7)"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS scheduled_backup_artifacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                schedule_id TEXT NOT NULL,
                job_id TEXT NOT NULL UNIQUE,
                filename TEXT NOT NULL,
                storage_type TEXT NOT NULL DEFAULT 'local',
                created_at TEXT NOT NULL,
                size INTEGER NOT NULL
            )"""
        )
        artifact_columns = {row["name"] for row in connection.execute("PRAGMA table_info(scheduled_backup_artifacts)")}
        if "storage_type" not in artifact_columns:
            connection.execute(
                "ALTER TABLE scheduled_backup_artifacts ADD COLUMN storage_type TEXT NOT NULL DEFAULT 'local'"
            )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS ix_backup_schedules_due ON backup_schedules(enabled, next_run_at)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS ix_scheduled_artifacts_retention ON scheduled_backup_artifacts(schedule_id, created_at DESC)"
        )
        connection.commit()
        return connection
    except sqlite3.Error as exc:
        connection.close()
        raise SSHServiceError("Backup schedule storage is not available.") from exc


def _utc_iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _interval(frequency: str) -> timedelta:
    return timedelta(hours=1) if frequency == "hourly" else timedelta(days=1)


def _next_occurrence(next_run: datetime, frequency: str, now: datetime) -> datetime:
    interval = _interval(frequency)
    if next_run > now:
        return next_run
    missed = (now - next_run) // interval + 1
    return next_run + missed * interval


def _public_schedule(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "kind": row["kind"],
        "storage_type": row["storage_type"],
        "destination_folder": row["destination_folder"],
        "destination_folder_id": row["destination_folder_id"],
        "frequency": row["frequency"],
        "start_at": row["start_at"],
        "next_run_at": row["next_run_at"],
        "retention_period": row["retention_period"],
        "enabled": bool(row["enabled"]),
        "created_at": row["created_at"],
        "last_run_at": row["last_run_at"],
        "last_job_id": row["last_job_id"],
        "last_status": row["last_status"],
        "last_error": row["last_error"],
        "successful_runs": row["successful_runs"],
        "failed_runs": row["failed_runs"],
    }


def create_schedule(body: BackupScheduleCreateRequest) -> dict[str, Any]:
    if body.storage_type == "google_drive":
        try:
            ensure_google_drive_access()
            if body.destination_folder_id:
                ensure_google_drive_folder_access(body.destination_folder_id)
        except GoogleDriveServiceError as exc:
            raise ScheduleServiceError(str(exc)) from exc

    if isinstance(body.backup, SSHBackupRequest):
        profile = get_profile_public(body.backup.connection_id)
        if profile is None:
            raise SSHProfileNotFound("SSH profile not found.")
        kind = "ssh"
        connection_id = str(body.backup.connection_id)
    elif isinstance(body.backup, DatabaseBackupRequest):
        kind = "database"
        connection_id = None
    else:
        raise ScheduleServiceError("Unsupported backup schedule type.")

    try:
        ciphertext = _fernet().encrypt(
            json.dumps(body.backup.model_dump(mode="json", by_alias=True), separators=(",", ":")).encode("utf-8")
        )
    except (TypeError, ValueError) as exc:
        raise ScheduleServiceError("Could not encrypt the scheduled backup configuration.") from exc

    now = datetime.now(timezone.utc)
    start_at = body.start_at.astimezone(timezone.utc)
    schedule_name = body.name
    schedule_id = uuid4().hex
    connection = _open_schedule_store()
    try:
        columns = {column["name"] for column in connection.execute("PRAGMA table_info(backup_schedules)")}
        if "retention_count" in columns:
            # A prior install may still have the original NOT NULL column after
            # its in-place migration added retention_period.
            connection.execute(
                """INSERT INTO backup_schedules
                   (id, name, kind, ssh_connection_id, payload_ciphertext, storage_type, destination_folder, destination_folder_id, frequency,
                    start_at, next_run_at, retention_count, retention_period, enabled, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)""",
                (
                    schedule_id, schedule_name, kind, connection_id, ciphertext,
                    body.storage_type, body.destination_folder, body.destination_folder_id, body.frequency, _utc_iso(start_at), _utc_iso(start_at),
                    min(body.retention_period, 100), body.retention_period, _utc_iso(now),
                ),
            )
        else:
            connection.execute(
                """INSERT INTO backup_schedules
                   (id, name, kind, ssh_connection_id, payload_ciphertext, storage_type, destination_folder, destination_folder_id, frequency,
                    start_at, next_run_at, retention_period, enabled, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)""",
                (
                    schedule_id, schedule_name, kind, connection_id, ciphertext,
                    body.storage_type, body.destination_folder, body.destination_folder_id, body.frequency, _utc_iso(start_at), _utc_iso(start_at),
                    body.retention_period, _utc_iso(now),
                ),
            )
        connection.commit()
        row = connection.execute("SELECT * FROM backup_schedules WHERE id = ?", (schedule_id,)).fetchone()
        return _public_schedule(row)
    except sqlite3.Error as exc:
        connection.rollback()
        raise SSHServiceError("Could not save the backup schedule.") from exc
    finally:
        connection.close()


def list_schedules() -> list[dict[str, Any]]:
    connection = _open_schedule_store()
    try:
        rows = connection.execute(
            "SELECT * FROM backup_schedules ORDER BY enabled DESC, next_run_at, name COLLATE NOCASE"
        ).fetchall()
        return [_public_schedule(row) for row in rows]
    except sqlite3.Error as exc:
        raise SSHServiceError("Could not read backup schedules.") from exc
    finally:
        connection.close()


def set_schedule_enabled(schedule_id: str, enabled: bool) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    connection = _open_schedule_store()
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT * FROM backup_schedules WHERE id = ?", (schedule_id,)).fetchone()
        if row is None:
            raise ScheduleNotFound("Backup schedule not found")
        next_run = datetime.fromisoformat(row["next_run_at"])
        if enabled:
            next_run = _next_occurrence(next_run, row["frequency"], now)
        connection.execute(
            "UPDATE backup_schedules SET enabled = ?, next_run_at = ? WHERE id = ?",
            (int(enabled), _utc_iso(next_run), schedule_id),
        )
        connection.commit()
        updated = connection.execute("SELECT * FROM backup_schedules WHERE id = ?", (schedule_id,)).fetchone()
        return _public_schedule(updated)
    except ScheduleNotFound:
        connection.rollback()
        raise
    except sqlite3.Error as exc:
        connection.rollback()
        raise SSHServiceError("Could not update the backup schedule.") from exc
    finally:
        connection.close()


def set_schedule_next_run(schedule_id: str, next_run_at: datetime) -> dict[str, Any]:
    if next_run_at.tzinfo is None or next_run_at.utcoffset() is None:
        raise ScheduleServiceError("Next backup time must include a timezone.")
    if next_run_at.astimezone(timezone.utc) <= datetime.now(timezone.utc):
        raise ScheduleServiceError("Next backup time must be in the future.")

    connection = _open_schedule_store()
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT id FROM backup_schedules WHERE id = ?", (schedule_id,)).fetchone()
        if row is None:
            raise ScheduleNotFound("Backup schedule not found")
        connection.execute(
            "UPDATE backup_schedules SET next_run_at = ? WHERE id = ?",
            (_utc_iso(next_run_at), schedule_id),
        )
        connection.commit()
        updated = connection.execute("SELECT * FROM backup_schedules WHERE id = ?", (schedule_id,)).fetchone()
        return _public_schedule(updated)
    except ScheduleNotFound:
        connection.rollback()
        raise
    except sqlite3.Error as exc:
        connection.rollback()
        raise SSHServiceError("Could not update the backup schedule time.") from exc
    finally:
        connection.close()


def delete_schedule(schedule_id: str) -> bool:
    connection = _open_schedule_store()
    try:
        cursor = connection.execute("DELETE FROM backup_schedules WHERE id = ?", (schedule_id,))
        connection.commit()
        return cursor.rowcount > 0
    except sqlite3.Error as exc:
        raise SSHServiceError("Could not delete the backup schedule.") from exc
    finally:
        connection.close()


def disable_schedules_for_connection(connection_id: str) -> int:
    connection = _open_schedule_store()
    try:
        cursor = connection.execute(
            """UPDATE backup_schedules
               SET enabled = 0, last_status = 'paused', last_error = 'Saved SSH connection was deleted.'
               WHERE ssh_connection_id = ? AND enabled = 1""",
            (connection_id,),
        )
        connection.commit()
        return cursor.rowcount
    except sqlite3.Error as exc:
        raise SSHServiceError("Could not pause schedules for the deleted SSH connection.") from exc
    finally:
        connection.close()


def claim_due_schedules() -> list[dict[str, Any]]:
    now = datetime.now(timezone.utc)
    now_iso = _utc_iso(now)
    connection = _open_schedule_store()
    try:
        connection.execute("BEGIN IMMEDIATE")
        rows = connection.execute(
            "SELECT * FROM backup_schedules WHERE enabled = 1 AND next_run_at <= ? ORDER BY next_run_at",
            (now_iso,),
        ).fetchall()
        claimed: list[dict[str, Any]] = []
        for row in rows:
            due = datetime.fromisoformat(row["next_run_at"])
            next_run = _next_occurrence(due, row["frequency"], now)
            connection.execute(
                """UPDATE backup_schedules
                   SET next_run_at = ?, last_run_at = ?, last_status = 'queued',
                       last_job_id = NULL, last_error = NULL
                   WHERE id = ? AND enabled = 1""",
                (_utc_iso(next_run), now_iso, row["id"]),
            )
            record = dict(row)
            record["next_run_at"] = _utc_iso(next_run)
            claimed.append(record)
        connection.commit()
        return claimed
    except sqlite3.Error as exc:
        connection.rollback()
        raise SSHServiceError("Could not load due backup schedules.") from exc
    finally:
        connection.close()


def decrypt_schedule_backup(ciphertext: bytes) -> DatabaseBackupRequest | SSHBackupRequest:
    try:
        payload = json.loads(_fernet().decrypt(ciphertext).decode("utf-8"))
        if payload.get("kind") == "database":
            return DatabaseBackupRequest.model_validate(payload)
        if payload.get("kind") == "ssh":
            return SSHBackupRequest.model_validate(payload)
    except (InvalidToken, ValueError, TypeError, UnicodeDecodeError) as exc:
        raise ScheduleServiceError("Saved backup configuration cannot be decrypted; check SSH_CREDENTIALS_KEY.") from exc
    raise ScheduleServiceError("Saved backup configuration is invalid.")


def record_schedule_run(schedule_id: str, job_id: str | None, status: str, error: str | None) -> None:
    connection = _open_schedule_store()
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT last_status FROM backup_schedules WHERE id = ?",
            (schedule_id,),
        ).fetchone()
        if row is None:
            connection.commit()
            return
        is_new_terminal_result = status in {"completed", "failed"} and row["last_status"] not in {"completed", "failed"}
        connection.execute(
            """UPDATE backup_schedules
               SET last_job_id = ?, last_status = ?, last_error = ?,
                   successful_runs = successful_runs + ?,
                   failed_runs = failed_runs + ?
               WHERE id = ?""",
            (
                job_id,
                status,
                error,
                int(is_new_terminal_result and status == "completed"),
                int(is_new_terminal_result and status == "failed"),
                schedule_id,
            ),
        )
        connection.commit()
    except sqlite3.Error as exc:
        raise SSHServiceError("Could not update backup schedule status.") from exc
    finally:
        connection.close()


def _safe_output_file(filename: str) -> Path | None:
    if not filename or "\\" in filename or "\x00" in filename:
        return None
    relative = PurePosixPath(filename)
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
        return None
    output_dir = config.BACKUP_OUTPUT_DIR.resolve()
    candidate = output_dir.joinpath(*relative.parts).resolve()
    try:
        candidate.relative_to(output_dir)
    except ValueError:
        return None
    return candidate if candidate != output_dir else None


def record_scheduled_artifact(
    schedule_id: str,
    job_id: str,
    filename: str,
    created_at: str,
    size: int,
    frequency: str,
    retention_period: int,
    storage_type: str = "local",
) -> list[str]:
    """Persist the new artifact, then remove artifacts outside its time window."""
    connection = _open_schedule_store()
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """INSERT INTO scheduled_backup_artifacts
               (schedule_id, job_id, filename, storage_type, created_at, size)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (schedule_id, job_id, filename, storage_type, created_at, size),
        )
        connection.commit()
    except sqlite3.Error as exc:
        connection.rollback()
        raise SSHServiceError("Could not record the scheduled backup artifact.") from exc
    finally:
        connection.close()

    try:
        connection = _open_schedule_store()
    except SSHServiceError:
        audit("scheduled_retention_incomplete", schedule_id=schedule_id, failed_deletions="storage")
        return []
    try:
        interval = _interval(frequency) * retention_period
        cutoff = _utc_iso(datetime.now(timezone.utc) - interval)
        old_rows = connection.execute(
            """SELECT id, job_id, filename, storage_type FROM scheduled_backup_artifacts
               WHERE schedule_id = ? AND created_at <= ?
               ORDER BY created_at, id""",
            (schedule_id, cutoff),
        ).fetchall()
    except sqlite3.Error:
        audit("scheduled_retention_incomplete", schedule_id=schedule_id, failed_deletions="database")
        return []
    finally:
        connection.close()

    pruned_job_ids: list[str] = []
    retention_failures = 0
    for row in old_rows:
        if row["storage_type"] == "google_drive":
            try:
                delete_google_drive_file(str(row["filename"]))
            except GoogleDriveServiceError:
                retention_failures += 1
                continue
        else:
            output_file = _safe_output_file(row["filename"])
            if output_file is None:
                retention_failures += 1
                continue
            try:
                output_file.unlink(missing_ok=True)
            except OSError:
                retention_failures += 1
                continue

        retention_connection: sqlite3.Connection | None = None
        try:
            retention_connection = _open_schedule_store()
            retention_connection.execute("DELETE FROM scheduled_backup_artifacts WHERE id = ?", (row["id"],))
            retention_connection.commit()
        except (SSHServiceError, sqlite3.Error):
            retention_failures += 1
            continue
        finally:
            if retention_connection is not None:
                retention_connection.close()
        pruned_job_ids.append(str(row["job_id"]))

    if retention_failures:
        audit("scheduled_retention_incomplete", schedule_id=schedule_id, failed_deletions=retention_failures)
    for pruned_job_id in pruned_job_ids:
        audit("scheduled_backup_pruned", schedule_id=schedule_id, job_id=pruned_job_id)
    return pruned_job_ids
