import uuid
from datetime import datetime

from pydantic import BaseModel

from app.db.models import ExecutionStatus


class DashboardCounts(BaseModel):
    total: int = 0
    healthy: int = 0
    late: int = 0
    failed: int = 0
    pending: int = 0
    paused: int = 0


class DashboardRecentExecution(BaseModel):
    execution_id: uuid.UUID
    monitor_id: uuid.UUID
    monitor_name: str
    status: ExecutionStatus
    started_at: datetime
    completed_at: datetime | None
    duration_ms: int | None
    failure_message: str | None
    last_heartbeat_at: datetime


class DashboardSummary(BaseModel):
    counts: DashboardCounts
    active_incidents: int
    recent_executions: list[DashboardRecentExecution]
