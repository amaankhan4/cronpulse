from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.db.models import Monitor, User
from app.schemas.settings import (
    MonitorAlertSetting,
    NotificationSettingsRead,
    NotificationSettingsUpdate,
)


def _monitor_not_found_error() -> AppError:
    return AppError(
        status_code=404,
        code="monitor_not_found",
        message="Monitor not found.",
    )


async def _read_settings(
    db: AsyncSession,
    settings: Settings,
    *,
    user: User,
) -> NotificationSettingsRead:
    rows = (
        await db.execute(
            select(Monitor.id, Monitor.name, Monitor.alerts_enabled)
            .where(Monitor.user_id == user.id)
            .order_by(Monitor.created_at.desc(), Monitor.id.desc())
        )
    ).all()
    return NotificationSettingsRead(
        account_email=user.email,
        alert_cooldown_seconds=settings.alert_cooldown_seconds,
        email_backend=settings.email_backend,
        smtp_configured=settings.smtp_configured,
        monitors=[
            MonitorAlertSetting(id=monitor_id, name=name, alerts_enabled=alerts_enabled)
            for monitor_id, name, alerts_enabled in rows
        ],
    )


async def get_notification_settings(
    db: AsyncSession,
    settings: Settings,
    *,
    user: User,
) -> NotificationSettingsRead:
    return await _read_settings(db, settings, user=user)


async def update_notification_settings(
    db: AsyncSession,
    settings: Settings,
    *,
    user: User,
    payload: NotificationSettingsUpdate,
) -> NotificationSettingsRead:
    toggles = payload.monitors or []
    toggled_ids = [toggle.id for toggle in toggles]

    if payload.alerts_enabled is not None:
        owned_rows = (
            await db.execute(
                select(Monitor.id, Monitor.alerts_enabled)
                .where(Monitor.user_id == user.id)
                .order_by(Monitor.id.asc())
                .with_for_update()
            )
        ).all()
        owned_enabled = {monitor_id: enabled for monitor_id, enabled in owned_rows}
    else:
        owned_rows = (
            await db.execute(
                select(Monitor.id, Monitor.alerts_enabled)
                .where(
                    Monitor.user_id == user.id,
                    Monitor.id.in_(toggled_ids),
                )
                .order_by(Monitor.id.asc())
                .with_for_update()
            )
        ).all()
        owned_enabled = {monitor_id: enabled for monitor_id, enabled in owned_rows}

    if any(monitor_id not in owned_enabled for monitor_id in toggled_ids):
        await db.rollback()
        raise _monitor_not_found_error()

    now = await db.scalar(select(func.now()))
    if now is None:
        raise RuntimeError("Database did not return a timestamp")

    if payload.alerts_enabled is not None:
        await db.execute(
            update(Monitor)
            .where(Monitor.user_id == user.id)
            .values(alerts_enabled=payload.alerts_enabled, updated_at=now)
        )
    for toggle in toggles:
        await db.execute(
            update(Monitor)
            .where(
                Monitor.id == toggle.id,
                Monitor.user_id == user.id,
            )
            .values(alerts_enabled=toggle.alerts_enabled, updated_at=now)
        )
    await db.commit()
    return await _read_settings(db, settings, user=user)
