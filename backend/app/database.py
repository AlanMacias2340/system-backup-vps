from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import zipfile
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pymysql
import pyodbc

from . import config
from .models import DatabaseBackupRequest, DatabaseConnection, TableSelection


class BackupOperationError(Exception):
    """Safe error text suitable for returning to an authenticated client."""


def default_port(engine: str) -> int:
    return {"postgres": 5432, "mysql": 3306, "sqlserver": 1433}[engine]


def _odbc_value(value: str) -> str:
    return "{" + value.replace("}", "}}") + "}"


def _connect_sqlserver(connection: DatabaseConnection) -> pyodbc.Connection:
    port = connection.port or default_port(connection.engine)
    server = f"{connection.host},{port}"
    dsn = ";".join(
        (
            f"DRIVER={_odbc_value(config.SQLSERVER_ODBC_DRIVER)}",
            f"SERVER={_odbc_value(server)}",
            f"DATABASE={_odbc_value(connection.database)}",
            f"UID={_odbc_value(connection.username)}",
            f"PWD={_odbc_value(connection.password)}",
            "Encrypt=yes",
            f"TrustServerCertificate={'yes' if config.SQLSERVER_TRUST_SERVER_CERTIFICATE else 'no'}",
        )
    )
    return pyodbc.connect(dsn, timeout=10)


def list_tables(connection: DatabaseConnection) -> list[dict[str, str]]:
    if connection.engine == "postgres":
        with psycopg.connect(
            host=connection.host,
            port=connection.port or default_port(connection.engine),
            dbname=connection.database,
            user=connection.username,
            password=connection.password,
            connect_timeout=10,
        ) as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """SELECT table_schema, table_name
                       FROM information_schema.tables
                       WHERE table_type = 'BASE TABLE'
                         AND table_schema NOT IN ('information_schema', 'pg_catalog')
                         AND (%s::text IS NULL OR table_schema = %s)
                       ORDER BY table_schema, table_name""",
                    (connection.database_schema, connection.database_schema),
                )
                return [{"schema": row[0], "name": row[1]} for row in cursor.fetchall()]

    if connection.engine == "mysql":
        with pymysql.connect(
            host=connection.host,
            port=connection.port or default_port(connection.engine),
            database=connection.database,
            user=connection.username,
            password=connection.password,
            connect_timeout=10,
            read_timeout=30,
            write_timeout=30,
            charset="utf8mb4",
        ) as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """SELECT table_schema, table_name
                       FROM information_schema.tables
                       WHERE table_schema = %s AND table_type = 'BASE TABLE'
                         AND (%s IS NULL OR table_schema = %s)
                       ORDER BY table_name""",
                    (connection.database, connection.database_schema, connection.database_schema),
                )
                return [{"schema": row[0], "name": row[1]} for row in cursor.fetchall()]

    conn = _connect_sqlserver(connection)
    try:
        cursor = conn.cursor()
        cursor.execute(
            """SELECT TABLE_SCHEMA, TABLE_NAME
               FROM INFORMATION_SCHEMA.TABLES
               WHERE TABLE_TYPE = 'BASE TABLE'
                 AND (? IS NULL OR TABLE_SCHEMA = ?)
               ORDER BY TABLE_SCHEMA, TABLE_NAME""",
            connection.database_schema,
            connection.database_schema,
        )
        return [{"schema": row[0], "name": row[1]} for row in cursor.fetchall()]
    finally:
        conn.close()


def _table_selection(request: DatabaseBackupRequest) -> list[TableSelection]:
    selections: list[TableSelection] = []
    for table in request.tables:
        if isinstance(table, TableSelection):
            selections.append(table)
        else:
            selections.append(TableSelection(name=str(table), database_schema=request.database_schema))
    return selections


_SIMPLE_CLI_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,127}$")


def _cli_identifier(value: str) -> str:
    # Native dump utilities treat table arguments as patterns. Restrict those
    # arguments to a conservative identifier alphabet to prevent wildcards.
    if not _SIMPLE_CLI_IDENTIFIER.fullmatch(value):
        raise BackupOperationError(
            "PostgreSQL and MySQL native dumps currently support letters, digits, underscore, and dollar signs in table names."
        )
    return value


def _tool(name: str, override: str | None = None) -> str:
    executable = override or name
    found = shutil.which(executable)
    if not found:
        raise BackupOperationError(f"Required backup utility '{name}' is not installed on the API host.")
    return found


