import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.services.incidents import should_enqueue_alert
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


def _parse_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def test_cooldown_policy_decision_boundaries() -> None:
    now = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    assert should_enqueue_alert(
        alerts_enabled=True,
        last_alert_enqueued_at=None,
        now=now,
        cooldown_seconds=300,
    )
    assert not should_enqueue_alert(
        alerts_enabled=False,
        last_alert_enqueued_at=None,
        now=now,
        cooldown_seconds=300,
    )
    assert should_enqueue_alert(
        alerts_enabled=True,
        last_alert_enqueued_at=now - timedelta(seconds=299),
        now=now,
        cooldown_seconds=0,
    )
    assert not should_enqueue_alert(
        alerts_enabled=True,
        last_alert_enqueued_at=now - timedelta(seconds=299),
        now=now,
        cooldown_seconds=300,
    )
    assert should_enqueue_alert(
        alerts_enabled=True,
        last_alert_enqueued_at=now - timedelta(seconds=300),
        now=now,
        cooldown_seconds=300,
    )


def test_failure_incident_cooldown_flapping_and_alerts_disabled(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    monitor_id = created["id"]

    _send(auth_client, created, "fail", {"message": "first failure"})
    first_incidents = auth_client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"]
    assert len(first_incidents) == 1
    first = first_incidents[0]
    assert first["kind"] == "failure"
    assert first["resolved_at"] is None
    assert first["resolution"] is None
    assert first["alert_enqueued_at"] is not None
    with database() as connection:
        first_alert_at = connection.execute(
            "SELECT last_alert_enqueued_at FROM monitors WHERE id = %s",
            (uuid.UUID(monitor_id),),
        ).fetchone()[0]
    assert first_alert_at is not None

    _send(auth_client, created, "fail", {"message": "second failure"})
    repeated = auth_client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"]
    assert len(repeated) == 1
    assert repeated[0]["id"] == first["id"]
    assert repeated[0]["alert_enqueued_at"] == first["alert_enqueued_at"]
    with database() as connection:
        repeated_alert_at = connection.execute(
            "SELECT last_alert_enqueued_at FROM monitors WHERE id = %s",
            (uuid.UUID(monitor_id),),
        ).fetchone()[0]
    assert repeated_alert_at == first_alert_at

    _send(auth_client, created, "success")
    recovered = auth_client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"]
    assert len(recovered) == 1
    assert recovered[0]["resolution"] == "recovered"
    assert recovered[0]["resolved_at"] is not None

    _send(auth_client, created, "fail", {"message": "flapping failure"})
    flapping = auth_client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"]
    assert len(flapping) == 2
    assert flapping[0]["id"] != first["id"]
    assert flapping[0]["resolved_at"] is None
    assert flapping[0]["alert_enqueued_at"] is None
    assert flapping[1]["id"] == first["id"]
    with database() as connection:
        last_alert = connection.execute(
            "SELECT last_alert_enqueued_at FROM monitors WHERE id = %s",
            (uuid.UUID(monitor_id),),
        ).fetchone()[0]
    assert last_alert == first_alert_at

    # A silent incident stays silent even after alerts are enabled mid-incident.
    alerts_off = create_monitor(
        auth_client,
        name="Alerts off",
        alerts_enabled=False,
    ).json()
    _send(auth_client, alerts_off, "fail")
    off_incident = auth_client.get(f"/api/v1/monitors/{alerts_off['id']}/incidents").json()[
        "items"
    ][0]
    assert off_incident["alert_enqueued_at"] is None
    enabled = auth_client.patch(
        f"/api/v1/monitors/{alerts_off['id']}",
        json={"alerts_enabled": True},
        headers=csrf_headers(auth_client),
    )
    assert enabled.status_code == 200
    _send(auth_client, alerts_off, "fail", {"message": "still same incident"})
    still_silent = auth_client.get(f"/api/v1/monitors/{alerts_off['id']}/incidents").json()["items"]
    assert len(still_silent) == 1
    assert still_silent[0]["id"] == off_incident["id"]
    assert still_silent[0]["alert_enqueued_at"] is None
    with database() as connection:
        alert_at = connection.execute(
            "SELECT last_alert_enqueued_at FROM monitors WHERE id = %s",
            (uuid.UUID(alerts_off["id"]),),
        ).fetchone()[0]
    assert alert_at is None


def test_cooldown_zero_queues_each_new_incident(
    client_factory: Callable[[Settings | None], TestClient],
    test_settings: Settings,
) -> None:
    settings = test_settings.model_copy(update={"alert_cooldown_seconds": 0})
    client = client_factory(settings)
    assert register(client).status_code == 201
    created = create_monitor(client).json()
    monitor_id = created["id"]

    _send(client, created, "fail")
    _send(client, created, "success")
    _send(client, created, "fail")

    incidents = client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"]
    assert len(incidents) == 2
    assert all(item["alert_enqueued_at"] is not None for item in incidents)
    assert incidents[0]["alert_enqueued_at"] != incidents[1]["alert_enqueued_at"]


def test_pause_closes_open_incident_as_paused_and_delete_cascades(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    monitor_id = created["id"]
    _send(auth_client, created, "fail")
    open_incident = auth_client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"][0]
    assert open_incident["resolved_at"] is None

    paused = auth_client.post(
        f"/api/v1/monitors/{monitor_id}/pause",
        headers=csrf_headers(auth_client),
    )
    assert paused.status_code == 200
    incident = auth_client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"][0]
    assert incident["resolution"] == "paused"
    assert incident["resolved_at"] is not None
    assert incident["alert_enqueued_at"] == open_incident["alert_enqueued_at"]

    # Heartbeats while paused do not reopen or modify the incident.
    _send(auth_client, created, "fail", {"message": "paused failure"})
    after_paused = auth_client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"]
    assert len(after_paused) == 1
    assert after_paused[0]["resolution"] == "paused"

    deleted = auth_client.delete(
        f"/api/v1/monitors/{monitor_id}",
        headers=csrf_headers(auth_client),
    )
    assert deleted.status_code == 204
    with database() as connection:
        remaining = connection.execute(
            "SELECT count(*) FROM incidents WHERE monitor_id = %s",
            (uuid.UUID(monitor_id),),
        ).fetchone()[0]
    assert remaining == 0


def test_incident_history_pagination_validation_and_tenant_isolation(
    auth_client: TestClient,
    client_factory: Callable[[Settings | None], TestClient],
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    monitor_id = created["id"]
    token = created["heartbeat_url"].rsplit("/", 1)[-1]

    for message in ("one", "two", "three"):
        _send(auth_client, created, "fail", {"message": message})
        _send(auth_client, created, "success")

    with database() as connection:
        connection.execute(
            "UPDATE incidents SET opened_at = now() - interval '1 hour', "
            "resolved_at = CASE WHEN resolved_at IS NULL THEN NULL "
            "ELSE now() - interval '30 minutes' END WHERE monitor_id = %s",
            (uuid.UUID(monitor_id),),
        )
        expected_ids = [
            row[0]
            for row in connection.execute(
                "SELECT id FROM incidents WHERE monitor_id = %s ORDER BY id DESC",
                (uuid.UUID(monitor_id),),
            ).fetchall()
        ]
    assert len(expected_ids) == 3

    seen: list[int] = []
    cursor: str | None = None
    while True:
        params: dict[str, Any] = {"limit": 2}
        if cursor is not None:
            params["cursor"] = cursor
        response = auth_client.get(
            f"/api/v1/monitors/{monitor_id}/incidents",
            params=params,
        )
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert token not in response.text
        assert created["heartbeat_url"] not in response.text
        body = response.json()
        seen.extend(item["id"] for item in body["items"])
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert seen == expected_ids
    assert [
        item["resolution"]
        for item in auth_client.get(
            f"/api/v1/monitors/{monitor_id}/incidents",
            params={"limit": 100},
        ).json()["items"]
    ] == ["recovered", "recovered", "recovered"]

    invalid_cursor = auth_client.get(
        f"/api/v1/monitors/{monitor_id}/incidents",
        params={"cursor": "bad-cursor"},
    )
    assert invalid_cursor.status_code == 400
    assert invalid_cursor.json()["error"]["code"] == "invalid_cursor"
    for params in ({"limit": 0}, {"limit": 101}, {"cursor": ""}):
        response = auth_client.get(
            f"/api/v1/monitors/{monitor_id}/incidents",
            params=params,
        )
        assert response.status_code in {400, 422}, params

    anonymous = client_factory()
    unauthenticated = anonymous.get(f"/api/v1/monitors/{monitor_id}/incidents")
    assert unauthenticated.status_code == 401
    assert unauthenticated.json()["error"]["code"] == "unauthenticated"

    second = client_factory()
    assert register(second, email="other@example.com").status_code == 201
    foreign = second.get(f"/api/v1/monitors/{monitor_id}/incidents")
    assert foreign.status_code == 404
    assert foreign.json()["error"]["code"] == "monitor_not_found"
    assert token not in foreign.text

    missing = auth_client.get(f"/api/v1/monitors/{uuid.uuid4()}/incidents")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "monitor_not_found"


def test_incident_database_constraints(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    monitor_id = uuid.UUID(created["id"])
    now = datetime.now(UTC)

    with database() as connection:
        connection.execute(
            "INSERT INTO incidents (monitor_id, kind, opened_at) VALUES (%s, 'missed', %s)",
            (monitor_id, now),
        )
        with pytest.raises(psycopg.errors.UniqueViolation):
            connection.execute(
                "INSERT INTO incidents (monitor_id, kind, opened_at) VALUES (%s, 'failure', %s)",
                (monitor_id, now),
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            connection.execute(
                "INSERT INTO incidents (monitor_id, kind, opened_at, resolved_at, resolution) "
                "VALUES (%s, 'unknown', %s, %s, 'recovered')",
                (uuid.uuid4(), now, now),
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            connection.execute(
                "INSERT INTO incidents (monitor_id, kind, opened_at, resolved_at) "
                "VALUES (%s, 'failure', %s, %s)",
                (uuid.uuid4(), now, now),
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            connection.execute(
                "INSERT INTO incidents (monitor_id, kind, opened_at, resolution) "
                "VALUES (%s, 'failure', %s, 'paused')",
                (uuid.uuid4(), now),
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            connection.execute(
                "INSERT INTO incidents (monitor_id, kind, opened_at, resolved_at, resolution) "
                "VALUES (%s, 'failure', %s, %s, 'recovered')",
                (uuid.uuid4(), now, now - timedelta(seconds=1)),
            )
        connection.execute(
            "UPDATE incidents SET resolved_at = %s, resolution = 'paused' WHERE monitor_id = %s",
            (now + timedelta(seconds=1), monitor_id),
        )
        closed = connection.execute(
            "SELECT resolution FROM incidents WHERE monitor_id = %s",
            (monitor_id,),
        ).fetchall()
    assert closed == [("paused",)]

    listed = auth_client.get(f"/api/v1/monitors/{created['id']}/incidents").json()["items"]
    assert len(listed) == 1
    assert _parse_datetime(listed[0]["resolved_at"]) >= _parse_datetime(listed[0]["opened_at"])
