from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import os
import posixpath
import socket
import sqlite3
import stat
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote
from uuid import uuid4

import paramiko
from cryptography.fernet import Fernet, InvalidToken

from . import config
from .models import SSHConnectionCreateRequest


class SSHServiceError(Exception):
    """Safe, user-facing SSH operation failure."""


class SSHHostKeyMismatch(SSHServiceError):
    pass


class SSHProfileNotFound(SSHServiceError):
    pass


class PinnedFingerprintPolicy(paramiko.MissingHostKeyPolicy):
    def __init__(self, expected_fingerprint: str) -> None:
        self.expected_fingerprint = expected_fingerprint.strip()

    def missing_host_key(self, client: paramiko.SSHClient, hostname: str, key: paramiko.PKey) -> None:
        actual = fingerprint_for_key(key)
        if not hmac.compare_digest(actual.encode("ascii"), self.expected_fingerprint.encode("ascii", "ignore")):
            raise SSHHostKeyMismatch("Remote SSH host key does not match the pinned fingerprint.")


_CONNECT_TIMEOUT = config.SSH_CONNECT_TIMEOUT_SECONDS
_READ_TIMEOUT = config.SSH_READ_TIMEOUT_SECONDS


def fingerprint_for_key(key: paramiko.PKey) -> str:
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")


def get_remote_fingerprint(host: str, port: int) -> str:
    """Retrieve a host key without sending user authentication credentials."""
    transport: paramiko.Transport | None = None
    sock: socket.socket | None = None
    try:
        sock = socket.create_connection((host, port), timeout=_CONNECT_TIMEOUT)
        sock.settimeout(_CONNECT_TIMEOUT)
        transport = paramiko.Transport(sock)
        transport.banner_timeout = _CONNECT_TIMEOUT
        transport.start_client(timeout=_CONNECT_TIMEOUT)
        return fingerprint_for_key(transport.get_remote_server_key())
    except Exception as exc:
        raise SSHServiceError("Could not retrieve an SSH host key from this address.") from exc
    finally:
        if transport is not None:
            transport.close()
        elif sock is not None:
            sock.close()


def _fernet() -> Fernet:
    try:
        config.validate_ssh_configuration()
        return Fernet(config.SSH_CREDENTIALS_KEY.encode("ascii"))
    except (RuntimeError, ValueError, TypeError, UnicodeEncodeError) as exc:
        raise SSHServiceError("SSH credential encryption is not configured correctly.") from exc


def _open_store() -> sqlite3.Connection:
    path = config.SSH_PROFILES_DB
    connection: sqlite3.Connection | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(descriptor)
        os.chmod(path, 0o600)
        connection = sqlite3.connect(str(path), timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute(
            """CREATE TABLE IF NOT EXISTS ssh_profiles (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                host TEXT NOT NULL,
                port INTEGER NOT NULL,
                username TEXT NOT NULL,
                auth_method TEXT NOT NULL,
                host_key_fingerprint TEXT NOT NULL,
                credentials_ciphertext BLOB NOT NULL,
                created_at TEXT NOT NULL
            )"""
        )
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(ssh_profiles)")}
        if "root_path" in columns:
            # Older profiles stored an application-level path restriction.
            # Drop that field while retaining their saved SSH credentials.
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """CREATE TABLE ssh_profiles_new (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    host TEXT NOT NULL,
                    port INTEGER NOT NULL,
                    username TEXT NOT NULL,
                    auth_method TEXT NOT NULL,
                    host_key_fingerprint TEXT NOT NULL,
                    credentials_ciphertext BLOB NOT NULL,
                    created_at TEXT NOT NULL
                )"""
            )
            connection.execute(
                """INSERT INTO ssh_profiles_new
                   (id, name, host, port, username, auth_method,
                    host_key_fingerprint, credentials_ciphertext, created_at)
                   SELECT id, name, host, port, username, auth_method,
                          host_key_fingerprint, credentials_ciphertext, created_at
                   FROM ssh_profiles"""
            )
            connection.execute("DROP TABLE ssh_profiles")
            connection.execute("ALTER TABLE ssh_profiles_new RENAME TO ssh_profiles")
        connection.commit()
        return connection
    except (OSError, sqlite3.Error) as exc:
        if connection is not None:
            connection.close()
        raise SSHServiceError("SSH profile storage is not available.") from exc


def _public_profile(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "host": row["host"],
        "port": row["port"],
        "username": row["username"],
    }


def list_profiles() -> list[dict[str, Any]]:
    connection = _open_store()
    try:
        rows = connection.execute(
            "SELECT id, name, host, port, username FROM ssh_profiles ORDER BY name, id"
        ).fetchall()
        return [_public_profile(row) for row in rows]
    except sqlite3.Error as exc:
        raise SSHServiceError("Could not read SSH profile storage.") from exc
    finally:
        connection.close()


