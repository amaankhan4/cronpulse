from collections.abc import Callable
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from tests.auth_helpers import (
    DEFAULT_EMAIL,
    DEFAULT_PASSWORD,
    csrf_headers,
    login,
    register,
)


def _session_set_cookie(response: Response) -> str:
    headers = response.headers.get_list("set-cookie")
    return next(header for header in headers if header.startswith("cronpulse_session="))


def _csrf_set_cookie(response: Response) -> str:
    headers = response.headers.get_list("set-cookie")
    return next(header for header in headers if header.startswith("cronpulse_csrf="))


def test_register_creates_user_session_and_cookies(auth_client: TestClient) -> None:
    response = register(auth_client, email="Owner@Example.COM")

    assert response.status_code == 201
    body = response.json()
    assert body["email"] == "owner@example.com"
    assert body["id"]
    assert body["created_at"]
    assert DEFAULT_PASSWORD not in response.text
    assert response.headers["cache-control"] == "no-store"

    session_cookie = _session_set_cookie(response)
    csrf_cookie = _csrf_set_cookie(response)
    assert "HttpOnly" in session_cookie
    assert "Secure" not in session_cookie
    assert "SameSite=lax" in session_cookie
    assert "Path=/" in session_cookie
    assert "Max-Age=1209600" in session_cookie
    assert "HttpOnly" not in csrf_cookie
    assert auth_client.cookies.get("cronpulse_session")
    assert auth_client.cookies.get("cronpulse_csrf")

    me = auth_client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["id"] == body["id"]
    assert me.headers["cache-control"] == "no-store"


def test_duplicate_registration_is_case_insensitive(auth_client: TestClient) -> None:
    assert register(auth_client, email="Owner@Example.com").status_code == 201

    response = register(auth_client, email="OWNER@example.com")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "email_taken"


def test_short_or_blank_password_is_rejected_without_echoing_it(
    auth_client: TestClient,
) -> None:
    short = auth_client.post(
        "/api/v1/auth/register",
        json={"email": "owner@example.com", "password": "short"},
    )
    blank = auth_client.post(
        "/api/v1/auth/register",
        json={"email": "owner@example.com", "password": " " * 12},
    )

    assert short.status_code == 422
    assert blank.status_code == 422
    assert '"short"' not in short.text
    assert " " * 12 not in blank.text


def test_login_issues_a_new_session_cookie(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201
    first_session = auth_client.cookies.get("cronpulse_session")

    response = login(auth_client, email=DEFAULT_EMAIL.upper())

    assert response.status_code == 200
    assert response.json()["email"] == DEFAULT_EMAIL
    second_session = auth_client.cookies.get("cronpulse_session")
    assert second_session
    assert second_session != first_session


def test_invalid_login_does_not_reveal_whether_email_exists(
    auth_client: TestClient,
) -> None:
    assert register(auth_client).status_code == 201

    unknown = login(auth_client, email="nobody@example.com")
    wrong_password = login(auth_client, password="wrong password value")

    assert unknown.status_code == 401
    assert wrong_password.status_code == 401
    assert unknown.json()["error"]["code"] == "invalid_credentials"
    assert wrong_password.json()["error"]["code"] == "invalid_credentials"
    assert unknown.json()["error"]["message"] == wrong_password.json()["error"]["message"]
    assert "nobody@example.com" not in unknown.text


def test_me_requires_a_session(auth_client: TestClient) -> None:
    response = auth_client.get("/api/v1/auth/me")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"
    assert response.headers["cache-control"] == "no-store"


def test_logout_requires_csrf_and_revokes_session(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    csrf = csrf_headers(auth_client)

    missing = auth_client.post("/api/v1/auth/logout")
    wrong = auth_client.post(
        "/api/v1/auth/logout", headers={"X-CSRF-Token": "not-the-cookie-value"}
    )
    assert missing.status_code == 403
    assert wrong.status_code == 403
    assert missing.json()["error"]["code"] == "csrf_failed"
    assert auth_client.get("/api/v1/auth/me").status_code == 200

    response = auth_client.post("/api/v1/auth/logout", headers=csrf)

    assert response.status_code == 204
    assert auth_client.cookies.get("cronpulse_session") is None
    assert auth_client.get("/api/v1/auth/me").status_code == 401
    with database() as connection:
        revoked_at = connection.execute(
            "SELECT revoked_at FROM sessions ORDER BY created_at DESC LIMIT 1"
        ).fetchone()[0]
    assert revoked_at is not None


def test_expired_session_is_rejected(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    with database() as connection:
        connection.execute("UPDATE sessions SET expires_at = now() - interval '1 second'")

    response = auth_client.get("/api/v1/auth/me")

    assert response.status_code == 401


def test_non_ascii_csrf_header_is_rejected_without_server_error(
    auth_client: TestClient,
) -> None:
    assert register(auth_client).status_code == 201

    response = auth_client.post(
        "/api/v1/auth/logout", headers={"X-CSRF-Token": b"not-the-token-\xe9"}
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "csrf_failed"


def test_successful_login_clears_its_own_throttle_events(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    assert login(auth_client).status_code == 200

    with database() as connection:
        count = connection.execute("SELECT count(*) FROM rate_limit_events").fetchone()[0]

    assert count == 1  # only the registration attempt remains


def test_failed_login_keeps_throttle_events(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    assert login(auth_client, password="wrong password value").status_code == 401

    with database() as connection:
        count = connection.execute("SELECT count(*) FROM rate_limit_events").fetchone()[0]

    assert count == 3  # registration + failed login email/IP events


def test_origin_and_referer_are_validated_for_unsafe_requests(
    auth_client: TestClient,
) -> None:
    evil_origin = auth_client.post(
        "/api/v1/auth/register",
        json={"email": DEFAULT_EMAIL, "password": DEFAULT_PASSWORD},
        headers={"Origin": "https://evil.example"},
    )
    assert evil_origin.status_code == 403
    assert evil_origin.json()["error"]["code"] == "origin_not_allowed"

    good_origin = auth_client.post(
        "/api/v1/auth/register",
        json={"email": DEFAULT_EMAIL, "password": DEFAULT_PASSWORD},
        headers={"Origin": "http://localhost:8000"},
    )
    assert good_origin.status_code == 201

    evil_referer = auth_client.post(
        "/api/v1/auth/login",
        json={"email": DEFAULT_EMAIL, "password": DEFAULT_PASSWORD},
        headers={"Referer": "https://evil.example/login"},
    )
    assert evil_referer.status_code == 403
    assert evil_referer.json()["error"]["code"] == "origin_not_allowed"


def test_registration_and_login_do_not_log_secrets(
    auth_client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    response = register(auth_client)
    csrf = csrf_headers(auth_client)

    assert response.status_code == 201
    assert login(auth_client).status_code == 200
    assert csrf["X-CSRF-Token"] not in str(caplog.records)
    assert DEFAULT_PASSWORD not in str(caplog.records)
