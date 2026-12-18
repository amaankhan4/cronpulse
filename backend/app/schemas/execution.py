import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.db.models import ExecutionStatus


class ExecutionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    execution_id: uuid.UUID
    status: ExecutionStatus
    started_at: datetime
    completed_at: datetime | None
    duration_ms: int | None
    failure_message: str | None
    last_heartbeat_at: datetime
    created_at: datetime


class ExecutionList(BaseModel):
    items: list[ExecutionRead]
    next_cursor: str | None
