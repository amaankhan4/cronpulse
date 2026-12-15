import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.config import Settings
from app.core.errors import AppError
from app.core.security import (
    generate_session_token,
    hash_password,
    hash_session_token,
    password_needs_rehash,
    verify_dummy_password,
    verify_password,
)
from app.db.models import AuthSession, User
from app.services.rate_limit import (
    clear_login_attempts,
    consume_login_attempts,
    consume_register_attempt,
)

logger = logging.getLogger("app.auth")


def normalize_email(email: str) -> str:
    return email.strip().lower()


async def _create_session(
    db: AsyncSession,
    settings: Settings,
    *,
    user_id: uuid.UUID,
) -> tuple[AuthSession, str]:
    token = generate_session_token()
    auth_session = AuthSession(
        user_id=user_id,
        token_hash=hash_session_token(token),
        expires_at=datetime.now(UTC) + timedelta(days=settings.session_ttl_days),
    )
    db.add(auth_session)
    await db.flush()
    return auth_session, token


async def register_user(
    db: AsyncSession,
    settings: Settings,
    *,
    email: str,
    password: str,
    client_ip: str,
) -> tuple[User, AuthSession, str]:
    normalized_email = normalize_email(email)

    # The attempt is committed before processing, so successful and failed
    # registrations both count toward the IP cap, including concurrent attempts.
    await consume_register_attempt(db, settings, client_ip=client_ip)

    existing = await db.scalar(select(User.id).where(User.email == normalized_email))
    if existing is not None:
        raise AppError(
            status_code=409,
            code="email_taken",
            message="An account with this email already exists.",
        )

    password_hash = await run_in_threadpool(hash_password, password)
    user = User(email=normalized_email, password_hash=password_hash)
    db.add(user)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise AppError(
            status_code=409,
            code="email_taken",
            message="An account with this email already exists.",
        ) from None

    auth_session, session_token = await _create_session(db, settings, user_id=user.id)
    await db.commit()
    await db.refresh(user)
    logger.info("user registered", extra={"user_id": str(user.id)})
    return user, auth_session, session_token


async def login_user(
    db: AsyncSession,
    settings: Settings,
    *,
    email: str,
    password: str,
    client_ip: str,
) -> tuple[User, AuthSession, str]:
    normalized_email = normalize_email(email)
    attempt_event_ids = await consume_login_attempts(
        db, settings, email=normalized_email, client_ip=client_ip
    )

    user = await db.scalar(select(User).where(User.email == normalized_email))
    if user is None:
        await run_in_threadpool(verify_dummy_password, password)
        raise _invalid_credentials_error()

    if not await run_in_threadpool(verify_password, user.password_hash, password):
        raise _invalid_credentials_error()

    if password_needs_rehash(user.password_hash):
        user.password_hash = await run_in_threadpool(hash_password, password)

    await clear_login_attempts(db, attempt_event_ids)
    auth_session, session_token = await _create_session(db, settings, user_id=user.id)
    await db.commit()
    await db.refresh(user)
    return user, auth_session, session_token


async def revoke_session(db: AsyncSession, auth_session: AuthSession) -> None:
    await db.execute(
        update(AuthSession).where(AuthSession.id == auth_session.id).values(revoked_at=func.now())
    )
    await db.commit()


def _invalid_credentials_error() -> AppError:
    return AppError(
        status_code=401,
        code="invalid_credentials",
        message="Invalid email or password.",
    )
