import logging
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.metrics import set_due_backlog
from app.db.models import (
    ExecutionStatus,
    IncidentKind,
    Monitor,
    MonitorStatus,
)
from app.repositories.executions import ExecutionRepository
from app.services.incidents import ensure_open_incident
from app.services.notifications import enqueue_incident_alert
from app.services.time import elapsed_ms

logger = logging.getLogger("app.worker.detector")

_ACTIVE_STATUSES = frozenset({MonitorStatus.pending.value, MonitorStatus.healthy.value})
_ABANDONED_MESSAGE = "Missed deadline"


@dataclass(frozen=True, slots=True)
class SweepResult:
    monitors_marked_late: int = 0
    abandoned_executions: int = 0
    incidents_opened: int = 0
    alerts_enqueued: int = 0


async def sweep_due_monitors(
    db: AsyncSession,
    settings: Settings,
    *,
    batch_size: int | None = None,
    now: datetime | None = None,
) -> SweepResult:
    """Mark due pending/healthy monitors late and apply incident policy.

    Due rows are claimed with ``FOR UPDATE SKIP LOCKED`` so concurrent workers do not
    process the same monitor. The transaction commits once per batch; a crash rolls back
    the whole batch and the next poll retries it.
    """

    effective_batch_size = batch_size if batch_size is not None else settings.worker_batch_size
    sweep_now = now if now is not None else await db.scalar(select(func.now()))
    if sweep_now is None:
        raise RuntimeError("Database did not return a timestamp")

    due_count, oldest_due = (
        await db.execute(
            select(func.count(Monitor.id), func.min(Monitor.next_due_at)).where(
                Monitor.status.in_(tuple(_ACTIVE_STATUSES)),
                Monitor.paused_at.is_(None),
                Monitor.next_due_at.is_not(None),
                Monitor.next_due_at <= sweep_now,
            )
        )
    ).one()
    lag_seconds = (
        max((sweep_now - oldest_due).total_seconds(), 0.0) if oldest_due is not None else 0.0
    )
    set_due_backlog(count=int(due_count or 0), lag_seconds=lag_seconds)

    statement = (
        select(Monitor)
        .where(
            Monitor.status.in_(tuple(_ACTIVE_STATUSES)),
            Monitor.paused_at.is_(None),
            Monitor.next_due_at.is_not(None),
            Monitor.next_due_at <= sweep_now,
        )
        .order_by(Monitor.next_due_at.asc(), Monitor.id.asc())
        .limit(effective_batch_size)
        .with_for_update(skip_locked=True)
    )
    due_monitors = list((await db.scalars(statement)).all())

    marked_late = 0
    abandoned = 0
    incidents_opened = 0
    alerts_enqueued = 0

    for monitor in due_monitors:
        # Recheck under the row lock; another transaction may have changed the row.
        if (
            monitor.status not in _ACTIVE_STATUSES
            or monitor.paused_at is not None
            or monitor.next_due_at is None
            or monitor.next_due_at > sweep_now
        ):
            continue

        executions = ExecutionRepository(db, monitor_id=monitor.id)
        for execution in await executions.list_running_for_update():
            completed_duration = elapsed_ms(execution.started_at, sweep_now)
            updated_execution = await executions.update_fields(
                execution.execution_id,
                {
                    "status": ExecutionStatus.abandoned.value,
                    "completed_at": sweep_now,
                    "duration_ms": completed_duration,
                    "failure_message": _ABANDONED_MESSAGE,
                },
            )
            if updated_execution is not None:
                abandoned += 1

        opened_incident = await ensure_open_incident(
            db,
            monitor,
            kind=IncidentKind.missed,
            now=sweep_now,
            cooldown_seconds=settings.alert_cooldown_seconds,
        )
        if opened_incident.created:
            incidents_opened += 1
        alert_queued = False
        if opened_incident.alert_enqueued:
            alert_queued = await enqueue_incident_alert(
                db,
                monitor,
                incident_id=opened_incident.incident_id,
                kind=IncidentKind.missed,
                opened_at=sweep_now,
                failure_message=None,
                max_attempts=settings.notification_max_attempts,
            )
            if alert_queued:
                alerts_enqueued += 1

        monitor_values: dict[str, object] = {
            "status": MonitorStatus.late.value,
            "status_changed_at": sweep_now,
            "updated_at": sweep_now,
        }
        if alert_queued:
            monitor_values["last_alert_enqueued_at"] = sweep_now
        await db.execute(update(Monitor).where(Monitor.id == monitor.id).values(**monitor_values))
        marked_late += 1

    await db.commit()
    return SweepResult(
        monitors_marked_late=marked_late,
        abandoned_executions=abandoned,
        incidents_opened=incidents_opened,
        alerts_enqueued=alerts_enqueued,
    )
