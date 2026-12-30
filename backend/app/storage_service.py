from __future__ import annotations

import json
import logging
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from cryptography.fernet import InvalidToken
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import AuthorizedSession, Request
from google_auth_oauthlib.flow import Flow
from google.oauth2.credentials import Credentials

from . import config
from .ssh_service import SSHServiceError, _fernet, _open_store


GOOGLE_DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
_GOOGLE_DRIVE_CONNECTION_ID = "google-drive"
_OAUTH_STATE_TTL = timedelta(minutes=10)
_logger = logging.getLogger("backup_manager.storage")


def _safe_oauth_error_code(value: Any) -> str:
    """Return a short OAuth error identifier without logging arbitrary input."""
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", value):
        return value
    return "unknown"


def _log_oauth_exception(stage: str, exc: Exception) -> None:
    """Log useful token-exchange diagnostics without exception text or secrets."""
    error_code = _safe_oauth_error_code(getattr(exc, "error", None))
    status_code = getattr(exc, "status_code", None)
    if not isinstance(status_code, int) or not 100 <= status_code <= 599:
        status_code = "unknown"
    _logger.warning(
        "google_drive_oauth_failed stage=%s exception_type=%s oauth_error=%s http_status=%s",
        stage,
        type(exc).__name__,
        error_code,
        status_code,
    )


class GoogleDriveServiceError(Exception):
    """Safe, user-facing Google Drive connection failure."""


class GoogleDriveAccessError(GoogleDriveServiceError):
    """A safe connection-check result that can be shown without leaking Google responses."""

    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status


def _utc_iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _redirect_uri() -> str:
    if not config.PUBLIC_APP_URL:
        raise GoogleDriveServiceError("PUBLIC_APP_URL is not configured on the backup server.")
    return f"{config.PUBLIC_APP_URL}/api/storage/google-drive/callback"


def _decrypt_client_secret(ciphertext: bytes) -> str:
    try:
        secret = _fernet().decrypt(ciphertext).decode("utf-8")
        if not secret:
            raise ValueError("empty Google OAuth client secret")
        return secret
    except (InvalidToken, UnicodeDecodeError, ValueError, TypeError, SSHServiceError) as exc:
        raise GoogleDriveServiceError("The saved Google OAuth client secret cannot be decrypted.") from exc


def _client_config() -> dict[str, Any]:
    connection = _open_storage_store()
    try:
        row = connection.execute(
            "SELECT client_id, client_secret_ciphertext FROM google_drive_oauth_config WHERE id = ?",
            (_GOOGLE_DRIVE_CONNECTION_ID,),
        ).fetchone()
    except sqlite3.Error as exc:
        raise GoogleDriveServiceError("Could not read Google Drive OAuth configuration.") from exc
    finally:
        connection.close()
    if row is None:
        raise GoogleDriveServiceError("Save Google Drive OAuth credentials on the Storage page first.")
    client_secret = _decrypt_client_secret(row["client_secret_ciphertext"])
    redirect_uri = _redirect_uri()
    return {
        "web": {
            "client_id": row["client_id"],
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/v2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [redirect_uri],
        }
    }


def _verify_google_drive_access(refresh_token: str) -> None:
    """Refresh the saved grant and make a minimal Drive API request."""
    web_config = _client_config()["web"]
    credentials = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri=web_config["token_uri"],
        client_id=web_config["client_id"],
        client_secret=web_config["client_secret"],
        scopes=[GOOGLE_DRIVE_SCOPE],
    )
    try:
        credentials.refresh(Request(timeout=5))
    except RefreshError as exc:
        response = getattr(exc, "response", None)
        status_code = getattr(response, "status_code", None)
        if status_code in (400, 401):
            raise GoogleDriveAccessError(
                "authorization_required",
                "Google Drive authorization is no longer valid. Reconnect the Google account.",
            ) from exc
        raise GoogleDriveAccessError(
            "verification_unavailable",
            "Could not verify access to Google Drive. Check the server connection and try again.",
        ) from exc
    except Exception as exc:
        raise GoogleDriveAccessError(
            "verification_unavailable",
            "Could not verify access to Google Drive. Check the server connection and try again.",
        ) from exc

    try:
        with AuthorizedSession(credentials) as session:
            response = session.get(
                "https://www.googleapis.com/drive/v3/files",
                params={"pageSize": 1, "fields": "files(id)"},
                timeout=5,
            )
    except Exception as exc:
        raise GoogleDriveAccessError(
            "verification_unavailable",
            "Could not verify access to Google Drive. Check the server connection and try again.",
        ) from exc

    if response.status_code in (401, 403):
        raise GoogleDriveAccessError(
            "access_denied",
            "Google Drive denied the requested access. Check the Drive API and OAuth settings.",
        )
    if not response.ok:
        raise GoogleDriveAccessError(
            "verification_unavailable",
            "Could not verify access to Google Drive. Check the server connection and try again.",
        )


