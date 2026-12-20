import asyncio
import signal

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.core.platform import compatible_loop_factory
from app.db.session import build_engine, build_session_factory
from app.worker.runner import Worker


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
    try:
        await worker.run()
    finally:
        await engine.dispose()


def main() -> None:
    asyncio.run(run_worker(), loop_factory=compatible_loop_factory())


if __name__ == "__main__":
    main()
