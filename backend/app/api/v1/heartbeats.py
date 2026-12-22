from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_app_settings, get_client_ip, get_db
from app.core.config import Settings
from app.schemas.heartbeat import (
    HeartbeatFailRequest,
    HeartbeatResponse,
    HeartbeatSignal,
    HeartbeatStartRequest,
    HeartbeatSuccessRequest,
)
from app.services.heartbeats import record_heartbeat

router = APIRouter(prefix="/hb", tags=["heartbeats"])

DbSession = Annotated[AsyncSession, Depends(get_db)]
ClientIp = Annotated[str, Depends(get_client_ip)]
AppSettings = Annotated[Settings, Depends(get_app_settings)]


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


@router.post(
    "/{token}/start",
    response_model=HeartbeatResponse,
    summary="Record the start of a monitored run",
)
async def heartbeat_start(
    token: str,
    response: Response,
    db: DbSession,
    client_ip: ClientIp,
    settings: AppSettings,
    payload: HeartbeatStartRequest | None = None,
) -> HeartbeatResponse:
    result = await record_heartbeat(
        db,
        token=token,
        signal=HeartbeatSignal.start,
        execution_id=payload.execution_id if payload is not None else None,
        duration_ms=None,
        message=None,
        client_ip=client_ip,
        cooldown_seconds=settings.alert_cooldown_seconds,
        notification_max_attempts=settings.notification_max_attempts,
    )
    _no_store(response)
    return result


@router.post(
    "/{token}/success",
    response_model=HeartbeatResponse,
    summary="Record the successful completion of a monitored run",
)
async def heartbeat_success(
    token: str,
    response: Response,
    db: DbSession,
    client_ip: ClientIp,
    settings: AppSettings,
    payload: HeartbeatSuccessRequest | None = None,
) -> HeartbeatResponse:
    result = await record_heartbeat(
        db,
        token=token,
        signal=HeartbeatSignal.success,
        execution_id=payload.execution_id if payload is not None else None,
        duration_ms=payload.duration_ms if payload is not None else None,
        message=None,
        client_ip=client_ip,
        cooldown_seconds=settings.alert_cooldown_seconds,
        notification_max_attempts=settings.notification_max_attempts,
    )
    _no_store(response)
    return result


@router.post(
    "/{token}/fail",
    response_model=HeartbeatResponse,
    summary="Record an explicit failure of a monitored run",
)
async def heartbeat_fail(
    token: str,
    response: Response,
    db: DbSession,
    client_ip: ClientIp,
    settings: AppSettings,
    payload: HeartbeatFailRequest | None = None,
) -> HeartbeatResponse:
    result = await record_heartbeat(
        db,
        token=token,
        signal=HeartbeatSignal.fail,
        execution_id=payload.execution_id if payload is not None else None,
        duration_ms=payload.duration_ms if payload is not None else None,
        message=payload.message if payload is not None else None,
        client_ip=client_ip,
        cooldown_seconds=settings.alert_cooldown_seconds,
        notification_max_attempts=settings.notification_max_attempts,
    )
    _no_store(response)
    return result
