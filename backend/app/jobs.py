from __future__ import annotations

import re
import threading
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

from . import config
from .audit import audit
from .database import BackupOperationError, backup_database
from .models import DatabaseBackupRequest, SSHBackupRequest
from .schedule_store import record_scheduled_artifact
from .storage_service import GoogleDriveServiceError, upload_backup_to_google_drive
from .ssh_service import SSHProfileNotFound, SSHServiceError, backup_remote_files, get_profile_public


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _scheduled_backup_filename(schedule_name: str) -> str:
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d-%H-%M-%S-utc")
    suffix = f"-{timestamp}.zip"
    safe_name = re.sub(r"[^\w.-]+", "-", schedule_name.strip().lower(), flags=re.UNICODE)
    safe_name = re.sub(r"-+", "-", safe_name).strip(".-")
    if not safe_name:
        safe_name = "scheduled-backup"

    # Keep the complete filename within common filesystem component limits.
    max_name_bytes = 255 - len(suffix.encode("utf-8"))
    safe_name = safe_name.encode("utf-8")[:max_name_bytes].decode("utf-8", errors="ignore").rstrip(".-")
    if not safe_name:
        safe_name = "scheduled-backup"
    return f"{safe_name}{suffix}"


def _remove_partial(path: Path | None) -> None:
    if path is not None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def _resolve_output_directory(destination_folder: str | None) -> Path:
    root = config.BACKUP_OUTPUT_DIR.resolve()
    folder = (destination_folder or "").strip()
    if folder:
        relative = PurePosixPath(folder)
        if (
            relative.is_absolute()
            or "\\" in folder
            or "\x00" in folder
            or any(part in {"", ".", ".."} for part in relative.parts)
        ):
            raise ValueError("Backup destination must stay inside the server backup directory.")
        destination = root.joinpath(*relative.parts).resolve()
        try:
            destination.relative_to(root)
        except ValueError as exc:
            raise ValueError("Backup destination must stay inside the server backup directory.") from exc
    else:
        destination = root

    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root.chmod(0o700)
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not destination.is_dir():
        raise ValueError("Backup destination is not a directory.")
    destination.chmod(0o700)
    return destination


@dataclass
class BackupJob:
    id: str
    source: str
    type: str
    status: str = "queued"
    storage_type: str = "local"
    schedule_id: str | None = None
    created_at: str = field(default_factory=_now)
    finished_at: str | None = None
    size: int | None = None
    filename: str | None = None
    error: str | None = None
    progress: str = "Queued for processing"
    progress_log: list[dict[str, str]] = field(default_factory=list)
    output_file: Path | None = field(default=None, repr=False)
    drive_file_id: str | None = field(default=None, repr=False)

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "source": self.source,
            "type": self.type,
            "storage_type": self.storage_type,
            "status": self.status,
            "schedule_id": self.schedule_id,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "size": self.size,
            "filename": self.filename,
            "error": self.error,
            "progress": self.progress,
            "progress_log": self.progress_log,
        }


_jobs: dict[str, BackupJob] = {}
_lock = threading.RLock()


def create_job(
    request: DatabaseBackupRequest | SSHBackupRequest,
    *,
    schedule_id: str | None = None,
    storage_type: str = "local",
) -> BackupJob:
    job_id = uuid4().hex
    if isinstance(request, DatabaseBackupRequest):
        job = BackupJob(id=job_id, source=request.engine, type="database", schedule_id=schedule_id, storage_type=storage_type)
    else:
        profile = get_profile_public(request.connection_id)
        if profile is None:
            raise SSHProfileNotFound("SSH profile not found.")
        safe_values = [
            "".join(char for char in str(value) if char.isprintable()).strip()
            for value in (profile["name"], profile["username"], profile["host"])
        ]
        source = f"{safe_values[0]} ({safe_values[1]}@{safe_values[2]})"[:320]
        job = BackupJob(id=job_id, source=source, type="ssh", schedule_id=schedule_id, storage_type=storage_type)
    with _lock:
        _jobs[job.id] = job
    return job


def get_job(job_id: str) -> BackupJob | None:
    with _lock:
        return _jobs.get(job_id)


def list_jobs() -> list[dict[str, Any]]:
    with _lock:
        recent = sorted(_jobs.values(), key=lambda job: job.created_at, reverse=True)
        return [job.public() for job in recent[:100]]


def _update_progress(job: BackupJob, message: str) -> None:
    entry = {"at": _now(), "message": message}
    with _lock:
        job.progress = message
        job.progress_log = [*job.progress_log[-7:], entry]
    audit("backup_progress", job_id=job.id, stage=message)


