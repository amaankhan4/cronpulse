import uuid
from collections.abc import Iterable
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Execution, ExecutionStatus, Incident, IncidentKind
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
    """Compute seven-day run and missed-incident statistics for monitors."""

    unique_ids = list(dict.fromkeys(monitor_ids))
    if not unique_ids:
        return {}

    execution_statement = (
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
    execution_rows = (await db.execute(execution_statement)).all()
    execution_counts = {
        monitor_id: (succeeded, failed, abandoned)
        for monitor_id, succeeded, failed, abandoned in execution_rows
    }

    incident_statement = (
        select(Incident.monitor_id, func.count())
        .where(
            Incident.monitor_id.in_(unique_ids),
            Incident.kind == IncidentKind.missed.value,
            Incident.opened_at >= func.now() - timedelta(days=7),
        )
        .group_by(Incident.monitor_id)
    )
    incident_rows = (await db.execute(incident_statement)).all()
    missed_counts = {monitor_id: count for monitor_id, count in incident_rows}

    stats: dict[uuid.UUID, MonitorStats] = {}
    for monitor_id in unique_ids:
        succeeded, failed, abandoned = execution_counts.get(monitor_id, (0, 0, 0))
        total = succeeded + failed + abandoned
        stats[monitor_id] = MonitorStats(
            success_rate_7d=round(succeeded / total, 4) if total else None,
            succeeded_7d=succeeded,
            failed_7d=failed,
            abandoned_7d=abandoned,
            missed_incidents_7d=missed_counts.get(monitor_id, 0),
        )
    return stats
