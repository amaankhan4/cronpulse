import uuid
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Notification, NotificationStatus


class NotificationRepository:
    """Persistence for the transactional notification outbox."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def insert_if_absent(
        self,
        *,
        dedupe_key: str,
        user_id: uuid.UUID,
        monitor_id: uuid.UUID | None,
        incident_id: int | None,
        kind: str,
        recipient_email: str,
        subject: str,
        body_text: str,
        body_html: str,
        max_attempts: int,
    ) -> int | None:
        statement = (
            insert(Notification)
            .values(
                dedupe_key=dedupe_key,
                user_id=user_id,
                monitor_id=monitor_id,
                incident_id=incident_id,
                kind=kind,
                recipient_email=recipient_email,
                subject=subject,
                body_text=body_text,
                body_html=body_html,
                status=NotificationStatus.pending.value,
                attempts=0,
                max_attempts=max_attempts,
                locked_at=None,
                sent_at=None,
                last_error=None,
            )
            .on_conflict_do_nothing(index_elements=["dedupe_key"])
            .returning(Notification.id)
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def cancel_pending_password_resets(
        self,
        *,
        user_id: uuid.UUID,
        now: datetime,
    ) -> int:
        """Cancel unsent reset emails and scrub their one-time links."""

        statement = (
            update(Notification)
            .where(
                Notification.user_id == user_id,
                Notification.kind == "password_reset",
                Notification.status.in_(
                    (
                        NotificationStatus.pending.value,
                        NotificationStatus.sending.value,
                    )
                ),
            )
            .values(
                status=NotificationStatus.cancelled.value,
                locked_at=None,
                body_text="",
                body_html="",
                updated_at=now,
            )
            .returning(Notification.id)
        )
        return len(list((await self.session.scalars(statement)).all()))

    async def cancel_pending_for_monitor(
        self,
        *,
        user_id: uuid.UUID,
        monitor_id: uuid.UUID,
        now: datetime,
    ) -> int:
        """Cancel every notification that has not been confirmed sent.

        ``sending`` rows are included best-effort: a worker may already be inside the
        SMTP call, and the subsequent delivery result update is conditional on the row
        still being in ``sending``, so the cancellation wins in the database.
        """

        statement = (
            update(Notification)
            .where(
                Notification.user_id == user_id,
                Notification.monitor_id == monitor_id,
                Notification.status.in_(
                    (
                        NotificationStatus.pending.value,
                        NotificationStatus.sending.value,
                    )
                ),
            )
            .values(
                status=NotificationStatus.cancelled.value,
                locked_at=None,
                updated_at=now,
            )
            .returning(Notification.id)
        )
        return len(list((await self.session.scalars(statement)).all()))

    async def prune_terminal(
        self,
        *,
        now: datetime,
        retention_days: int,
        limit: int = 5_000,
    ) -> int:
        cutoff = now - timedelta(days=retention_days)
        expired_ids = (
            select(Notification.id)
            .where(
                Notification.status.in_(
                    (
                        NotificationStatus.sent.value,
                        NotificationStatus.failed.value,
                        NotificationStatus.cancelled.value,
                    )
                ),
                Notification.updated_at < cutoff,
            )
            .order_by(Notification.id.asc())
            .limit(limit)
        )
        statement = (
            delete(Notification).where(Notification.id.in_(expired_ids)).returning(Notification.id)
        )
        return len(list((await self.session.scalars(statement)).all()))

    async def recover_stale_locks(
        self,
        *,
        now: datetime,
        stale_seconds: int,
        limit: int = 100,
    ) -> int:
        cutoff = now - timedelta(seconds=stale_seconds)
        stale_rows = (
            await self.session.execute(
                select(
                    Notification.id,
                    Notification.attempts,
                    Notification.max_attempts,
                    Notification.kind,
                )
                .where(
                    Notification.status == NotificationStatus.sending.value,
                    Notification.locked_at.is_not(None),
                    Notification.locked_at < cutoff,
                )
                .order_by(Notification.id.asc())
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        ).all()
        for notification_id, attempts, max_attempts, kind in stale_rows:
            if attempts >= max_attempts:
                values: dict[str, object] = {
                    "status": NotificationStatus.failed.value,
                    "locked_at": None,
                    "last_error": "Delivery lock expired",
                    "updated_at": now,
                }
                if kind == "password_reset":
                    values["body_text"] = ""
                    values["body_html"] = ""
            else:
                values = {
                    "status": NotificationStatus.pending.value,
                    "locked_at": None,
                    "last_error": "Delivery lock expired; retrying",
                    "next_attempt_at": now,
                    "updated_at": now,
                }
            await self.session.execute(
                update(Notification).where(Notification.id == notification_id).values(**values)
            )
        return len(stale_rows)

    async def claim_due(
        self,
        *,
        now: datetime,
        limit: int,
    ) -> list[Notification]:
        rows = list(
            (
                await self.session.scalars(
                    select(Notification)
                    .where(
                        Notification.status == NotificationStatus.pending.value,
                        Notification.next_attempt_at <= now,
                    )
                    .order_by(Notification.next_attempt_at.asc(), Notification.id.asc())
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
            ).all()
        )
        if not rows:
            return []
        ids = [row.id for row in rows]
        updated_rows = list(
            (
                await self.session.scalars(
                    update(Notification)
                    .where(
                        Notification.id.in_(ids),
                        Notification.status == NotificationStatus.pending.value,
                    )
                    .values(
                        status=NotificationStatus.sending.value,
                        locked_at=now,
                        attempts=Notification.attempts + 1,
                        updated_at=now,
                    )
                    .returning(Notification)
                    .execution_options(populate_existing=True)
                )
            ).all()
        )
        by_id = {row.id: row for row in updated_rows}
        return [by_id[notification_id] for notification_id in ids if notification_id in by_id]

    async def mark_sent(
        self,
        notification_id: int,
        *,
        now: datetime,
        scrub_body: bool = False,
    ) -> Notification | None:
        values: dict[str, object] = {
            "status": NotificationStatus.sent.value,
            "sent_at": now,
            "locked_at": None,
            "last_error": None,
            "updated_at": now,
        }
        if scrub_body:
            # Password-reset links contain a short-lived single-use secret; do not
            # retain the rendered message after delivery.
            values["body_text"] = ""
            values["body_html"] = ""
        statement = (
            update(Notification)
            .where(
                Notification.id == notification_id,
                Notification.status == NotificationStatus.sending.value,
            )
            .values(**values)
            .returning(Notification)
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(statement)).one_or_none()

    async def mark_retry(
        self,
        notification_id: int,
        *,
        last_error: str,
        next_attempt_at: datetime,
        now: datetime,
    ) -> Notification | None:
        statement = (
            update(Notification)
            .where(
                Notification.id == notification_id,
                Notification.status == NotificationStatus.sending.value,
            )
            .values(
                status=NotificationStatus.pending.value,
                locked_at=None,
                last_error=last_error,
                next_attempt_at=next_attempt_at,
                updated_at=now,
            )
            .returning(Notification)
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(statement)).one_or_none()

    async def mark_failed(
        self,
        notification_id: int,
        *,
        last_error: str,
        now: datetime,
        scrub_body: bool = False,
    ) -> Notification | None:
        values: dict[str, object] = {
            "status": NotificationStatus.failed.value,
            "locked_at": None,
            "last_error": last_error,
            "updated_at": now,
        }
        if scrub_body:
            values["body_text"] = ""
            values["body_html"] = ""
        statement = (
            update(Notification)
            .where(
                Notification.id == notification_id,
                Notification.status == NotificationStatus.sending.value,
            )
            .values(**values)
            .returning(Notification)
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(statement)).one_or_none()

    async def release_claimed(self, notification_ids: list[int], *, now: datetime) -> int:
        """Return claimed-but-unsent rows to pending so graceful shutdown is prompt."""

        if not notification_ids:
            return 0
        statement = (
            update(Notification)
            .where(
                Notification.id.in_(notification_ids),
                Notification.status == NotificationStatus.sending.value,
            )
            .values(
                status=NotificationStatus.pending.value,
                locked_at=None,
                attempts=func.greatest(Notification.attempts - 1, 0),
                updated_at=now,
            )
            .returning(Notification.id)
        )
        return len(list((await self.session.scalars(statement)).all()))
