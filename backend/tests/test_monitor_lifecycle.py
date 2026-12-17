import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any

import psycopg
from fastapi.testclient import TestClient

from tests.auth_helpers import csrf_headers, register
from tests.monitor_helpers import create_monitor


def _parse_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def test_pause_and_resume_transitions(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client, interval_seconds=3600, grace_seconds=300).json()
    monitor_id = created["id"]
    headers = csrf_headers(auth_client)

    paused_response = auth_client.post(f"/api/v1/monitors/{monitor_id}/pause", headers=headers)

    assert paused_response.status_code == 200
    assert paused_response.headers["cache-control"] == "no-store"
    paused = paused_response.json()
    assert paused["status"] == "paused"
    assert paused["paused_at"] is not None
    assert paused["next_due_at"] is None
    paused_at = _parse_datetime(paused["paused_at"])
    assert _parse_datetime(paused["status_changed_at"]) == paused_at
    assert _parse_datetime(paused["updated_at"]) == paused_at
    assert "heartbeat_url" not in paused
    assert "heartbeat_token_hash" not in paused

    paused_again = auth_client.post(f"/api/v1/monitors/{monitor_id}/pause", headers=headers)
    assert paused_again.status_code == 409
    assert paused_again.json()["error"]["code"] == "monitor_already_paused"
    unchanged = auth_client.get(f"/api/v1/monitors/{monitor_id}").json()
    assert unchanged["paused_at"] == paused["paused_at"]

    resumed_response = auth_client.post(f"/api/v1/monitors/{monitor_id}/resume", headers=headers)

    assert resumed_response.status_code == 200
    assert resumed_response.headers["cache-control"] == "no-store"
    resumed = resumed_response.json()
    assert resumed["status"] == "pending"
    assert resumed["paused_at"] is None
    assert resumed["next_due_at"] is not None
    resumed_updated_at = _parse_datetime(resumed["updated_at"])
    assert _parse_datetime(resumed["status_changed_at"]) == resumed_updated_at
    assert (_parse_datetime(resumed["next_due_at"]) - resumed_updated_at).total_seconds() == 3900

    resumed_again = auth_client.post(f"/api/v1/monitors/{monitor_id}/resume", headers=headers)
    assert resumed_again.status_code == 409
    assert resumed_again.json()["error"]["code"] == "monitor_not_paused"


def test_schedule_edit_while_paused_applies_on_resume(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client, interval_seconds=3600, grace_seconds=300).json()
    monitor_id = created["id"]
    headers = csrf_headers(auth_client)
    paused = auth_client.post(f"/api/v1/monitors/{monitor_id}/pause", headers=headers).json()

    patched = auth_client.patch(
        f"/api/v1/monitors/{monitor_id}",
        json={"interval_seconds": 600, "grace_seconds": 60},
        headers=headers,
    )

    assert patched.status_code == 200
    patched_body = patched.json()
    assert patched_body["status"] == "paused"
    assert patched_body["paused_at"] == paused["paused_at"]
    assert patched_body["next_due_at"] is None
    assert patched_body["interval_seconds"] == 600
    assert patched_body["grace_seconds"] == 60

    resumed = auth_client.post(f"/api/v1/monitors/{monitor_id}/resume", headers=headers).json()
    assert resumed["status"] == "pending"
    assert (
        _parse_datetime(resumed["next_due_at"]) - _parse_datetime(resumed["updated_at"])
    ).total_seconds() == 660


def test_schedule_edit_resets_only_pending_and_healthy_deadlines(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client, interval_seconds=3600, grace_seconds=300).json()
    monitor_id = created["id"]
    headers = csrf_headers(auth_client)

    with database() as connection:
        connection.execute(
            "UPDATE monitors SET status = 'healthy' WHERE id = %s",
            (uuid.UUID(monitor_id),),
        )
    healthy_update = auth_client.patch(
        f"/api/v1/monitors/{monitor_id}",
        json={"grace_seconds": 60},
        headers=headers,
    )
    assert healthy_update.status_code == 200
    healthy_body = healthy_update.json()
    assert (
        _parse_datetime(healthy_body["next_due_at"]) - _parse_datetime(healthy_body["updated_at"])
    ).total_seconds() == 3660

    with database() as connection:
        connection.execute(
            "UPDATE monitors SET status = 'late' WHERE id = %s",
            (uuid.UUID(monitor_id),),
        )
    late_before = auth_client.get(f"/api/v1/monitors/{monitor_id}").json()
    late_update = auth_client.patch(
        f"/api/v1/monitors/{monitor_id}",
        json={"interval_seconds": 600},
        headers=headers,
    )
    assert late_update.status_code == 200
    late_after = late_update.json()
    assert late_after["interval_seconds"] == 600
    assert late_after["grace_seconds"] == 60
    assert late_after["next_due_at"] == late_before["next_due_at"]

    with database() as connection:
        connection.execute(
            "UPDATE monitors SET status = 'failed' WHERE id = %s",
            (uuid.UUID(monitor_id),),
        )
    failed_before = auth_client.get(f"/api/v1/monitors/{monitor_id}").json()
    failed_update = auth_client.patch(
        f"/api/v1/monitors/{monitor_id}",
        json={"interval_seconds": 1200},
        headers=headers,
    )
    assert failed_update.status_code == 200
    failed_after = failed_update.json()
    assert failed_after["interval_seconds"] == 1200
    assert failed_after["next_due_at"] == failed_before["next_due_at"]


def test_pause_allowed_from_late_and_failed_states(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    headers = csrf_headers(auth_client)

    for state in ("late", "failed"):
        created = create_monitor(auth_client, name=f"{state} monitor").json()
        monitor_id = created["id"]
        with database() as connection:
            connection.execute(
                "UPDATE monitors SET status = %s WHERE id = %s",
                (state, uuid.UUID(monitor_id)),
            )

        paused = auth_client.post(f"/api/v1/monitors/{monitor_id}/pause", headers=headers)

        assert paused.status_code == 200
        body = paused.json()
        assert body["status"] == "paused"
        assert body["paused_at"] is not None
        assert body["next_due_at"] is None


def test_rotation_works_while_paused(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    monitor_id = created["id"]
    headers = csrf_headers(auth_client)
    assert (
        auth_client.post(f"/api/v1/monitors/{monitor_id}/pause", headers=headers).status_code == 200
    )

    rotated = auth_client.post(
        f"/api/v1/monitors/{monitor_id}/rotate-heartbeat",
        headers=headers,
    )

    assert rotated.status_code == 200
    body = rotated.json()
    assert body["status"] == "paused"
    assert body["next_due_at"] is None
    assert body["heartbeat_url"] != created["heartbeat_url"]
