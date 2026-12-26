import logging
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.core.security import generate_heartbeat_token, hash_heartbeat_token
from app.db.models import IncidentResolution, Monitor, MonitorStatus, User
from app.repositories.monitors import MonitorRepository
from app.schemas.monitor import MonitorCreate, MonitorUpdate
from app.services.cursor import decode_time_id_cursor
from app.services.incidents import resolve_open_incident
from app.services.notifications import cancel_pending_notifications

logger = logging.getLogger("app.monitors")

_ACTIVE_DEADLINE_STATUSES = frozenset({MonitorStatus.pending.value, MonitorStatus.healthy.value})


def _monitor_not_found_error() -> AppError:
    return AppError(
        status_code=404,
        code="monitor_not_found",
        message="Monitor not found.",
    )


def build_heartbeat_url(settings: Settings, token: str) -> str:
    return f"{settings.app_base_url}/api/v1/hb/{token}"


async def create_monitor(
    db: AsyncSession,
    settings: Settings,
    *,
    user_id: uuid.UUID,
    payload: MonitorCreate,
) -> tuple[Monitor, str]:
    # Serialize monitor creation per user with a row lock so concurrent requests
    # cannot race past the per-user cap.
    owner_id = await db.scalar(select(User.id).where(User.id == user_id).with_for_update())
    if owner_id is None:
        raise AppError(
            status_code=401,
            code="unauthenticated",
            message="Authentication required.",
        )
    monitor_count = await db.scalar(
        select(func.count()).select_from(Monitor).where(Monitor.user_id == user_id)
    )
    if monitor_count is not None and monitor_count >= settings.max_monitors_per_user:
        raise AppError(
            status_code=409,
            code="monitor_limit_reached",
            message="Monitor limit reached. Delete an existing monitor before creating another.",
            details={"limit": settings.max_monitors_per_user},
        )

    token = generate_heartbeat_token()
    repository = MonitorRepository(db, user_id=user_id)
    monitor = await repository.insert(
        monitor_id=uuid.uuid4(),
        name=payload.name,
        description=payload.description,
        interval_seconds=payload.interval_seconds,
        grace_seconds=payload.grace_seconds,
        alerts_enabled=payload.alerts_enabled,
        allowed_source_cidrs=payload.allowed_source_cidrs,
        heartbeat_token_hash=hash_heartbeat_token(token),
    )
    await db.commit()
    logger.info(
        "monitor created",
        extra={"monitor_id": str(monitor.id), "user_id": str(user_id)},
    )
    return monitor, build_heartbeat_url(settings, token)


async def list_monitors(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    status: MonitorStatus | None,
    cursor: str | None,
    limit: int,
) -> tuple[list[Monitor], str | None]:
    decoded_cursor = decode_time_id_cursor(cursor) if cursor is not None else None
    repository = MonitorRepository(db, user_id=user_id)
    return await repository.list_page(status=status, cursor=decoded_cursor, limit=limit)


async def get_monitor(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    monitor_id: uuid.UUID,
) -> Monitor:
    repository = MonitorRepository(db, user_id=user_id)
    monitor = await repository.get(monitor_id)
    if monitor is None:
        raise _monitor_not_found_error()
    return monitor


async def update_monitor(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    monitor_id: uuid.UUID,
    payload: MonitorUpdate,
) -> Monitor:
    repository = MonitorRepository(db, user_id=user_id)
    monitor = await repository.get(monitor_id, for_update=True)
    if monitor is None:
        raise _monitor_not_found_error()

    changes: dict[str, Any] = payload.model_dump(exclude_unset=True)
    new_interval = changes.get("interval_seconds", monitor.interval_seconds)
    new_grace = changes.get("grace_seconds", monitor.grace_seconds)
    schedule_changed = (
        "interval_seconds" in changes and changes["interval_seconds"] != monitor.interval_seconds
    ) or ("grace_seconds" in changes and changes["grace_seconds"] != monitor.grace_seconds)

    values: dict[str, Any] = dict(changes)
    if schedule_changed and monitor.status in _ACTIVE_DEADLINE_STATUSES:
        # Avoid a surprise instant-late transition when a schedule is edited.
        values["next_due_at"] = func.now() + timedelta(seconds=new_interval + new_grace)
    values["updated_at"] = func.now()

    updated = await repository.update_fields(monitor_id, values)
    if updated is None:
        raise _monitor_not_found_error()
    await db.commit()
    logger.info(
        "monitor updated",
        extra={"monitor_id": str(monitor_id), "user_id": str(user_id)},
    )
    return updated


