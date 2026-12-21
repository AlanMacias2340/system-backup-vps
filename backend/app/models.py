from __future__ import annotations

import posixpath
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator


NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


class LoginRequest(BaseModel):
    username: NonEmpty
    password: str = Field(min_length=1, max_length=1024)


class DatabaseConnection(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    engine: Literal["postgres", "mysql", "sqlserver"]
    host: NonEmpty
    port: int | None = Field(default=None, ge=1, le=65535)
    database: NonEmpty
    username: NonEmpty
    password: str = Field(min_length=1, max_length=4096)
    database_schema: str | None = Field(default=None, alias="schema", max_length=255)


class TableSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    name: NonEmpty
    database_schema: str | None = Field(default=None, alias="schema", max_length=255)


class DatabaseBackupRequest(DatabaseConnection):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["database"]
    tables: list[TableSelection | str] = Field(min_length=1, max_length=200)

    @field_validator("tables", mode="before")
    @classmethod
    def normalize_table_strings(cls, tables: list[object]) -> list[object]:
        # Accept simple table-name arrays as well as {name, schema} selections.
        return [TableSelection(name=item) if isinstance(item, str) else item for item in tables]


class SSHHostKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: NonEmpty
    port: int = Field(default=22, ge=1, le=65535)


class SSHConnectionCreateRequest(SSHHostKeyRequest):
    name: NonEmpty
    username: NonEmpty
    auth_method: Literal["password", "private_key"]
    password: str | None = Field(default=None, max_length=4096)
    private_key: str | None = Field(default=None, max_length=65536)
    passphrase: str | None = Field(default=None, max_length=4096)
    host_key_fingerprint: str = Field(min_length=10, max_length=128)

    @field_validator("host_key_fingerprint")
    @classmethod
    def fingerprint_must_be_sha256(cls, value: str) -> str:
        if not re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}", value):
            raise ValueError("host_key_fingerprint must use SHA256 format")
        return value

    @field_validator("password", "private_key", "passphrase")
    @classmethod
    def secrets_must_not_be_empty(cls, value: str | None) -> str | None:
        return value if value else None

    @model_validator(mode="after")
    def validate_credentials(self) -> "SSHConnectionCreateRequest":
        if self.auth_method == "password":
            if self.password is None or self.private_key is not None or self.passphrase is not None:
                raise ValueError("Password authentication requires only password")
        elif self.private_key is None or self.password is not None:
            raise ValueError("Private-key authentication requires private_key and no password")
        return self


class SSHBackupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["ssh"]
    connection_id: NonEmpty
    paths: list[str] = Field(min_length=1, max_length=100)

    @field_validator("paths")
    @classmethod
    def paths_must_be_non_empty_absolute(cls, paths: list[str]) -> list[str]:
        if any(not item.strip() or not posixpath.isabs(item) or "\x00" in item for item in paths):
            raise ValueError("SSH backup paths must be absolute POSIX paths")
        return paths


BackupRequest = Annotated[
    DatabaseBackupRequest | SSHBackupRequest,
    Field(discriminator="kind"),
]

