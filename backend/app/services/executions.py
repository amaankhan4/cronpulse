import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db.models import Execution, ExecutionStatus
from app.repositories.executions import ExecutionRepository
from app.repositories.monitors import MonitorRepository
from app.services.cursor import decode_time_int_cursor


async def list_executions(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    monitor_id: uuid.UUID,
    status: ExecutionStatus | None,
    cursor: str | None,
    limit: int,
) -> tuple[list[Execution], str | None]:
    monitor = await MonitorRepository(db, user_id=user_id).get(monitor_id)
    if monitor is None:
        raise AppError(
            status_code=404,
            code="monitor_not_found",
            message="Monitor not found.",
        )
    decoded_cursor = decode_time_int_cursor(cursor) if cursor is not None else None
    return await ExecutionRepository(db, monitor_id=monitor.id).list_page(
        status=status,
        cursor=decoded_cursor,
        limit=limit,
    )
