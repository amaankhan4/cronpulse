from typing import Any

from fastapi.testclient import TestClient
from httpx2 import Response

from tests.auth_helpers import csrf_headers


def monitor_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "name": "Nightly backup",
        "interval_seconds": 3600,
        "grace_seconds": 300,
    }
    payload.update(overrides)
    return payload


def create_monitor(client: TestClient, **overrides: Any) -> Response:
    return client.post(
        "/api/v1/monitors",
        json=monitor_payload(**overrides),
        headers=csrf_headers(client),
    )
