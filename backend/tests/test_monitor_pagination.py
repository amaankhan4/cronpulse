import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from tests.auth_helpers import DEFAULT_EMAIL, OTHER_EMAIL, csrf_headers, register
from tests.monitor_helpers import create_monitor


def _parse_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _sort_key(item: dict[str, Any]) -> tuple[datetime, uuid.UUID]:
    return _parse_datetime(item["created_at"]), uuid.UUID(item["id"])


def _collect_pages(
    client: TestClient,
    *,
    params: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    items: list[dict[str, Any]] = []
    cursors: list[str] = []
    request_params = dict(params or {})
    while True:
        response = client.get("/api/v1/monitors", params=request_params)
        assert response.status_code == 200
        body = response.json()
        items.extend(body["items"])
        next_cursor = body["next_cursor"]
        if next_cursor is None:
            return items, cursors
        cursors.append(next_cursor)
        request_params["cursor"] = next_cursor


def test_list_paginates_newest_first_with_opaque_cursor(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201
    created = [create_monitor(auth_client, name=f"Monitor {index}").json() for index in range(5)]
    expected = sorted(created, key=_sort_key, reverse=True)

    first = auth_client.get("/api/v1/monitors", params={"limit": 2})
    assert first.status_code == 200
    first_body = first.json()
    assert [item["id"] for item in first_body["items"]] == [item["id"] for item in expected[:2]]
    first_cursor = first_body["next_cursor"]
    assert first_cursor is not None
    assert not any(item["id"] in first_cursor for item in created)
    assert "heartbeat_url" not in first.text

    second = auth_client.get(
        "/api/v1/monitors",
        params={"limit": 2, "cursor": first_cursor},
    )
    assert second.status_code == 200
    second_body = second.json()
    assert [item["id"] for item in second_body["items"]] == [item["id"] for item in expected[2:4]]
    second_cursor = second_body["next_cursor"]
    assert second_cursor is not None
    assert second_cursor != first_cursor

    third = auth_client.get(
        "/api/v1/monitors",
        params={"limit": 2, "cursor": second_cursor},
    )
    assert third.status_code == 200
    third_body = third.json()
    assert [item["id"] for item in third_body["items"]] == [expected[4]["id"]]
    assert third_body["next_cursor"] is None

    exact = auth_client.get("/api/v1/monitors", params={"limit": 5})
    assert exact.status_code == 200
    exact_body = exact.json()
    assert [item["id"] for item in exact_body["items"]] == [item["id"] for item in expected]
    assert exact_body["next_cursor"] is None


def test_list_default_limit_is_twenty(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201
    created_ids = {
        create_monitor(auth_client, name=f"Monitor {index}").json()["id"] for index in range(21)
    }

    response = auth_client.get("/api/v1/monitors")

    assert response.status_code == 200
    body = response.json()
    assert len(body["items"]) == 20
    assert body["next_cursor"] is not None
    second_page, _ = _collect_pages(auth_client, params={"cursor": body["next_cursor"]})
    all_ids = {item["id"] for item in body["items"]} | {item["id"] for item in second_page}
    assert all_ids == created_ids


def test_list_filters_by_status(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    healthy = create_monitor(auth_client, name="Healthy").json()
    late = create_monitor(auth_client, name="Late").json()
    paused = create_monitor(auth_client, name="Paused").json()
    headers = csrf_headers(auth_client)
    assert (
        auth_client.post(f"/api/v1/monitors/{paused['id']}/pause", headers=headers).status_code
        == 200
    )
    with database() as connection:
        connection.execute(
            "UPDATE monitors SET status = 'healthy' WHERE id = %s",
            (uuid.UUID(healthy["id"]),),
        )
        connection.execute(
            "UPDATE monitors SET status = 'late' WHERE id = %s",
            (uuid.UUID(late["id"]),),
        )

    paused_items, _ = _collect_pages(auth_client, params={"status": "paused"})
    assert [item["id"] for item in paused_items] == [paused["id"]]
    assert paused_items[0]["status"] == "paused"

    late_items, _ = _collect_pages(auth_client, params={"status": "late"})
    assert [item["id"] for item in late_items] == [late["id"]]

    healthy_items, _ = _collect_pages(auth_client, params={"status": "healthy"})
    assert [item["id"] for item in healthy_items] == [healthy["id"]]

    invalid_status = auth_client.get("/api/v1/monitors", params={"status": "unknown"})
    assert invalid_status.status_code == 422
    assert invalid_status.json()["error"]["code"] == "validation_error"


@pytest.mark.parametrize("cursor", ["not-a-cursor!", "e30", "", "A" * 257, "e30="])
def test_list_rejects_malformed_cursor(auth_client: TestClient, cursor: str) -> None:
    assert register(auth_client).status_code == 201
    assert create_monitor(auth_client).status_code == 201

    response = auth_client.get("/api/v1/monitors", params={"cursor": cursor})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_cursor"
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("limit", ["0", "101", "abc", "-1"])
def test_list_rejects_invalid_limit(auth_client: TestClient, limit: str) -> None:
    assert register(auth_client).status_code == 201

    response = auth_client.get("/api/v1/monitors", params={"limit": limit})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_cursor_never_bypasses_tenant_scope(
    client_factory: Callable[[Settings | None], TestClient],
) -> None:
    owner = client_factory()
    other = client_factory()
    assert register(owner, email=DEFAULT_EMAIL).status_code == 201
    assert register(other, email=OTHER_EMAIL).status_code == 201
    for index in range(3):
        assert create_monitor(owner, name=f"Owner {index}").status_code == 201
    other_created = create_monitor(other, name="Other monitor").json()

    owner_page = owner.get("/api/v1/monitors", params={"limit": 1}).json()
    owner_cursor = owner_page["next_cursor"]
    assert owner_cursor is not None

    other_items, other_cursors = _collect_pages(other, params={"cursor": owner_cursor})
    assert len(other_items) <= 1
    assert all(item["id"] == other_created["id"] for item in other_items)
    assert other_cursors == []
