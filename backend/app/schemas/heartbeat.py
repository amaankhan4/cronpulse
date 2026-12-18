import uuid
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

from app.db.models import MonitorStatus

_MAX_DURATION_MS = 604_800_000  # 7 days
_MAX_FAILURE_MESSAGE_LENGTH = 500


class HeartbeatSignal(StrEnum):
    start = "start"
    success = "success"
    fail = "fail"


class HeartbeatResult(StrEnum):
    accepted = "accepted"
    duplicate = "duplicate"


def _normalize_execution_id(value: object) -> object:
    if value is None:
        return None
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError("execution_id must be a UUID string")
    try:
        return uuid.UUID(value)
    except ValueError:
        raise ValueError("execution_id must be a valid UUID") from None


def _normalize_message(value: object) -> object:
    if value is None or not isinstance(value, str):
        return value
    if "\x00" in value:
        raise ValueError("message must not contain null characters")
    cleaned = value.strip()
    return cleaned if cleaned else None


class HeartbeatStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    execution_id: uuid.UUID | None = None

    @field_validator("execution_id", mode="before")
    @classmethod
    def validate_execution_id(cls, value: object) -> object:
        return _normalize_execution_id(value)


class HeartbeatSuccessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    execution_id: uuid.UUID | None = None
    duration_ms: StrictInt | None = Field(default=None, ge=0, le=_MAX_DURATION_MS)

    @field_validator("execution_id", mode="before")
    @classmethod
    def validate_execution_id(cls, value: object) -> object:
        return _normalize_execution_id(value)


class HeartbeatFailRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    execution_id: uuid.UUID | None = None
    duration_ms: StrictInt | None = Field(default=None, ge=0, le=_MAX_DURATION_MS)
    message: str | None = Field(
        default=None,
        max_length=_MAX_FAILURE_MESSAGE_LENGTH,
    )

    @field_validator("execution_id", mode="before")
    @classmethod
    def validate_execution_id(cls, value: object) -> object:
        return _normalize_execution_id(value)

    @field_validator("message", mode="before")
    @classmethod
    def validate_message(cls, value: object) -> object:
        return _normalize_message(value)


class HeartbeatResponse(BaseModel):
    execution_id: uuid.UUID
    signal: HeartbeatSignal
    result: HeartbeatResult
    monitor_status: MonitorStatus