def get_profile_public(profile_id: str) -> dict[str, Any] | None:
    connection = _open_store()
    try:
        row = connection.execute(
            "SELECT id, name, host, port, username FROM ssh_profiles WHERE id = ?",
            (profile_id,),
        ).fetchone()
        return _public_profile(row) if row is not None else None
    except sqlite3.Error as exc:
        raise SSHServiceError("Could not read SSH profile storage.") from exc
    finally:
        connection.close()


def delete_profile(profile_id: str) -> bool:
    connection = _open_store()
    try:
        cursor = connection.execute("DELETE FROM ssh_profiles WHERE id = ?", (profile_id,))
        connection.commit()
        return cursor.rowcount > 0
    except sqlite3.Error as exc:
        raise SSHServiceError("Could not update SSH profile storage.") from exc
    finally:
        connection.close()


def _load_private_key(private_key: str, passphrase: str | None) -> paramiko.PKey:
    key_classes = (paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.RSAKey)
    for key_class in key_classes:
        try:
            return key_class.from_private_key(io.StringIO(private_key), password=passphrase)
        except Exception:
            continue
    raise SSHServiceError("Private key is invalid, unsupported, or its passphrase is incorrect.")


def _connect(
    *,
    host: str,
    port: int,
    username: str,
    host_key_fingerprint: str,
    auth_method: str,
    password: str | None,
    private_key: str | None,
    passphrase: str | None,
) -> paramiko.SSHClient:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(PinnedFingerprintPolicy(host_key_fingerprint))
    try:
        auth_values: dict[str, Any]
        if auth_method == "password":
            auth_values = {"password": password}
        else:
            if private_key is None:
                raise SSHServiceError("Private-key authentication requires a private key.")
            auth_values = {"pkey": _load_private_key(private_key, passphrase)}
        client.connect(
            hostname=host,
            port=port,
            username=username,
            timeout=_CONNECT_TIMEOUT,
            banner_timeout=_CONNECT_TIMEOUT,
            auth_timeout=_CONNECT_TIMEOUT,
            channel_timeout=_READ_TIMEOUT,
            allow_agent=False,
            look_for_keys=False,
            **auth_values,
        )
        return client
    except SSHHostKeyMismatch:
        client.close()
        raise
    except paramiko.AuthenticationException as exc:
        client.close()
        raise SSHServiceError("SSH authentication failed.") from exc
    except SSHServiceError:
        client.close()
        raise
    except Exception as exc:
        client.close()
        raise SSHServiceError("Could not connect to the SSH server.") from exc


def _open_sftp(client: paramiko.SSHClient) -> paramiko.SFTPClient:
    try:
        sftp = client.open_sftp()
        sftp.get_channel().settimeout(_READ_TIMEOUT)
        return sftp
    except Exception as exc:
        client.close()
        raise SSHServiceError("The SSH server did not provide SFTP access.") from exc


def _normalize(sftp: paramiko.SFTPClient, path: str) -> str:
    if not path.startswith("/") or "\x00" in path:
        raise SSHServiceError("Remote paths must be absolute POSIX paths.")
    try:
        normalized = sftp.normalize(path)
    except Exception as exc:
        raise SSHServiceError("Remote path does not exist or cannot be read.") from exc
    if not normalized or not normalized.startswith("/"):
        raise SSHServiceError("The SFTP server returned an invalid canonical path.")
    return posixpath.normpath(normalized)


def _sftp_root(sftp: paramiko.SFTPClient) -> str:
    root = _normalize(sftp, "/")
    try:
        attrs = sftp.stat(root)
    except Exception as exc:
        raise SSHServiceError("The SSH account's SFTP root is not available.") from exc
    if attrs.st_mode is None or not stat.S_ISDIR(attrs.st_mode):
        raise SSHServiceError("The SSH account's SFTP root is not a directory.")
    return root


