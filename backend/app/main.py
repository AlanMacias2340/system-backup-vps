from __future__ import annotations

import hmac

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from . import config
from .auth import issue_token, require_user
from .database import list_tables
from .jobs import create_job, get_job, list_jobs, run_backup
from .models import (
    BackupRequest,
    DatabaseConnection,
    LoginRequest,
    SSHConnectionCreateRequest,
    SSHHostKeyRequest,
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


app = FastAPI(
    title="Backup Manager API",
    description="Authenticated API for browsing SSH server paths and creating database or file backups.",
    version="0.1.0",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.exception_handler(RequestValidationError)
async def sanitize_ssh_validation_errors(request: Request, exc: RequestValidationError):
    # Default validation responses include rejected input values. SSH payloads
    # can contain secrets, so only return a generic field-validation message.
    if request.url.path.startswith("/api/ssh/"):
        return JSONResponse(status_code=422, content={"detail": "Invalid SSH request fields"})
    return await request_validation_exception_handler(request, exc)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/auth/login")
def login(body: LoginRequest) -> dict[str, str]:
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
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid username or password")
    return {"access_token": issue_token(body.username), "token_type": "bearer"}


@app.post("/api/databases/tables")
def tables(
    body: DatabaseConnection,
    _: str = Depends(require_user),
) -> dict[str, list[dict[str, str]]]:
    try:
        return {"tables": list_tables(body)}
    except Exception:
        # Connection errors can contain sensitive host and account information.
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
        return create_profile(body)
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
    return {"deleted": True}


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
    body: BackupRequest,
    background_tasks: BackgroundTasks,
    _: str = Depends(require_user),
) -> dict[str, object]:
    try:
        job = create_job(body)
    except SSHProfileNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except SSHServiceError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    background_tasks.add_task(run_backup, job.id, body)
    return job.public()


@app.get("/api/backups")
def backups(_: str = Depends(require_user)) -> list[dict[str, object]]:
    return list_jobs()


@app.get("/api/backups/{job_id}/download")
def download_backup(job_id: str, _: str = Depends(require_user)) -> FileResponse:
    job = get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Backup job not found")
    if job.status != "completed" or job.output_file is None or not job.output_file.is_file():
        raise HTTPException(status_code=409, detail="Backup file is not available")
    return FileResponse(job.output_file, filename=job.filename or job.output_file.name)

