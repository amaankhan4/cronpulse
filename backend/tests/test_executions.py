import uuid
from collections.abc import Callable
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from tests.auth_helpers import register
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


def test_execution_history_cursor_pagination_order_and_status_filter(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    monitor_id = created["id"]
    token = created["heartbeat_url"].rsplit("/", 1)[-1]

    for _ in range(5):
        execution_id = str(uuid.uuid4())
        response = auth_client.post(
            f"/api/v1/hb/{token}/success",
            json={"execution_id": execution_id},
        )
        assert response.status_code == 200
    failed_id = str(uuid.uuid4())
    failed = auth_client.post(
        f"/api/v1/hb/{token}/fail",
        json={"execution_id": failed_id, "message": "boom"},
    )
    assert failed.status_code == 200

    with database() as connection:
        # Force identical timestamps to prove the internal execution ID is the tie-breaker.
        connection.execute(
            "UPDATE executions SET started_at = '2026-12-16 12:00:00+00', "
            "completed_at = '2026-12-16 12:00:00+00' WHERE monitor_id = %s",
            (uuid.UUID(monitor_id),),
        )
        expected_order = [
            str(row[0])
            for row in connection.execute(
                "SELECT execution_id FROM executions ORDER BY id DESC"
            ).fetchall()
        ]

    assert len(expected_order) == 6
    assert expected_order[0] == failed_id

    seen: list[str] = []
    cursor: str | None = None
    while True:
        params: dict[str, Any] = {"limit": 2}
        if cursor is not None:
            params["cursor"] = cursor
        response = auth_client.get(
            f"/api/v1/monitors/{monitor_id}/executions",
            params=params,
        )
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        body = response.json()
        seen.extend(item["execution_id"] for item in body["items"])
        cursor = body["next_cursor"]
        if cursor is None:
            break

    assert seen == expected_order

    failed_only = auth_client.get(
        f"/api/v1/monitors/{monitor_id}/executions",
        params={"status": "failed", "limit": 100},
    )
    assert failed_only.status_code == 200
    assert [item["execution_id"] for item in failed_only.json()["items"]] == [failed_id]
    assert failed_only.json()["next_cursor"] is None

    empty_filter = auth_client.get(
        f"/api/v1/monitors/{monitor_id}/executions",
        params={"status": "running"},
    )
    assert empty_filter.status_code == 200
    assert empty_filter.json() == {"items": [], "next_cursor": None}


def test_execution_history_validation_tenant_isolation_and_secret_safety(
    auth_client: TestClient,
    client_factory: Callable[[Settings | None], TestClient],
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    monitor_id = created["id"]
    token = created["heartbeat_url"].rsplit("/", 1)[-1]
    _send(auth_client, created, "success", {"execution_id": str(uuid.uuid4())})

    valid = auth_client.get(f"/api/v1/monitors/{monitor_id}/executions")
    assert valid.status_code == 200
    assert token not in valid.text
    assert created["heartbeat_url"] not in valid.text
    assert "heartbeat_token_hash" not in valid.text

    invalid_cursor = auth_client.get(
        f"/api/v1/monitors/{monitor_id}/executions",
        params={"cursor": "not-a-cursor"},
    )
    assert invalid_cursor.status_code == 400
    assert invalid_cursor.json()["error"]["code"] == "invalid_cursor"

    for params in (
        {"limit": 0},
        {"limit": 101},
        {"status": "paused"},
        {"cursor": ""},
    ):
        response = auth_client.get(
            f"/api/v1/monitors/{monitor_id}/executions",
            params=params,
        )
        assert response.status_code in {400, 422}, params

    # A different authenticated tenant cannot distinguish the monitor from a missing one.
    second = client_factory()
    assert register(second, email="other@example.com").status_code == 201
    foreign = second.get(f"/api/v1/monitors/{monitor_id}/executions")
    assert foreign.status_code == 404
    assert foreign.json()["error"]["code"] == "monitor_not_found"
    assert token not in foreign.text


def test_seven_day_stats_aggregate_terminal_executions_for_list_and_detail(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    monitor_id = created["id"]

    old_success = str(uuid.uuid4())
    old_fail = str(uuid.uuid4())
    abandoned_id = str(uuid.uuid4())
    recent_success = str(uuid.uuid4())
    recent_fail = str(uuid.uuid4())
    running_id = str(uuid.uuid4())
    _send(auth_client, created, "success", {"execution_id": old_success})
    _send(auth_client, created, "fail", {"execution_id": old_fail, "message": "old"})
    _send(auth_client, created, "start", {"execution_id": abandoned_id})
    _send(auth_client, created, "success", {"execution_id": recent_success})
    _send(auth_client, created, "fail", {"execution_id": recent_fail, "message": "new"})
    _send(auth_client, created, "start", {"execution_id": running_id})

    with database() as connection:
        connection.execute(
            "UPDATE executions SET started_at = started_at - interval '8 days', "
            "completed_at = completed_at - interval '8 days' "
            "WHERE execution_id = ANY(%s::uuid[])",
            ([old_success, old_fail],),
        )
        connection.execute(
            "UPDATE executions SET status = 'abandoned', completed_at = now(), "
            "duration_ms = 50, failure_message = 'Missed deadline' "
            "WHERE execution_id = %s",
            (uuid.UUID(abandoned_id),),
        )

    expected_stats = {
        "success_rate_7d": round(1 / 3, 4),
        "succeeded_7d": 1,
        "failed_7d": 1,
        "abandoned_7d": 1,
        "missed_incidents_7d": 0,
    }
    detail = auth_client.get(f"/api/v1/monitors/{monitor_id}")
    assert detail.status_code == 200
    assert detail.json()["stats"] == expected_stats

    listed = auth_client.get("/api/v1/monitors")
    assert listed.status_code == 200
    assert listed.json()["items"][0]["stats"] == expected_stats

    # Count only terminal rows started in the last seven days; running runs do not count.
    history = auth_client.get(
        f"/api/v1/monitors/{monitor_id}/executions",
        params={"limit": 100},
    ).json()
    assert len(history["items"]) == 6
    assert any(item["status"] == "running" for item in history["items"])


def test_execution_database_constraints(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    monitor_id = uuid.UUID(created["id"])
    execution_id = uuid.uuid4()
    response = auth_client.post(
        created["heartbeat_url"] + "/start",
        json={"execution_id": str(execution_id)},
    )
    assert response.status_code == 200

    with database() as connection:
        with pytest.raises(psycopg.errors.UniqueViolation):
            connection.execute(
                "INSERT INTO executions (monitor_id, execution_id, status, started_at, "
                "last_heartbeat_at) VALUES (%s, %s, 'running', now(), now())",
                (monitor_id, execution_id),
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            connection.execute(
                "INSERT INTO executions (monitor_id, execution_id, status, started_at, "
                "completed_at, last_heartbeat_at) "
                "VALUES (%s, %s, 'running', now(), now(), now())",
                (monitor_id, uuid.uuid4()),
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            connection.execute(
                "INSERT INTO executions (monitor_id, execution_id, status, started_at, "
                "completed_at, failure_message, last_heartbeat_at) "
                "VALUES (%s, %s, 'succeeded', now(), now(), 'not allowed', now())",
                (monitor_id, uuid.uuid4()),
            )


def test_start_does_not_change_late_or_failed_status_or_deadline(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client, interval_seconds=3600, grace_seconds=300).json()
    monitor_id = created["id"]

    for status in ("late", "failed"):
        with database() as connection:
            connection.execute(
                "UPDATE monitors SET status = %s, status_changed_at = now(), updated_at = now() "
                "WHERE id = %s",
                (status, monitor_id),
            )
        before = auth_client.get(f"/api/v1/monitors/{monitor_id}").json()
        execution_id = str(uuid.uuid4())
        response = auth_client.post(
            created["heartbeat_url"] + "/start",
            json={"execution_id": execution_id},
        )
        assert response.status_code == 200
        assert response.json()["monitor_status"] == status
        after = auth_client.get(f"/api/v1/monitors/{monitor_id}").json()
        assert after["status"] == status
        assert after["next_due_at"] == before["next_due_at"]
        assert after["status_changed_at"] == before["status_changed_at"]
        assert after["last_heartbeat_at"] is not None
        history = auth_client.get(
            f"/api/v1/monitors/{monitor_id}/executions",
            params={"status": "running"},
        ).json()["items"]
        assert any(item["execution_id"] == execution_id for item in history)
