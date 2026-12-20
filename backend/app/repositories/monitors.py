import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, func, insert, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Monitor, MonitorStatus
from app.services.cursor import TimeIdCursor, encode_time_id_cursor


class MonitorRepository:
    """Tenant-scoped persistence for monitors.

    Every statement includes ``user_id`` from the authenticated session. A monitor ID
    belonging to another user is indistinguishable from a missing ID at this layer.
    """

    def __init__(self, session: AsyncSession, *, user_id: uuid.UUID) -> None:
        self.session = session
        self.user_id = user_id

    async def get(self, monitor_id: uuid.UUID, *, for_update: bool = False) -> Monitor | None:
        statement = select(Monitor).where(
            Monitor.id == monitor_id,
            Monitor.user_id == self.user_id,
        )
        if for_update:
            statement = statement.with_for_update()
        return await self.session.scalar(statement)

    async def list_page(
        self,
        *,
        status: MonitorStatus | None,
        cursor: TimeIdCursor | None,
        limit: int,
    ) -> tuple[list[Monitor], str | None]:
        statement = select(Monitor).where(Monitor.user_id == self.user_id)
        if status is not None:
            statement = statement.where(Monitor.status == status.value)
        if cursor is not None:
            statement = statement.where(
                tuple_(Monitor.created_at, Monitor.id) < tuple_(cursor.created_at, cursor.id)
            )
        statement = statement.order_by(Monitor.created_at.desc(), Monitor.id.desc()).limit(
            limit + 1
        )
        rows = list((await self.session.scalars(statement)).all())
        page = rows[:limit]
        has_more = len(rows) > limit
        next_cursor = (
            encode_time_id_cursor(created_at=page[-1].created_at, id=page[-1].id)
            if has_more and page
            else None
        )
        return page, next_cursor

    async def insert(
        self,
        *,
        monitor_id: uuid.UUID,
        name: str,
        description: str | None,
        interval_seconds: int,
        grace_seconds: int,
        alerts_enabled: bool,
        allowed_source_cidrs: list[str],
        heartbeat_token_hash: bytes,
    ) -> Monitor:
        statement = (
            insert(Monitor)
            .values(
                id=monitor_id,
                user_id=self.user_id,
                name=name,
                description=description,
                interval_seconds=interval_seconds,
                grace_seconds=grace_seconds,
                status=MonitorStatus.pending.value,
                paused_at=None,
                next_due_at=func.now() + timedelta(seconds=interval_seconds + grace_seconds),
                last_heartbeat_at=None,
                status_changed_at=func.now(),
                alerts_enabled=alerts_enabled,
                allowed_source_cidrs=allowed_source_cidrs,
                heartbeat_token_hash=heartbeat_token_hash,
                last_alert_enqueued_at=None,
            )
            .returning(Monitor)
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(statement)).one()

    async def update_fields(
        self,
        monitor_id: uuid.UUID,
        values: dict[str, Any],
    ) -> Monitor | None:
        statement = (
            update(Monitor)
            .where(Monitor.id == monitor_id, Monitor.user_id == self.user_id)
            .values(**values)
            .returning(Monitor)
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(statement)).one_or_none()

    async def lock_by_id(self, monitor_id: uuid.UUID) -> Monitor | None:
        """Lock a monitor for worker processing without tenant scoping."""

        statement = select(Monitor).where(Monitor.id == monitor_id).with_for_update()
        return await self.session.scalar(statement)

    async def delete(self, monitor_id: uuid.UUID) -> bool:
        statement = (
            delete(Monitor)
            .where(Monitor.id == monitor_id, Monitor.user_id == self.user_id)
            .returning(Monitor.id)
        )
        return await self.session.scalar(statement) is not None
