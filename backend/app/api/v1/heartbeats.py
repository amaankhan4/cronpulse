import uuid
from typing import Annotated, NoReturn

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    get_app_settings,
    get_client_ip,
    get_db,
    get_heartbeat_rate_limiter,
)
from app.core.config import Settings
from app.core.errors import AppError
from app.core.metrics import record_heartbeat_outcome
from app.schemas.heartbeat import (
    HeartbeatFailRequest,
    HeartbeatResponse,
    HeartbeatSignal,
    HeartbeatStartRequest,
    HeartbeatSuccessRequest,
)
from app.services.heartbeat_rate_limit import (
    HeartbeatRateLimiter,
    retry_after_header_value,
)
from app.services.heartbeats import record_heartbeat

router = APIRouter(prefix="/hb", tags=["heartbeats"])

DbSession = Annotated[AsyncSession, Depends(get_db)]
ClientIp = Annotated[str, Depends(get_client_ip)]
AppSettings = Annotated[Settings, Depends(get_app_settings)]
RateLimiter = Annotated[HeartbeatRateLimiter, Depends(get_heartbeat_rate_limiter)]


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def _rate_limited_error(retry_after: int) -> AppError:
    return AppError(
        status_code=429,
        code="rate_limited",
        message="Too many heartbeat requests. Try again later.",
        details={"retry_after_seconds": retry_after},
        headers={"Retry-After": str(retry_after)},
    )


def _raise_rate_limited(retry_after_seconds: float) -> NoReturn:
    raise _rate_limited_error(retry_after_header_value(retry_after_seconds))


async def _record_with_rate_limit(
    *,
    db: AsyncSession,
    settings: Settings,
    limiter: HeartbeatRateLimiter,
    token: str,
    signal: HeartbeatSignal,
    execution_id: uuid.UUID | None,
    duration_ms: int | None,
    message: str | None,
    client_ip: str,
) -> HeartbeatResponse:
    token_key, ip_key = limiter.keys_for_request(
        settings,
        token=token,
        client_ip=client_ip,
    )
    allowed, retry_after = limiter.check(token_key=token_key, ip_key=ip_key)
    if not allowed:
        record_heartbeat_outcome(signal=signal.value, result="rate_limited")
        _raise_rate_limited(retry_after)

    try:
        result = await record_heartbeat(
            db,
            token=token,
            signal=signal,
            execution_id=execution_id,
            duration_ms=duration_ms,
            message=message,
            client_ip=client_ip,
            cooldown_seconds=settings.alert_cooldown_seconds,
            notification_max_attempts=settings.notification_max_attempts,
        )
    except AppError as exc:
        result_label = "rate_limited" if exc.status_code == 429 else "error"
        record_heartbeat_outcome(signal=signal.value, result=result_label)
        raise
    except Exception:
        record_heartbeat_outcome(signal=signal.value, result="error")
        raise

    record_heartbeat_outcome(signal=signal.value, result=result.result.value)
    return result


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
    limiter: RateLimiter,
    payload: HeartbeatStartRequest | None = None,
) -> HeartbeatResponse:
    result = await _record_with_rate_limit(
        db=db,
        settings=settings,
        limiter=limiter,
        token=token,
        signal=HeartbeatSignal.start,
        execution_id=payload.execution_id if payload is not None else None,
        duration_ms=None,
        message=None,
        client_ip=client_ip,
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
    limiter: RateLimiter,
    payload: HeartbeatSuccessRequest | None = None,
) -> HeartbeatResponse:
    result = await _record_with_rate_limit(
        db=db,
        settings=settings,
        limiter=limiter,
        token=token,
        signal=HeartbeatSignal.success,
        execution_id=payload.execution_id if payload is not None else None,
        duration_ms=payload.duration_ms if payload is not None else None,
        message=None,
        client_ip=client_ip,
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
    limiter: RateLimiter,
    payload: HeartbeatFailRequest | None = None,
) -> HeartbeatResponse:
    result = await _record_with_rate_limit(
        db=db,
        settings=settings,
        limiter=limiter,
        token=token,
        signal=HeartbeatSignal.fail,
        execution_id=payload.execution_id if payload is not None else None,
        duration_ms=payload.duration_ms if payload is not None else None,
        message=payload.message if payload is not None else None,
        client_ip=client_ip,
    )
    _no_store(response)
    return result
