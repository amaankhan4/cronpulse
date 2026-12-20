from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.db.models import IncidentKind, IncidentResolution


class IncidentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    kind: IncidentKind
    opened_at: datetime
    resolved_at: datetime | None
    resolution: IncidentResolution | None
    alert_enqueued_at: datetime | None
    created_at: datetime


class IncidentList(BaseModel):
    items: list[IncidentRead]
    next_cursor: str | None
