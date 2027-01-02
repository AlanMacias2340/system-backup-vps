from __future__ import annotations

import hmac
import ipaddress
import logging
import re
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse

from . import config
from .audit import audit
from .auth import decode_token, issue_token, require_user
from .database import list_tables
from .database_profiles import (
    DatabaseProfileError,
    DatabaseProfileNotFound,
    create_database_profile,
    delete_database_profile,
    get_database_profile,
    list_database_profiles,
    update_database_profile,
)
from .jobs import create_job, discard_job, enqueue_backup_job, get_job, list_jobs
from .job_store import BackupQueueFull
from .login_throttle import login_throttle
from .models import (
    BackupCreateRequest,
    BackupScheduleCreateRequest,
    BackupScheduleUpdateRequest,
    DatabaseConnection,
    DatabaseConnectionProfileCreateRequest,
    GoogleDriveOAuthConfigRequest,
    LoginRequest,
    SSHConnectionCreateRequest,
    SSHHostKeyRequest,
)
from .schedule_store import (
    ScheduleNotFound,
    ScheduleServiceError,
    create_schedule,
    delete_schedule,
    disable_schedules_for_connection,
    list_schedules,
    set_schedule_enabled,
    set_schedule_next_run,
)
from .scheduler import start_scheduler, stop_scheduler
from .storage_service import (
    GoogleDriveServiceError,
    begin_google_drive_connection,
    disconnect_google_drive,
    ensure_google_drive_access,
    ensure_google_drive_folder_access,
    finish_google_drive_connection,
    get_google_drive_folder,
    get_google_drive_picker_config,
    get_google_drive_status,
    list_google_drive_folders,
    save_google_drive_oauth_config,
    stream_google_drive_backup,
)
from .ssh_service import (
    SSHHostKeyMismatch,
    SSHProfileNotFound,
    SSHServiceError,
    browse_remote,
    create_profile,
    delete_profile,
    get_remote_fingerprint,
    list_profiles,
)


