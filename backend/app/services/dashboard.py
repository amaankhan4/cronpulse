import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Execution, ExecutionStatus, Incident, Monitor, MonitorStatus
from app.schemas.dashboard import DashboardCounts, DashboardRecentExecution, DashboardSummary

_RECENT_EXECUTION_LIMIT = 20


async def get_dashboard_summary(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
) -> DashboardSummary:
    """Return tenant-scoped monitor counts, open incidents, and recent executions."""

    count_rows = (
        await db.execute(
            select(Monitor.status, func.count())
            .where(Monitor.user_id == user_id)
            .group_by(Monitor.status)
        )
    ).all()
    status_counts = {status: count for status, count in count_rows}
    counts = DashboardCounts(
        total=sum(status_counts.values()),
        healthy=status_counts.get(MonitorStatus.healthy.value, 0),
        late=status_counts.get(MonitorStatus.late.value, 0),
        failed=status_counts.get(MonitorStatus.failed.value, 0),
        pending=status_counts.get(MonitorStatus.pending.value, 0),
        paused=status_counts.get(MonitorStatus.paused.value, 0),
    )

    active_incidents = await db.scalar(
        select(func.count())
        .select_from(Incident)
        .join(Monitor, Monitor.id == Incident.monitor_id)
        .where(
            Monitor.user_id == user_id,
            Incident.resolved_at.is_(None),
        )
    )

    recent_rows = (
        await db.execute(
            select(Execution, Monitor.name)
            .join(Monitor, Monitor.id == Execution.monitor_id)
            .where(Monitor.user_id == user_id)
            .order_by(Execution.started_at.desc(), Execution.id.desc())
            .limit(_RECENT_EXECUTION_LIMIT)
        )
    ).all()
    recent_executions = [
        DashboardRecentExecution(
            execution_id=execution.execution_id,
            monitor_id=execution.monitor_id,
            monitor_name=monitor_name,
            status=ExecutionStatus(execution.status),
            started_at=execution.started_at,
            completed_at=execution.completed_at,
            duration_ms=execution.duration_ms,
            failure_message=execution.failure_message,
            last_heartbeat_at=execution.last_heartbeat_at,
        )
        for execution, monitor_name in recent_rows
    ]

    return DashboardSummary(
        counts=counts,
        active_incidents=active_incidents or 0,
        recent_executions=recent_executions,
    )
