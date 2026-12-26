import asyncio
import uuid
from collections.abc import Callable
from typing import Any

import psycopg
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.config import Settings
from app.core.errors import AppError
from app.db.models import Monitor
from app.db.session import build_engine, build_session_factory
from app.schemas.monitor import MonitorCreate
from app.services.monitors import create_monitor
from tests.async_helpers import run_async
from tests.auth_helpers import OTHER_EMAIL, csrf_headers, register
from tests.monitor_helpers import create_monitor as create_monitor_request


def _capped_settings(test_settings: Settings, limit: int) -> Settings:
    return test_settings.model_copy(update={"max_monitors_per_user": limit})


def test_monitor_cap_blocks_creation_at_limit_and_delete_frees_capacity(
    test_settings: Settings,
    client_factory: Callable[[Settings | None], TestClient],
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    settings = _capped_settings(test_settings, 2)
    client = client_factory(settings)
    assert register(client).status_code == 201

    first = create_monitor_request(client, name="First job")
    second = create_monitor_request(client, name="Second job")
    assert first.status_code == 201
    assert second.status_code == 201

    blocked = create_monitor_request(client, name="Third job")
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "monitor_limit_reached"
    assert blocked.json()["error"]["message"] == (
        "Monitor limit reached. Delete an existing monitor before creating another."
    )
    assert blocked.json()["error"]["details"] == {"limit": 2}
    assert blocked.headers["cache-control"] == "no-store"
    assert blocked.headers["x-request-id"]

    listing = client.get("/api/v1/monitors")
    assert listing.status_code == 200
    assert len(listing.json()["items"]) == 2
    with database() as connection:
        count = connection.execute("SELECT count(*) FROM monitors").fetchone()[0]
    assert count == 2

    # Limits are per user.
    other = client_factory(settings)
    assert register(other, email=OTHER_EMAIL).status_code == 201
    assert create_monitor_request(other, name="Other one").status_code == 201
    assert create_monitor_request(other, name="Other two").status_code == 201
    assert create_monitor_request(other, name="Other three").status_code == 409

    deleted = client.delete(
        f"/api/v1/monitors/{first.json()['id']}",
        headers=csrf_headers(client),
    )
    assert deleted.status_code == 204
    replacement = create_monitor_request(client, name="Replacement job")
    assert replacement.status_code == 201
    assert create_monitor_request(client, name="Over limit again").status_code == 409


def test_monitor_cap_default_setting_is_100(test_settings: Settings) -> None:
    assert test_settings.max_monitors_per_user == 100


def test_concurrent_monitor_creation_cannot_exceed_cap(
    test_settings: Settings,
    client_factory: Callable[[Settings | None], TestClient],
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    settings = _capped_settings(test_settings, 2)
    client = client_factory(settings)
    registered = register(client)
    assert registered.status_code == 201
    user_id = uuid.UUID(registered.json()["id"])

    async def run() -> list[Any]:
        engine = build_engine(settings)
        session_factory = build_session_factory(engine)
        try:

            async def attempt(index: int) -> Any:
                payload = MonitorCreate(
                    name=f"Concurrent job {index}",
                    interval_seconds=60,
                    grace_seconds=30,
                )
                async with session_factory() as session:
                    try:
                        return await create_monitor(
                            session,
                            settings,
                            user_id=user_id,
                            payload=payload,
                        )
                    except AppError as exc:
                        await session.rollback()
                        return exc

            async with session_factory() as session:
                before = await session.scalar(
                    select(func.count()).select_from(Monitor).where(Monitor.user_id == user_id)
                )
            assert before == 0
            return list(await asyncio.gather(*(attempt(index) for index in range(5))))

        finally:
            await engine.dispose()

    results = run_async(run())
    successes = [result for result in results if isinstance(result, tuple)]
    errors = [result for result in results if isinstance(result, AppError)]
    assert len(successes) == 2
    assert len(errors) == 3
    assert len({monitor.id for monitor, _url in successes}) == 2
    for monitor, heartbeat_url in successes:
        assert monitor.user_id == user_id
        assert heartbeat_url.startswith(f"{settings.app_base_url}/api/v1/hb/cp_hb_")
    for error in errors:
        assert error.status_code == 409
        assert error.code == "monitor_limit_reached"
        assert error.details == {"limit": 2}

    with database() as connection:
        final_count = connection.execute("SELECT count(*) FROM monitors").fetchone()[0]
    assert final_count == 2
