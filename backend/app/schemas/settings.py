import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator


class MonitorAlertSetting(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    alerts_enabled: bool


class NotificationSettingsRead(BaseModel):
    account_email: str
    alert_cooldown_seconds: int
    email_backend: Literal["console", "smtp"]
    smtp_configured: bool
    monitors: list[MonitorAlertSetting]


class MonitorAlertToggle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    alerts_enabled: bool


class NotificationSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    alerts_enabled: bool | None = None
    monitors: list[MonitorAlertToggle] | None = None

    @field_validator("monitors")
    @classmethod
    def validate_monitors(
        cls,
        value: list[MonitorAlertToggle] | None,
    ) -> list[MonitorAlertToggle] | None:
        if value is None:
            return value
        if not value:
            raise ValueError("At least one monitor toggle is required")
        ids = [item.id for item in value]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate monitor IDs are not allowed")
        return value

    @model_validator(mode="after")
    def validate_at_least_one_toggle(self) -> NotificationSettingsUpdate:
        if self.alerts_enabled is None and not self.monitors:
            raise ValueError("Provide alerts_enabled or monitors")
        return self
