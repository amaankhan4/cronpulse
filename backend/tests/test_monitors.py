import hashlib
import logging
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.core.logging import JsonFormatter
from tests.auth_helpers import csrf_headers, register
from tests.monitor_helpers import create_monitor, monitor_payload

EMPTY_STATS = {
    "success_rate_7d": None,
    "succeeded_7d": 0,
    "failed_7d": 0,
    "abandoned_7d": 0,
    "missed_incidents_7d": 0,
}


def _parse_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _token_from_url(url: str) -> str:
    token = url.rsplit("/", 1)[-1]
    assert token.startswith("cp_hb_")
    return token


def test_create_monitor_returns_one_time_url_and_stores_only_hash(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201

    response = create_monitor(
        auth_client,
        name="  Nightly backup  ",
        description="  Copies database  ",
        interval_seconds=3600,
        grace_seconds=300,
        alerts_enabled=False,
    )

    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["name"] == "Nightly backup"
    assert body["description"] == "Copies database"
    assert body["interval_seconds"] == 3600
    assert body["grace_seconds"] == 300
    assert body["alerts_enabled"] is False
    assert body["allowed_source_cidrs"] == []
    assert body["status"] == "pending"
    assert body["paused_at"] is None
    assert body["next_due_at"] is not None
    assert body["last_heartbeat_at"] is None
    assert body["stats"] == EMPTY_STATS
    assert "heartbeat_token_hash" not in body
    assert "last_alert_enqueued_at" not in body

    heartbeat_url = body["heartbeat_url"]
    assert heartbeat_url.startswith("http://localhost:8000/api/v1/hb/cp_hb_")
    token = _token_from_url(heartbeat_url)

    created_at = _parse_datetime(body["created_at"])
    next_due_at = _parse_datetime(body["next_due_at"])
    assert created_at.tzinfo is not None
    assert (next_due_at - created_at).total_seconds() == 3900
    assert _parse_datetime(body["updated_at"]) == created_at
    assert _parse_datetime(body["status_changed_at"]) == created_at

    with database() as connection:
        row = connection.execute(
            "SELECT heartbeat_token_hash FROM monitors WHERE id = %s",
            (uuid.UUID(body["id"]),),
        ).fetchone()
        row_json = connection.execute(
            "SELECT row_to_json(m)::text FROM monitors m WHERE id = %s",
            (uuid.UUID(body["id"]),),
        ).fetchone()[0]

    stored_hash = bytes(row[0])
    assert len(stored_hash) == 32
    assert stored_hash == hashlib.sha256(token.encode("utf-8")).digest()
    assert token.encode("utf-8") not in stored_hash
    assert token not in row_json


def test_create_monitor_defaults(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201

    response = create_monitor(auth_client)

    assert response.status_code == 201
    body = response.json()
    assert body["alerts_enabled"] is True
    assert body["description"] is None
    assert body["status"] == "pending"


def test_list_and_detail_never_return_heartbeat_secret(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    token = _token_from_url(created["heartbeat_url"])
    monitor_id = created["id"]

    detail = auth_client.get(f"/api/v1/monitors/{monitor_id}")
    listed = auth_client.get("/api/v1/monitors")

    assert detail.status_code == 200
    assert detail.headers["cache-control"] == "no-store"
    detail_body = detail.json()
    assert detail_body["id"] == monitor_id
    assert detail_body["stats"] == EMPTY_STATS
    assert "heartbeat_url" not in detail_body
    assert "heartbeat_token_hash" not in detail_body
    assert token not in detail.text
    assert created["heartbeat_url"] not in detail.text

    assert listed.status_code == 200
    assert listed.headers["cache-control"] == "no-store"
    list_body = listed.json()
    assert list_body["next_cursor"] is None
    assert [item["id"] for item in list_body["items"]] == [monitor_id]
    item = list_body["items"][0]
    assert "heartbeat_url" not in item
    assert "heartbeat_token_hash" not in item
    assert token not in listed.text
    assert created["heartbeat_url"] not in listed.text


def test_patch_monitor_updates_fields_without_resetting_deadline(
    auth_client: TestClient,
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client, description="Original description").json()
    monitor_id = created["id"]

    response = auth_client.patch(
        f"/api/v1/monitors/{monitor_id}",
        json={"name": "  Renamed  ", "description": "  New description  ", "alerts_enabled": False},
        headers=csrf_headers(auth_client),
    )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["name"] == "Renamed"
    assert body["description"] == "New description"
    assert body["alerts_enabled"] is False
    assert body["interval_seconds"] == created["interval_seconds"]
    assert body["grace_seconds"] == created["grace_seconds"]
    assert body["next_due_at"] == created["next_due_at"]
    assert _parse_datetime(body["updated_at"]) >= _parse_datetime(created["updated_at"])
    assert "heartbeat_url" not in body
    assert "heartbeat_token_hash" not in body

    cleared = auth_client.patch(
        f"/api/v1/monitors/{monitor_id}",
        json={"description": "   "},
        headers=csrf_headers(auth_client),
    )
    assert cleared.status_code == 200
    assert cleared.json()["description"] is None
    assert cleared.json()["name"] == "Renamed"


def test_patch_source_cidrs_normalizes_replaces_and_clears(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    monitor_id = created["id"]

    updated = auth_client.patch(
        f"/api/v1/monitors/{monitor_id}",
        json={"allowed_source_cidrs": [" 198.51.100.9/24 ", "198.51.100.0/24", "2001:db8::/32"]},
        headers=csrf_headers(auth_client),
    )
    assert updated.status_code == 200
    assert updated.json()["allowed_source_cidrs"] == ["198.51.100.0/24", "2001:db8::/32"]

    cleared = auth_client.patch(
        f"/api/v1/monitors/{monitor_id}",
        json={"allowed_source_cidrs": []},
        headers=csrf_headers(auth_client),
    )
    assert cleared.status_code == 200
    assert cleared.json()["allowed_source_cidrs"] == []


def test_patch_schedule_resets_deadline_for_active_monitor(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client, interval_seconds=3600, grace_seconds=300).json()
    monitor_id = created["id"]

    response = auth_client.patch(
        f"/api/v1/monitors/{monitor_id}",
        json={"interval_seconds": 600, "grace_seconds": 120},
        headers=csrf_headers(auth_client),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["interval_seconds"] == 600
    assert body["grace_seconds"] == 120
    updated_at = _parse_datetime(body["updated_at"])
    next_due_at = _parse_datetime(body["next_due_at"])
    assert (next_due_at - updated_at).total_seconds() == 720
    assert body["next_due_at"] != created["next_due_at"]


def test_create_validation_rejects_invalid_payloads(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201
    headers = csrf_headers(auth_client)
    secret_marker = "cp_hb_validation-secret-should-not-be-echoed"
    invalid_payloads: list[Any] = [
        {},
        [],
        {"interval_seconds": 60, "grace_seconds": 0},
        monitor_payload(name=""),
        monitor_payload(name="   "),
        monitor_payload(name="x" * 101),
        monitor_payload(name="bad\x00name"),
        monitor_payload(description="x" * 1001),
        monitor_payload(description="bad\x00description"),
        monitor_payload(description=123),
        monitor_payload(interval_seconds=9),
        monitor_payload(interval_seconds=2_592_001),
        monitor_payload(interval_seconds=0),
        monitor_payload(interval_seconds="60"),
        monitor_payload(interval_seconds=60.5),
        monitor_payload(interval_seconds=True),
        monitor_payload(interval_seconds=None),
        monitor_payload(grace_seconds=-1),
        monitor_payload(grace_seconds=604_801),
        monitor_payload(grace_seconds="0"),
        monitor_payload(grace_seconds=False),
        monitor_payload(alerts_enabled="true"),
        monitor_payload(alerts_enabled=1),
        monitor_payload(alerts_enabled=None),
        monitor_payload(allowed_source_cidrs="203.0.113.0/24"),
        monitor_payload(allowed_source_cidrs=["not-a-cidr"]),
        monitor_payload(allowed_source_cidrs=[""]),
        monitor_payload(allowed_source_cidrs=["203.0.113.0/24\x00"]),
        monitor_payload(allowed_source_cidrs=[123]),
        monitor_payload(allowed_source_cidrs=[f"203.0.{index}.0/24" for index in range(51)]),
        monitor_payload(heartbeat_url=secret_marker),
        monitor_payload(heartbeat_token_hash=secret_marker),
        monitor_payload(status="healthy"),
    ]

    for payload in invalid_payloads:
        response = auth_client.post("/api/v1/monitors", json=payload, headers=headers)
        assert response.status_code == 422, payload
        error = response.json()["error"]
        assert error["code"] == "validation_error", payload
        assert error["request_id"]
        assert secret_marker not in response.text

    listed = auth_client.get("/api/v1/monitors")
    assert listed.status_code == 200
    assert listed.json() == {"items": [], "next_cursor": None}


def test_patch_validation_rejects_invalid_payloads(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    monitor_id = created["id"]
    headers = csrf_headers(auth_client)
    invalid_payloads: list[Any] = [
        {},
        [],
        {"name": None},
        {"name": ""},
        {"name": "   "},
        {"name": "x" * 101},
        {"name": "bad\x00name"},
        {"description": "x" * 1001},
        {"description": "bad\x00description"},
        {"interval_seconds": None},
        {"interval_seconds": 9},
        {"interval_seconds": 2_592_001},
        {"interval_seconds": "60"},
        {"interval_seconds": True},
        {"grace_seconds": None},
        {"grace_seconds": -1},
        {"grace_seconds": 604_801},
        {"alerts_enabled": None},
        {"alerts_enabled": "false"},
        {"allowed_source_cidrs": None},
        {"allowed_source_cidrs": "203.0.113.0/24"},
        {"allowed_source_cidrs": ["not-a-cidr"]},
        {"allowed_source_cidrs": [""]},
        {"allowed_source_cidrs": ["203.0.113.0/24\x00"]},
        {"allowed_source_cidrs": [123]},
        {"allowed_source_cidrs": [f"203.0.{index}.0/24" for index in range(51)]},
        {"heartbeat_url": "not-allowed"},
        {"heartbeat_token_hash": "not-allowed"},
        {"status": "healthy"},
    ]

    for payload in invalid_payloads:
        response = auth_client.patch(
            f"/api/v1/monitors/{monitor_id}",
            json=payload,
            headers=headers,
        )
        assert response.status_code == 422, payload
        error = response.json()["error"]
        assert error["code"] == "validation_error", payload
        assert error["request_id"]

    detail = auth_client.get(f"/api/v1/monitors/{monitor_id}").json()
    assert detail["name"] == created["name"]
    assert detail["interval_seconds"] == created["interval_seconds"]
    assert detail["grace_seconds"] == created["grace_seconds"]
    assert detail["alerts_enabled"] is True
    assert detail["next_due_at"] == created["next_due_at"]


def test_rotate_heartbeat_reveals_new_url_once_and_replaces_hash(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    monitor_id = created["id"]
    old_token = _token_from_url(created["heartbeat_url"])
    old_hash = hashlib.sha256(old_token.encode("utf-8")).digest()

    response = auth_client.post(
        f"/api/v1/monitors/{monitor_id}/rotate-heartbeat",
        headers=csrf_headers(auth_client),
    )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["id"] == monitor_id
    assert "heartbeat_token_hash" not in body
    assert created["heartbeat_url"] not in response.text
    new_url = body["heartbeat_url"]
    new_token = _token_from_url(new_url)
    assert new_url != created["heartbeat_url"]
    assert new_token != old_token
    new_hash = hashlib.sha256(new_token.encode("utf-8")).digest()

    with database() as connection:
        stored = connection.execute(
            "SELECT heartbeat_token_hash FROM monitors WHERE id = %s",
            (uuid.UUID(monitor_id),),
        ).fetchone()[0]
        old_hash_count = connection.execute(
            "SELECT count(*) FROM monitors WHERE heartbeat_token_hash = %s",
            (old_hash,),
        ).fetchone()[0]

    assert bytes(stored) == new_hash
    assert bytes(stored) != old_hash
    assert old_hash_count == 0

    detail = auth_client.get(f"/api/v1/monitors/{monitor_id}")
    assert new_token not in detail.text
    assert "heartbeat_url" not in detail.json()


def test_delete_monitor_removes_row_and_returns_204(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201
    first = create_monitor(auth_client, name="First").json()
    second = create_monitor(auth_client, name="Second").json()
    headers = csrf_headers(auth_client)

    response = auth_client.delete(f"/api/v1/monitors/{first['id']}", headers=headers)

    assert response.status_code == 204
    assert response.headers["cache-control"] == "no-store"
    assert response.content == b""
    missing = auth_client.get(f"/api/v1/monitors/{first['id']}")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "monitor_not_found"
    second_delete = auth_client.delete(f"/api/v1/monitors/{first['id']}", headers=headers)
    assert second_delete.status_code == 404

    listed = auth_client.get("/api/v1/monitors").json()
    assert [item["id"] for item in listed["items"]] == [second["id"]]


def test_monitor_routes_require_session(auth_client: TestClient) -> None:
    monitor_id = uuid.uuid4()
    cases = [
        ("GET", "/api/v1/monitors", None),
        ("POST", "/api/v1/monitors", monitor_payload()),
        ("GET", f"/api/v1/monitors/{monitor_id}", None),
        ("PATCH", f"/api/v1/monitors/{monitor_id}", {"name": "New"}),
        ("POST", f"/api/v1/monitors/{monitor_id}/pause", None),
        ("POST", f"/api/v1/monitors/{monitor_id}/resume", None),
        ("POST", f"/api/v1/monitors/{monitor_id}/rotate-heartbeat", None),
        ("DELETE", f"/api/v1/monitors/{monitor_id}", None),
        ("GET", f"/api/v1/monitors/{monitor_id}/executions", None),
    ]
    for method, path, payload in cases:
        response = auth_client.request(method, path, json=payload)
        assert response.status_code == 401, (method, path)
        assert response.json()["error"]["code"] == "unauthenticated"

    assert auth_client.get("/api/v1/monitors").status_code == 401


def test_monitor_unsafe_routes_require_csrf_and_valid_origin(
    auth_client: TestClient,
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    monitor_id = created["id"]
    valid_headers = csrf_headers(auth_client)
    bad_headers = {"X-CSRF-Token": "not-the-cookie-value"}

    unsafe_requests = [
        ("POST", "/api/v1/monitors", monitor_payload(name="CSRF blocked")),
        ("PATCH", f"/api/v1/monitors/{monitor_id}", {"name": "CSRF blocked"}),
        ("POST", f"/api/v1/monitors/{monitor_id}/pause", None),
        ("POST", f"/api/v1/monitors/{monitor_id}/resume", None),
        ("POST", f"/api/v1/monitors/{monitor_id}/rotate-heartbeat", None),
        ("DELETE", f"/api/v1/monitors/{monitor_id}", None),
    ]
    for method, path, payload in unsafe_requests:
        missing = auth_client.request(method, path, json=payload)
        wrong = auth_client.request(method, path, json=payload, headers=bad_headers)
        assert missing.status_code == 403, (method, path)
        assert wrong.status_code == 403, (method, path)
        assert missing.json()["error"]["code"] == "csrf_failed"
        assert wrong.json()["error"]["code"] == "csrf_failed"

    evil_origin = auth_client.post(
        "/api/v1/monitors",
        json=monitor_payload(name="Origin blocked"),
        headers={**valid_headers, "Origin": "https://evil.example"},
    )
    assert evil_origin.status_code == 403
    assert evil_origin.json()["error"]["code"] == "origin_not_allowed"

    detail = auth_client.get(f"/api/v1/monitors/{monitor_id}")
    assert detail.status_code == 200
    assert detail.json()["name"] == created["name"]
    assert detail.json()["status"] == "pending"
    listed = auth_client.get("/api/v1/monitors").json()
    assert [item["id"] for item in listed["items"]] == [monitor_id]


def test_heartbeat_secret_is_never_logged(
    auth_client: TestClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    assert register(auth_client).status_code == 201
    headers = csrf_headers(auth_client)

    created = create_monitor(auth_client).json()
    monitor_id = created["id"]
    first_token = _token_from_url(created["heartbeat_url"])
    assert auth_client.get("/api/v1/monitors").status_code == 200
    assert auth_client.get(f"/api/v1/monitors/{monitor_id}").status_code == 200
    assert (
        auth_client.patch(
            f"/api/v1/monitors/{monitor_id}",
            json={"name": "Updated name"},
            headers=headers,
        ).status_code
        == 200
    )
    assert (
        auth_client.post(f"/api/v1/monitors/{monitor_id}/pause", headers=headers).status_code == 200
    )
    assert (
        auth_client.post(f"/api/v1/monitors/{monitor_id}/resume", headers=headers).status_code
        == 200
    )
    rotated = auth_client.post(
        f"/api/v1/monitors/{monitor_id}/rotate-heartbeat",
        headers=headers,
    )
    assert rotated.status_code == 200
    second_token = _token_from_url(rotated.json()["heartbeat_url"])
    assert auth_client.delete(f"/api/v1/monitors/{monitor_id}", headers=headers).status_code == 204

    raw_logs = "\n".join(f"{record.getMessage()} {record.__dict__}" for record in caplog.records)
    formatted_logs = "\n".join(
        JsonFormatter(service="api").format(record) for record in caplog.records
    )
    for token in (first_token, second_token):
        assert token not in raw_logs
        assert token not in formatted_logs
    assert "heartbeat_url" not in raw_logs


def test_database_constraints_enforce_monitor_invariants(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    monitor_id = uuid.UUID(created["id"])

    with database() as connection:
        with pytest.raises(psycopg.errors.CheckViolation):
            connection.execute(
                "UPDATE monitors SET interval_seconds = 9 WHERE id = %s",
                (monitor_id,),
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            connection.execute(
                "UPDATE monitors SET status = 'paused' WHERE id = %s",
                (monitor_id,),
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            connection.execute(
                "UPDATE monitors SET name = '   ' WHERE id = %s",
                (monitor_id,),
            )
