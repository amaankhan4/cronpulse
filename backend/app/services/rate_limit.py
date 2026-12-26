from datetime import timedelta
from typing import Final

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.core.security import rate_limit_key
from app.db.models import RateLimitEvent

_RETENTION: Final = timedelta(hours=24)


async def _enforce_count(
    db: AsyncSession,
    *,
    key_hash: bytes,
    limit: int,
    window_seconds: int,
) -> None:
    window_start = func.now() - timedelta(seconds=window_seconds)
    count = await db.scalar(
        select(func.count())
        .select_from(RateLimitEvent)
        .where(
            RateLimitEvent.key_hash == key_hash,
            RateLimitEvent.occurred_at >= window_start,
        )
    )
    if count is None or count <= limit:
        return

    row = (
        await db.execute(
            select(func.min(RateLimitEvent.occurred_at), func.now()).where(
                RateLimitEvent.key_hash == key_hash,
                RateLimitEvent.occurred_at >= window_start,
            )
        )
    ).one()
    oldest, database_now = row
    retry_after = max(
        1,
        int((oldest + timedelta(seconds=window_seconds) - database_now).total_seconds()),
    )
    raise AppError(
        status_code=429,
        code="rate_limited",
        message="Too many attempts. Try again later.",
        details={"retry_after_seconds": retry_after},
        headers={"Retry-After": str(retry_after)},
    )


async def _add_event(
    db: AsyncSession,
    settings: Settings,
    *,
    action: str,
    value: str,
) -> tuple[bytes, RateLimitEvent]:
    key_hash = rate_limit_key(settings.app_secret_key, action=action, value=value)
    event = RateLimitEvent(key_hash=key_hash, occurred_at=func.now())
    db.add(event)
    await db.execute(
        delete(RateLimitEvent).where(
            RateLimitEvent.key_hash == key_hash,
            RateLimitEvent.occurred_at < func.now() - _RETENTION,
        )
    )
    return key_hash, event


async def consume_login_attempts(
    db: AsyncSession,
    settings: Settings,
    *,
    email: str,
    client_ip: str,
) -> list[int]:
    email_key, email_event = await _add_event(db, settings, action="login_email", value=email)
    ip_key, ip_event = await _add_event(db, settings, action="login_ip", value=client_ip)

    # Commit before counting. A concurrent attempt then sees this event, which
    # closes the check-then-record race that would otherwise allow bursts past
    # the limit. Successful logins delete their own events afterward.
    await db.commit()
    event_ids = [email_event.id, ip_event.id]

    await _enforce_count(
        db,
        key_hash=email_key,
        limit=settings.login_email_rate_limit,
        window_seconds=settings.auth_rate_window_seconds,
    )
    await _enforce_count(
        db,
        key_hash=ip_key,
        limit=settings.login_ip_rate_limit,
        window_seconds=settings.auth_rate_window_seconds,
    )
    return event_ids


async def clear_login_attempts(db: AsyncSession, event_ids: list[int]) -> None:
    if not event_ids:
        return
    await db.execute(delete(RateLimitEvent).where(RateLimitEvent.id.in_(event_ids)))


async def consume_register_attempt(
    db: AsyncSession,
    settings: Settings,
    *,
    client_ip: str,
) -> None:
    key_hash, _event = await _add_event(db, settings, action="register_ip", value=client_ip)
    await db.commit()
    await _enforce_count(
        db,
        key_hash=key_hash,
        limit=settings.register_ip_rate_limit,
        window_seconds=settings.auth_rate_window_seconds,
    )


async def consume_forgot_password_attempts(
    db: AsyncSession,
    settings: Settings,
    *,
    email: str,
    client_ip: str,
) -> None:
    # Attempts are recorded for every submitted email, known or unknown, so the
    # throttle behavior cannot be used to enumerate accounts.
    email_key, _email_event = await _add_event(
        db, settings, action="forgot_password_email", value=email
    )
    ip_key, _ip_event = await _add_event(db, settings, action="forgot_password_ip", value=client_ip)
    await db.commit()
    await _enforce_count(
        db,
        key_hash=email_key,
        limit=settings.forgot_password_email_rate_limit,
        window_seconds=settings.auth_rate_window_seconds,
    )
    await _enforce_count(
        db,
        key_hash=ip_key,
        limit=settings.forgot_password_ip_rate_limit,
        window_seconds=settings.auth_rate_window_seconds,
    )


async def consume_password_reset_attempt(
    db: AsyncSession,
    settings: Settings,
    *,
    client_ip: str,
) -> None:
    key_hash, _event = await _add_event(db, settings, action="reset_password_ip", value=client_ip)
    await db.commit()
    await _enforce_count(
        db,
        key_hash=key_hash,
        limit=settings.reset_password_ip_rate_limit,
        window_seconds=settings.auth_rate_window_seconds,
    )