class _OAuthCallbackAccessLogFilter(logging.Filter):
    """Keep authorization codes and OAuth state out of Uvicorn access logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            sanitized_args = []
            for value in record.args:
                if isinstance(value, str) and "/api/storage/google-drive/callback" in value:
                    value = value.split("?", 1)[0]
                sanitized_args.append(value)
            record.args = tuple(sanitized_args)
        return True


logging.getLogger("uvicorn.access").addFilter(_OAuthCallbackAccessLogFilter())


def _safe_database_driver_code(exc: Exception) -> str | None:
    """Return only a structured SQLSTATE/driver number, never driver text."""
    sqlstate = getattr(exc, "sqlstate", None)
    if isinstance(sqlstate, str) and re.fullmatch(r"[A-Z0-9]{5}", sqlstate.upper()):
        return sqlstate.upper()

    for argument in getattr(exc, "args", ()):
        if isinstance(argument, int) and 0 <= argument <= 999999:
            return str(argument)
        if isinstance(argument, str) and re.fullmatch(r"[A-Z0-9]{5}", argument.strip().upper()):
            return argument.strip().upper()
    return None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    start_scheduler()
    try:
        yield
    finally:
        stop_scheduler()


app = FastAPI(
    title="Backup Manager API",
    description="Authenticated API for creating backups and configuring storage connections.",
    version="0.1.0",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.exception_handler(RequestValidationError)
async def sanitize_ssh_validation_errors(request: Request, exc: RequestValidationError):
    # Default validation responses include rejected input values. SSH payloads
    # can contain secrets, so only return a generic field-validation message.
    sensitive_request_paths = (
        "/api/auth/",
        "/api/ssh/",
        "/api/databases/",
        "/api/backups",
        "/api/schedules",
        "/api/storage/",
    )
    if request.url.path.startswith(sensitive_request_paths):
        return JSONResponse(status_code=422, content={"detail": "Invalid request fields"})
    return await request_validation_exception_handler(request, exc)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


def _login_client_key(request: Request) -> str:
    # The bundled Nginx overwrites X-Real-IP. The backend port is not published
    # to the host, so do not trust the caller-controlled X-Forwarded-For chain.
    forwarded_peer = request.headers.get("x-real-ip", "")
    try:
        return str(ipaddress.ip_address(forwarded_peer))
    except ValueError:
        return request.client.host if request.client is not None else "unknown"


@app.post("/api/auth/login")
def login(body: LoginRequest, request: Request) -> dict[str, str | int]:
    source_ip = _login_client_key(request)
    retry_after = login_throttle.retry_after(source_ip)
    if retry_after:
        audit("login_throttled")
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many login attempts. Try again after the cooldown.",
            headers={"Retry-After": str(retry_after)},
        )
    try:
        config.validate_auth_configuration()
    except RuntimeError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is not configured. Set the initial admin and JWT secret in the environment.",
        )
    user_matches = hmac.compare_digest(
        body.username.encode("utf-8"), config.INITIAL_ADMIN_USERNAME.encode("utf-8")
    )
    password_matches = hmac.compare_digest(
        body.password.encode("utf-8"), config.INITIAL_ADMIN_PASSWORD.encode("utf-8")
    )
    if not (user_matches and password_matches):
        login_throttle.record_failure(source_ip)
        audit("login_failed")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid username or password")
    login_throttle.record_success(source_ip)
    audit("login_succeeded")
    access_token = issue_token(body.username)
    expires_at = int(decode_token(access_token)["exp"])
    return {"access_token": access_token, "token_type": "bearer", "expires_at": expires_at}


@app.get("/api/databases/connections")
def database_connections(_: str = Depends(require_user)) -> list[dict[str, object]]:
    try:
        return list_database_profiles()
    except (DatabaseProfileError, SSHServiceError) as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))


@app.post("/api/databases/connections/{profile_id}/load")
def load_database_connection(
    profile_id: str,
    response: Response,
    _: str = Depends(require_user),
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store"
    try:
        return get_database_profile(profile_id)
    except DatabaseProfileNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except (DatabaseProfileError, SSHServiceError) as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))


@app.post("/api/databases/connections", status_code=status.HTTP_201_CREATED)
def save_database_connection(
    body: DatabaseConnectionProfileCreateRequest,
    _: str = Depends(require_user),
) -> dict[str, object]:
    try:
        profile = create_database_profile(body)
        audit("database_profile_created", profile_id=profile["id"], engine=profile["engine"])
        return profile
    except (DatabaseProfileError, SSHServiceError) as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))


@app.put("/api/databases/connections/{profile_id}")
def edit_database_connection(
    profile_id: str,
    body: DatabaseConnectionProfileCreateRequest,
    _: str = Depends(require_user),
) -> dict[str, object]:
    try:
        profile = update_database_profile(profile_id, body)
        audit("database_profile_updated", profile_id=profile["id"], engine=profile["engine"])
        return profile
    except DatabaseProfileNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except (DatabaseProfileError, SSHServiceError) as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))


@app.delete("/api/databases/connections/{profile_id}")
def remove_database_connection(profile_id: str, _: str = Depends(require_user)) -> dict[str, bool]:
    try:
        deleted = delete_database_profile(profile_id)
    except (DatabaseProfileError, SSHServiceError) as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Database connection profile not found.")
    audit("database_profile_deleted", profile_id=profile_id)
    return {"deleted": True}


@app.post("/api/databases/tables")
def tables(
    body: DatabaseConnection,
    _: str = Depends(require_user),
) -> dict[str, list[dict[str, str]]]:
    try:
        return {"tables": list_tables(body)}
    except Exception as exc:
        # Connection errors can contain sensitive host and account information.
        # Log only the selected engine, exception class, and structured driver code.
        logging.getLogger("backup_manager.database").warning(
            "database_table_discovery_failed engine=%s exception_type=%s driver_code=%s",
            body.engine,
            type(exc).__name__,
            _safe_database_driver_code(exc) or "unavailable",
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Could not connect or list tables. Check the database settings and API host drivers.",
        )


@app.post("/api/ssh/host-key")
def ssh_host_key(
    body: SSHHostKeyRequest,
    _: str = Depends(require_user),
) -> dict[str, str]:
    # This request model only accepts host/port. The preview performs SSH key
    # exchange without loading credentials or attempting authentication.
    try:
        return {"fingerprint": get_remote_fingerprint(body.host, body.port)}
    except SSHServiceError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))


@app.post("/api/ssh/connections")
def ssh_create_connection(
    body: SSHConnectionCreateRequest,
    _: str = Depends(require_user),
) -> dict[str, object]:
    try:
        profile = create_profile(body)
        audit("ssh_profile_created", profile_id=profile["id"])
        return profile
    except SSHHostKeyMismatch as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except SSHServiceError as exc:
        code = (
            status.HTTP_503_SERVICE_UNAVAILABLE
            if "encryption is not configured" in str(exc) or "SSH profile storage" in str(exc)
            else status.HTTP_502_BAD_GATEWAY
        )
        raise HTTPException(status_code=code, detail=str(exc))


@app.get("/api/ssh/connections")
def ssh_list_connections(_: str = Depends(require_user)) -> list[dict[str, object]]:
    try:
        return list_profiles()
    except SSHServiceError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))


@app.delete("/api/ssh/connections/{connection_id}")
def ssh_delete_connection(
    connection_id: str,
    _: str = Depends(require_user),
) -> dict[str, bool]:
    try:
        deleted = delete_profile(connection_id)
    except SSHServiceError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="SSH profile not found")
    try:
        disabled_schedules = disable_schedules_for_connection(connection_id)
    except SSHServiceError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    audit("ssh_profile_deleted", profile_id=connection_id, schedules_disabled=disabled_schedules)
    return {"deleted": True}


@app.get("/api/storage/google-drive")
def google_drive_status(_: str = Depends(require_user)) -> dict[str, object]:
    try:
        return get_google_drive_status()
    except GoogleDriveServiceError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))


@app.get("/api/storage/google-drive/folders")
def google_drive_folders(
    path: str = Query(default="", max_length=500),
    page_token: str | None = Query(default=None, max_length=4096),
    _: str = Depends(require_user),
) -> dict[str, object]:
    try:
        return list_google_drive_folders(path, page_token)
    except GoogleDriveServiceError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))


@app.get("/api/storage/google-drive/folders/{folder_id}")
def google_drive_folder(folder_id: str, _: str = Depends(require_user)) -> dict[str, str]:
    try:
        return get_google_drive_folder(folder_id)
    except GoogleDriveServiceError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@app.get("/api/storage/google-drive/picker")
def google_drive_picker(
    response: Response,
    _: str = Depends(require_user),
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store, private"
    try:
        return get_google_drive_picker_config()
    except GoogleDriveServiceError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))


@app.post("/api/storage/google-drive/configuration")
def save_google_drive_configuration(
    body: GoogleDriveOAuthConfigRequest,
    _: str = Depends(require_user),
) -> dict[str, object]:
    try:
        return save_google_drive_oauth_config(body.client_id, body.client_secret)
    except GoogleDriveServiceError as exc:
        code = (
            status.HTTP_503_SERVICE_UNAVAILABLE
            if "storage is not available" in str(exc)
            or "encryption is not configured" in str(exc)
            or "PUBLIC_APP_URL" in str(exc)
            else status.HTTP_400_BAD_REQUEST
        )
        raise HTTPException(status_code=code, detail=str(exc))


@app.post("/api/storage/google-drive/authorize")
def google_drive_authorize(_: str = Depends(require_user)) -> dict[str, str]:
    try:
        return {"authorization_url": begin_google_drive_connection()}
    except GoogleDriveServiceError as exc:
        code = status.HTTP_503_SERVICE_UNAVAILABLE if "not configured" in str(exc) else status.HTTP_502_BAD_GATEWAY
        raise HTTPException(status_code=code, detail=str(exc))


@app.get("/api/storage/google-drive/callback", include_in_schema=False)
def google_drive_callback(
    state: str | None = Query(default=None),
    code: str | None = Query(default=None),
    error: str | None = Query(default=None),
) -> RedirectResponse:
    try:
        finish_google_drive_connection(state, code, error)
        result = "connected"
        logging.getLogger("backup_manager.storage").info("google_drive_oauth_callback_succeeded")
    except GoogleDriveServiceError as exc:
        # Service errors contain only fixed, user-facing diagnostics. Never log
        # callback query values such as the authorization code or OAuth state.
        logging.getLogger("backup_manager.storage").warning(
            "google_drive_oauth_callback_failed reason=%s",
            str(exc),
        )
        result = "error"
    return RedirectResponse(
        f"{config.PUBLIC_APP_URL}/app/storage?google_drive={result}",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@app.delete("/api/storage/google-drive")
def google_drive_disconnect(_: str = Depends(require_user)) -> dict[str, bool]:
    try:
        disconnect_google_drive()
    except GoogleDriveServiceError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    return {"disconnected": True}


@app.get("/api/ssh/connections/{connection_id}/files")
def ssh_browse_files(
    connection_id: str,
    path: str | None = Query(default=None),
    _: str = Depends(require_user),
) -> dict[str, object]:
    try:
        return browse_remote(connection_id, path)
    except SSHServiceError as exc:
        message = str(exc)
        if message == "SSH profile not found.":
            code = status.HTTP_404_NOT_FOUND
        elif "credential encryption is not configured" in message or "SSH_CREDENTIALS_KEY" in message:
            code = status.HTTP_503_SERVICE_UNAVAILABLE
        elif "absolute POSIX paths" in message:
            code = status.HTTP_400_BAD_REQUEST
        else:
            code = status.HTTP_502_BAD_GATEWAY
        raise HTTPException(status_code=code, detail=message)


@app.post("/api/backups", status_code=status.HTTP_202_ACCEPTED)
def start_backup(
    body: BackupCreateRequest,
    _: str = Depends(require_user),
) -> dict[str, object]:
    try:
        if body.storage_type == "google_drive":
            ensure_google_drive_access()
            if body.destination_folder_id:
                ensure_google_drive_folder_access(body.destination_folder_id)
        job = create_job(body.backup, storage_type=body.storage_type)
    except SSHProfileNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except SSHServiceError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    except GoogleDriveServiceError as exc:
        code = status.HTTP_503_SERVICE_UNAVAILABLE if "Could not verify access" in str(exc) else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=code, detail=str(exc))
    try:
        enqueue_backup_job(
            job,
            body.backup,
            destination_folder=body.destination_folder,
            destination_folder_id=body.destination_folder_id,
        )
    except BackupQueueFull as exc:
        discard_job(job.id)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={"Retry-After": "5"},
        )
    except SSHServiceError as exc:
        discard_job(job.id)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    audit("backup_job_queued", job_id=job.id, backup_type=job.type, storage_type=body.storage_type)
    return job.public()


@app.post("/api/schedules", status_code=status.HTTP_201_CREATED)
def save_schedule(
    body: BackupScheduleCreateRequest,
    _: str = Depends(require_user),
) -> dict[str, object]:
    try:
        schedule = create_schedule(body)
        audit("backup_schedule_created", schedule_id=schedule["id"], frequency=schedule["frequency"])
        return schedule
    except (SSHServiceError, ScheduleNotFound, ScheduleServiceError) as exc:
        code = status.HTTP_404_NOT_FOUND if isinstance(exc, ScheduleNotFound) else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=code, detail=str(exc))


@app.get("/api/schedules")
def schedules(_: str = Depends(require_user)) -> list[dict[str, object]]:
    try:
        return list_schedules()
    except SSHServiceError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))


@app.patch("/api/schedules/{schedule_id}")
def update_schedule(
    schedule_id: str,
    body: BackupScheduleUpdateRequest,
    _: str = Depends(require_user),
) -> dict[str, object]:
    try:
        if body.enabled is not None:
            schedule = set_schedule_enabled(schedule_id, body.enabled)
            audit("backup_schedule_enabled" if body.enabled else "backup_schedule_paused", schedule_id=schedule_id)
        elif body.next_run_at is not None:
            schedule = set_schedule_next_run(schedule_id, body.next_run_at)
            audit("backup_schedule_rescheduled", schedule_id=schedule_id)
        else:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Choose a schedule update.")
        return schedule
    except ScheduleNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ScheduleServiceError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except SSHServiceError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))


@app.delete("/api/schedules/{schedule_id}")
def remove_schedule(schedule_id: str, _: str = Depends(require_user)) -> dict[str, bool]:
    try:
        deleted = delete_schedule(schedule_id)
    except SSHServiceError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Backup schedule not found")
    audit("backup_schedule_deleted", schedule_id=schedule_id)
    return {"deleted": True}


@app.get("/api/backups")
def backups(_: str = Depends(require_user)) -> list[dict[str, object]]:
    try:
        return list_jobs()
    except SSHServiceError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))


@app.get("/api/backups/{job_id}")
def backup_status(job_id: str, _: str = Depends(require_user)) -> dict[str, object]:
    try:
        job = get_job(job_id)
    except SSHServiceError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    if job is None:
        raise HTTPException(status_code=404, detail="Backup job not found")
    return job.public()


@app.get("/api/backups/{job_id}/download")
def download_backup(job_id: str, _: str = Depends(require_user)) -> Response:
    try:
        job = get_job(job_id)
    except SSHServiceError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    if job is None:
        raise HTTPException(status_code=404, detail="Backup job not found")
    if job.status != "completed":
        raise HTTPException(status_code=409, detail="Backup file is not available")
    if job.storage_type == "google_drive":
        if not job.drive_file_id:
            raise HTTPException(status_code=409, detail="Backup file is not available")
        try:
            stream = stream_google_drive_backup(job.drive_file_id)
        except GoogleDriveServiceError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))
        filename = job.filename or f"backup-{job.id}.zip"
        return StreamingResponse(
            stream,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    if job.status != "completed" or job.output_file is None or not job.output_file.is_file():
        raise HTTPException(status_code=409, detail="Backup file is not available")
    return FileResponse(job.output_file, filename=job.filename or job.output_file.name)

