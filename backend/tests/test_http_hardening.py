from collections.abc import Callable

from fastapi.testclient import TestClient

from app.core.config import Settings
from tests.auth_helpers import DEFAULT_PASSWORD, register


def test_security_headers_are_applied(auth_client: TestClient) -> None:
    response = auth_client.get("/health/live")

    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "camera=()" in response.headers["permissions-policy"]
    assert response.headers["cross-origin-opener-policy"] == "same-origin"
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert "strict-transport-security" not in response.headers


def test_documentation_routes_are_not_blocked_by_api_csp(
    auth_client: TestClient,
) -> None:
    response = auth_client.get("/docs")

    assert response.status_code == 200
    assert "content-security-policy" not in response.headers
    assert response.headers["x-content-type-options"] == "nosniff"


def test_request_body_over_limit_is_rejected(auth_client: TestClient) -> None:
    payload = b"x" * 70_000

    response = auth_client.post(
        "/api/v1/auth/login",
        content=payload,
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "request_too_large"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-request-id"]
    assert payload.decode() not in response.text


def test_production_adds_hsts_and_host_prefixed_secure_cookies(
    test_settings: Settings,
    client_factory: Callable[[Settings | None], TestClient],
) -> None:
    production = test_settings.model_copy(
        update={
            "app_env": "production",
            "app_base_url": "https://cronpulse.example",
        }
    )
    client = client_factory(production)

    live = client.get("/health/live")
    assert live.headers["strict-transport-security"].startswith("max-age=")
    assert client.get("/docs").status_code == 404

    response = register(client, password=DEFAULT_PASSWORD)

    assert response.status_code == 201
    cookies = response.headers.get_list("set-cookie")
    session_cookie = next(
        cookie for cookie in cookies if cookie.startswith("__Host-cronpulse_session=")
    )
    csrf_cookie = next(cookie for cookie in cookies if cookie.startswith("__Host-cronpulse_csrf="))
    assert "Secure" in session_cookie
    assert "HttpOnly" in session_cookie
    assert "Secure" in csrf_cookie
    assert "HttpOnly" not in csrf_cookie
