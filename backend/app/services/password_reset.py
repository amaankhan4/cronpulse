import logging
import re
from datetime import datetime, timedelta
from typing import Final

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.config import Settings
from app.core.errors import AppError
from app.core.security import (
    generate_password_reset_token,
    hash_password,
    hash_password_reset_token,
)
from app.db.models import AuthSession, PasswordResetToken, User
from app.repositories.notifications import NotificationRepository
from app.services.notifications import enqueue_password_reset_email
from app.services.rate_limit import (
    consume_forgot_password_attempts,
    consume_password_reset_attempt,
)

logger = logging.getLogger("app.password_reset")

_RESET_TOKEN_PATTERN: Final = re.compile(r"^cp_pw_[A-Za-z0-9_-]{43}$")


def normalize_email(email: str) -> str:
    return email.strip().lower()


def invalid_reset_token_error() -> AppError:
    return AppError(
        status_code=400,
        code="invalid_reset_token",
        message="This password reset link is invalid or has expired.",
    )


async def _database_now(db: AsyncSession) -> datetime:
    now = await db.scalar(select(func.now()))
    if now is None:
        raise RuntimeError("Database did not return a timestamp")
    return now


async def request_password_reset(
    db: AsyncSession,
    settings: Settings,
    *,
    email: str,
    client_ip: str,
) -> None:
    """Create a reset token and queue its email when the account exists.

    The caller returns a generic response regardless of whether the account exists.
    """

    normalized_email = normalize_email(email)
    await consume_forgot_password_attempts(
        db,
        settings,
        email=normalized_email,
        client_ip=client_ip,
    )

    # Lock the user row to serialize reset requests per account. This keeps lock
    # ordering consistent with password confirmation (user first, then tokens) and
    # guarantees only the newest emailed link remains pending/usable.
    user = await db.scalar(select(User).where(User.email == normalized_email).with_for_update())
    if user is None:
        logger.info("password reset requested for unknown account")
        return

    now = await _database_now(db)
    token = generate_password_reset_token()
    token_hash = hash_password_reset_token(token)
    expires_at = now + timedelta(minutes=settings.password_reset_ttl_minutes)

    await db.execute(
        delete(PasswordResetToken).where(
            PasswordResetToken.user_id == user.id,
            PasswordResetToken.used_at.is_(None),
        )
    )
    await NotificationRepository(db).cancel_pending_password_resets(
        user_id=user.id,
        now=now,
    )
    db.add(
        PasswordResetToken(
            user_id=user.id,
            token_hash=token_hash,
            expires_at=expires_at,
        )
    )
    reset_url = f"{settings.app_base_url}/reset-password?token={token}"
    await enqueue_password_reset_email(
        db,
        app_name=settings.app_name,
        user_id=user.id,
        recipient_email=user.email,
        token_hash=token_hash,
        reset_url=reset_url,
        ttl_minutes=settings.password_reset_ttl_minutes,
        max_attempts=settings.notification_max_attempts,
    )
    await db.commit()
    logger.info("password reset email enqueued", extra={"user_id": str(user.id)})


async def confirm_password_reset(
    db: AsyncSession,
    settings: Settings,
    *,
    token: str,
    new_password: str,
    client_ip: str,
) -> None:
    """Consume a single-use reset token, update the password, and revoke sessions."""

    await consume_password_reset_attempt(db, settings, client_ip=client_ip)

    if not _RESET_TOKEN_PATTERN.fullmatch(token):
        raise invalid_reset_token_error()

    token_hash = hash_password_reset_token(token)
    owner_id = await db.scalar(
        select(PasswordResetToken.user_id).where(PasswordResetToken.token_hash == token_hash)
    )
    if owner_id is None:
        raise invalid_reset_token_error()

    # Lock order is user -> token(s), matching token issuance, to avoid deadlocks.
    user = await db.scalar(select(User).where(User.id == owner_id).with_for_update())
    if user is None:
        raise invalid_reset_token_error()

    now = await _database_now(db)
    reset_token = await db.scalar(
        select(PasswordResetToken)
        .where(
            PasswordResetToken.token_hash == token_hash,
            PasswordResetToken.used_at.is_(None),
            PasswordResetToken.expires_at > now,
        )
        .with_for_update()
    )
    if reset_token is None:
        raise invalid_reset_token_error()

    user.password_hash = await run_in_threadpool(hash_password, new_password)

    # Invalidate every reset link for the account as well as all existing sessions.
    await db.execute(
        update(PasswordResetToken)
        .where(
            PasswordResetToken.user_id == user.id,
            PasswordResetToken.used_at.is_(None),
        )
        .values(used_at=now)
    )
    await db.execute(
        update(AuthSession)
        .where(
            AuthSession.user_id == user.id,
            AuthSession.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    await NotificationRepository(db).cancel_pending_password_resets(
        user_id=user.id,
        now=now,
    )
    await db.commit()
    logger.info("password reset completed", extra={"user_id": str(user.id)})
