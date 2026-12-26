import asyncio
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.config import Settings
from app.core.metrics import METRICS
from app.db.models import Execution
from app.db.session import build_engine, build_session_factory
from app.worker.retention import (
    RETENTION_BATCH_SIZE,
    RETENTION_MAX_BATCHES_PER_RUN,
    RetentionResult,
    run_retention,
)
from app.worker.runner import Worker
from tests.async_helpers import run_async
from tests.auth_helpers import register
from tests.monitor_helpers import create_monitor


def _insert_execution(
    connection: psycopg.Connection[Any],
    monitor_id: uuid.UUID,
    *,
    started_at: datetime | None = None,
    age: timedelta | None = None,
) -> int:
    if started_at is None:
        assert age is not None
        query = (
            "INSERT INTO executions (monitor_id, execution_id, status, started_at, "
            "completed_at, duration_ms, last_heartbeat_at, created_at) "
            "VALUES (%s, %s, 'succeeded', now() - %s, now() - %s, 10, now() - %s, now() - %s) "
            "RETURNING id"
        )
        params: tuple[Any, ...] = (
            monitor_id,
            uuid.uuid4(),
            age,
            age,
            age,
            age,
        )
    else:
        query = (
            "INSERT INTO executions (monitor_id, execution_id, status, started_at, "
            "completed_at, duration_ms, last_heartbeat_at, created_at) "
            "VALUES (%s, %s, 'succeeded', %s, %s, 10, %s, %s) RETURNING id"
        )
        params = (monitor_id, uuid.uuid4(), started_at, started_at, started_at, started_at)
    return int(connection.execute(query, params).fetchone()[0])


def _run_retention(settings: Settings, **kwargs: Any) -> RetentionResult:
    async def run() -> RetentionResult:
        engine = build_engine(settings)
        session_factory = build_session_factory(engine)
        try:
            return await run_retention(session_factory, settings, **kwargs)
        finally:
            await engine.dispose()

    return run_async(run())