def _save_profile(body: SSHConnectionCreateRequest, credentials: dict[str, str | None]) -> dict[str, Any]:
    fernet = _fernet()
    profile_id = uuid4().hex
    ciphertext = fernet.encrypt(json.dumps(credentials, separators=(",", ":")).encode("utf-8"))
    created_at = datetime.now(timezone.utc).isoformat()
    connection = _open_store()
    try:
        connection.execute(
            """INSERT INTO ssh_profiles
               (id, name, host, port, username, auth_method,
                host_key_fingerprint, credentials_ciphertext, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                profile_id,
                body.name,
                body.host,
                body.port,
                body.username,
                body.auth_method,
                body.host_key_fingerprint,
                ciphertext,
                created_at,
            ),
        )
        connection.commit()
        row = connection.execute(
            "SELECT id, name, host, port, username FROM ssh_profiles WHERE id = ?",
            (profile_id,),
        ).fetchone()
        return _public_profile(row)
    except sqlite3.Error as exc:
        connection.rollback()
        raise SSHServiceError("Could not save the SSH profile.") from exc
    finally:
        connection.close()


def create_profile(body: SSHConnectionCreateRequest) -> dict[str, Any]:
    _fernet()
    if body.auth_method == "password":
        credentials = {"password": body.password, "private_key": None, "passphrase": None}
    else:
        credentials = {"password": None, "private_key": body.private_key, "passphrase": body.passphrase}
    client = _connect(
        host=body.host,
        port=body.port,
        username=body.username,
        host_key_fingerprint=body.host_key_fingerprint,
        auth_method=body.auth_method,
        password=body.password,
        private_key=body.private_key,
        passphrase=body.passphrase,
    )
    sftp: paramiko.SFTPClient | None = None
    try:
        sftp = _open_sftp(client)
        _sftp_root(sftp)
    finally:
        if sftp is not None:
            sftp.close()
        client.close()
    return _save_profile(body, credentials)


def _load_profile_for_connection(profile_id: str) -> tuple[dict[str, Any], dict[str, str | None], str, str]:
    fernet = _fernet()
    connection = _open_store()
    try:
        row = connection.execute("SELECT * FROM ssh_profiles WHERE id = ?", (profile_id,)).fetchone()
    except sqlite3.Error as exc:
        raise SSHServiceError("Could not read SSH profile storage.") from exc
    finally:
        connection.close()
    if row is None:
        raise SSHProfileNotFound("SSH profile not found.")
    try:
        credentials = json.loads(fernet.decrypt(row["credentials_ciphertext"]).decode("utf-8"))
    except (InvalidToken, ValueError, UnicodeDecodeError) as exc:
        raise SSHServiceError("Stored SSH credentials cannot be decrypted; verify SSH_CREDENTIALS_KEY.") from exc
    return _public_profile(row), credentials, str(row["auth_method"]), str(row["host_key_fingerprint"])


def _connect_saved_profile(profile_id: str) -> tuple[dict[str, Any], paramiko.SSHClient, paramiko.SFTPClient]:
    profile, credentials, auth_method, fingerprint = _load_profile_for_connection(profile_id)
    if not isinstance(credentials, dict) or auth_method not in {"password", "private_key"}:
        raise SSHServiceError("Stored SSH profile data is invalid.")
    client = _connect(
        host=profile["host"],
        port=profile["port"],
        username=profile["username"],
        host_key_fingerprint=fingerprint,
        auth_method=auth_method,
        password=credentials.get("password"),
        private_key=credentials.get("private_key"),
        passphrase=credentials.get("passphrase"),
    )
    try:
        sftp = _open_sftp(client)
        return profile, client, sftp
    except Exception:
        client.close()
        raise


def _canonical_remote_path(sftp: paramiko.SFTPClient, raw_path: str) -> str:
    return _normalize(sftp, raw_path)


def browse_remote(profile_id: str, requested_path: str | None) -> dict[str, Any]:
    profile, client, sftp = _connect_saved_profile(profile_id)
    try:
        directory = _canonical_remote_path(sftp, requested_path) if requested_path is not None else _sftp_root(sftp)
        attrs = sftp.stat(directory)
        if attrs.st_mode is None or not stat.S_ISDIR(attrs.st_mode):
            raise SSHServiceError("Remote path is not a directory.")
        entries: list[dict[str, Any]] = []
        for entry in sftp.listdir_attr(directory):
            name = entry.filename
            if not name or name in {".", ".."} or "/" in name or "\x00" in name:
                continue
            mode = entry.st_mode or 0
            # SFTP attributes from listdir_attr are lstat-style; never follow links.
            if stat.S_ISLNK(mode):
                continue
            if stat.S_ISDIR(mode):
                kind = "directory"
            elif stat.S_ISREG(mode):
                kind = "file"
            else:
                continue
            remote_path = posixpath.join(directory, name)
            # directory is already canonical, and listdir_attr supplied this
            # entry's type without following links. Joining the validated name
            # avoids one extra SFTP round trip per item in large directories.
            item: dict[str, Any] = {"name": name, "path": remote_path, "type": kind}
            if kind == "file" and entry.st_size is not None:
                item["size"] = entry.st_size
            entries.append(item)
        entries.sort(key=lambda item: (item["type"] != "directory", item["name"].casefold()))
        return {"current_path": directory, "entries": entries}
    except SSHServiceError:
        raise
    except Exception as exc:
        raise SSHServiceError("Could not list the remote directory.") from exc
    finally:
        sftp.close()
        client.close()


def _zip_member_name(root_path: str, remote_path: str, archive_root: str) -> str:
    relative_path = posixpath.relpath(remote_path, root_path)
    parts = [archive_root] if relative_path == "." else [archive_root, *relative_path.split("/")]
    if any(part in {"", ".", ".."} for part in parts):
        raise SSHServiceError("Remote path could not be represented safely in the archive.")
    safe_parts = [quote(part, safe="-_.") for part in parts]
    return "/".join(safe_parts)


def _unique_archive_root(remote_path: str, used: set[str]) -> str:
    base_name = posixpath.basename(remote_path.rstrip("/")) or "selected-root"
    candidate = base_name
    suffix = 2
    while quote(candidate, safe="-_.") in used:
        stem, extension = posixpath.splitext(base_name)
        candidate = f"{stem or base_name}-{suffix}{extension}"
        suffix += 1
    used.add(quote(candidate, safe="-_."))
    return candidate


def _archive_remote_path(
    sftp: paramiko.SFTPClient,
    start_path: str,
    archive: zipfile.ZipFile,
    seen: set[str],
    archive_root: str,
    on_bytes_copied: Callable[[int], None] | None = None,
) -> None:
    stack = [start_path]
    while stack:
        current = stack.pop()
        current = _canonical_remote_path(sftp, current)
        attrs = sftp.lstat(current)
        mode = attrs.st_mode or 0
        if stat.S_ISLNK(mode):
            continue
        if stat.S_ISDIR(mode):
            member = _zip_member_name(start_path, current, archive_root).rstrip("/") + "/"
            if member not in seen:
                archive.writestr(member, "")
                seen.add(member)
            children = sftp.listdir_attr(current)
            for child in reversed(children):
                name = child.filename
                if not name or name in {".", ".."} or "/" in name or "\x00" in name:
                    continue
                child_mode = child.st_mode or 0
                if stat.S_ISLNK(child_mode) or not (stat.S_ISDIR(child_mode) or stat.S_ISREG(child_mode)):
                    continue
                child_path = _canonical_remote_path(sftp, posixpath.join(current, name))
                stack.append(child_path)
        elif stat.S_ISREG(mode):
            member = _zip_member_name(start_path, current, archive_root)
            if member in seen:
                continue
            with sftp.open(current, "rb") as remote_file, archive.open(member, "w") as archive_file:
                while True:
                    chunk = remote_file.read(64 * 1024)
                    if not chunk:
                        break
                    archive_file.write(chunk)
                    if on_bytes_copied is not None:
                        on_bytes_copied(len(chunk))
            seen.add(member)
        else:
            raise SSHServiceError("Only regular files and directories can be backed up over SFTP.")


def backup_remote_files(
    profile_id: str,
    paths: list[str],
    output_file: Path,
    progress: Callable[[str], None] | None = None,
) -> None:
    if progress is not None:
        progress("Connecting to saved SSH server")
    _, client, sftp = _connect_saved_profile(profile_id)
    unique_paths: list[str] = []
    seen_paths: set[str] = set()
    try:
        if progress is not None:
            progress("Resolving selected remote paths")
        for path in paths:
            canonical = _canonical_remote_path(sftp, path)
            if canonical not in seen_paths:
                unique_paths.append(canonical)
                seen_paths.add(canonical)
        used_roots: set[str] = set()
        archive_roots = {path: _unique_archive_root(path, used_roots) for path in unique_paths}
        seen_members: set[str] = set()
        copied_bytes = 0
        last_progress_at = time.monotonic()

        def report_bytes_copied(size: int) -> None:
            nonlocal copied_bytes, last_progress_at
            copied_bytes += size
            now = time.monotonic()
            if progress is not None and now - last_progress_at >= 3:
                progress(f"Transferring remote data ({copied_bytes / (1024 * 1024):.1f} MB copied)")
                last_progress_at = now

        if progress is not None:
            progress("Building compressed ZIP archive")
        with zipfile.ZipFile(output_file, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
            for index, path in enumerate(unique_paths, start=1):
                if progress is not None:
                    progress(f"Packing selected source {index} of {len(unique_paths)}")
                _archive_remote_path(sftp, path, archive, seen_members, archive_roots[path], report_bytes_copied)
            if not seen_members:
                raise SSHServiceError("The selected remote paths contain no readable files.")
        if progress is not None:
            progress(f"ZIP archive ready ({len(seen_members)} entries)")
    except SSHServiceError:
        output_file.unlink(missing_ok=True)
        raise
    except Exception as exc:
        output_file.unlink(missing_ok=True)
        raise SSHServiceError("Could not read the selected remote paths over SFTP.") from exc
    finally:
        sftp.close()
        client.close()


