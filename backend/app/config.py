from __future__ import annotations

import os
from pathlib import Path

from cryptography.fernet import Fernet
from dotenv import load_dotenv


BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = BACKEND_DIR.parent

# Let backend/.env override a root .env while keeping shell variables highest priority.
load_dotenv(BACKEND_DIR / ".env", override=False)
load_dotenv(PROJECT_DIR / ".env", override=False)


def _csv_env(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.getenv(name, default).split(",") if item.strip()]


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc


def _project_path(value: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = PROJECT_DIR / path
    return path.resolve()


def _is_placeholder(value: str) -> bool:
    normalized = value.strip().casefold().replace("-", "_").replace(" ", "_")
    return normalized.startswith(
        (
            "replace_",
            "your_",
            "change_",
            "changeme",
            "placeholder",
            "example_",
            "sample_",
            "set_",
            "insert_",
        )
    )


INITIAL_ADMIN_USERNAME = os.getenv("INITIAL_ADMIN_USERNAME", "")
INITIAL_ADMIN_PASSWORD = os.getenv("INITIAL_ADMIN_PASSWORD", "")
JWT_SECRET_KEY = os.getenv("JWT_SECRET_KEY", "")
ACCESS_TOKEN_MINUTES = _int_env("ACCESS_TOKEN_MINUTES", 60)
LOGIN_RATE_LIMIT_ATTEMPTS = _int_env("LOGIN_RATE_LIMIT_ATTEMPTS", 8)
LOGIN_RATE_LIMIT_WINDOW_SECONDS = _int_env("LOGIN_RATE_LIMIT_WINDOW_SECONDS", 300)
LOGIN_RATE_LIMIT_COOLDOWN_SECONDS = _int_env("LOGIN_RATE_LIMIT_COOLDOWN_SECONDS", 300)
BACKUP_OUTPUT_DIR = _project_path(os.getenv("BACKUP_OUTPUT_DIR", "./data/backups"))
CORS_ORIGINS = _csv_env("CORS_ORIGINS", "http://localhost:5173")
SQLSERVER_ODBC_DRIVER = os.getenv("SQLSERVER_ODBC_DRIVER", "ODBC Driver 18 for SQL Server")
SQLSERVER_TRUST_SERVER_CERTIFICATE = os.getenv("SQLSERVER_TRUST_SERVER_CERTIFICATE", "false").lower() in {
    "1",
    "true",
    "yes",
}
BACKUP_TIMEOUT_SECONDS = _int_env("BACKUP_TIMEOUT_SECONDS", 3600)
BACKUP_WORKERS = _int_env("BACKUP_WORKERS", 1)
BACKUP_QUEUE_LIMIT = _int_env("BACKUP_QUEUE_LIMIT", 20)
SSH_PROFILES_DB = _project_path(os.getenv("SSH_PROFILES_DB", "./data/ssh_profiles.sqlite3"))
SSH_CREDENTIALS_KEY = os.getenv("SSH_CREDENTIALS_KEY", "")
SSH_CONNECT_TIMEOUT_SECONDS = _int_env("SSH_CONNECT_TIMEOUT_SECONDS", 10)
SSH_READ_TIMEOUT_SECONDS = _int_env("SSH_READ_TIMEOUT_SECONDS", 30)
PUBLIC_APP_URL = os.getenv("PUBLIC_APP_URL", "http://localhost:8080").rstrip("/")
GOOGLE_PICKER_API_KEY = os.getenv("GOOGLE_PICKER_API_KEY", "").strip()
GOOGLE_CLOUD_PROJECT_NUMBER = os.getenv("GOOGLE_CLOUD_PROJECT_NUMBER", "").strip()


def validate_auth_configuration() -> None:
    if not INITIAL_ADMIN_USERNAME or not INITIAL_ADMIN_PASSWORD:
        raise RuntimeError("Set INITIAL_ADMIN_USERNAME and INITIAL_ADMIN_PASSWORD in the environment")
    if len(INITIAL_ADMIN_PASSWORD) < 12:
        raise RuntimeError("INITIAL_ADMIN_PASSWORD must be at least 12 characters")
    if _is_placeholder(INITIAL_ADMIN_PASSWORD):
        raise RuntimeError("Replace the INITIAL_ADMIN_PASSWORD placeholder in the environment")
    if len(JWT_SECRET_KEY) < 32:
        raise RuntimeError("JWT_SECRET_KEY must be at least 32 characters")
    if _is_placeholder(JWT_SECRET_KEY):
        raise RuntimeError("Replace the JWT_SECRET_KEY placeholder in the environment")
    if ACCESS_TOKEN_MINUTES < 1:
        raise RuntimeError("ACCESS_TOKEN_MINUTES must be positive")
    if min(
        LOGIN_RATE_LIMIT_ATTEMPTS,
        LOGIN_RATE_LIMIT_WINDOW_SECONDS,
        LOGIN_RATE_LIMIT_COOLDOWN_SECONDS,
    ) < 1:
        raise RuntimeError("Login rate-limit settings must be positive")


def validate_ssh_configuration() -> None:
    if not SSH_CREDENTIALS_KEY or _is_placeholder(SSH_CREDENTIALS_KEY):
        raise RuntimeError("Set a generated SSH_CREDENTIALS_KEY in the environment")
    try:
        Fernet(SSH_CREDENTIALS_KEY.encode("ascii"))
    except (UnicodeEncodeError, ValueError, TypeError) as exc:
        raise RuntimeError("SSH_CREDENTIALS_KEY must be a valid Fernet key") from exc
    if SSH_CONNECT_TIMEOUT_SECONDS < 1 or SSH_READ_TIMEOUT_SECONDS < 1:
        raise RuntimeError("SSH connection and read timeouts must be positive")


def validate_backup_queue_configuration() -> None:
    if not 1 <= BACKUP_WORKERS <= 16:
        raise RuntimeError("BACKUP_WORKERS must be between 1 and 16")
    if not 1 <= BACKUP_QUEUE_LIMIT <= 1000:
        raise RuntimeError("BACKUP_QUEUE_LIMIT must be between 1 and 1000")

