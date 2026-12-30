from __future__ import annotations

import json
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from cryptography.fernet import InvalidToken
from google_auth_oauthlib.flow import Flow

from . import config
from .ssh_service import SSHServiceError, _fernet, _open_store


GOOGLE_DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
_GOOGLE_DRIVE_CONNECTION_ID = "google-drive"
_OAUTH_STATE_TTL = timedelta(minutes=10)


class GoogleDriveServiceError(Exception):
    """Safe, user-facing Google Drive connection failure."""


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


def _flow(state: str) -> Flow:
    flow = Flow.from_client_config(
        _client_config(),
        scopes=[GOOGLE_DRIVE_SCOPE],
        state=state,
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
                created_at TEXT NOT NULL
            )"""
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
    return {
        "configured": configured,
        "client_id": config_row["client_id"] if config_row is not None else None,
        "redirect_uri": f"{config.PUBLIC_APP_URL}/api/storage/google-drive/callback" if config.PUBLIC_APP_URL else None,
        "connected": bool(connection_row is not None and configured),
        "connected_at": connection_row["connected_at"] if connection_row is not None and configured else None,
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
        authorization_url, returned_state = _flow(state).authorization_url(
            access_type="offline",
            include_granted_scopes="true",
            prompt="consent",
        )
    except GoogleDriveServiceError:
        raise
    except Exception as exc:
        raise GoogleDriveServiceError("Could not start Google Drive authorization.") from exc
    if not returned_state:
        raise GoogleDriveServiceError("Could not prepare Google Drive authorization.")

    now = datetime.now(timezone.utc)
    connection = _open_storage_store()
    try:
        expired_before = _utc_iso(now - _OAUTH_STATE_TTL)
        connection.execute("DELETE FROM google_drive_oauth_states WHERE created_at < ?", (expired_before,))
        connection.execute(
            "INSERT INTO google_drive_oauth_states (state, created_at) VALUES (?, ?)",
            (returned_state, _utc_iso(now)),
        )
        connection.commit()
        return authorization_url
    except sqlite3.Error as exc:
        connection.rollback()
        raise GoogleDriveServiceError("Could not prepare Google Drive authorization.") from exc
    finally:
        connection.close()


def _consume_oauth_state(state: str) -> None:
    connection = _open_storage_store()
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT created_at FROM google_drive_oauth_states WHERE state = ?",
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
    _consume_oauth_state(state)
    if error or not code:
        raise GoogleDriveServiceError("Google Drive authorization was not completed.")

    try:
        flow = _flow(state)
        flow.fetch_token(code=code)
        refresh_token = flow.credentials.refresh_token or _existing_refresh_token()
    except GoogleDriveServiceError:
        raise
    except Exception as exc:
        raise GoogleDriveServiceError("Could not complete Google Drive authorization.") from exc
    if not refresh_token:
        raise GoogleDriveServiceError("Google did not provide offline access. Reconnect and approve the requested access.")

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
