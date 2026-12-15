from fastapi.testclient import TestClient
from httpx2 import Response

DEFAULT_EMAIL = "owner@example.com"
DEFAULT_PASSWORD = "correct horse battery staple"
OTHER_EMAIL = "other@example.com"


def register(
    client: TestClient,
    *,
    email: str = DEFAULT_EMAIL,
    password: str = DEFAULT_PASSWORD,
) -> Response:
    return client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password},
    )


def login(
    client: TestClient,
    *,
    email: str = DEFAULT_EMAIL,
    password: str = DEFAULT_PASSWORD,
) -> Response:
    return client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )


def csrf_headers(client: TestClient) -> dict[str, str]:
    token = client.cookies.get("cronpulse_csrf")
    assert token
    return {"X-CSRF-Token": token}
