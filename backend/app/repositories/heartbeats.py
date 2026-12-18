from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Monitor


async def lock_monitor_by_token_hash(session: AsyncSession, token_hash: bytes) -> Monitor | None:
    """Resolve and lock a monitor by its heartbeat token hash.

    Heartbeat secrets authenticate the monitor rather than a user; tenant scoping does
    not apply to this lookup. The row lock serializes signals for one monitor.
    """

    statement = select(Monitor).where(Monitor.heartbeat_token_hash == token_hash).with_for_update()
    return await session.scalar(statement)
