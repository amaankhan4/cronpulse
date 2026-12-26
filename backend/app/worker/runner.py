import asyncio
import logging
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.services.email import EmailTransport, build_transport
from app.worker.detector import SweepResult, sweep_due_monitors
from app.worker.outbox import (
    DispatchResult,
    PruneResult,
    dispatch_due_notifications,
    prune_notification_log,
)
from app.worker.retention import RetentionResult, run_retention

logger = logging.getLogger("app.worker")


class Worker:
    """Polling worker that owns no critical state in memory.

    Detection and outbox delivery run as independent loops in the same process so a slow
    SMTP send does not delay due-deadline detection. Each iteration uses a fresh
    session/transaction so a crash or restart only delays work until the next poll.
    ``stop_event`` lets the process finish the current sweep/delivery and exit within the
    container stop grace period.
    """

    def __init__(
        self,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        stop_event: asyncio.Event | None = None,
        transport: EmailTransport | None = None,
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.stop_event = stop_event or asyncio.Event()
        self.transport = transport if transport is not None else build_transport(settings)

    async def run_once(self) -> SweepResult:
        async with self.session_factory() as session:
            return await sweep_due_monitors(session, self.settings)

    async def dispatch_once(self) -> DispatchResult:
        return await dispatch_due_notifications(
            self.session_factory,
            self.settings,
            self.transport,
            stop_event=self.stop_event,
        )

    async def prune_once(self) -> PruneResult:
        return await prune_notification_log(self.session_factory, self.settings)

    async def retention_once(self) -> RetentionResult:
        return await run_retention(self.session_factory, self.settings)

    async def _detect_iteration(self) -> None:
        result = await self.run_once()
        if result.monitors_marked_late:
            logger.info(
                "due sweep completed",
                extra={
                    "monitors_marked_late": result.monitors_marked_late,
                    "abandoned_executions": result.abandoned_executions,
                    "incidents_opened": result.incidents_opened,
                    "alerts_enqueued": result.alerts_enqueued,
                },
            )

    async def _outbox_iteration(self) -> None:
        result = await self.dispatch_once()
        if result.claimed or result.stale_recovered:
            logger.info(
                "outbox dispatch completed",
                extra={
                    "claimed": result.claimed,
                    "sent": result.sent,
                    "retried": result.retried,
                    "failed": result.failed,
                    "cancelled": result.cancelled,
                    "stale_recovered": result.stale_recovered,
                    "released": result.released,
                },
            )
        pruned = await self.prune_once()
        if pruned.deleted:
            logger.info(
                "notification log pruned",
                extra={"deleted": pruned.deleted},
            )

    async def _retention_iteration(self) -> None:
        result = await self.retention_once()
        if result.total_deleted:
            logger.info(
                "retention cleanup completed",
                extra={
                    "executions_deleted": result.executions_deleted,
                    "sessions_deleted": result.sessions_deleted,
                    "rate_limit_events_deleted": result.rate_limit_events_deleted,
                    "password_reset_tokens_deleted": result.password_reset_tokens_deleted,
                    "total_deleted": result.total_deleted,
                },
            )

    async def _run_loop(
        self,
        *,
        loop_name: str,
        interval_seconds: float,
        iteration: Callable[[], Awaitable[None]],
    ) -> None:
        while not self.stop_event.is_set():
            try:
                await iteration()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception(
                    "worker iteration failed",
                    extra={"loop": loop_name, "exception_type": type(exc).__name__},
                )
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=interval_seconds)
            except TimeoutError:
                pass

    async def run(self) -> None:
        logger.info(
            "worker started",
            extra={
                "poll_interval_seconds": self.settings.worker_poll_interval_seconds,
                "outbox_poll_interval_seconds": self.settings.outbox_poll_interval_seconds,
                "retention_interval_seconds": self.settings.retention_interval_seconds,
                "email_backend": self.settings.email_backend,
            },
        )
        await asyncio.gather(
            self._run_loop(
                loop_name="detector",
                interval_seconds=self.settings.worker_poll_interval_seconds,
                iteration=self._detect_iteration,
            ),
            self._run_loop(
                loop_name="outbox",
                interval_seconds=self.settings.outbox_poll_interval_seconds,
                iteration=self._outbox_iteration,
            ),
            self._run_loop(
                loop_name="retention",
                interval_seconds=float(self.settings.retention_interval_seconds),
                iteration=self._retention_iteration,
            ),
        )
        logger.info("worker stopped")
