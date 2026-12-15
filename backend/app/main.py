from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.health import router as health_router
from app.api.v1.router import api_router
from app.core.config import Settings, get_settings
from app.core.errors import register_exception_handlers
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


def create_app(settings: Settings | None = None) -> FastAPI:
    app_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.settings = app_settings
        app.state.shutting_down = False
        app.state.db_engine = build_engine(app_settings)
        app.state.session_factory = build_session_factory(app.state.db_engine)
        app.state.expected_db_revision = get_alembic_head_revision()
        try:
            yield
        finally:
            app.state.shutting_down = True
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