def _run_dump(args: list[str], env: dict[str, str], output_file: Path) -> None:
    try:
        subprocess.run(
            args,
            check=True,
            capture_output=True,
            text=True,
            timeout=config.BACKUP_TIMEOUT_SECONDS,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise BackupOperationError("Database backup timed out.") from exc
    except (subprocess.CalledProcessError, OSError) as exc:
        # Native utilities may include server details in stderr. Keep credentials
        # and connection diagnostics out of API responses and application logs.
        raise BackupOperationError("Database backup failed. Check connectivity, permissions, and server logs.") from exc
    if not output_file.is_file() or output_file.stat().st_size == 0:
        raise BackupOperationError("The database utility did not create a backup file.")


def _postgres_backup(request: DatabaseBackupRequest, output_file: Path) -> None:
    port = request.port or default_port(request.engine)
    tables = _table_selection(request)
    args = [
        _tool("pg_dump", os.getenv("PG_DUMP_BIN")),
        "--format=custom",
        "--no-owner",
        "--no-privileges",
        "--no-password",
        f"--host={request.host}",
        f"--port={port}",
        f"--username={request.username}",
        f"--dbname={request.database}",
        f"--file={output_file}",
    ]
    if not tables and request.database_schema:
        args.append(f"--schema={_cli_identifier(request.database_schema)}")
    for table in tables:
        schema_name = _cli_identifier(table.database_schema or request.database_schema or "public")
        table_name = _cli_identifier(table.name)
        # Quotes in the pg_dump pattern preserve case for mixed-case identifiers.
        args.append(f'--table="{schema_name}"."{table_name}"')
    env = os.environ.copy()
    env["PGPASSWORD"] = request.password
    env["PGCONNECT_TIMEOUT"] = "10"
    _run_dump(args, env, output_file)


def _mysql_backup(request: DatabaseBackupRequest, output_file: Path) -> None:
    port = request.port or default_port(request.engine)
    tables = _table_selection(request)
    if request.database_schema and request.database_schema != request.database:
        raise BackupOperationError("For MySQL, the schema must match the selected database.")
    for table in tables:
        if table.database_schema and table.database_schema != request.database:
            raise BackupOperationError("For MySQL, the schema must match the selected database.")
    args = [
        _tool("mysqldump", os.getenv("MYSQLDUMP_BIN")),
        f"--host={request.host}",
        f"--port={port}",
        f"--user={request.username}",
        "--single-transaction",
        "--quick",
        "--skip-lock-tables",
        "--no-tablespaces",
        "--",
        _cli_identifier(request.database),
        *[_cli_identifier(table.name) for table in tables],
    ]
    env = os.environ.copy()
    env["MYSQL_PWD"] = request.password
    try:
        with output_file.open("wb") as output:
            subprocess.run(
                args,
                check=True,
                stdout=output,
                stderr=subprocess.DEVNULL,
                timeout=config.BACKUP_TIMEOUT_SECONDS,
                env=env,
            )
    except subprocess.TimeoutExpired as exc:
        output_file.unlink(missing_ok=True)
        raise BackupOperationError("Database backup timed out.") from exc
    except (subprocess.CalledProcessError, OSError) as exc:
        output_file.unlink(missing_ok=True)
        raise BackupOperationError("Database backup failed. Check connectivity, permissions, and server logs.") from exc
    if output_file.stat().st_size == 0:
        output_file.unlink(missing_ok=True)
        raise BackupOperationError("The database utility did not create a backup file.")


def _quote_sqlserver_identifier(value: str) -> str:
    return "[" + value.replace("]", "]]") + "]"


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, bytes):
        return {"$binary_base64": base64.b64encode(value).decode("ascii")}
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, UUID):
        return str(value)
    return str(value)


def _sqlserver_backup(request: DatabaseBackupRequest, output_file: Path) -> None:
    tables = _table_selection(request)
    if not tables:
        tables = [
            TableSelection(name=table["name"], schema=table["schema"])
            for table in list_tables(request)
        ]
    conn = _connect_sqlserver(request)
    try:
        with zipfile.ZipFile(output_file, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            manifest: dict[str, Any] = {
                "format": "sqlserver-table-data-jsonl-v1",
                "database": request.database,
                "tables": [],
            }
            for table in tables:
                schema_name = table.database_schema or request.database_schema or "dbo"
                cursor = conn.cursor()
                sql = (
                    "SELECT * FROM "
                    f"{_quote_sqlserver_identifier(schema_name)}."
                    f"{_quote_sqlserver_identifier(table.name)}"
                )
                try:
                    cursor.execute(sql)
                    columns = [description[0] for description in cursor.description or []]
                    if not columns:
                        raise BackupOperationError(f"Table {schema_name}.{table.name} has no selectable columns.")
                    raw_name = f"{schema_name}.{table.name}"
                    safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", raw_name)
                    suffix = hashlib.sha256(raw_name.encode("utf-8")).hexdigest()[:8]
                    safe_name = f"{safe_name}-{suffix}"
                    member_name = f"tables/{safe_name}.jsonl"
                    with archive.open(member_name, "w") as destination:
                        header = {"_format": "table-data-v1", "schema": schema_name, "table": table.name, "columns": columns}
                        destination.write((json.dumps(header, separators=(",", ":")) + "\n").encode("utf-8"))
                        while rows := cursor.fetchmany(1000):
                            for row in rows:
                                data = {column: _json_value(value) for column, value in zip(columns, row)}
                                destination.write((json.dumps(data, separators=(",", ":")) + "\n").encode("utf-8"))
                    manifest["tables"].append({"schema": schema_name, "name": table.name, "columns": columns})
                finally:
                    cursor.close()
            archive.writestr("manifest.json", json.dumps(manifest, indent=2))
    finally:
        conn.close()


def backup_database(request: DatabaseBackupRequest, output_file: Path) -> None:
    if request.engine == "postgres":
        _postgres_backup(request, output_file)
    elif request.engine == "mysql":
        _mysql_backup(request, output_file)
    else:
        _sqlserver_backup(request, output_file)

