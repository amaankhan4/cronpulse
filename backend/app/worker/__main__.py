import asyncio
import logging
import signal

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.core.metrics import METRICS, update_db_pool_metrics
from app.core.metrics_server import MetricsServer
from app.core.platform import compatible_loop_factory
from app.db.session import build_engine, build_session_factory
from app.worker.runner import Worker

logger = logging.getLogger("app.worker")


def _install_signal_handlers(stop_event: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()

    def request_stop(*_args: object) -> None:
        loop.call_soon_threadsafe(stop_event.set)

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            signal.signal(sig, request_stop)


async def run_worker(settings: Settings | None = None) -> None:
    app_settings = settings or get_settings()
    configure_logging(app_settings.log_level, service="worker")
    engine = build_engine(app_settings)
    session_factory = build_session_factory(engine)
    stop_event = asyncio.Event()
    _install_signal_handlers(stop_event)
    worker = Worker(app_settings, session_factory, stop_event=stop_event)

    metrics_server: MetricsServer | None = None
    if app_settings.metrics_enabled:
        metrics_server = MetricsServer(
            host=app_settings.metrics_host,
            port=app_settings.metrics_port,
            render=lambda: _render_metrics(engine),
        )
        await metrics_server.start()
        logger.info(
            "metrics server started",
            extra={
                "host": app_settings.metrics_host,
                "port": metrics_server.bound_port,
            },
        )
    try:
        await worker.run()
    finally:
        if metrics_server is not None:
            await metrics_server.stop()
        await engine.dispose()


def _render_metrics(engine: object) -> str:
    update_db_pool_metrics(engine)
    return METRICS.render()


def main() -> None:
    asyncio.run(run_worker(), loop_factory=compatible_loop_factory())


if __name__ == "__main__":
    main()
