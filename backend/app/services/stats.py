import uuid
from collections.abc import Iterable
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Execution, ExecutionStatus
from app.schemas.monitor import MonitorStats

_TERMINAL_STATUSES = (
    ExecutionStatus.succeeded.value,
    ExecutionStatus.failed.value,
    ExecutionStatus.abandoned.value,
)


async def load_monitor_stats(
    db: AsyncSession,
    monitor_ids: Iterable[uuid.UUID],
) -> dict[uuid.UUID, MonitorStats]:
    """Compute seven-day run statistics for monitors in grouped queries."""

    unique_ids = list(dict.fromkeys(monitor_ids))
    stats = {monitor_id: MonitorStats() for monitor_id in unique_ids}
    if not unique_ids:
        return stats

    statement = (
        select(
            Execution.monitor_id,
            func.count().filter(Execution.status == ExecutionStatus.succeeded.value),
            func.count().filter(Execution.status == ExecutionStatus.failed.value),
            func.count().filter(Execution.status == ExecutionStatus.abandoned.value),
        )
        .where(
            Execution.monitor_id.in_(unique_ids),
            Execution.status.in_(_TERMINAL_STATUSES),
            Execution.started_at >= func.now() - timedelta(days=7),
        )
        .group_by(Execution.monitor_id)
    )
    rows = (await db.execute(statement)).all()
    for monitor_id, succeeded, failed, abandoned in rows:
        total = succeeded + failed + abandoned
        success_rate = round(succeeded / total, 4) if total else None
        stats[monitor_id] = MonitorStats(
            success_rate_7d=success_rate,
            succeeded_7d=succeeded,
            failed_7d=failed,
            abandoned_7d=abandoned,
            missed_incidents_7d=0,
        )
    return stats
