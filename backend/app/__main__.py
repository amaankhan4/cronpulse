from types import FrameType

import uvicorn
from fastapi import FastAPI

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.core.platform import compatible_loop_factory
from app.main import create_app


class CronPulseServer(uvicorn.Server):
    """Flip readiness before draining when a termination signal arrives."""

    def __init__(self, config: uvicorn.Config, app: FastAPI) -> None:
        super().__init__(config)
        self._app = app

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        state = getattr(self._app, "state", None)
        if state is not None:
            state.shutting_down = True
        super().handle_exit(sig, frame)


def build_server(app: FastAPI, settings: Settings) -> CronPulseServer:
    config = uvicorn.Config(
        app,
        host=settings.api_host,
        port=settings.api_port,
        loop=compatible_loop_factory() or "auto",
        log_config=None,
        access_log=False,
        server_header=False,
        date_header=False,
        proxy_headers=False,
        timeout_graceful_shutdown=settings.graceful_shutdown_seconds,
    )
    return CronPulseServer(config, app)


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, service="api")
    app = create_app(settings)
    build_server(app, settings).run()


if __name__ == "__main__":
    main()
