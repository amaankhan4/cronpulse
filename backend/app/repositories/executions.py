import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import insert, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Execution, ExecutionStatus
from app.services.cursor import TimeIntCursor, encode_time_int_cursor


class ExecutionRepository:
    """Persistence for one monitor's executions.

    Callers establish ownership or authenticated access to the monitor first; every
    execution statement is still constrained by that monitor ID.
    """

    def __init__(self, session: AsyncSession, *, monitor_id: uuid.UUID) -> None:
        self.session = session
        self.monitor_id = monitor_id

    async def get_by_execution_id(
        self,
        execution_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> Execution | None:
        statement = select(Execution).where(
            Execution.monitor_id == self.monitor_id,
            Execution.execution_id == execution_id,
        )
        if for_update:
            statement = statement.with_for_update()
        return await self.session.scalar(statement)

    async def insert(
        self,
        *,
        execution_id: uuid.UUID,
        status: ExecutionStatus,
        started_at: datetime,
        completed_at: datetime | None,
        duration_ms: int | None,
        failure_message: str | None,
        last_heartbeat_at: datetime,
    ) -> Execution:
        statement = (
            insert(Execution)
            .values(
                monitor_id=self.monitor_id,
                execution_id=execution_id,
                status=status.value,
                started_at=started_at,
                completed_at=completed_at,
                duration_ms=duration_ms,
                failure_message=failure_message,
                last_heartbeat_at=last_heartbeat_at,
            )
            .returning(Execution)
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(statement)).one()

    async def list_running_for_update(self) -> list[Execution]:
        statement = (
            select(Execution)
            .where(
                Execution.monitor_id == self.monitor_id,
                Execution.status == ExecutionStatus.running.value,
            )
            .order_by(Execution.id.asc())
            .with_for_update()
        )
        return list((await self.session.scalars(statement)).all())

    async def update_fields(
        self,
        execution_id: uuid.UUID,
        values: dict[str, Any],
    ) -> Execution | None:
        statement = (
            update(Execution)
            .where(
                Execution.monitor_id == self.monitor_id,
                Execution.execution_id == execution_id,
            )
            .values(**values)
            .returning(Execution)
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(statement)).one_or_none()

    async def list_page(
        self,
        *,
        status: ExecutionStatus | None,
        cursor: TimeIntCursor | None,
        limit: int,
    ) -> tuple[list[Execution], str | None]:
        statement = select(Execution).where(Execution.monitor_id == self.monitor_id)
        if status is not None:
            statement = statement.where(Execution.status == status.value)
        if cursor is not None:
            statement = statement.where(
                tuple_(Execution.started_at, Execution.id) < tuple_(cursor.timestamp, cursor.id)
            )
        statement = statement.order_by(Execution.started_at.desc(), Execution.id.desc()).limit(
            limit + 1
        )
        rows = list((await self.session.scalars(statement)).all())
        page = rows[:limit]
        has_more = len(rows) > limit
        next_cursor = (
            encode_time_int_cursor(timestamp=page[-1].started_at, id=page[-1].id)
            if has_more and page
            else None
        )
        return page, next_cursor
