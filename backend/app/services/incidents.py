import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db.models import Incident, IncidentKind, IncidentResolution, Monitor
from app.repositories.incidents import IncidentRepository
from app.repositories.monitors import MonitorRepository
from app.services.cursor import decode_time_int_cursor


@dataclass(frozen=True, slots=True)
class OpenIncidentResult:
    incident_id: int
    kind: str
    created: bool
    alert_enqueued: bool


@dataclass(frozen=True, slots=True)
class ClosedIncidentResult:
    incident_id: int
    kind: str
    opened_at: datetime
    recovery_required: bool


def should_enqueue_alert(
    *,
    alerts_enabled: bool,
    last_alert_enqueued_at: datetime | None,
    now: datetime,
    cooldown_seconds: int,
) -> bool:
    """Decide whether a newly opened incident should queue an alert.

    A silent incident never gets a retrospective alert. Cooldown 0 disables suppression.
    """

    if not alerts_enabled:
        return False
    if last_alert_enqueued_at is None or cooldown_seconds <= 0:
        return True
    return now >= last_alert_enqueued_at + timedelta(seconds=cooldown_seconds)


async def ensure_open_incident(
    db: AsyncSession,
    monitor: Monitor,
    *,
    kind: IncidentKind,
    now: datetime,
    cooldown_seconds: int,
) -> OpenIncidentResult:
    """Return the open incident, opening one and applying alert policy if absent.

    The caller holds the monitor row lock (heartbeat or worker), so monitor -> incident
    lock order is preserved and at most one open incident can be created.
    """

    repository = IncidentRepository(db, monitor_id=monitor.id)
    existing = await repository.get_open(for_update=True)
    if existing is not None:
        return OpenIncidentResult(
            incident_id=existing.id,
            kind=existing.kind,
            created=False,
            alert_enqueued=False,
        )

    alert_enqueued = should_enqueue_alert(
        alerts_enabled=monitor.alerts_enabled,
        last_alert_enqueued_at=monitor.last_alert_enqueued_at,
        now=now,
        cooldown_seconds=cooldown_seconds,
    )
    incident = await repository.insert(
        kind=kind.value,
        opened_at=now,
        alert_enqueued_at=now if alert_enqueued else None,
    )
    return OpenIncidentResult(
        incident_id=incident.id,
        kind=incident.kind,
        created=True,
        alert_enqueued=alert_enqueued,
    )


async def resolve_open_incident(
    db: AsyncSession,
    monitor: Monitor,
    *,
    resolution: IncidentResolution,
    now: datetime,
) -> ClosedIncidentResult | None:
    """Resolve the monitor's open incident, returning whether recovery mail is due."""

    repository = IncidentRepository(db, monitor_id=monitor.id)
    existing = await repository.get_open(for_update=True)
    if existing is None:
        return None
    updated = await repository.resolve(
        existing.id,
        values={"resolved_at": now, "resolution": resolution.value},
    )
    if updated is None:
        return None
    recovery_required = (
        resolution is IncidentResolution.recovered
        and monitor.alerts_enabled
        and existing.alert_enqueued_at is not None
    )
    return ClosedIncidentResult(
        incident_id=updated.id,
        kind=existing.kind,
        opened_at=existing.opened_at,
        recovery_required=recovery_required,
    )


async def list_incidents(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    monitor_id: uuid.UUID,
    cursor: str | None,
    limit: int,
) -> tuple[list[Incident], str | None]:
    monitor = await MonitorRepository(db, user_id=user_id).get(monitor_id)
    if monitor is None:
        raise AppError(
            status_code=404,
            code="monitor_not_found",
            message="Monitor not found.",
        )
    decoded_cursor = decode_time_int_cursor(cursor) if cursor is not None else None
    return await IncidentRepository(db, monitor_id=monitor.id).list_page(
        cursor=decoded_cursor,
        limit=limit,
    )
