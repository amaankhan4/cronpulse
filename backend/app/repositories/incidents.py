import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import insert, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Incident
from app.services.cursor import TimeIntCursor, encode_time_int_cursor


class IncidentRepository:
    """Persistence for one monitor's incidents.

    Callers establish ownership or locked worker access to the monitor first; every
    statement is still constrained by that monitor ID.
    """

    def __init__(self, session: AsyncSession, *, monitor_id: uuid.UUID) -> None:
        self.session = session
        self.monitor_id = monitor_id

    async def get_open(self, *, for_update: bool = False) -> Incident | None:
        statement = select(Incident).where(
            Incident.monitor_id == self.monitor_id,
            Incident.resolved_at.is_(None),
        )
        if for_update:
            statement = statement.with_for_update()
        return await self.session.scalar(statement)

    async def insert(
        self,
        *,
        kind: str,
        opened_at: datetime,
        alert_enqueued_at: datetime | None,
    ) -> Incident:
        statement = (
            insert(Incident)
            .values(
                monitor_id=self.monitor_id,
                kind=kind,
                opened_at=opened_at,
                resolved_at=None,
                resolution=None,
                alert_enqueued_at=alert_enqueued_at,
            )
            .returning(Incident)
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(statement)).one()

    async def resolve(
        self,
        incident_id: int,
        *,
        values: dict[str, Any],
    ) -> Incident | None:
        statement = (
            update(Incident)
            .where(
                Incident.id == incident_id,
                Incident.monitor_id == self.monitor_id,
                Incident.resolved_at.is_(None),
            )
            .values(**values)
            .returning(Incident)
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(statement)).one_or_none()

    async def list_page(
        self,
        *,
        cursor: TimeIntCursor | None,
        limit: int,
    ) -> tuple[list[Incident], str | None]:
        statement = select(Incident).where(Incident.monitor_id == self.monitor_id)
        if cursor is not None:
            statement = statement.where(
                tuple_(Incident.opened_at, Incident.id) < tuple_(cursor.timestamp, cursor.id)
            )
        statement = statement.order_by(Incident.opened_at.desc(), Incident.id.desc()).limit(
            limit + 1
        )
        rows = list((await self.session.scalars(statement)).all())
        page = rows[:limit]
        has_more = len(rows) > limit
        next_cursor = (
            encode_time_int_cursor(timestamp=page[-1].opened_at, id=page[-1].id)
            if has_more and page
            else None
        )
        return page, next_cursor
