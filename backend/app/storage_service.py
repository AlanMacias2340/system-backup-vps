from __future__ import annotations

import json
import logging
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote, urlsplit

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


def _log_drive_verification_failure(
    stage: str,
    exc: Exception | None = None,
    status_code: int | None = None,
) -> None:
    """Log safe details for a Drive status check without logging response data."""
    if exc is not None:
        response = getattr(exc, "response", None)
        exception_status = getattr(exc, "status_code", None)
        response_status = getattr(response, "status_code", None)
        if isinstance(exception_status, int):
            status_code = exception_status
        elif isinstance(response_status, int):
            status_code = response_status
        exception_type = type(exc).__name__
        error_code = _safe_oauth_error_code(getattr(exc, "error", None))
    else:
        exception_type = "none"
        error_code = "unknown"

    if not isinstance(status_code, int) or not 100 <= status_code <= 599:
        status_code = "unknown"
    _logger.warning(
        "google_drive_verification_failed stage=%s exception_type=%s oauth_error=%s http_status=%s",
        stage,
        exception_type,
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


def _authorized_drive_session(refresh_token: str | None = None) -> AuthorizedSession:
    """Refresh the saved grant and return an authenticated Drive API session."""
    token = refresh_token or _existing_refresh_token()
    if not token:
        raise GoogleDriveAccessError(
            "authorization_required",
            "Connect a Google Drive account before using Drive storage.",
        )
    web_config = _client_config()["web"]
    credentials = Credentials(
        token=None,
        refresh_token=token,
        token_uri=web_config["token_uri"],
        client_id=web_config["client_id"],
        client_secret=web_config["client_secret"],
        scopes=[GOOGLE_DRIVE_SCOPE],
    )
    try:
        request = Request()

        def request_with_timeout(*args: Any, **kwargs: Any) -> Any:
            kwargs.setdefault("timeout", 5)
            return request(*args, **kwargs)

        credentials.refresh(request_with_timeout)
    except RefreshError as exc:
        _log_drive_verification_failure("token_refresh", exc)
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
        _log_drive_verification_failure("token_refresh", exc)
        raise GoogleDriveAccessError(
            "verification_unavailable",
            "Could not verify access to Google Drive. Check the server connection and try again.",
        ) from exc

    return AuthorizedSession(credentials)


def _verify_google_drive_access(refresh_token: str) -> None:
    """Refresh the saved grant and make a minimal Drive API request."""
    session = _authorized_drive_session(refresh_token)
    try:
        with session:
            response = session.get(
                "https://www.googleapis.com/drive/v3/files",
                params={"pageSize": 1, "fields": "files(id)"},
                timeout=5,
            )
    except Exception as exc:
        _log_drive_verification_failure("drive_api", exc)
        raise GoogleDriveAccessError(
            "verification_unavailable",
            "Could not verify access to Google Drive. Check the server connection and try again.",
        ) from exc

    if response.status_code in (401, 403):
        _log_drive_verification_failure("drive_api", status_code=response.status_code)
        raise GoogleDriveAccessError(
            "access_denied",
            "Google Drive denied the requested access. Check the Drive API and OAuth settings.",
        )
    if not response.ok:
        _log_drive_verification_failure("drive_api", status_code=response.status_code)
        raise GoogleDriveAccessError(
            "verification_unavailable",
            "Could not verify access to Google Drive. Check the server connection and try again.",
        )


def ensure_google_drive_access() -> None:
    refresh_token = _existing_refresh_token()
    if not refresh_token:
        raise GoogleDriveAccessError(
            "authorization_required",
            "Connect a Google Drive account before using Drive storage.",
        )
    _verify_google_drive_access(refresh_token)


def _drive_response_json(response: Any, operation: str) -> dict[str, Any]:
    if response.status_code in (401, 403):
        raise GoogleDriveServiceError(f"Google Drive denied access while {operation}.")
    if not response.ok:
        raise GoogleDriveServiceError(f"Could not complete the Google Drive operation while {operation}.")
    try:
        payload = response.json()
    except (TypeError, ValueError) as exc:
        raise GoogleDriveServiceError(f"Google Drive returned an invalid response while {operation}.") from exc
    if not isinstance(payload, dict):
        raise GoogleDriveServiceError(f"Google Drive returned an invalid response while {operation}.")
    return payload


def _drive_folder_path_parts(folder_path: str, allow_root: bool = False) -> tuple[str, list[str]]:
    normalized = folder_path.strip()
    if not normalized and allow_root:
        return normalized, []
    parts = normalized.split("/")
    if (
        not normalized
        or normalized.startswith("/")
        or "\\" in normalized
        or "\x00" in normalized
        or any(part in {"", ".", ".."} for part in parts)
        or any(len(part.encode("utf-8")) > 255 for part in parts)
    ):
        raise GoogleDriveServiceError("Google Drive folder must be a relative path without parent traversal.")
    return normalized, parts


def _find_existing_drive_folder_id(session: AuthorizedSession, parts: list[str]) -> str:
    parent_id = "root"
    folder_mime_type = "application/vnd.google-apps.folder"
    for folder_name in parts:
        escaped_name = folder_name.replace("\\", "\\\\").replace("'", "\\'")
        escaped_parent = parent_id.replace("\\", "\\\\").replace("'", "\\'")
        query = (
            f"name = '{escaped_name}' and mimeType = '{folder_mime_type}' "
            f"and '{escaped_parent}' in parents and trashed = false"
        )
        try:
            response = session.get(
                "https://www.googleapis.com/drive/v3/files",
                params={
                    "q": query,
                    "pageSize": 100,
                    "fields": "files(id)",
                    "supportsAllDrives": "true",
                    "includeItemsFromAllDrives": "true",
                    "corpora": "user",
                },
                timeout=10,
            )
        except Exception as exc:
            raise GoogleDriveServiceError("Could not find the Google Drive folder.") from exc
        payload = _drive_response_json(response, "finding the Google Drive folder")
        files = payload.get("files")
        folder_id = next(
            (item.get("id") for item in files if isinstance(item, dict) and isinstance(item.get("id"), str)),
            None,
        ) if isinstance(files, list) else None
        if not folder_id:
            raise GoogleDriveServiceError("That Google Drive folder is not available to this app.")
        parent_id = folder_id
    return parent_id


def list_google_drive_folders(folder_path: str = "", page_token: str | None = None) -> dict[str, Any]:
    """List the folders available to this app under one existing Drive folder."""
    normalized, parts = _drive_folder_path_parts(folder_path, allow_root=True)
    session = _authorized_drive_session()
    folder_mime_type = "application/vnd.google-apps.folder"
    try:
        with session:
            parent_id = _find_existing_drive_folder_id(session, parts)
            escaped_parent = parent_id.replace("\\", "\\\\").replace("'", "\\'")
            query = (
                f"mimeType = '{folder_mime_type}' and '{escaped_parent}' in parents "
                "and trashed = false"
            )
            params: dict[str, Any] = {
                "q": query,
                "pageSize": 100,
                "orderBy": "name",
                "fields": "nextPageToken,files(id,name)",
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
                "corpora": "user",
            }
            if page_token:
                params["pageToken"] = page_token
            try:
                response = session.get(
                    "https://www.googleapis.com/drive/v3/files",
                    params=params,
                    timeout=10,
                )
            except Exception as exc:
                raise GoogleDriveServiceError("Could not list Google Drive folders.") from exc
            payload = _drive_response_json(response, "listing Google Drive folders")
    finally:
        session.close()

    files = payload.get("files")
    folders: list[dict[str, str]] = []
    if isinstance(files, list):
        for item in files:
            if not isinstance(item, dict):
                continue
            folder_id = item.get("id")
            name = item.get("name")
            if (
                not isinstance(folder_id, str)
                or not isinstance(name, str)
                or not name.strip()
                or name in {".", ".."}
                or "/" in name
                or "\\" in name
                or "\x00" in name
                or len(name.encode("utf-8")) > 255
            ):
                continue
            folders.append({
                "id": folder_id,
                "name": name,
                "path": f"{normalized}/{name}" if normalized else name,
            })

    next_page_token = payload.get("nextPageToken")
    return {
        "path": normalized,
        "folders": folders,
        "next_page_token": next_page_token if isinstance(next_page_token, str) else None,
    }


def _drive_folder_id(session: AuthorizedSession, folder_path: str) -> str:
    _, parts = _drive_folder_path_parts(folder_path)

    parent_id = "root"
    folder_mime_type = "application/vnd.google-apps.folder"
    for folder_name in parts:
        escaped_name = folder_name.replace("\\", "\\\\").replace("'", "\\'")
        escaped_parent = parent_id.replace("\\", "\\\\").replace("'", "\\'")
        query = (
            f"name = '{escaped_name}' and mimeType = '{folder_mime_type}' "
            f"and '{escaped_parent}' in parents and trashed = false"
        )
        try:
            response = session.get(
                "https://www.googleapis.com/drive/v3/files",
                params={
                    "q": query,
                    "pageSize": 100,
                    "fields": "files(id)",
                    "supportsAllDrives": "true",
                    "includeItemsFromAllDrives": "true",
                    "corpora": "user",
                },
                timeout=10,
            )
        except Exception as exc:
            raise GoogleDriveServiceError("Could not find the Google Drive destination folder.") from exc
        payload = _drive_response_json(response, "finding the destination folder")
        files = payload.get("files")
        if isinstance(files, list) and files:
            first = files[0]
            if isinstance(first, dict) and isinstance(first.get("id"), str):
                parent_id = first["id"]
                continue

        try:
            response = session.post(
                "https://www.googleapis.com/drive/v3/files",
                params={"fields": "id", "supportsAllDrives": "true"},
                json={"name": folder_name, "mimeType": folder_mime_type, "parents": [parent_id]},
                timeout=10,
            )
        except Exception as exc:
            raise GoogleDriveServiceError("Could not create the Google Drive destination folder.") from exc
        payload = _drive_response_json(response, "creating the destination folder")
        created_id = payload.get("id")
        if not isinstance(created_id, str) or not created_id:
            raise GoogleDriveServiceError("Google Drive did not return the destination folder ID.")
        parent_id = created_id
    return parent_id


def _google_drive_folder_metadata(session: AuthorizedSession, folder_id: str) -> dict[str, Any]:
    normalized_id = folder_id.strip()
    if not normalized_id or len(normalized_id) > 1024 or any(ord(char) < 32 for char in normalized_id):
        raise GoogleDriveServiceError("Google Drive folder ID is invalid.")
    try:
        response = session.get(
            f"https://www.googleapis.com/drive/v3/files/{quote(normalized_id, safe='')}",
            params={"fields": "id,name,mimeType,trashed", "supportsAllDrives": "true"},
            timeout=10,
        )
    except Exception as exc:
        raise GoogleDriveServiceError("Could not verify the selected Google Drive folder.") from exc
    payload = _drive_response_json(response, "verifying the selected folder")
    if payload.get("id") != normalized_id or payload.get("mimeType") != "application/vnd.google-apps.folder" or payload.get("trashed") is True:
        raise GoogleDriveServiceError("The selected Google Drive item is not an available folder.")
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        raise GoogleDriveServiceError("Google Drive did not return the selected folder name.")
    return {"id": normalized_id, "name": name}


def _validate_google_drive_folder_id(session: AuthorizedSession, folder_id: str) -> str:
    return str(_google_drive_folder_metadata(session, folder_id)["id"])


def ensure_google_drive_folder_access(folder_id: str) -> str:
    """Confirm a Picker-selected ID is an accessible folder before saving or running."""
    session = _authorized_drive_session()
    try:
        with session:
            return _validate_google_drive_folder_id(session, folder_id)
    finally:
        session.close()


def get_google_drive_folder(folder_id: str) -> dict[str, str]:
    """Return the friendly name for a folder ID accessible to the connected account."""
    session = _authorized_drive_session()
    try:
        with session:
            metadata = _google_drive_folder_metadata(session, folder_id)
            return {"id": str(metadata["id"]), "name": str(metadata["name"])}
    finally:
        session.close()


def upload_backup_to_google_drive(
    path: Path,
    folder_path: str,
    filename: str,
    folder_id: str | None = None,
) -> dict[str, Any]:
    if not path.is_file():
        raise GoogleDriveServiceError("The backup file is unavailable for Google Drive upload.")
    size = path.stat().st_size
    session = _authorized_drive_session()
    try:
        with session:
            destination_id = _validate_google_drive_folder_id(session, folder_id) if folder_id else _drive_folder_id(session, folder_path)
            try:
                response = session.post(
                    "https://www.googleapis.com/upload/drive/v3/files",
                    params={"uploadType": "resumable", "fields": "id,name,size", "supportsAllDrives": "true"},
                    json={"name": filename, "mimeType": "application/zip", "parents": [destination_id]},
                    headers={
                        "X-Upload-Content-Type": "application/zip",
                        "X-Upload-Content-Length": str(size),
                    },
                    timeout=10,
                )
            except Exception as exc:
                raise GoogleDriveServiceError("Could not start the Google Drive backup upload.") from exc
            if not response.ok:
                _drive_response_json(response, "starting the backup upload")
            upload_url = response.headers.get("Location")
            parsed_url = urlsplit(upload_url or "")
            if parsed_url.scheme != "https" or parsed_url.hostname != "www.googleapis.com":
                raise GoogleDriveServiceError("Google Drive returned an invalid backup upload URL.")

            try:
                with path.open("rb") as archive:
                    response = session.put(
                        upload_url,
                        data=archive,
                        headers={
                            "Content-Type": "application/zip",
                            "Content-Length": str(size),
                        },
                        timeout=max(30, config.BACKUP_TIMEOUT_SECONDS),
                    )
            except OSError as exc:
                raise GoogleDriveServiceError("Could not read the backup file for Google Drive upload.") from exc
            except Exception as exc:
                raise GoogleDriveServiceError("Could not upload the backup to Google Drive.") from exc
            payload = _drive_response_json(response, "finishing the backup upload")
            file_id = payload.get("id")
            if not isinstance(file_id, str) or not file_id:
                raise GoogleDriveServiceError("Google Drive did not return the uploaded backup ID.")
            returned_size = payload.get("size")
            try:
                uploaded_size = int(returned_size) if returned_size is not None else size
            except (TypeError, ValueError):
                uploaded_size = size
            return {"id": file_id, "name": payload.get("name") or filename, "size": uploaded_size}
    except GoogleDriveServiceError:
        raise
    except Exception as exc:
        raise GoogleDriveServiceError("Could not upload the backup to Google Drive.") from exc


def delete_google_drive_file(file_id: str) -> None:
    if not file_id:
        raise GoogleDriveServiceError("Google Drive backup ID is missing.")
    session = _authorized_drive_session()
    try:
        with session:
            try:
                response = session.delete(
                    f"https://www.googleapis.com/drive/v3/files/{quote(file_id, safe='')}",
                    params={"supportsAllDrives": "true"},
                    timeout=10,
                )
            except Exception as exc:
                raise GoogleDriveServiceError("Could not remove an expired backup from Google Drive.") from exc
            if response.status_code == 404 or response.ok:
                return
            _drive_response_json(response, "removing an expired backup")
    except GoogleDriveServiceError:
        raise
    except Exception as exc:
        raise GoogleDriveServiceError("Could not remove an expired backup from Google Drive.") from exc


def stream_google_drive_backup(file_id: str) -> Iterator[bytes]:
    if not file_id:
        raise GoogleDriveServiceError("Google Drive backup ID is missing.")
    session = _authorized_drive_session()
    try:
        response = session.get(
            f"https://www.googleapis.com/drive/v3/files/{quote(file_id, safe='')}",
            params={"alt": "media", "supportsAllDrives": "true"},
            stream=True,
            timeout=(10, max(30, config.BACKUP_TIMEOUT_SECONDS)),
        )
    except Exception as exc:
        session.close()
        raise GoogleDriveServiceError("Could not download the backup from Google Drive.") from exc
    if response.status_code in (401, 403) or not response.ok:
        response.close()
        session.close()
        raise GoogleDriveServiceError("Could not download the backup from Google Drive.")

    def chunks():
        try:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    yield chunk
        finally:
            response.close()
            session.close()

    return chunks()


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


def get_google_drive_picker_config() -> dict[str, Any]:
    """Return Picker's public configuration and a fresh, short-lived user token."""
    configured = bool(config.GOOGLE_PICKER_API_KEY and config.GOOGLE_CLOUD_PROJECT_NUMBER)
    if not configured:
        return {"configured": False, "api_key": None, "app_id": None, "access_token": None}

    session = _authorized_drive_session()
    try:
        access_token = session.credentials.token
    finally:
        session.close()
    if not isinstance(access_token, str) or not access_token:
        raise GoogleDriveServiceError("Could not prepare Google Drive folder selection.")
    return {
        "configured": True,
        "api_key": config.GOOGLE_PICKER_API_KEY,
        "app_id": config.GOOGLE_CLOUD_PROJECT_NUMBER,
        "access_token": access_token,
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
