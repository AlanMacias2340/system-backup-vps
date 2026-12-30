from __future__ import annotations

import posixpath
import re
from datetime import datetime, timezone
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


class GoogleDriveOAuthConfigRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_id: str = Field(min_length=1, max_length=512)
    client_secret: str | None = Field(default=None, max_length=4096)

    @field_validator("client_id")
    @classmethod
    def client_id_must_not_be_blank(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Google OAuth client ID is required")
        return normalized

    @field_validator("client_secret")
    @classmethod
    def normalize_optional_client_secret(cls, value: str | None) -> str | None:
        normalized = value.strip() if value is not None else None
        return normalized or None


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


class BackupScheduleCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: NonEmpty
    backup: BackupRequest
    storage_type: Literal["local", "google_drive"] = "local"
    destination_folder: str = Field(default="scheduled", min_length=1, max_length=500)
    frequency: Literal["hourly", "daily"]
    start_at: datetime
    retention_period: int = Field(ge=1)

    @field_validator("name")
    @classmethod
    def normalize_schedule_name(cls, value: str) -> str:
        normalized = re.sub(r"-+", "-", re.sub(r"\s+", "-", value.strip()).lower()).strip("-")
        if not normalized:
            raise ValueError("Schedule name must contain a non-space character.")
        has_timestamp = re.search(r"-\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2}-utc$", normalized)
        max_length = 255 if has_timestamp else 231
        if len(normalized) > max_length:
            raise ValueError(f"Schedule name cannot exceed {max_length} characters in this format.")
        return normalized

    @field_validator("destination_folder")
    @classmethod
    def destination_folder_must_be_relative(cls, value: str) -> str:
        normalized = value.strip()
        parts = normalized.split("/")
        if (
            not normalized
            or normalized.startswith("/")
            or "\\" in normalized
            or "\x00" in normalized
            or any(part in {"", ".", ".."} for part in parts)
            or any(len(part.encode("utf-8")) > 255 for part in parts)
        ):
            raise ValueError("Destination folder must be a relative folder path without parent traversal.")
        return "/".join(parts)

    @model_validator(mode="before")
    @classmethod
    def default_retention_period(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        normalized = dict(value)
        if "retention_period" not in normalized:
            legacy_count = normalized.pop("retention_count", None)
            if legacy_count is not None:
                normalized["retention_period"] = legacy_count
            else:
                normalized["retention_period"] = 1
        return normalized

    @field_validator("start_at")
    @classmethod
    def start_must_be_timezone_aware_and_future(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Schedule start time must include a timezone")
        if value.astimezone(timezone.utc) <= datetime.now(timezone.utc):
            raise ValueError("Schedule start time must be in the future")
        return value

    @model_validator(mode="after")
    def retention_period_must_fit_frequency(self) -> "BackupScheduleCreateRequest":
        retention_max = 12 if self.frequency == "hourly" else 7
        retention_unit = "hours" if self.frequency == "hourly" else "days"
        if self.retention_period > retention_max:
            raise ValueError(f"{self.frequency.capitalize()} backup retention cannot exceed {retention_max} {retention_unit}")
        return self


class BackupScheduleUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool

