from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from cryptography.fernet import InvalidToken
from pydantic import ValidationError

from .models import DatabaseConnection, DatabaseConnectionProfileCreateRequest
from .ssh_service import SSHServiceError, _fernet, _open_store


class DatabaseProfileError(Exception):
    """Safe, user-facing database profile storage failure."""


class DatabaseProfileNotFound(DatabaseProfileError):
    pass


def _open_database_profile_store() -> sqlite3.Connection:
    connection = _open_store()
    try:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS database_profiles (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                engine TEXT NOT NULL CHECK (engine IN ('postgres', 'mysql', 'sqlserver')),
                host TEXT NOT NULL,
                port INTEGER,
                database_name TEXT NOT NULL,
                username TEXT NOT NULL,
                database_schema TEXT,
                password_ciphertext BLOB NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )"""
        )
        connection.commit()
        return connection
    except sqlite3.Error as exc:
        connection.close()
        raise DatabaseProfileError("Database connection profile storage is unavailable.") from exc


def _public_profile(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "engine": row["engine"],
        "host": row["host"],
        "port": row["port"],
        "database": row["database_name"],
        "username": row["username"],
        "schema": row["database_schema"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_database_profiles() -> list[dict[str, Any]]:
    connection = _open_database_profile_store()
    try:
        rows = connection.execute(
            "SELECT * FROM database_profiles ORDER BY name COLLATE NOCASE, created_at"
        ).fetchall()
        return [_public_profile(row) for row in rows]
    except sqlite3.Error as exc:
        raise DatabaseProfileError("Could not read database connection profiles.") from exc
    finally:
        connection.close()


def get_database_profile(profile_id: str) -> dict[str, Any]:
    fernet = _fernet()
    connection = _open_database_profile_store()
    try:
        row = connection.execute(
            "SELECT * FROM database_profiles WHERE id = ?", (profile_id,)
        ).fetchone()
    except sqlite3.Error as exc:
        raise DatabaseProfileError("Could not read the database connection profile.") from exc
    finally:
        connection.close()

    if row is None:
        raise DatabaseProfileNotFound("Database connection profile not found.")
    try:
        password = fernet.decrypt(row["password_ciphertext"]).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError, TypeError) as exc:
        raise DatabaseProfileError(
            "Saved database credentials cannot be decrypted; verify SSH_CREDENTIALS_KEY."
        ) from exc
    profile = _public_profile(row)
    try:
        connection_data = DatabaseConnection.model_validate(
            {
                "engine": profile["engine"],
                "host": profile["host"],
                "port": profile["port"],
                "database": profile["database"],
                "username": profile["username"],
                "password": password,
                "schema": profile["schema"],
            }
        )
    except ValidationError as exc:
        raise DatabaseProfileError("Saved database connection profile is invalid.") from exc
    profile["password"] = connection_data.password
    return profile


def _persist_profile(
    body: DatabaseConnectionProfileCreateRequest,
    *,
    profile_id: str | None = None,
) -> dict[str, Any]:
    fernet = _fernet()
    now = datetime.now(timezone.utc).isoformat()
    resolved_id = profile_id or uuid4().hex
    password_ciphertext = fernet.encrypt(body.password.encode("utf-8"))
    connection = _open_database_profile_store()
    try:
        if profile_id is None:
            connection.execute(
                """INSERT INTO database_profiles
                   (id, name, engine, host, port, database_name, username,
                    database_schema, password_ciphertext, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    resolved_id,
                    body.name,
                    body.engine,
                    body.host,
                    body.port,
                    body.database,
                    body.username,
                    body.database_schema,
                    password_ciphertext,
                    now,
                    now,
                ),
            )
        else:
            cursor = connection.execute(
                """UPDATE database_profiles
                   SET name = ?, engine = ?, host = ?, port = ?, database_name = ?,
                       username = ?, database_schema = ?, password_ciphertext = ?, updated_at = ?
                   WHERE id = ?""",
                (
                    body.name,
                    body.engine,
                    body.host,
                    body.port,
                    body.database,
                    body.username,
                    body.database_schema,
                    password_ciphertext,
                    now,
                    resolved_id,
                ),
            )
            if cursor.rowcount == 0:
                raise DatabaseProfileNotFound("Database connection profile not found.")
        connection.commit()
        row = connection.execute(
            "SELECT * FROM database_profiles WHERE id = ?", (resolved_id,)
        ).fetchone()
        return _public_profile(row)
    except DatabaseProfileNotFound:
        connection.rollback()
        raise
    except sqlite3.Error as exc:
        connection.rollback()
        raise DatabaseProfileError("Could not save the database connection profile.") from exc
    finally:
        connection.close()


def create_database_profile(body: DatabaseConnectionProfileCreateRequest) -> dict[str, Any]:
    return _persist_profile(body)


def update_database_profile(
    profile_id: str, body: DatabaseConnectionProfileCreateRequest
) -> dict[str, Any]:
    return _persist_profile(body, profile_id=profile_id)


def delete_database_profile(profile_id: str) -> bool:
    connection = _open_database_profile_store()
    try:
        cursor = connection.execute("DELETE FROM database_profiles WHERE id = ?", (profile_id,))
        connection.commit()
        return cursor.rowcount > 0
    except sqlite3.Error as exc:
        connection.rollback()
        raise DatabaseProfileError("Could not delete the database connection profile.") from exc
    finally:
        connection.close()
