"""Batched retention cleanup for executions, sessions, and rate-limit state."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.metrics import record_retention_deleted
from app.db.models import AuthSession, Execution, PasswordResetToken, RateLimitEvent

RETENTION_BATCH_SIZE = 5_000
RETENTION_MAX_BATCHES_PER_RUN = 20
RATE_LIMIT_EVENT_RETENTION = timedelta(hours=24)
USED_RESET_TOKEN_GRACE = timedelta(hours=24)


@dataclass(frozen=True, slots=True)
class RetentionResult:
    executions_deleted: int = 0
    sessions_deleted: int = 0
    rate_limit_events_deleted: int = 0
    password_reset_tokens_deleted: int = 0

    @property
    def total_deleted(self) -> int:
        return (
            self.executions_deleted
            + self.sessions_deleted
            + self.rate_limit_events_deleted
            + self.password_reset_tokens_deleted
        )


async def _delete_batch(
    session_factory: async_sessionmaker[AsyncSession],
    model: type[Execution] | type[AuthSession] | type[RateLimitEvent] | type[PasswordResetToken],
    *,
    id_column: object,
    condition: object,
    batch_size: int,
) -> int:
    async with session_factory() as session:
        expired_ids = (
            select(id_column)
            .where(condition)
            .order_by(id_column.asc())  # type: ignore[union-attr]
            .limit(batch_size)
        )
        rows = await session.scalars(
            delete(model).where(id_column.in_(expired_ids)).returning(id_column)  # type: ignore[union-attr]
        )
        deleted = len(list(rows.all()))
        await session.commit()
        return deleted


async def _delete_in_batches(
    session_factory: async_sessionmaker[AsyncSession],
    model: type[Execution] | type[AuthSession] | type[RateLimitEvent] | type[PasswordResetToken],
    *,
    id_column: object,
    condition: object,
    batch_size: int,
    max_batches: int,
) -> int:
    total = 0
    for _ in range(max_batches):
        deleted = await _delete_batch(
            session_factory,
            model,
            id_column=id_column,
            condition=condition,
            batch_size=batch_size,
        )
        total += deleted
        if deleted < batch_size:
            break
    return total


async def run_retention(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    *,
    now: datetime | None = None,
    batch_size: int = RETENTION_BATCH_SIZE,
    max_batches: int = RETENTION_MAX_BATCHES_PER_RUN,
) -> RetentionResult:
    """Delete aged rows in bounded batches, committing each batch separately."""

    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    if max_batches < 1:
        raise ValueError("max_batches must be at least 1")

    if now is None:
        async with session_factory() as session:
            current = await session.scalar(select(func.now()))
        if current is None:
            raise RuntimeError("Database did not return a timestamp")
    else:
        current = now

    execution_cutoff = current - timedelta(days=settings.execution_retention_days)
    rate_limit_cutoff = current - RATE_LIMIT_EVENT_RETENTION
    reset_token_cutoff = current - USED_RESET_TOKEN_GRACE

    executions_deleted = await _delete_in_batches(
        session_factory,
        Execution,
        id_column=Execution.id,
        condition=Execution.started_at < execution_cutoff,
        batch_size=batch_size,
        max_batches=max_batches,
    )
    sessions_deleted = await _delete_in_batches(
        session_factory,
        AuthSession,
        id_column=AuthSession.id,
        condition=AuthSession.expires_at < current,
        batch_size=batch_size,
        max_batches=max_batches,
    )
    rate_limit_events_deleted = await _delete_in_batches(
        session_factory,
        RateLimitEvent,
        id_column=RateLimitEvent.id,
        condition=RateLimitEvent.occurred_at < rate_limit_cutoff,
        batch_size=batch_size,
        max_batches=max_batches,
    )
    password_reset_tokens_deleted = await _delete_in_batches(
        session_factory,
        PasswordResetToken,
        id_column=PasswordResetToken.id,
        condition=or_(
            PasswordResetToken.expires_at < current,
            PasswordResetToken.used_at < reset_token_cutoff,
        ),
        batch_size=batch_size,
        max_batches=max_batches,
    )

    record_retention_deleted(resource="executions", count=executions_deleted)
    record_retention_deleted(resource="sessions", count=sessions_deleted)
    record_retention_deleted(resource="rate_limit_events", count=rate_limit_events_deleted)
    record_retention_deleted(
        resource="password_reset_tokens",
        count=password_reset_tokens_deleted,
    )
    return RetentionResult(
        executions_deleted=executions_deleted,
        sessions_deleted=sessions_deleted,
        rate_limit_events_deleted=rate_limit_events_deleted,
        password_reset_tokens_deleted=password_reset_tokens_deleted,
    )