def run_backup(
    job_id: str,
    request: DatabaseBackupRequest | SSHBackupRequest,
    *,
    schedule_id: str | None = None,
    schedule_name: str | None = None,
    schedule_frequency: str = "daily",
    retention_period: int = 7,
    destination_folder: str | None = None,
    destination_folder_id: str | None = None,
    storage_type: str = "local",
) -> None:
    job = get_job(job_id)
    if job is None:
        return
    with _lock:
        job.status = "running"
    audit("backup_started", job_id=job.id, backup_type=job.type, schedule_id=schedule_id or "manual")
    _update_progress(job, "Preparing backup")

    output_file: Path | None = None
    partial_file: Path | None = None
    artifact_size = 0
    try:
        _update_progress(job, "Preparing destination folder")
        output_directory = _resolve_output_directory(".staging" if storage_type == "google_drive" else destination_folder)
        backup_filename = (
            _scheduled_backup_filename(schedule_name)
            if schedule_id is not None and schedule_name
            else f"{job.id}.zip"
        )
        if isinstance(request, DatabaseBackupRequest):
            output_file = output_directory / backup_filename
            job.filename = output_file.name
            job.output_file = output_file
            _update_progress(job, "Exporting selected database data")
            if request.engine == "sqlserver":
                backup_database(request, output_file)
            else:
                extension = ".dump" if request.engine == "postgres" else ".sql"
                partial_file = output_directory / f"{job.id}{extension}"
                backup_database(request, partial_file)
                _update_progress(job, "Compressing database export into ZIP")
                with zipfile.ZipFile(output_file, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                    archive.write(partial_file, arcname=f"database-backup{extension}")
                partial_file.unlink(missing_ok=True)
                partial_file = None
            _update_progress(job, "Verifying database ZIP archive")
        else:
            output_file = output_directory / backup_filename
            job.filename = output_file.name
            job.output_file = output_file
            backup_remote_files(
                request.connection_id,
                request.paths,
                output_file,
                progress=lambda message: _update_progress(job, message),
            )
        artifact_size = output_file.stat().st_size
        artifact_reference = output_file.relative_to(config.BACKUP_OUTPUT_DIR.resolve()).as_posix()
        if storage_type == "google_drive":
            _update_progress(job, "Uploading backup to Google Drive")
            uploaded = upload_backup_to_google_drive(
                output_file,
                destination_folder or "scheduled",
                output_file.name,
                destination_folder_id,
            )
            job.drive_file_id = str(uploaded["id"])
            job.filename = output_file.name
            job.output_file = None
            artifact_reference = job.drive_file_id
            artifact_size = int(uploaded["size"])
            _remove_partial(output_file)
        if schedule_id is not None:
            _update_progress(job, "Applying scheduled retention")
            try:
                pruned_job_ids = record_scheduled_artifact(
                    schedule_id,
                    job.id,
                    artifact_reference,
                    _now(),
                    artifact_size,
                    schedule_frequency,
                    retention_period,
                    storage_type,
                )
            except SSHServiceError:
                # The backup itself succeeded. Keep it if retention metadata is
                # temporarily unavailable; pruning must never discard the new copy.
                audit("scheduled_artifact_index_failed", schedule_id=schedule_id, job_id=job.id)
            else:
                with _lock:
                    for old_job_id in pruned_job_ids:
                        old_job = _jobs.get(old_job_id)
                        if old_job is not None:
                            old_job.status = "expired"
                            old_job.error = "Removed by the scheduled backup retention policy."
        _update_progress(job, "Backup complete")
        with _lock:
            job.status = "completed"
            job.size = artifact_size
            job.finished_at = _now()
        audit("backup_completed", job_id=job.id, backup_type=job.type, size=job.size or 0)
    except BackupOperationError as exc:
        _remove_partial(output_file or job.output_file)
        _remove_partial(partial_file)
        _update_progress(job, "Backup failed")
        with _lock:
            job.status = "failed"
            job.error = str(exc)
            job.finished_at = _now()
        audit("backup_failed", job_id=job.id, backup_type=job.type)
    except GoogleDriveServiceError as exc:
        _remove_partial(output_file or job.output_file)
        _remove_partial(partial_file)
        _update_progress(job, "Backup failed")
        with _lock:
            job.status = "failed"
            job.error = str(exc)
            job.finished_at = _now()
        audit("backup_failed", job_id=job.id, backup_type=job.type)
    except SSHServiceError as exc:
        _remove_partial(output_file or job.output_file)
        _remove_partial(partial_file)
        _update_progress(job, "Backup failed")
        with _lock:
            job.status = "failed"
            job.error = str(exc)
            job.finished_at = _now()
        audit("backup_failed", job_id=job.id, backup_type=job.type)
    except Exception:
        _remove_partial(output_file or job.output_file)
        _remove_partial(partial_file)
        _update_progress(job, "Backup failed")
        with _lock:
            job.status = "failed"
            job.error = "Backup failed. Check server configuration, file permissions, or database connectivity."
            job.finished_at = _now()
        audit("backup_failed", job_id=job.id, backup_type=job.type)

