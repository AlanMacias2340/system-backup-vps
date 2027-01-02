from __future__ import annotations

import posixpath
import re
from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationInfo, field_validator, model_validator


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


class DatabaseConnectionProfileCreateRequest(DatabaseConnection):
    name: NonEmpty


class TableSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    name: NonEmpty
    database_schema: str | None = Field(default=None, alias="schema", max_length=255)


class DatabaseBackupRequest(DatabaseConnection):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["database"]
    # An empty list means the whole database (or all base tables for SQL Server).
    tables: list[TableSelection | str] = Field(max_length=200)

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


class BackupCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    backup: BackupRequest
    storage_type: Literal["local", "google_drive"] = "local"
    destination_folder_id: str | None = Field(default=None, max_length=1024)
    destination_folder: str | None = Field(default=None, max_length=500)

    @model_validator(mode="before")
    @classmethod
    def wrap_legacy_backup_payload(cls, value: object) -> object:
        if not isinstance(value, dict) or "backup" in value:
            return value
        if value.get("kind") not in ("database", "ssh"):
            return value
        backup_fields = {key: item for key, item in value.items() if key not in {"storage_type", "destination_folder", "destination_folder_id"}}
        return {
            "backup": backup_fields,
            "storage_type": value.get("storage_type", "local"),
            "destination_folder": value.get("destination_folder"),
            "destination_folder_id": value.get("destination_folder_id"),
        }

    @field_validator("destination_folder")
    @classmethod
    def destination_folder_must_be_relative(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if info.data.get("destination_folder_id"):
            if not normalized or "\x00" in normalized:
                raise ValueError("Selected Google Drive folder name is invalid.")
            return normalized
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

    @field_validator("destination_folder_id")
    @classmethod
    def normalize_destination_folder_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized or any(ord(char) < 32 for char in normalized):
            raise ValueError("Google Drive folder ID is invalid.")
        return normalized

    @model_validator(mode="after")
    def google_drive_requires_destination_folder(self) -> "BackupCreateRequest":
        if self.storage_type == "google_drive" and not (self.destination_folder_id or self.destination_folder):
            raise ValueError("Choose a Google Drive destination folder.")
        if self.storage_type == "local" and self.destination_folder_id:
            raise ValueError("A Google Drive folder ID can only be used with Google Drive storage.")
        return self


class BackupScheduleCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: NonEmpty
    backup: BackupRequest
    storage_type: Literal["local", "google_drive"] = "local"
    destination_folder_id: str | None = Field(default=None, max_length=1024)
    destination_folder: str = Field(default="scheduled", min_length=1, max_length=500)
    frequency: Literal["hourly", "daily"]
    start_at: datetime
    retention_period: int = Field(ge=1)

    @field_validator("name")
    @classmethod
    def normalize_schedule_name(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if not normalized:
            raise ValueError("Schedule title must contain a non-space character.")
        return normalized

    @field_validator("destination_folder")
    @classmethod
    def destination_folder_must_be_relative(cls, value: str, info: ValidationInfo) -> str:
        normalized = value.strip()
        if info.data.get("destination_folder_id"):
            if not normalized or "\x00" in normalized:
                raise ValueError("Selected Google Drive folder name is invalid.")
            return normalized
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

    @field_validator("destination_folder_id")
    @classmethod
    def normalize_destination_folder_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized or any(ord(char) < 32 for char in normalized):
            raise ValueError("Google Drive folder ID is invalid.")
        return normalized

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
        if self.storage_type == "google_drive" and not (self.destination_folder_id or self.destination_folder):
            raise ValueError("Choose a Google Drive destination folder.")
        if self.storage_type == "local" and self.destination_folder_id:
            raise ValueError("A Google Drive folder ID can only be used with Google Drive storage.")
        retention_max = 12 if self.frequency == "hourly" else 7
        retention_unit = "hours" if self.frequency == "hourly" else "days"
        if self.retention_period > retention_max:
            raise ValueError(f"{self.frequency.capitalize()} backup retention cannot exceed {retention_max} {retention_unit}")
        return self


class BackupScheduleUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    next_run_at: datetime | None = None

    @model_validator(mode="after")
    def validate_update_target(self) -> "BackupScheduleUpdateRequest":
        if (self.enabled is None) == (self.next_run_at is None):
            raise ValueError("Set either the enabled state or the next backup time.")
        if self.next_run_at is not None:
            if self.next_run_at.tzinfo is None or self.next_run_at.utcoffset() is None:
                raise ValueError("Next backup time must include a timezone.")
            if self.next_run_at.astimezone(timezone.utc) <= datetime.now(timezone.utc):
                raise ValueError("Next backup time must be in the future.")
        return self

