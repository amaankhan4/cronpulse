import uvicorn

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.platform import compatible_loop_factory
from app.main import create_app


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, service="api")
    app = create_app(settings)
    uvicorn.run(
        app,
        host=settings.api_host,
        port=settings.api_port,
        loop=compatible_loop_factory() or "auto",
        log_config=None,
        access_log=False,
        server_header=False,
        date_header=False,
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
