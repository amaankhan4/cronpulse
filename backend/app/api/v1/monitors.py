import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    AuthContext,
    get_app_settings,
    get_auth_context,
    get_db,
    require_csrf,
)
from app.core.config import Settings
from app.db.models import ExecutionStatus, Monitor, MonitorStatus
from app.schemas.execution import ExecutionList, ExecutionRead
from app.schemas.incident import IncidentList, IncidentRead
from app.schemas.monitor import (
    MonitorCreate,
    MonitorCreated,
    MonitorList,
    MonitorRead,
    MonitorStats,
    MonitorUpdate,
)
from app.services import monitors as monitor_service
from app.services.executions import list_executions
from app.services.incidents import list_incidents
from app.services.stats import load_monitor_stats

router = APIRouter(prefix="/monitors", tags=["monitors"])

DbSession = Annotated[AsyncSession, Depends(get_db)]
AppSettings = Annotated[Settings, Depends(get_app_settings)]
CurrentAuth = Annotated[AuthContext, Depends(get_auth_context)]
CsrfProtected = Annotated[None, Depends(require_csrf)]


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


async def _read_monitors(db: AsyncSession, monitors: list[Monitor]) -> list[MonitorRead]:
    stats = await load_monitor_stats(db, [monitor.id for monitor in monitors])
    return [
        MonitorRead.model_validate(monitor).model_copy(
            update={"stats": stats.get(monitor.id, MonitorStats())}
        )
        for monitor in monitors
    ]


async def _read_monitor(db: AsyncSession, monitor: Monitor) -> MonitorRead:
    return (await _read_monitors(db, [monitor]))[0]


def _created_monitor(monitor: MonitorRead, heartbeat_url: str) -> MonitorCreated:
    return MonitorCreated(
        **monitor.model_dump(),
        heartbeat_url=heartbeat_url,
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=MonitorCreated,
    summary="Create a monitor and reveal its heartbeat URL once",
)
async def create_monitor(
    payload: MonitorCreate,
    response: Response,
    auth: CurrentAuth,
    _csrf: CsrfProtected,
    db: DbSession,
    settings: AppSettings,
) -> MonitorCreated:
    monitor, heartbeat_url = await monitor_service.create_monitor(
        db,
        settings,
        user_id=auth.user.id,
        payload=payload,
    )
    _no_store(response)
    return _created_monitor(await _read_monitor(db, monitor), heartbeat_url)


