import asyncio
import logging
import random
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.logging import redact_sensitive_text
from app.core.metrics import record_notification_delivery, set_outbox_pending
from app.db.models import Notification, NotificationKind, NotificationStatus
from app.repositories.notifications import NotificationRepository
from app.services.email import (
    EmailTransport,
    PermanentEmailDeliveryError,
)
from app.services.notifications import retry_delay_seconds

logger = logging.getLogger("app.worker.outbox")

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]+")
_WHITESPACE = re.compile(r"\s+")
_MAX_ERROR_LENGTH = 1_000


@dataclass(frozen=True, slots=True)
class ClaimedBatch:
    notifications: list[Notification]
    stale_recovered: int


@dataclass(frozen=True, slots=True)
class DispatchResult:
    claimed: int = 0
    sent: int = 0
    retried: int = 0
    failed: int = 0
    cancelled: int = 0
    stale_recovered: int = 0
    released: int = 0


@dataclass(frozen=True, slots=True)
class PruneResult:
    deleted: int = 0


def sanitize_last_error(error: BaseException) -> str:
    detail = str(error).strip()
    raw = f"{type(error).__name__}: {detail}" if detail else type(error).__name__
    cleaned = redact_sensitive_text(raw)
    cleaned = _WHITESPACE.sub(" ", _CONTROL_CHARS.sub(" ", cleaned)).strip()
    if not cleaned:
        return type(error).__name__
    return cleaned[:_MAX_ERROR_LENGTH]


async def _database_now(session: AsyncSession) -> datetime:
    now = await session.scalar(select(func.now()))
    if now is None:
        raise RuntimeError("Database did not return a timestamp")
    return now


async def claim_due_notifications(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    *,
    batch_size: int | None = None,
    now: datetime | None = None,
) -> ClaimedBatch:
    async with session_factory() as session:
        current = now if now is not None else await _database_now(session)
        repository = NotificationRepository(session)
        stale_recovered = await repository.recover_stale_locks(
            now=current,
            stale_seconds=settings.notification_stale_lock_seconds,
        )
        claimed = await repository.claim_due(
            now=current,
            limit=batch_size if batch_size is not None else settings.outbox_batch_size,
        )
        await session.commit()
        return ClaimedBatch(notifications=claimed, stale_recovered=stale_recovered)


async def prune_notification_log(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    *,
    now: datetime | None = None,
    limit: int = 5_000,
) -> PruneResult:
    """Delete terminal notification rows older than the configured retention window."""

    async with session_factory() as session:
        current = now if now is not None else await _database_now(session)
        deleted = await NotificationRepository(session).prune_terminal(
            now=current,
            retention_days=settings.notification_retention_days,
            limit=limit,
        )
        await session.commit()
        return PruneResult(deleted=deleted)


async def release_claimed_notifications(
    session_factory: async_sessionmaker[AsyncSession],
    notification_ids: list[int],
) -> int:
    if not notification_ids:
        return 0
    async with session_factory() as session:
        now = await _database_now(session)
        released = await NotificationRepository(session).release_claimed(
            notification_ids,
            now=now,
        )
        await session.commit()
        return released


async def update_outbox_metrics(session_factory: async_sessionmaker[AsyncSession]) -> None:
    """Refresh pending count/age gauges from the durable outbox state."""

    async with session_factory() as session:
        now = await _database_now(session)
        count, oldest = (
            await session.execute(
                select(
                    func.count(Notification.id),
                    func.min(Notification.created_at),
                ).where(Notification.status == NotificationStatus.pending.value)
            )
        ).one()
    age = max((now - oldest).total_seconds(), 0.0) if oldest is not None else 0.0
    set_outbox_pending(count=int(count or 0), oldest_age_seconds=age)


async def dispatch_due_notifications(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    transport: EmailTransport,
    *,
    batch_size: int | None = None,
    rng: random.Random | None = None,
    stop_event: asyncio.Event | None = None,
) -> DispatchResult:
    """Claim due notifications, send outside the transaction, and record outcomes."""

    batch = await claim_due_notifications(
        session_factory,
        settings,
        batch_size=batch_size,
    )
    if batch.stale_recovered:
        logger.warning(
            "stale notification locks recovered",
            extra={"count": batch.stale_recovered},
        )

    sent = 0
    retried = 0
    failed = 0
    cancelled = 0
    released = 0
    for index, notification in enumerate(batch.notifications):
        if stop_event is not None and stop_event.is_set():
            remaining_ids = [item.id for item in batch.notifications[index:]]
            released = await release_claimed_notifications(session_factory, remaining_ids)
            logger.info(
                "outbox dispatch interrupted for shutdown",
                extra={"released": released},
            )
            break
        is_password_reset = notification.kind == NotificationKind.password_reset.value
        log_context = {
            "notification_id": notification.id,
            "monitor_id": (
                str(notification.monitor_id) if notification.monitor_id is not None else None
            ),
            "kind": notification.kind,
            "attempts": notification.attempts,
        }
        try:
            await transport.send(notification)
        except Exception as exc:
            error_text = sanitize_last_error(exc)
            permanent = isinstance(exc, PermanentEmailDeliveryError)
            if permanent or notification.attempts >= notification.max_attempts:
                async with session_factory() as session:
                    now = await _database_now(session)
                    updated = await NotificationRepository(session).mark_failed(
                        notification.id,
                        last_error=error_text,
                        now=now,
                        scrub_body=is_password_reset,
                    )
                    await session.commit()
                if updated is None:
                    cancelled += 1
                    record_notification_delivery(result="cancelled")
                    logger.info(
                        "notification cancelled during delivery",
                        extra=log_context,
                    )
                    continue
                failed += 1
                record_notification_delivery(result="failed")
                logger.error(
                    "notification failed",
                    extra={
                        **log_context,
                        "permanent": permanent,
                        "exception_type": type(exc).__name__,
                    },
                )
            else:
                delay = retry_delay_seconds(notification.attempts, rng=rng)
                async with session_factory() as session:
                    now = await _database_now(session)
                    updated = await NotificationRepository(session).mark_retry(
                        notification.id,
                        last_error=error_text,
                        next_attempt_at=now + timedelta(seconds=delay),
                        now=now,
                    )
                    await session.commit()
                if updated is None:
                    cancelled += 1
                    record_notification_delivery(result="cancelled")
                    logger.info(
                        "notification cancelled during delivery",
                        extra=log_context,
                    )
                    continue
                retried += 1
                record_notification_delivery(result="retried")
                logger.warning(
                    "notification retry scheduled",
                    extra={
                        **log_context,
                        "delay_seconds": round(delay, 3),
                        "exception_type": type(exc).__name__,
                    },
                )
        else:
            async with session_factory() as session:
                now = await _database_now(session)
                updated = await NotificationRepository(session).mark_sent(
                    notification.id,
                    now=now,
                    scrub_body=is_password_reset,
                )
                await session.commit()
            if updated is None:
                cancelled += 1
                record_notification_delivery(result="cancelled")
                logger.info(
                    "notification cancelled during delivery",
                    extra=log_context,
                )
                continue
            sent += 1
            record_notification_delivery(result="sent")
            logger.info("notification sent", extra=log_context)

    await update_outbox_metrics(session_factory)
    return DispatchResult(
        claimed=len(batch.notifications),
        sent=sent,
        retried=retried,
        failed=failed,
        cancelled=cancelled,
        stale_recovered=batch.stale_recovered,
        released=released,
    )
