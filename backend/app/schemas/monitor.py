import uuid
from datetime import datetime

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    field_validator,
    model_validator,
)

from app.db.models import MonitorStatus

_MIN_INTERVAL_SECONDS = 10
_MAX_INTERVAL_SECONDS = 2_592_000  # 30 days
_MIN_GRACE_SECONDS = 0
_MAX_GRACE_SECONDS = 604_800  # 7 days


def _clean_text(value: object, *, field_name: str, allow_blank: bool) -> object:
    if not isinstance(value, str):
        return value
    if "\x00" in value:
        raise ValueError(f"{field_name} must not contain null characters")
    cleaned = value.strip()
    if not cleaned and not allow_blank:
        raise ValueError(f"{field_name} must not be blank")
    return cleaned if cleaned else None


class MonitorCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=1000)
    interval_seconds: StrictInt = Field(ge=_MIN_INTERVAL_SECONDS, le=_MAX_INTERVAL_SECONDS)
    grace_seconds: StrictInt = Field(ge=_MIN_GRACE_SECONDS, le=_MAX_GRACE_SECONDS)
    alerts_enabled: StrictBool = True

    @field_validator("name", mode="before")
    @classmethod
    def normalize_name(cls, value: object) -> object:
        return _clean_text(value, field_name="Name", allow_blank=False)

    @field_validator("description", mode="before")
    @classmethod
    def normalize_description(cls, value: object) -> object:
        return _clean_text(value, field_name="Description", allow_blank=True)


class MonitorUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=1000)
    interval_seconds: StrictInt | None = Field(
        default=None, ge=_MIN_INTERVAL_SECONDS, le=_MAX_INTERVAL_SECONDS
    )
    grace_seconds: StrictInt | None = Field(
        default=None, ge=_MIN_GRACE_SECONDS, le=_MAX_GRACE_SECONDS
    )
    alerts_enabled: StrictBool | None = None

    @field_validator("name", mode="before")
    @classmethod
    def normalize_name(cls, value: object) -> object:
        if value is None:
            return None
        return _clean_text(value, field_name="Name", allow_blank=False)

    @field_validator("description", mode="before")
    @classmethod
    def normalize_description(cls, value: object) -> object:
        return _clean_text(value, field_name="Description", allow_blank=True)

    @model_validator(mode="after")
    def validate_changes(self) -> MonitorUpdate:
        if not self.model_fields_set:
            raise ValueError("At least one field must be provided")
        for field_name in ("name", "interval_seconds", "grace_seconds", "alerts_enabled"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null")
        return self


class MonitorStats(BaseModel):
    """Rolling run statistics.

    M2 defines the response shape before execution and incident tables exist; every
    monitor therefore has no runs and reports null/zero statistics until M3 wires the
    grouped aggregation query.
    """

    success_rate_7d: float | None = None
    succeeded_7d: int = 0
    failed_7d: int = 0
    abandoned_7d: int = 0
    missed_incidents_7d: int = 0


class MonitorRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None
    interval_seconds: int
    grace_seconds: int
    status: MonitorStatus
    paused_at: datetime | None
    next_due_at: datetime | None
    last_heartbeat_at: datetime | None
    status_changed_at: datetime
    alerts_enabled: bool
    created_at: datetime
    updated_at: datetime
    stats: MonitorStats = Field(default_factory=MonitorStats)


class MonitorCreated(MonitorRead):
    """Monitor plus the one-time heartbeat URL; never used for list/detail responses."""

    heartbeat_url: str


class MonitorList(BaseModel):
    items: list[MonitorRead]
    next_cursor: str | None
