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
from app.db.models import Monitor, MonitorStatus
from app.schemas.monitor import (
    MonitorCreate,
    MonitorCreated,
    MonitorList,
    MonitorRead,
    MonitorUpdate,
)
from app.services import monitors as monitor_service

router = APIRouter(prefix="/monitors", tags=["monitors"])

DbSession = Annotated[AsyncSession, Depends(get_db)]
AppSettings = Annotated[Settings, Depends(get_app_settings)]
CurrentAuth = Annotated[AuthContext, Depends(get_auth_context)]
CsrfProtected = Annotated[None, Depends(require_csrf)]


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def _read_monitor(monitor: Monitor) -> MonitorRead:
    return MonitorRead.model_validate(monitor)


def _created_monitor(monitor: Monitor, heartbeat_url: str) -> MonitorCreated:
    return MonitorCreated(
        **_read_monitor(monitor).model_dump(),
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
    return _created_monitor(monitor, heartbeat_url)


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
    _no_store(response)
    return MonitorList(
        items=[_read_monitor(monitor) for monitor in monitors],
        next_cursor=next_cursor,
    )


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
    return _read_monitor(monitor)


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
    return _read_monitor(monitor)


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
    return _read_monitor(monitor)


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
    return _read_monitor(monitor)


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
    return _created_monitor(monitor, heartbeat_url)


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
