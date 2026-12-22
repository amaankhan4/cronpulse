import logging
import re
import uuid
from datetime import timedelta
from ipaddress import ip_address, ip_network
from typing import Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.security import hash_heartbeat_token
from app.db.models import (
    ExecutionStatus,
    IncidentKind,
    IncidentResolution,
    MonitorStatus,
)
from app.repositories.executions import ExecutionRepository
from app.repositories.heartbeats import lock_monitor_by_token_hash
from app.repositories.monitors import MonitorRepository
from app.schemas.heartbeat import (
    HeartbeatResponse,
    HeartbeatResult,
    HeartbeatSignal,
)
from app.services.incidents import ensure_open_incident, resolve_open_incident
from app.services.notifications import (
    enqueue_incident_alert,
    enqueue_recovery_notification,
)
from app.services.time import elapsed_ms

logger = logging.getLogger("app.heartbeats")

_HEARTBEAT_TOKEN_PATTERN: Final = re.compile(r"^cp_hb_[A-Za-z0-9_-]{43}$")


def _invalid_token_error() -> AppError:
    return AppError(
        status_code=401,
        code="invalid_heartbeat_token",
        message="Invalid heartbeat token.",
    )


def _execution_closed_error() -> AppError:
    return AppError(
        status_code=409,
        code="execution_closed",
        message="Execution is already closed.",
    )


def _source_forbidden_error() -> AppError:
    return AppError(
        status_code=403,
        code="forbidden",
        message="Request is not allowed.",
    )


def source_is_allowed(allowed_cidrs: list[str], client_ip: str) -> bool:
    """Return whether ``client_ip`` matches an allowlist; an empty list allows all."""

    if not allowed_cidrs:
        return True
    try:
        address = ip_address(client_ip)
    except ValueError:
        return False
    for value in allowed_cidrs:
        try:
            network = ip_network(value, strict=False)
        except ValueError:
            continue
        if address.version == network.version and address in network:
            return True
    return False


def _signal_for_log(signal: HeartbeatSignal) -> str:
    return signal.value


