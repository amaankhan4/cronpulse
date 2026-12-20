import asyncio
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import psycopg
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.config import Settings
from app.db.models import IncidentResolution, Monitor, MonitorStatus
from app.db.session import build_engine, build_session_factory
from app.schemas.heartbeat import HeartbeatResult, HeartbeatSignal
from app.services.heartbeats import record_heartbeat
from app.services.incidents import resolve_open_incident
from app.worker.detector import SweepResult, sweep_due_monitors
from app.worker.runner import Worker
from tests.async_helpers import run_async
from tests.auth_helpers import csrf_headers, register
from tests.monitor_helpers import create_monitor


def _send(
    client: TestClient,
    created: dict[str, Any],
    action: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    url = f"{created['heartbeat_url']}/{action}"
    response = client.post(url, json=payload) if payload is not None else client.post(url)
    assert response.status_code == 200, response.text
    return response.json()


def _run_sweep(settings: Settings, *, now: datetime | None = None) -> SweepResult:
    async def run() -> SweepResult:
        engine = build_engine(settings)
        session_factory = build_session_factory(engine)
        try:
            async with session_factory() as session:
                return await sweep_due_monitors(session, settings, now=now)
        finally:
            await engine.dispose()

    return run_async(run())


def _make_due(database: Callable[[], psycopg.Connection[Any]], monitor_id: str) -> None:
    with database() as connection:
        connection.execute(
            "UPDATE monitors SET next_due_at = now() - interval '1 second' WHERE id = %s",
            (uuid.UUID(monitor_id),),
        )


def _parse_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def test_worker_marks_due_monitor_late_abandons_running_and_repeats_safely(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client, interval_seconds=3600, grace_seconds=300).json()
    monitor_id = created["id"]
    execution_id = str(uuid.uuid4())
    _send(auth_client, created, "start", {"execution_id": execution_id})

    assert _run_sweep(test_settings) == SweepResult()
    before = auth_client.get(f"/api/v1/monitors/{monitor_id}").json()
    assert before["status"] == "pending"

    _make_due(database, monitor_id)
    due_detail = auth_client.get(f"/api/v1/monitors/{monitor_id}").json()
    result = _run_sweep(test_settings)

    assert result == SweepResult(
        monitors_marked_late=1,
        abandoned_executions=1,
        incidents_opened=1,
        alerts_enqueued=1,
    )
    detail = auth_client.get(f"/api/v1/monitors/{monitor_id}").json()
    assert detail["status"] == "late"
    assert detail["next_due_at"] == due_detail["next_due_at"]
    assert detail["last_heartbeat_at"] == before["last_heartbeat_at"]
    assert _parse_datetime(detail["status_changed_at"]) >= _parse_datetime(
        before["status_changed_at"]
    )
    assert detail["stats"]["missed_incidents_7d"] == 1

    execution = auth_client.get(
        f"/api/v1/monitors/{monitor_id}/executions",
        params={"status": "abandoned"},
    ).json()["items"][0]
    assert execution["execution_id"] == execution_id
    assert execution["completed_at"] is not None
    assert execution["duration_ms"] is not None
    assert execution["duration_ms"] >= 0
    assert execution["failure_message"] == "Missed deadline"

    incidents = auth_client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"]
    assert len(incidents) == 1
    assert incidents[0]["kind"] == "missed"
    assert incidents[0]["opened_at"] == detail["status_changed_at"]
    assert incidents[0]["alert_enqueued_at"] is not None
    assert incidents[0]["resolved_at"] is None
    with database() as connection:
        last_alert_at = connection.execute(
            "SELECT last_alert_enqueued_at FROM monitors WHERE id = %s",
            (uuid.UUID(monitor_id),),
        ).fetchone()[0]
    assert last_alert_at is not None

    after_first = _run_sweep(test_settings)
    assert after_first == SweepResult()
    assert len(auth_client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"]) == 1
    assert auth_client.get(f"/api/v1/monitors/{monitor_id}").json()["status"] == "late"

    with database() as connection:
        connection.execute(
            "UPDATE incidents SET opened_at = now() - interval '8 days' WHERE monitor_id = %s",
            (uuid.UUID(monitor_id),),
        )
    old_stats = auth_client.get(f"/api/v1/monitors/{monitor_id}").json()["stats"]
    assert old_stats["missed_incidents_7d"] == 0

    failed_monitor = create_monitor(auth_client, name="Explicit failure").json()
    _send(auth_client, failed_monitor, "fail", {"message": "boom"})
    failed_stats = auth_client.get(f"/api/v1/monitors/{failed_monitor['id']}").json()["stats"]
    assert failed_stats["failed_7d"] == 1
    assert failed_stats["missed_incidents_7d"] == 0


def test_worker_skips_future_failed_and_paused_monitors_and_resume_resets_clock(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    active = create_monitor(auth_client, name="Active").json()
    failed = create_monitor(auth_client, name="Failed").json()

    assert _run_sweep(test_settings) == SweepResult()

    _send(auth_client, failed, "fail", {"message": "already failed"})
    _make_due(database, failed["id"])
    assert _run_sweep(test_settings) == SweepResult()
    assert auth_client.get(f"/api/v1/monitors/{failed['id']}").json()["status"] == "failed"

    paused = auth_client.post(
        f"/api/v1/monitors/{active['id']}/pause",
        headers=csrf_headers(auth_client),
    )
    assert paused.status_code == 200
    assert _run_sweep(test_settings) == SweepResult()

    resumed = auth_client.post(
        f"/api/v1/monitors/{active['id']}/resume",
        headers=csrf_headers(auth_client),
    )
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "pending"
    assert _run_sweep(test_settings) == SweepResult()

    _make_due(database, active["id"])
    result = _run_sweep(test_settings)
    assert result.monitors_marked_late == 1
    assert result.incidents_opened == 1
    assert auth_client.get(f"/api/v1/monitors/{active['id']}").json()["status"] == "late"


def test_worker_respects_alert_cooldown_and_alerts_disabled(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    cooldown = create_monitor(auth_client, name="Cooldown").json()
    alerts_off = create_monitor(auth_client, name="Alerts off", alerts_enabled=False).json()
    with database() as connection:
        connection.execute(
            "UPDATE monitors SET last_alert_enqueued_at = now() WHERE id = %s",
            (uuid.UUID(cooldown["id"]),),
        )
        last_alert_before = connection.execute(
            "SELECT last_alert_enqueued_at FROM monitors WHERE id = %s",
            (uuid.UUID(cooldown["id"]),),
        ).fetchone()[0]
    _make_due(database, cooldown["id"])
    _make_due(database, alerts_off["id"])

    result = _run_sweep(test_settings)
    assert result.monitors_marked_late == 2
    assert result.incidents_opened == 2
    assert result.alerts_enqueued == 0

    cooldown_incident = auth_client.get(f"/api/v1/monitors/{cooldown['id']}/incidents").json()[
        "items"
    ][0]
    off_incident = auth_client.get(f"/api/v1/monitors/{alerts_off['id']}/incidents").json()[
        "items"
    ][0]
    assert cooldown_incident["alert_enqueued_at"] is None
    assert off_incident["alert_enqueued_at"] is None
    with database() as connection:
        last_alert_after = connection.execute(
            "SELECT last_alert_enqueued_at FROM monitors WHERE id = %s",
            (uuid.UUID(cooldown["id"]),),
        ).fetchone()[0]
    assert last_alert_after == last_alert_before


def test_late_to_fail_keeps_single_missed_incident_and_success_recovers(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client, interval_seconds=3600, grace_seconds=300).json()
    monitor_id = created["id"]
    _make_due(database, monitor_id)
    assert _run_sweep(test_settings).incidents_opened == 1
    original = auth_client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"][0]
    with database() as connection:
        original_last_alert = connection.execute(
            "SELECT last_alert_enqueued_at FROM monitors WHERE id = %s",
            (uuid.UUID(monitor_id),),
        ).fetchone()[0]

    failed = _send(auth_client, created, "fail", {"message": "late failure"})
    assert failed["monitor_status"] == "failed"
    failed_detail = auth_client.get(f"/api/v1/monitors/{monitor_id}").json()
    assert failed_detail["status"] == "failed"
    assert (
        _parse_datetime(failed_detail["next_due_at"]) - _parse_datetime(failed_detail["updated_at"])
    ).total_seconds() == 3900
    incidents = auth_client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"]
    assert len(incidents) == 1
    assert incidents[0]["id"] == original["id"]
    assert incidents[0]["kind"] == "missed"
    assert incidents[0]["alert_enqueued_at"] == original["alert_enqueued_at"]
    assert incidents[0]["resolved_at"] is None
    with database() as connection:
        failed_last_alert = connection.execute(
            "SELECT last_alert_enqueued_at FROM monitors WHERE id = %s",
            (uuid.UUID(monitor_id),),
        ).fetchone()[0]
    assert failed_last_alert == original_last_alert

    _send(auth_client, created, "fail", {"message": "still failing"})
    assert len(auth_client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"]) == 1

    _send(auth_client, created, "success", {"duration_ms": 250})
    recovered_monitor = auth_client.get(f"/api/v1/monitors/{monitor_id}").json()
    assert recovered_monitor["status"] == "healthy"
    recovered = auth_client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"][0]
    assert recovered["id"] == original["id"]
    assert recovered["resolution"] == "recovered"
    assert recovered["resolved_at"] is not None


def test_worker_skip_locked_and_two_worker_race(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    locked_monitor = create_monitor(auth_client, name="Locked").json()
    race_monitor = create_monitor(auth_client, name="Race").json()
    _make_due(database, locked_monitor["id"])

    async def run() -> None:
        engine = build_engine(test_settings)
        session_factory = build_session_factory(engine)
        try:
            async with session_factory() as holder, session_factory() as sweeper:
                locked_row = await holder.scalar(
                    select(Monitor)
                    .where(Monitor.id == uuid.UUID(locked_monitor["id"]))
                    .with_for_update()
                )
                assert locked_row is not None
                skipped = await sweep_due_monitors(sweeper, test_settings)
                assert skipped.monitors_marked_late == 0
                await holder.rollback()
                processed = await sweep_due_monitors(sweeper, test_settings)
                assert processed.monitors_marked_late == 1

            _make_due(database, race_monitor["id"])
            async with session_factory() as first, session_factory() as second:
                results = await asyncio.gather(
                    sweep_due_monitors(first, test_settings),
                    sweep_due_monitors(second, test_settings),
                )
            assert sum(result.monitors_marked_late for result in results) == 1
            assert sum(result.incidents_opened for result in results) == 1
        finally:
            await engine.dispose()

    run_async(run())

    for monitor in (locked_monitor, race_monitor):
        detail = auth_client.get(f"/api/v1/monitors/{monitor['id']}").json()
        assert detail["status"] == "late"
        incidents = auth_client.get(f"/api/v1/monitors/{monitor['id']}/incidents").json()["items"]
        assert len(incidents) == 1


def test_worker_restart_state_and_graceful_runner_stop(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    first_monitor = create_monitor(auth_client, name="Restart").json()
    loop_monitor = create_monitor(auth_client, name="Runner loop").json()
    _make_due(database, first_monitor["id"])

    async def run() -> None:
        first_engine = build_engine(test_settings)
        first_sessions = build_session_factory(first_engine)
        try:
            first_worker = Worker(test_settings, first_sessions)
            first_result = await first_worker.run_once()
            assert first_result.monitors_marked_late == 1
        finally:
            await first_engine.dispose()

        _make_due(database, loop_monitor["id"])
        second_engine = build_engine(test_settings)
        second_sessions = build_session_factory(second_engine)
        try:
            restarted_worker = Worker(test_settings, second_sessions)
            restarted_result = await restarted_worker.run_once()
            assert restarted_result.monitors_marked_late == 1
            assert restarted_result.incidents_opened == 1

            stop_event = asyncio.Event()
            loop_settings = test_settings.model_copy(update={"worker_poll_interval_seconds": 1.0})
            loop_worker = Worker(loop_settings, second_sessions, stop_event=stop_event)
            task = asyncio.create_task(loop_worker.run())
            try:
                for _ in range(100):
                    async with second_sessions() as session:
                        status = await session.scalar(
                            select(Monitor.status).where(
                                Monitor.id == uuid.UUID(loop_monitor["id"])
                            )
                        )
                    if status == MonitorStatus.late.value:
                        break
                    await asyncio.sleep(0.02)
                else:
                    raise AssertionError("Worker loop did not process the due monitor")
            finally:
                stop_event.set()
            await asyncio.wait_for(task, timeout=2.0)
            assert task.done()
            assert not task.cancelled()
        finally:
            await second_engine.dispose()

    run_async(run())

    for monitor in (first_monitor, loop_monitor):
        assert auth_client.get(f"/api/v1/monitors/{monitor['id']}").json()["status"] == "late"
        assert (
            len(auth_client.get(f"/api/v1/monitors/{monitor['id']}/incidents").json()["items"]) == 1
        )


def test_deadline_boundary_grace_and_missed_recovery(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(
        auth_client,
        name="Boundary",
        interval_seconds=10,
        grace_seconds=60,
    ).json()
    monitor_id = created["id"]
    detail = auth_client.get(f"/api/v1/monitors/{monitor_id}").json()
    assert (
        _parse_datetime(detail["next_due_at"]) - _parse_datetime(detail["created_at"])
    ).total_seconds() == 70

    # Start records heartbeat history but does not extend the deadline.
    initial_deadline = detail["next_due_at"]
    _send(auth_client, created, "start")
    assert (
        auth_client.get(f"/api/v1/monitors/{monitor_id}").json()["next_due_at"] == initial_deadline
    )

    with database() as connection:
        connection.execute(
            "UPDATE executions SET started_at = now() - interval '2 hours', "
            "last_heartbeat_at = now() - interval '2 hours', "
            "created_at = now() - interval '2 hours' WHERE monitor_id = %s",
            (uuid.UUID(monitor_id),),
        )
        connection.execute(
            "UPDATE monitors SET next_due_at = now() - interval '1 hour' WHERE id = %s",
            (uuid.UUID(monitor_id),),
        )
        deadline = connection.execute(
            "SELECT next_due_at FROM monitors WHERE id = %s",
            (uuid.UUID(monitor_id),),
        ).fetchone()[0]

    assert _run_sweep(test_settings, now=deadline - timedelta(microseconds=1)) == SweepResult()
    assert auth_client.get(f"/api/v1/monitors/{monitor_id}").json()["status"] == "pending"

    result = _run_sweep(test_settings, now=deadline)
    assert result == SweepResult(
        monitors_marked_late=1,
        abandoned_executions=1,
        incidents_opened=1,
        alerts_enqueued=1,
    )
    assert auth_client.get(f"/api/v1/monitors/{monitor_id}").json()["status"] == "late"
    incident = auth_client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"][0]
    assert incident["kind"] == "missed"
    assert incident["alert_enqueued_at"] is not None

    recovered = _send(auth_client, created, "success", {"duration_ms": 100})
    assert recovered["monitor_status"] == "healthy"
    incidents = auth_client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"]
    assert len(incidents) == 1
    assert incidents[0]["id"] == incident["id"]
    assert incidents[0]["resolution"] == "recovered"
    assert incidents[0]["resolved_at"] is not None


def test_worker_batch_limit_processes_remaining_due_monitors(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    monitors = [create_monitor(auth_client, name=f"Batch {index}").json() for index in range(2)]
    for monitor in monitors:
        _make_due(database, monitor["id"])
    settings = test_settings.model_copy(update={"worker_batch_size": 1})

    first = _run_sweep(settings)
    second = _run_sweep(settings)
    assert first.monitors_marked_late == 1
    assert second.monitors_marked_late == 1
    assert _run_sweep(settings) == SweepResult()
    assert all(
        auth_client.get(f"/api/v1/monitors/{monitor['id']}").json()["status"] == "late"
        for monitor in monitors
    )


def test_success_just_before_deadline_avoids_incident(
    auth_client: TestClient,
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client, interval_seconds=3600, grace_seconds=300).json()
    _send(auth_client, created, "success")
    assert _run_sweep(test_settings) == SweepResult()
    detail = auth_client.get(f"/api/v1/monitors/{created['id']}").json()
    assert detail["status"] == "healthy"
    assert auth_client.get(f"/api/v1/monitors/{created['id']}/incidents").json()["items"] == []
    assert (
        _parse_datetime(detail["next_due_at"]) - _parse_datetime(detail["updated_at"])
    ).total_seconds() == 3900


def test_resolve_open_incident_recovery_required_only_when_alerted(
    auth_client: TestClient,
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    alerted = create_monitor(auth_client, name="Alerted").json()
    silent = create_monitor(auth_client, name="Silent", alerts_enabled=False).json()
    disabled_later = create_monitor(auth_client, name="Disabled later").json()
    _send(auth_client, alerted, "fail")
    _send(auth_client, silent, "fail")
    _send(auth_client, disabled_later, "fail")
    patched = auth_client.patch(
        f"/api/v1/monitors/{disabled_later['id']}",
        json={"alerts_enabled": False},
        headers=csrf_headers(auth_client),
    )
    assert patched.status_code == 200

    async def run() -> None:
        engine = build_engine(test_settings)
        session_factory = build_session_factory(engine)
        try:
            async with session_factory() as session:
                now = await session.scalar(select(func.now()))
                assert now is not None
                expected = (
                    (alerted, True),
                    (silent, False),
                    (disabled_later, False),
                )
                for created, recovery_required in expected:
                    monitor = await session.scalar(
                        select(Monitor)
                        .where(Monitor.id == uuid.UUID(created["id"]))
                        .with_for_update()
                    )
                    assert monitor is not None
                    closed = await resolve_open_incident(
                        session,
                        monitor,
                        resolution=IncidentResolution.recovered,
                        now=now,
                    )
                    assert closed is not None
                    assert closed.recovery_required is recovery_required
                    await session.commit()
        finally:
            await engine.dispose()

    run_async(run())


def test_heartbeat_and_worker_at_deadline_boundary(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client, interval_seconds=3600, grace_seconds=300).json()
    monitor_id = created["id"]
    token = created["heartbeat_url"].rsplit("/", 1)[-1]
    _make_due(database, monitor_id)

    async def run() -> SweepResult:
        engine = build_engine(test_settings)
        session_factory = build_session_factory(engine)
        try:
            async with (
                session_factory() as worker_session,
                session_factory() as heartbeat_session,
            ):
                heartbeat, sweep = await asyncio.gather(
                    record_heartbeat(
                        heartbeat_session,
                        token=token,
                        signal=HeartbeatSignal.success,
                        execution_id=None,
                        duration_ms=100,
                        message=None,
                        client_ip="127.0.0.1",
                        cooldown_seconds=test_settings.alert_cooldown_seconds,
                    ),
                    sweep_due_monitors(worker_session, test_settings),
                )
                assert heartbeat.result is HeartbeatResult.accepted
                assert heartbeat.monitor_status is MonitorStatus.healthy
                return sweep
        finally:
            await engine.dispose()

    sweep = run_async(run())
    detail = auth_client.get(f"/api/v1/monitors/{monitor_id}").json()
    assert detail["status"] == "healthy"
    executions = auth_client.get(
        f"/api/v1/monitors/{monitor_id}/executions",
        params={"status": "succeeded"},
    ).json()["items"]
    assert len(executions) == 1
    incidents = auth_client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"]
    assert len(incidents) == sweep.monitors_marked_late
    assert len(incidents) <= 1
    if incidents:
        assert incidents[0]["kind"] == "missed"
        assert incidents[0]["resolution"] == "recovered"
        assert incidents[0]["alert_enqueued_at"] is not None