def _seed_owner(
    client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> tuple[str, str]:
    registered = register(client)
    assert registered.status_code == 201
    user_id = registered.json()["id"]
    created = create_monitor(client)
    assert created.status_code == 201
    return user_id, created.json()["id"]


def test_retention_deletes_old_executions_sessions_and_rate_limit_events(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    assert RETENTION_BATCH_SIZE == 5_000
    assert RETENTION_MAX_BATCHES_PER_RUN >= 1
    METRICS.reset()
    user_id, monitor_id = _seed_owner(auth_client, database)
    owner_uuid = uuid.UUID(user_id)
    monitor_uuid = uuid.UUID(monitor_id)

    with database() as connection:
        old_executions = [
            _insert_execution(connection, monitor_uuid, age=timedelta(days=31)) for _ in range(3)
        ]
        recent_execution = _insert_execution(connection, monitor_uuid, age=timedelta(days=1))
        connection.execute(
            "INSERT INTO sessions (id, user_id, token_hash, expires_at, created_at) "
            "VALUES (%s, %s, %s, now() - interval '1 hour', now() - interval '20 days')",
            (uuid.uuid4(), owner_uuid, b"s" * 32),
        )
        connection.execute(
            "INSERT INTO rate_limit_events (key_hash, occurred_at) "
            "VALUES (%s, now() - interval '25 hours')",
            (b"o" * 32,),
        )
        connection.execute(
            "INSERT INTO rate_limit_events (key_hash, occurred_at) "
            "VALUES (%s, now() - interval '23 hours')",
            (b"r" * 32,),
        )
        expired_token = b"e" * 32
        old_used_token = b"u" * 32
        recent_used_token = b"n" * 32
        active_token = b"a" * 32
        for token_hash, expires_sql, used_sql in (
            (expired_token, "now() - interval '1 hour'", "NULL"),
            (old_used_token, "now() + interval '1 hour'", "now() - interval '25 hours'"),
            (recent_used_token, "now() + interval '30 minutes'", "now() - interval '1 hour'"),
            (active_token, "now() + interval '30 minutes'", "NULL"),
        ):
            connection.execute(
                f"INSERT INTO password_reset_tokens "  # noqa: S608
                f"(user_id, token_hash, expires_at, used_at) "
                f"VALUES (%s, %s, {expires_sql}, {used_sql})",
                (owner_uuid, token_hash),
            )

    result = _run_retention(test_settings)

    assert result == RetentionResult(
        executions_deleted=3,
        sessions_deleted=1,
        rate_limit_events_deleted=1,
        password_reset_tokens_deleted=2,
    )
    assert result.total_deleted == 7

    with database() as connection:
        remaining_executions = connection.execute(
            "SELECT id FROM executions ORDER BY id"
        ).fetchall()
        assert [row[0] for row in remaining_executions] == [recent_execution]
        assert not set(old_executions) & {row[0] for row in remaining_executions}
        assert connection.execute("SELECT count(*) FROM sessions").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM rate_limit_events").fetchone()[0] == 2
        tokens = connection.execute(
            "SELECT token_hash FROM password_reset_tokens ORDER BY token_hash"
        ).fetchall()
        assert {bytes(row[0]) for row in tokens} == {recent_used_token, active_token}

    metrics = METRICS.render()
    assert 'cronpulse_retention_deleted_total{resource="executions"} 3' in metrics
    assert 'cronpulse_retention_deleted_total{resource="sessions"} 1' in metrics
    assert 'cronpulse_retention_deleted_total{resource="rate_limit_events"} 1' in metrics
    assert 'cronpulse_retention_deleted_total{resource="password_reset_tokens"} 2' in metrics


def test_retention_respects_batch_size_and_max_batches(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    _, monitor_id = _seed_owner(auth_client, database)
    monitor_uuid = uuid.UUID(monitor_id)
    with database() as connection:
        for _ in range(5):
            _insert_execution(connection, monitor_uuid, age=timedelta(days=45))

    first = _run_retention(test_settings, batch_size=2, max_batches=1)
    assert first.executions_deleted == 2
    second = _run_retention(test_settings, batch_size=2, max_batches=1)
    assert second.executions_deleted == 2
    third = _run_retention(test_settings, batch_size=2, max_batches=10)
    assert third.executions_deleted == 1
    fourth = _run_retention(test_settings, batch_size=2)
    assert fourth.executions_deleted == 0

    with database() as connection:
        assert connection.execute("SELECT count(*) FROM executions").fetchone()[0] == 0


def test_execution_retention_days_is_configurable(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    _, monitor_id = _seed_owner(auth_client, database)
    monitor_uuid = uuid.UUID(monitor_id)
    with database() as connection:
        stale = _insert_execution(connection, monitor_uuid, age=timedelta(days=8))
        fresh = _insert_execution(connection, monitor_uuid, age=timedelta(days=2))

    settings = test_settings.model_copy(update={"execution_retention_days": 7})
    result = _run_retention(settings)

    assert result.executions_deleted == 1
    with database() as connection:
        remaining = [row[0] for row in connection.execute("SELECT id FROM executions").fetchall()]
    assert remaining == [fresh]
    assert stale not in remaining


def test_retention_uses_explicit_now_for_cutoffs(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    _, monitor_id = _seed_owner(auth_client, database)
    monitor_uuid = uuid.UUID(monitor_id)
    fixed_now = datetime.now(UTC) + timedelta(days=400)
    stale_time = fixed_now - timedelta(days=30, seconds=1)
    fresh_time = fixed_now - timedelta(days=29, hours=23)
    with database() as connection:
        stale = _insert_execution(connection, monitor_uuid, started_at=stale_time)
        fresh = _insert_execution(connection, monitor_uuid, started_at=fresh_time)

    result = _run_retention(test_settings, now=fixed_now)

    assert result.executions_deleted == 1
    with database() as connection:
        remaining = [row[0] for row in connection.execute("SELECT id FROM executions").fetchall()]
    assert remaining == [fresh]
    assert stale not in remaining


def test_worker_runs_retention_loop_and_stops_cleanly(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    _, monitor_id = _seed_owner(auth_client, database)
    monitor_uuid = uuid.UUID(monitor_id)
    with database() as connection:
        old_execution = _insert_execution(connection, monitor_uuid, age=timedelta(days=40))

    async def run() -> None:
        engine = build_engine(test_settings)
        session_factory = build_session_factory(engine)
        stop_event = asyncio.Event()
        worker = Worker(test_settings, session_factory, stop_event=stop_event)
        task = asyncio.create_task(worker.run())
        try:
            for _ in range(100):
                async with session_factory() as session:
                    remaining = await session.scalar(
                        select(func.count())
                        .select_from(Execution)
                        .where(Execution.id == old_execution)
                    )
                if remaining == 0:
                    break
                await asyncio.sleep(0.05)
            else:
                raise AssertionError("worker retention loop did not delete aged execution")
        finally:
            stop_event.set()
            await asyncio.wait_for(task, timeout=5)
            await engine.dispose()

    run_async(run())
    with database() as connection:
        assert connection.execute("SELECT count(*) FROM executions").fetchone()[0] == 0