async def pause_monitor(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    monitor_id: uuid.UUID,
) -> Monitor:
    repository = MonitorRepository(db, user_id=user_id)
    monitor = await repository.get(monitor_id, for_update=True)
    if monitor is None:
        raise _monitor_not_found_error()
    if monitor.status == MonitorStatus.paused.value:
        raise AppError(
            status_code=409,
            code="monitor_already_paused",
            message="Monitor is already paused.",
        )

    now = await db.scalar(select(func.now()))
    if now is None:
        raise RuntimeError("Database did not return a timestamp")
    await resolve_open_incident(
        db,
        monitor,
        resolution=IncidentResolution.paused,
        now=now,
    )
    await cancel_pending_notifications(db, monitor, now=now)
    updated = await repository.update_fields(
        monitor_id,
        {
            "status": MonitorStatus.paused.value,
            "paused_at": now,
            "next_due_at": None,
            "status_changed_at": now,
            "updated_at": now,
        },
    )
    if updated is None:
        raise _monitor_not_found_error()
    await db.commit()
    logger.info(
        "monitor paused",
        extra={"monitor_id": str(monitor_id), "user_id": str(user_id)},
    )
    return updated


async def resume_monitor(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    monitor_id: uuid.UUID,
) -> Monitor:
    repository = MonitorRepository(db, user_id=user_id)
    monitor = await repository.get(monitor_id, for_update=True)
    if monitor is None:
        raise _monitor_not_found_error()
    if monitor.status != MonitorStatus.paused.value:
        raise AppError(
            status_code=409,
            code="monitor_not_paused",
            message="Monitor is not paused.",
        )

    now = func.now()
    next_due_at = now + timedelta(seconds=monitor.interval_seconds + monitor.grace_seconds)
    updated = await repository.update_fields(
        monitor_id,
        {
            "status": MonitorStatus.pending.value,
            "paused_at": None,
            "next_due_at": next_due_at,
            "status_changed_at": now,
            "updated_at": now,
        },
    )
    if updated is None:
        raise _monitor_not_found_error()
    await db.commit()
    logger.info(
        "monitor resumed",
        extra={"monitor_id": str(monitor_id), "user_id": str(user_id)},
    )
    return updated


async def rotate_monitor_heartbeat(
    db: AsyncSession,
    settings: Settings,
    *,
    user_id: uuid.UUID,
    monitor_id: uuid.UUID,
) -> tuple[Monitor, str]:
    repository = MonitorRepository(db, user_id=user_id)
    monitor = await repository.get(monitor_id, for_update=True)
    if monitor is None:
        raise _monitor_not_found_error()

    token = generate_heartbeat_token()
    updated = await repository.update_fields(
        monitor_id,
        {
            "heartbeat_token_hash": hash_heartbeat_token(token),
            "updated_at": func.now(),
        },
    )
    if updated is None:
        raise _monitor_not_found_error()
    await db.commit()
    logger.info(
        "monitor heartbeat rotated",
        extra={"monitor_id": str(monitor_id), "user_id": str(user_id)},
    )
    return updated, build_heartbeat_url(settings, token)


async def delete_monitor(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    monitor_id: uuid.UUID,
) -> None:
    repository = MonitorRepository(db, user_id=user_id)
    deleted = await repository.delete(monitor_id)
    if not deleted:
        raise _monitor_not_found_error()
    await db.commit()
    logger.info(
        "monitor deleted",
        extra={"monitor_id": str(monitor_id), "user_id": str(user_id)},
    )
