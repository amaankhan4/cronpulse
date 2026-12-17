import hashlib
import uuid
from collections.abc import Callable
from typing import Any

import psycopg
from fastapi.testclient import TestClient

from app.core.config import Settings
from tests.auth_helpers import (
    DEFAULT_EMAIL,
    OTHER_EMAIL,
    csrf_headers,
    register,
)
from tests.monitor_helpers import create_monitor


def test_foreign_monitor_ids_return_not_found_for_every_route(
    client_factory: Callable[[Settings | None], TestClient],
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    owner = client_factory()
    other = client_factory()
    assert register(owner, email=DEFAULT_EMAIL).status_code == 201
    assert register(other, email=OTHER_EMAIL).status_code == 201
    created = create_monitor(owner, name="Owner monitor").json()
    monitor_id = created["id"]
    token = created["heartbeat_url"].rsplit("/", 1)[-1]
    expected_hash = hashlib.sha256(token.encode("utf-8")).digest()
    other_headers = csrf_headers(other)

    other_list = other.get("/api/v1/monitors")
    assert other_list.status_code == 200
    assert other_list.json() == {"items": [], "next_cursor": None}

    foreign_requests = [
        ("GET", f"/api/v1/monitors/{monitor_id}", None),
        ("PATCH", f"/api/v1/monitors/{monitor_id}", {"name": "Hijacked"}),
        ("POST", f"/api/v1/monitors/{monitor_id}/pause", None),
        ("POST", f"/api/v1/monitors/{monitor_id}/resume", None),
        ("POST", f"/api/v1/monitors/{monitor_id}/rotate-heartbeat", None),
        ("DELETE", f"/api/v1/monitors/{monitor_id}", None),
    ]
    for method, path, payload in foreign_requests:
        response = other.request(method, path, json=payload, headers=other_headers)
        assert response.status_code == 404, (method, path)
        error = response.json()["error"]
        assert error["code"] == "monitor_not_found"
        assert error["message"] == "Monitor not found."

    unknown_id = uuid.uuid4()
    unknown = owner.get(f"/api/v1/monitors/{unknown_id}")
    assert unknown.status_code == 404
    assert unknown.json()["error"]["code"] == "monitor_not_found"
    assert unknown.json()["error"]["message"] == "Monitor not found."

    owner_detail = owner.get(f"/api/v1/monitors/{monitor_id}")
    assert owner_detail.status_code == 200
    owner_body = owner_detail.json()
    assert owner_body["name"] == "Owner monitor"
    assert owner_body["status"] == "pending"
    assert "heartbeat_token_hash" not in owner_body
    owner_list = owner.get("/api/v1/monitors").json()
    assert [item["id"] for item in owner_list["items"]] == [monitor_id]
    with database() as connection:
        stored = connection.execute(
            "SELECT name, status, heartbeat_token_hash FROM monitors WHERE id = %s",
            (uuid.UUID(monitor_id),),
        ).fetchone()
    assert stored[0] == "Owner monitor"
    assert stored[1] == "pending"
    assert bytes(stored[2]) == expected_hash