@router.get(
    "",
    response_model=MonitorList,
    summary="List the authenticated user's monitors",
)
async def list_monitors(
    response: Response,
    auth: CurrentAuth,
    db: DbSession,
    status_filter: Annotated[MonitorStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: str | None = None,
) -> MonitorList:
    monitors, next_cursor = await monitor_service.list_monitors(
        db,
        user_id=auth.user.id,
        status=status_filter,
        cursor=cursor,
        limit=limit,
    )
    items = await _read_monitors(db, monitors)
    _no_store(response)
    return MonitorList(items=items, next_cursor=next_cursor)


@router.get(
    "/{monitor_id}",
    response_model=MonitorRead,
    summary="Get one of the authenticated user's monitors",
)
async def get_monitor(
    monitor_id: uuid.UUID,
    response: Response,
    auth: CurrentAuth,
    db: DbSession,
) -> MonitorRead:
    monitor = await monitor_service.get_monitor(
        db,
        user_id=auth.user.id,
        monitor_id=monitor_id,
    )
    _no_store(response)
    return await _read_monitor(db, monitor)


@router.get(
    "/{monitor_id}/executions",
    response_model=ExecutionList,
    summary="List a monitor's execution history",
)
async def list_monitor_executions(
    monitor_id: uuid.UUID,
    response: Response,
    auth: CurrentAuth,
    db: DbSession,
    status_filter: Annotated[ExecutionStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: str | None = None,
) -> ExecutionList:
    executions, next_cursor = await list_executions(
        db,
        user_id=auth.user.id,
        monitor_id=monitor_id,
        status=status_filter,
        cursor=cursor,
        limit=limit,
    )
    _no_store(response)
    return ExecutionList(
        items=[ExecutionRead.model_validate(execution) for execution in executions],
        next_cursor=next_cursor,
    )


@router.get(
    "/{monitor_id}/incidents",
    response_model=IncidentList,
    summary="List a monitor's incident history",
)
async def list_monitor_incidents(
    monitor_id: uuid.UUID,
    response: Response,
    auth: CurrentAuth,
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: str | None = None,
) -> IncidentList:
    incidents, next_cursor = await list_incidents(
        db,
        user_id=auth.user.id,
        monitor_id=monitor_id,
        cursor=cursor,
        limit=limit,
    )
    _no_store(response)
    return IncidentList(
        items=[IncidentRead.model_validate(incident) for incident in incidents],
        next_cursor=next_cursor,
    )


@router.patch(
    "/{monitor_id}",
    response_model=MonitorRead,
    summary="Edit a monitor",
)
async def update_monitor(
    monitor_id: uuid.UUID,
    payload: MonitorUpdate,
    response: Response,
    auth: CurrentAuth,
    _csrf: CsrfProtected,
    db: DbSession,
) -> MonitorRead:
    monitor = await monitor_service.update_monitor(
        db,
        user_id=auth.user.id,
        monitor_id=monitor_id,
        payload=payload,
    )
    _no_store(response)
    return await _read_monitor(db, monitor)


@router.post(
    "/{monitor_id}/pause",
    response_model=MonitorRead,
    summary="Pause a monitor",
)
async def pause_monitor(
    monitor_id: uuid.UUID,
    response: Response,
    auth: CurrentAuth,
    _csrf: CsrfProtected,
    db: DbSession,
) -> MonitorRead:
    monitor = await monitor_service.pause_monitor(
        db,
        user_id=auth.user.id,
        monitor_id=monitor_id,
    )
    _no_store(response)
    return await _read_monitor(db, monitor)


@router.post(
    "/{monitor_id}/resume",
    response_model=MonitorRead,
    summary="Resume a paused monitor with a fresh deadline",
)
async def resume_monitor(
    monitor_id: uuid.UUID,
    response: Response,
    auth: CurrentAuth,
    _csrf: CsrfProtected,
    db: DbSession,
) -> MonitorRead:
    monitor = await monitor_service.resume_monitor(
        db,
        user_id=auth.user.id,
        monitor_id=monitor_id,
    )
    _no_store(response)
    return await _read_monitor(db, monitor)


@router.post(
    "/{monitor_id}/rotate-heartbeat",
    response_model=MonitorCreated,
    summary="Rotate a monitor's heartbeat secret and reveal the new URL once",
)
async def rotate_monitor_heartbeat(
    monitor_id: uuid.UUID,
    response: Response,
    auth: CurrentAuth,
    _csrf: CsrfProtected,
    db: DbSession,
    settings: AppSettings,
) -> MonitorCreated:
    monitor, heartbeat_url = await monitor_service.rotate_monitor_heartbeat(
        db,
        settings,
        user_id=auth.user.id,
        monitor_id=monitor_id,
    )
    _no_store(response)
    return _created_monitor(await _read_monitor(db, monitor), heartbeat_url)


@router.delete(
    "/{monitor_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a monitor and its history",
)
async def delete_monitor(
    monitor_id: uuid.UUID,
    auth: CurrentAuth,
    _csrf: CsrfProtected,
    db: DbSession,
) -> Response:
    await monitor_service.delete_monitor(
        db,
        user_id=auth.user.id,
        monitor_id=monitor_id,
    )
    return Response(
        status_code=status.HTTP_204_NO_CONTENT,
        headers={"Cache-Control": "no-store"},
    )
