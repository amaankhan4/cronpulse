from collections.abc import Callable

from fastapi.testclient import TestClient

from app.core.config import Settings
from tests.auth_helpers import (
    DEFAULT_EMAIL,
    OTHER_EMAIL,
    csrf_headers,
    register,
)


def test_sessions_are_scoped_to_their_own_user(
    client_factory: Callable[[Settings | None], TestClient],
) -> None:
    first = client_factory()
    second = client_factory()
    assert register(first, email=DEFAULT_EMAIL).status_code == 201
    assert register(second, email=OTHER_EMAIL).status_code == 201

    first_me = first.get("/api/v1/auth/me")
    second_me = second.get("/api/v1/auth/me")

    assert first_me.status_code == 200
    assert second_me.status_code == 200
    assert first_me.json()["email"] == DEFAULT_EMAIL
    assert second_me.json()["email"] == OTHER_EMAIL
    assert first_me.json()["id"] != second_me.json()["id"]

    assert first.post("/api/v1/auth/logout", headers=csrf_headers(first)).status_code == 204
    assert first.get("/api/v1/auth/me").status_code == 401
    assert second.get("/api/v1/auth/me").status_code == 200
