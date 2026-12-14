import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

logger = logging.getLogger("app.health")

router = APIRouter(tags=["operations"])


@router.get("/health/live", include_in_schema=False)
async def liveness() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/ready", include_in_schema=False)
async def readiness(request: Request) -> JSONResponse:
    state = request.app.state

    if state.shutting_down:
        return JSONResponse(
            status_code=503,
            content={
                "status": "unavailable",
                "checks": {"shutdown": "in_progress"},
            },
            headers={"Cache-Control": "no-store"},
        )

    checks = {"database": "unavailable", "migrations": "unknown"}
    try:
        async with state.db_engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
            checks["database"] = "ok"
            current_revision = await connection.scalar(
                text("SELECT version_num FROM alembic_version LIMIT 1")
            )
            if current_revision == state.expected_db_revision:
                checks["migrations"] = "ok"
            else:
                checks["migrations"] = "not_at_head"
    except Exception as exc:
        # Do not expose driver messages or connection strings in a public readiness body.
        logger.warning(
            "readiness check failed",
            extra={"exception_type": type(exc).__name__},
        )

    ready = checks["database"] == "ok" and checks["migrations"] == "ok"
    return JSONResponse(
        status_code=200 if ready else 503,
        content={
            "status": "ok" if ready else "unavailable",
            "checks": checks,
        },
        headers={"Cache-Control": "no-store"},
    )