async def record_heartbeat(
    db: AsyncSession,
    *,
    token: str,
    signal: HeartbeatSignal,
    execution_id: uuid.UUID | None,
    duration_ms: int | None,
    message: str | None,
    client_ip: str,
    cooldown_seconds: int = 300,
    notification_max_attempts: int = 5,
) -> HeartbeatResponse:
    if not _HEARTBEAT_TOKEN_PATTERN.fullmatch(token):
        raise _invalid_token_error()

    monitor = await lock_monitor_by_token_hash(db, hash_heartbeat_token(token))
    if monitor is None:
        raise _invalid_token_error()
    if not source_is_allowed(monitor.allowed_source_cidrs, client_ip):
        await db.rollback()
        raise _source_forbidden_error()

    now = await db.scalar(select(func.now()))
    if now is None:
        raise RuntimeError("Database did not return a timestamp")
    effective_execution_id = execution_id or uuid.uuid4()
    executions = ExecutionRepository(db, monitor_id=monitor.id)
    monitor_repository = MonitorRepository(db, user_id=monitor.user_id)
    existing = await executions.get_by_execution_id(effective_execution_id, for_update=True)

    if signal is HeartbeatSignal.start:
        if existing is not None:
            if existing.status != ExecutionStatus.running.value:
                await db.rollback()
                raise _execution_closed_error()
            existing_execution_id = existing.execution_id
            current_status = MonitorStatus(monitor.status)
            await db.rollback()
            return HeartbeatResponse(
                execution_id=existing_execution_id,
                signal=signal,
                result=HeartbeatResult.duplicate,
                monitor_status=current_status,
            )
        await executions.insert(
            execution_id=effective_execution_id,
            status=ExecutionStatus.running,
            started_at=now,
            completed_at=None,
            duration_ms=None,
            failure_message=None,
            last_heartbeat_at=now,
        )
        await monitor_repository.update_fields(
            monitor.id,
            {
                "last_heartbeat_at": now,
                "updated_at": now,
            },
        )
        await db.commit()
        logger.info(
            "heartbeat accepted",
            extra={
                "monitor_id": str(monitor.id),
                "signal": _signal_for_log(signal),
                "result": HeartbeatResult.accepted.value,
            },
        )
        return HeartbeatResponse(
            execution_id=effective_execution_id,
            signal=signal,
            result=HeartbeatResult.accepted,
            monitor_status=MonitorStatus(monitor.status),
        )

    terminal_status = (
        ExecutionStatus.succeeded if signal is HeartbeatSignal.success else ExecutionStatus.failed
    )
    if existing is not None:
        if existing.status == terminal_status.value:
            existing_execution_id = existing.execution_id
            current_status = MonitorStatus(monitor.status)
            await db.rollback()
            return HeartbeatResponse(
                execution_id=existing_execution_id,
                signal=signal,
                result=HeartbeatResult.duplicate,
                monitor_status=current_status,
            )
        if existing.status != ExecutionStatus.running.value:
            await db.rollback()
            raise _execution_closed_error()
        completed_duration = (
            duration_ms if duration_ms is not None else elapsed_ms(existing.started_at, now)
        )
        await executions.update_fields(
            effective_execution_id,
            {
                "status": terminal_status.value,
                "completed_at": now,
                "duration_ms": completed_duration,
                "failure_message": message if signal is HeartbeatSignal.fail else None,
                "last_heartbeat_at": now,
            },
        )
    else:
        if duration_ms is not None:
            started_at = now - timedelta(milliseconds=duration_ms)
            stored_duration = duration_ms
        else:
            started_at = now
            stored_duration = None
        await executions.insert(
            execution_id=effective_execution_id,
            status=terminal_status,
            started_at=started_at,
            completed_at=now,
            duration_ms=stored_duration,
            failure_message=message if signal is HeartbeatSignal.fail else None,
            last_heartbeat_at=now,
        )

    monitor_values: dict[str, object] = {
        "last_heartbeat_at": now,
        "updated_at": now,
    }
    if monitor.status == MonitorStatus.paused.value:
        # Heartbeats while paused are recorded in history but never affect health,
        # deadlines, incidents, or notifications.
        await monitor_repository.update_fields(monitor.id, monitor_values)
    elif signal is HeartbeatSignal.success:
        closed_incident = await resolve_open_incident(
            db,
            monitor,
            resolution=IncidentResolution.recovered,
            now=now,
        )
        if monitor.status != MonitorStatus.healthy.value:
            monitor_values["status"] = MonitorStatus.healthy.value
            monitor_values["status_changed_at"] = now
        monitor_values["next_due_at"] = now + timedelta(
            seconds=monitor.interval_seconds + monitor.grace_seconds
        )
        if closed_incident is not None and closed_incident.recovery_required:
            await enqueue_recovery_notification(
                db,
                monitor,
                incident_id=closed_incident.incident_id,
                incident_kind=closed_incident.kind,
                opened_at=closed_incident.opened_at,
                resolved_at=now,
                max_attempts=notification_max_attempts,
            )
        await monitor_repository.update_fields(monitor.id, monitor_values)
        if closed_incident is not None:
            logger.info(
                "incident recovered",
                extra={
                    "monitor_id": str(monitor.id),
                    "kind": closed_incident.kind,
                    "recovery_required": closed_incident.recovery_required,
                },
            )
    else:
        opened_incident = await ensure_open_incident(
            db,
            monitor,
            kind=IncidentKind.failure,
            now=now,
            cooldown_seconds=cooldown_seconds,
        )
        if opened_incident.alert_enqueued:
            enqueued = await enqueue_incident_alert(
                db,
                monitor,
                incident_id=opened_incident.incident_id,
                kind=IncidentKind.failure,
                opened_at=now,
                failure_message=message,
                max_attempts=notification_max_attempts,
            )
            if enqueued:
                monitor_values["last_alert_enqueued_at"] = now
        if monitor.status != MonitorStatus.failed.value:
            monitor_values["status"] = MonitorStatus.failed.value
            monitor_values["status_changed_at"] = now
        monitor_values["next_due_at"] = now + timedelta(
            seconds=monitor.interval_seconds + monitor.grace_seconds
        )
        await monitor_repository.update_fields(monitor.id, monitor_values)
        if opened_incident.created:
            logger.info(
                "incident opened",
                extra={
                    "monitor_id": str(monitor.id),
                    "kind": opened_incident.kind,
                    "alert_enqueued": opened_incident.alert_enqueued,
                },
            )

    await db.commit()
    logger.info(
        "heartbeat accepted",
        extra={
            "monitor_id": str(monitor.id),
            "signal": _signal_for_log(signal),
            "result": HeartbeatResult.accepted.value,
        },
    )
    return HeartbeatResponse(
        execution_id=effective_execution_id,
        signal=signal,
        result=HeartbeatResult.accepted,
        monitor_status=MonitorStatus(
            monitor.status
            if monitor.status == MonitorStatus.paused.value
            else (
                MonitorStatus.healthy.value
                if signal is HeartbeatSignal.success
                else MonitorStatus.failed.value
            )
        ),
    )