def _flow(state: str, code_verifier: str | None = None) -> Flow:
    flow = Flow.from_client_config(
        _client_config(),
        scopes=[GOOGLE_DRIVE_SCOPE],
        state=state,
        code_verifier=code_verifier,
        autogenerate_code_verifier=code_verifier is None,
    )
    flow.redirect_uri = _redirect_uri()
    return flow


def _open_storage_store() -> sqlite3.Connection:
    try:
        connection = _open_store()
    except SSHServiceError as exc:
        raise GoogleDriveServiceError("Google Drive connection storage is not available.") from exc
    try:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS google_drive_oauth_config (
                id TEXT PRIMARY KEY,
                client_id TEXT NOT NULL,
                client_secret_ciphertext BLOB NOT NULL,
                updated_at TEXT NOT NULL
            )"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS google_drive_connection (
                id TEXT PRIMARY KEY,
                refresh_token_ciphertext BLOB NOT NULL,
                connected_at TEXT NOT NULL
            )"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS google_drive_oauth_states (
                state TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                code_verifier_ciphertext BLOB
            )"""
        )
        state_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(google_drive_oauth_states)")
        }
        if "code_verifier_ciphertext" not in state_columns:
            connection.execute(
                "ALTER TABLE google_drive_oauth_states ADD COLUMN code_verifier_ciphertext BLOB"
            )
        connection.commit()
        return connection
    except sqlite3.Error as exc:
        connection.close()
        raise GoogleDriveServiceError("Google Drive connection storage is not available.") from exc


def get_google_drive_status() -> dict[str, Any]:
    connection = _open_storage_store()
    try:
        config_row = connection.execute(
            "SELECT client_id, client_secret_ciphertext FROM google_drive_oauth_config WHERE id = ?",
            (_GOOGLE_DRIVE_CONNECTION_ID,),
        ).fetchone()
        connection_row = connection.execute(
            "SELECT connected_at FROM google_drive_connection WHERE id = ?",
            (_GOOGLE_DRIVE_CONNECTION_ID,),
        ).fetchone()
    except sqlite3.Error as exc:
        raise GoogleDriveServiceError("Could not read Google Drive connection status.") from exc
    finally:
        connection.close()

    configured = bool(config_row is not None and config.PUBLIC_APP_URL)
    if configured:
        try:
            _decrypt_client_secret(config_row["client_secret_ciphertext"])
        except GoogleDriveServiceError:
            configured = False
    connection_status = "not_configured" if not configured else "not_connected"
    if connection_row is not None and configured:
        try:
            refresh_token = _existing_refresh_token()
            if not refresh_token:
                raise GoogleDriveAccessError(
                    "authorization_required",
                    "Google Drive authorization is no longer valid. Reconnect the Google account.",
                )
            _verify_google_drive_access(refresh_token)
            connection_status = "connected"
        except GoogleDriveAccessError as exc:
            connection_status = exc.status
        except GoogleDriveServiceError:
            connection_status = "authorization_required"

    return {
        "configured": configured,
        "client_id": config_row["client_id"] if config_row is not None else None,
        "redirect_uri": f"{config.PUBLIC_APP_URL}/api/storage/google-drive/callback" if config.PUBLIC_APP_URL else None,
        "connected": connection_status == "connected",
        "connection_status": connection_status,
        "connected_at": connection_row["connected_at"] if connection_status == "connected" else None,
    }


def save_google_drive_oauth_config(client_id: str, client_secret: str | None) -> dict[str, Any]:
    normalized_client_id = client_id.strip()
    normalized_client_secret = client_secret.strip() if client_secret is not None else None
    if not normalized_client_id:
        raise GoogleDriveServiceError("Google OAuth client ID is required.")
    if not config.PUBLIC_APP_URL:
        raise GoogleDriveServiceError("PUBLIC_APP_URL is not configured on the backup server.")

    connection = _open_storage_store()
    try:
        existing = connection.execute(
            "SELECT client_id FROM google_drive_oauth_config WHERE id = ?",
            (_GOOGLE_DRIVE_CONNECTION_ID,),
        ).fetchone()
        if normalized_client_secret:
            try:
                ciphertext = _fernet().encrypt(normalized_client_secret.encode("utf-8"))
            except SSHServiceError as exc:
                raise GoogleDriveServiceError("Google Drive credential encryption is not configured correctly.") from exc
            connection.execute(
                """INSERT INTO google_drive_oauth_config (id, client_id, client_secret_ciphertext, updated_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                       client_id = excluded.client_id,
                       client_secret_ciphertext = excluded.client_secret_ciphertext,
                       updated_at = excluded.updated_at""",
                (_GOOGLE_DRIVE_CONNECTION_ID, normalized_client_id, ciphertext, _utc_iso(datetime.now(timezone.utc))),
            )
            connection.execute(
                "DELETE FROM google_drive_connection WHERE id = ?",
                (_GOOGLE_DRIVE_CONNECTION_ID,),
            )
            connection.execute("DELETE FROM google_drive_oauth_states")
        elif existing is None or existing["client_id"] != normalized_client_id:
            raise GoogleDriveServiceError("Enter the client secret when saving a new or changed client ID.")
        connection.commit()
    except sqlite3.Error as exc:
        connection.rollback()
        raise GoogleDriveServiceError("Could not save Google Drive OAuth configuration.") from exc
    finally:
        connection.close()
    return get_google_drive_status()


def begin_google_drive_connection() -> str:
    state = secrets.token_urlsafe(32)
    try:
        flow = _flow(state)
        authorization_url, returned_state = flow.authorization_url(
            access_type="offline",
            include_granted_scopes="true",
            prompt="consent",
        )
    except GoogleDriveServiceError:
        raise
    except Exception as exc:
        raise GoogleDriveServiceError("Could not start Google Drive authorization.") from exc
    if not returned_state or not flow.code_verifier:
        raise GoogleDriveServiceError("Could not prepare Google Drive authorization.")
    try:
        code_verifier_ciphertext = _fernet().encrypt(flow.code_verifier.encode("ascii"))
    except (UnicodeEncodeError, SSHServiceError) as exc:
        raise GoogleDriveServiceError("Google Drive credential encryption is not configured correctly.") from exc

    now = datetime.now(timezone.utc)
    connection = _open_storage_store()
    try:
        expired_before = _utc_iso(now - _OAUTH_STATE_TTL)
        connection.execute("DELETE FROM google_drive_oauth_states WHERE created_at < ?", (expired_before,))
        connection.execute(
            """INSERT INTO google_drive_oauth_states
               (state, created_at, code_verifier_ciphertext) VALUES (?, ?, ?)""",
            (returned_state, _utc_iso(now), code_verifier_ciphertext),
        )
        connection.commit()
        return authorization_url
    except sqlite3.Error as exc:
        connection.rollback()
        raise GoogleDriveServiceError("Could not prepare Google Drive authorization.") from exc
    finally:
        connection.close()


def _consume_oauth_state(state: str) -> str:
    connection = _open_storage_store()
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT created_at, code_verifier_ciphertext FROM google_drive_oauth_states WHERE state = ?",
            (state,),
        ).fetchone()
        connection.execute("DELETE FROM google_drive_oauth_states WHERE state = ?", (state,))
        connection.commit()
    except sqlite3.Error as exc:
        connection.rollback()
        raise GoogleDriveServiceError("Could not verify Google Drive authorization state.") from exc
    finally:
        connection.close()

    if row is None:
        raise GoogleDriveServiceError("Google Drive authorization expired or could not be verified.")
    try:
        created_at = datetime.fromisoformat(row["created_at"])
        state_age = datetime.now(timezone.utc) - created_at
        if created_at.tzinfo is None or state_age < timedelta(0) or state_age > _OAUTH_STATE_TTL:
            raise ValueError("expired OAuth state")
    except (TypeError, ValueError) as exc:
        raise GoogleDriveServiceError("Google Drive authorization expired or could not be verified.") from exc

    if not row["code_verifier_ciphertext"]:
        raise GoogleDriveServiceError("Google Drive authorization state is incomplete. Start the connection again.")
    try:
        code_verifier = _fernet().decrypt(row["code_verifier_ciphertext"]).decode("ascii")
        if not code_verifier:
            raise ValueError("empty OAuth code verifier")
        return code_verifier
    except (InvalidToken, UnicodeDecodeError, ValueError, TypeError) as exc:
        raise GoogleDriveServiceError("Google Drive authorization state could not be verified.") from exc
    except SSHServiceError as exc:
        raise GoogleDriveServiceError("Google Drive credential encryption is not configured correctly.") from exc


def _existing_refresh_token() -> str | None:
    connection = _open_storage_store()
    try:
        row = connection.execute(
            "SELECT refresh_token_ciphertext FROM google_drive_connection WHERE id = ?",
            (_GOOGLE_DRIVE_CONNECTION_ID,),
        ).fetchone()
    except sqlite3.Error as exc:
        raise GoogleDriveServiceError("Could not read the saved Google Drive connection.") from exc
    finally:
        connection.close()
    if row is None:
        return None
    try:
        payload = json.loads(_fernet().decrypt(row["refresh_token_ciphertext"]).decode("utf-8"))
        refresh_token = payload.get("refresh_token") if isinstance(payload, dict) else None
        return refresh_token if isinstance(refresh_token, str) and refresh_token else None
    except (InvalidToken, ValueError, TypeError, UnicodeDecodeError) as exc:
        raise GoogleDriveServiceError("The saved Google Drive credentials cannot be decrypted.") from exc
    except SSHServiceError as exc:
        raise GoogleDriveServiceError("Google Drive credential encryption is not configured correctly.") from exc


def finish_google_drive_connection(state: str | None, code: str | None, error: str | None) -> None:
    if not state:
        raise GoogleDriveServiceError("Google Drive authorization expired or could not be verified.")
    code_verifier = _consume_oauth_state(state)
    if error or not code:
        _logger.warning(
            "google_drive_oauth_failed stage=google_callback oauth_error=%s code_present=%s",
            _safe_oauth_error_code(error),
            bool(code),
        )
        raise GoogleDriveServiceError("Google Drive authorization was not completed.")

    try:
        flow = _flow(state, code_verifier)
        flow.fetch_token(code=code)
        refresh_token = flow.credentials.refresh_token or _existing_refresh_token()
    except GoogleDriveServiceError:
        raise
    except Exception as exc:
        _log_oauth_exception("token_exchange", exc)
        raise GoogleDriveServiceError("Could not complete Google Drive authorization.") from exc
    if not refresh_token:
        _logger.warning("google_drive_oauth_failed stage=refresh_token reason=missing_offline_refresh_token")
        raise GoogleDriveServiceError("Google did not provide offline access. Reconnect and approve the requested access.")

    _verify_google_drive_access(refresh_token)

    try:
        ciphertext = _fernet().encrypt(
            json.dumps({"refresh_token": refresh_token}, separators=(",", ":")).encode("utf-8")
        )
    except SSHServiceError as exc:
        raise GoogleDriveServiceError("Google Drive credential encryption is not configured correctly.") from exc

    connection = _open_storage_store()
    try:
        connection.execute(
            """INSERT INTO google_drive_connection (id, refresh_token_ciphertext, connected_at)
               VALUES (?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET
                   refresh_token_ciphertext = excluded.refresh_token_ciphertext,
                   connected_at = excluded.connected_at""",
            (_GOOGLE_DRIVE_CONNECTION_ID, ciphertext, _utc_iso(datetime.now(timezone.utc))),
        )
        connection.commit()
    except sqlite3.Error as exc:
        connection.rollback()
        raise GoogleDriveServiceError("Could not save the Google Drive connection.") from exc
    finally:
        connection.close()


def disconnect_google_drive() -> None:
    connection = _open_storage_store()
    try:
        connection.execute(
            "DELETE FROM google_drive_connection WHERE id = ?",
            (_GOOGLE_DRIVE_CONNECTION_ID,),
        )
        connection.commit()
    except sqlite3.Error as exc:
        connection.rollback()
        raise GoogleDriveServiceError("Could not remove the saved Google Drive connection.") from exc
    finally:
        connection.close()
