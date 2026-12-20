import asyncio
import logging

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.worker.detector import SweepResult, sweep_due_monitors

logger = logging.getLogger("app.worker")


class Worker:
    """Polling worker that owns no critical state in memory.

    Each iteration uses a fresh session/transaction so a crash or restart only delays
    detection until the next poll. ``stop`` lets the process finish the current sweep and
    exit within the container stop grace period.
    """

    def __init__(
        self,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.stop_event = stop_event or asyncio.Event()

    async def run_once(self) -> SweepResult:
        async with self.session_factory() as session:
            return await sweep_due_monitors(session, self.settings)

    async def run(self) -> None:
        logger.info(
            "worker started",
            extra={"poll_interval_seconds": self.settings.worker_poll_interval_seconds},
        )
        while not self.stop_event.is_set():
            try:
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
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception(
                    "worker iteration failed",
                    extra={"exception_type": type(exc).__name__},
                )
            try:
                await asyncio.wait_for(
                    self.stop_event.wait(),
                    timeout=self.settings.worker_poll_interval_seconds,
                )
            except TimeoutError:
                pass
        logger.info("worker stopped")
