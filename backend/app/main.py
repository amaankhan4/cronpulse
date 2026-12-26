import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.health import router as health_router
from app.api.v1.router import api_router
from app.core.config import Settings, get_settings
from app.core.errors import register_exception_handlers
from app.core.metrics import METRICS, update_db_pool_metrics
from app.core.metrics_server import MetricsServer
from app.core.middleware import (
    BodySizeLimitMiddleware,
    RequestContextMiddleware,
    SecurityHeadersMiddleware,
)
from app.db.session import (
    build_engine,
    build_session_factory,
    get_alembic_head_revision,
)
from app.services.heartbeat_rate_limit import HeartbeatRateLimiter

logger = logging.getLogger("app.main")


def _render_metrics(engine: object) -> str:
    update_db_pool_metrics(engine)
    return METRICS.render()


def create_app(settings: Settings | None = None) -> FastAPI:
    app_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.settings = app_settings
        app.state.shutting_down = False
        app.state.heartbeat_rate_limiter = HeartbeatRateLimiter(app_settings)
        app.state.metrics_server = None
        app.state.metrics_port = None
        app.state.db_engine = build_engine(app_settings)
        app.state.session_factory = build_session_factory(app.state.db_engine)
        app.state.expected_db_revision = get_alembic_head_revision()
        metrics_server: MetricsServer | None = None
        try:
            if app_settings.metrics_enabled:
                metrics_server = MetricsServer(
                    host=app_settings.metrics_host,
                    port=app_settings.metrics_port,
                    render=lambda: _render_metrics(app.state.db_engine),
                )
                await metrics_server.start()
                app.state.metrics_server = metrics_server
                app.state.metrics_port = metrics_server.bound_port
                logger.info(
                    "metrics server started",
                    extra={
                        "host": app_settings.metrics_host,
                        "port": metrics_server.bound_port,
                    },
                )
            yield
        finally:
            app.state.shutting_down = True
            if metrics_server is not None:
                await metrics_server.stop()
                app.state.metrics_port = None
            await app.state.db_engine.dispose()

    app = FastAPI(
        title=app_settings.app_name,
        version="0.1.0",
        docs_url="/docs" if app_settings.docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if app_settings.docs_enabled else None,
        lifespan=lifespan,
    )

    # Added last = outermost. Security headers apply even to body-limit rejections,
    # and request IDs are assigned before any response or error is produced.
    app.add_middleware(
        BodySizeLimitMiddleware,
        max_bytes=app_settings.max_request_body_bytes,
    )
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(SecurityHeadersMiddleware, settings=app_settings)
    register_exception_handlers(app)
    app.include_router(health_router)
    app.include_router(api_router)

    return app
