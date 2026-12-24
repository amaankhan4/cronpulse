import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any

import psycopg
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.db.session import build_engine, build_session_factory
from app.worker.detector import sweep_due_monitors
from tests.async_helpers import run_async
from tests.auth_helpers import OTHER_EMAIL, csrf_headers, register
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


def _make_due(database: Callable[[], psycopg.Connection[Any]], monitor_id: str) -> None:
    with database() as connection:
        connection.execute(
            "UPDATE monitors SET next_due_at = now() - interval '1 second' WHERE id = %s",
            (uuid.UUID(monitor_id),),
        )


def _run_sweep(settings: Settings) -> None:
    async def run() -> None:
        engine = build_engine(settings)
        session_factory = build_session_factory(engine)
        try:
            async with session_factory() as session:
                await sweep_due_monitors(session, settings)
        finally:
            await engine.dispose()

    run_async(run())


def _parse_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def test_dashboard_summary_requires_authentication(
    client_factory: Callable[[Settings | None], TestClient],
) -> None:
    anonymous = client_factory()
    response = anonymous.get("/api/v1/dashboard/summary")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"


def test_dashboard_summary_empty_account(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201
    response = auth_client.get("/api/v1/dashboard/summary")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "counts": {
            "total": 0,
            "healthy": 0,
            "late": 0,
            "failed": 0,
            "pending": 0,
            "paused": 0,
        },
        "active_incidents": 0,
        "recent_executions": [],
    }


def test_dashboard_summary_counts_active_incidents_and_recent_executions(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    healthy = create_monitor(auth_client, name="Healthy job").json()
    failed = create_monitor(auth_client, name="Failed job").json()
    late = create_monitor(auth_client, name="Late job").json()
    paused = create_monitor(auth_client, name="Paused job").json()
    pending = create_monitor(auth_client, name="Pending job").json()

    _send(auth_client, healthy, "success", {"duration_ms": 42})
    _send(auth_client, failed, "fail", {"message": "boom"})
    started = _send(auth_client, late, "start")
    _make_due(database, late["id"])
    _run_sweep(test_settings)
    pause_response = auth_client.post(
        f"/api/v1/monitors/{paused['id']}/pause",
        headers=csrf_headers(auth_client),
    )
    assert pause_response.status_code == 200

    response = auth_client.get("/api/v1/dashboard/summary")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["counts"] == {
        "total": 5,
        "healthy": 1,
        "late": 1,
        "failed": 1,
        "pending": 1,
        "paused": 1,
    }
    assert body["active_incidents"] == 2

    recent = body["recent_executions"]
    assert len(recent) == 3
    by_id = {item["execution_id"]: item for item in recent}
    assert by_id[started["execution_id"]]["status"] == "abandoned"
    assert by_id[started["execution_id"]]["monitor_name"] == "Late job"
    assert by_id[started["execution_id"]]["monitor_id"] == late["id"]
    assert by_id[started["execution_id"]]["completed_at"] is not None
    assert by_id[started["execution_id"]]["failure_message"] == "Missed deadline"
    assert "duration_ms" in by_id[started["execution_id"]]

    statuses = {item["monitor_name"]: item["status"] for item in recent}
    assert statuses == {
        "Healthy job": "succeeded",
        "Failed job": "failed",
        "Late job": "abandoned",
    }
    for item in recent:
        assert set(item) == {
            "execution_id",
            "monitor_id",
            "monitor_name",
            "status",
            "started_at",
            "completed_at",
            "duration_ms",
            "failure_message",
            "last_heartbeat_at",
        }
    for monitor in (healthy, failed, late, paused, pending):
        token = monitor["heartbeat_url"].rsplit("/", 1)[-1]
        assert token not in response.text
        assert "heartbeat_url" not in response.text

    timestamps = [_parse_datetime(item["started_at"]) for item in recent]
    assert timestamps == sorted(timestamps, reverse=True)


def test_dashboard_recent_executions_are_capped_and_tenant_scoped(
    auth_client: TestClient,
    client_factory: Callable[[Settings | None], TestClient],
) -> None:
    assert register(auth_client).status_code == 201
    first = create_monitor(auth_client, name="Owner first").json()
    second = create_monitor(auth_client, name="Owner second").json()
    latest_execution_id = ""
    for index in range(12):
        _send(auth_client, first, "success", {"duration_ms": index})
        latest_execution_id = _send(auth_client, second, "success", {"duration_ms": index})[
            "execution_id"
        ]

    owner_summary = auth_client.get("/api/v1/dashboard/summary").json()
    recent = owner_summary["recent_executions"]
    assert len(recent) == 20
    assert recent[0]["execution_id"] == latest_execution_id
    assert len({item["execution_id"] for item in recent}) == 20
    assert {item["monitor_name"] for item in recent} == {"Owner first", "Owner second"}
    timestamps = [_parse_datetime(item["started_at"]) for item in recent]
    assert timestamps == sorted(timestamps, reverse=True)
    assert first["heartbeat_url"] not in str(owner_summary)
    assert second["heartbeat_url"] not in str(owner_summary)

    other = client_factory()
    assert register(other, email=OTHER_EMAIL).status_code == 201
    foreign = create_monitor(other, name="Other tenant").json()
    _send(other, foreign, "fail", {"message": "foreign failure"})

    other_summary = other.get("/api/v1/dashboard/summary").json()
    assert other_summary["counts"]["total"] == 1
    assert other_summary["counts"]["failed"] == 1
    assert other_summary["active_incidents"] == 1
    assert len(other_summary["recent_executions"]) == 1
    assert other_summary["recent_executions"][0]["monitor_name"] == "Other tenant"
    assert foreign["id"] not in [item["monitor_id"] for item in owner_summary["recent_executions"]]

    refreshed_owner = auth_client.get("/api/v1/dashboard/summary").json()
    assert refreshed_owner["counts"]["total"] == 2
    assert refreshed_owner["active_incidents"] == 0
    assert all(
        item["monitor_name"] != "Other tenant" for item in refreshed_owner["recent_executions"]
    )
    assert foreign["id"] not in str(refreshed_owner)
