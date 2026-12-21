from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from . import config
from .database import BackupOperationError, backup_database
from .models import DatabaseBackupRequest, SSHBackupRequest
from .ssh_service import SSHProfileNotFound, SSHServiceError, backup_remote_files, get_profile_public


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _remove_partial(path: Path | None) -> None:
    if path is not None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


@dataclass
class BackupJob:
    id: str
    source: str
    type: str
    status: str = "queued"
    created_at: str = field(default_factory=_now)
    finished_at: str | None = None
    size: int | None = None
    filename: str | None = None
    error: str | None = None
    output_file: Path | None = field(default=None, repr=False)

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "source": self.source,
            "type": self.type,
            "status": self.status,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "size": self.size,
            "filename": self.filename,
            "error": self.error,
        }


_jobs: dict[str, BackupJob] = {}
_lock = threading.RLock()


def create_job(request: DatabaseBackupRequest | SSHBackupRequest) -> BackupJob:
    job_id = uuid4().hex
    if isinstance(request, DatabaseBackupRequest):
        job = BackupJob(id=job_id, source=request.engine, type="database")
    else:
        profile = get_profile_public(request.connection_id)
        if profile is None:
            raise SSHProfileNotFound("SSH profile not found.")
        safe_values = [
            "".join(char for char in str(value) if char.isprintable()).strip()
            for value in (profile["name"], profile["username"], profile["host"])
        ]
        source = f"{safe_values[0]} ({safe_values[1]}@{safe_values[2]})"[:320]
        job = BackupJob(id=job_id, source=source, type="ssh")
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


def run_backup(
    job_id: str,
    request: DatabaseBackupRequest | SSHBackupRequest,
) -> None:
    job = get_job(job_id)
    if job is None:
        return
    with _lock:
        job.status = "running"

    output_file: Path | None = None
    try:
        config.BACKUP_OUTPUT_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        config.BACKUP_OUTPUT_DIR.chmod(0o700)
        if isinstance(request, DatabaseBackupRequest):
            extension = {"postgres": ".dump", "mysql": ".sql", "sqlserver": ".zip"}[request.engine]
            output_file = config.BACKUP_OUTPUT_DIR / f"{job.id}{extension}"
            job.filename = output_file.name
            job.output_file = output_file
            backup_database(request, output_file)
        else:
            output_file = config.BACKUP_OUTPUT_DIR / f"{job.id}.zip"
            job.filename = output_file.name
            job.output_file = output_file
            backup_remote_files(request.connection_id, request.paths, output_file)
        with _lock:
            job.status = "completed"
            job.size = output_file.stat().st_size
            job.finished_at = _now()
    except BackupOperationError as exc:
        partial_file = output_file or job.output_file
        _remove_partial(partial_file)
        with _lock:
            job.status = "failed"
            job.error = str(exc)
            job.finished_at = _now()
    except SSHServiceError as exc:
        partial_file = output_file or job.output_file
        _remove_partial(partial_file)
        with _lock:
            job.status = "failed"
            job.error = str(exc)
            job.finished_at = _now()
    except Exception:
        partial_file = output_file or job.output_file
        _remove_partial(partial_file)
        with _lock:
            job.status = "failed"
            job.error = "Backup failed. Check server configuration, file permissions, or database connectivity."
            job.finished_at = _now()

