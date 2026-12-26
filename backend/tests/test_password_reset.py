import hashlib
import logging
import re
from collections.abc import Callable
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from app.core.config import Settings
from app.db.session import build_engine, build_session_factory
from app.services.email import PermanentEmailDeliveryError
from app.worker.outbox import claim_due_notifications, dispatch_due_notifications
from tests.async_helpers import run_async
from tests.auth_helpers import (
    DEFAULT_EMAIL,
    DEFAULT_PASSWORD,
    OTHER_EMAIL,
    csrf_headers,
    login,
    register,
)
from tests.monitor_helpers import create_monitor

GENERIC_MESSAGE = "If an account exists for that email, password reset instructions have been sent."
NEW_PASSWORD = "a brand new correct horse battery staple"
NOTIFICATION_COLUMNS = (
    "id, dedupe_key, user_id, monitor_id, incident_id, kind, recipient_email, subject, "
    "body_text, body_html, status, attempts, max_attempts, locked_at, sent_at, last_error"
)


class RecordingTransport:
    def __init__(self, failure: BaseException | None = None) -> None:
        self.failure = failure
        self.delivered: list[dict[str, Any]] = []

    async def send(self, notification: Any) -> None:
        if self.failure is not None:
            raise self.failure
        self.delivered.append(
            {
                "id": notification.id,
                "recipient_email": notification.recipient_email,
                "subject": notification.subject,
                "body_text": notification.body_text,
                "body_html": notification.body_html,
            }
        )


def _reset_settings(test_settings: Settings, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "forgot_password_email_rate_limit": 100,
        "forgot_password_ip_rate_limit": 100,
        "reset_password_ip_rate_limit": 100,
    }
    values.update(overrides)
    return test_settings.model_copy(update=values)


def _forgot(client: TestClient, email: str = DEFAULT_EMAIL) -> Any:
    return client.post("/api/v1/auth/forgot-password", json={"email": email})


def _reset(client: TestClient, token: str, password: str = NEW_PASSWORD) -> Any:
    return client.post(
        "/api/v1/auth/reset-password",
        json={"token": token, "password": password},
    )


def _reset_notifications(
    database: Callable[[], psycopg.Connection[Any]],
) -> list[dict[str, Any]]:
    query = (
        f"SELECT {NOTIFICATION_COLUMNS} FROM notifications "  # noqa: S608
        "WHERE kind = 'password_reset' ORDER BY id ASC"
    )
    with database() as connection, connection.cursor(row_factory=dict_row) as cursor:
        return list(cursor.execute(query).fetchall())


def _reset_token_rows(
    database: Callable[[], psycopg.Connection[Any]],
) -> list[dict[str, Any]]:
    with database() as connection, connection.cursor(row_factory=dict_row) as cursor:
        return list(
            cursor.execute(
                "SELECT user_id, token_hash, expires_at, used_at, created_at "
                "FROM password_reset_tokens ORDER BY id ASC"
            ).fetchall()
        )


def _extract_token(body: str) -> str:
    match = re.search(r"/reset-password\?token=(cp_pw_[A-Za-z0-9_-]+)", body)
    assert match is not None, body
    return match.group(1)


def _dispatch(settings: Settings, transport: RecordingTransport) -> Any:
    async def run() -> Any:
        engine = build_engine(settings)
        session_factory = build_session_factory(engine)
        try:
            return await dispatch_due_notifications(session_factory, settings, transport)
        finally:
            await engine.dispose()

    return run_async(run())


def _claim(settings: Settings) -> Any:
    async def run() -> Any:
        engine = build_engine(settings)
        session_factory = build_session_factory(engine)
        try:
            return await claim_due_notifications(session_factory, settings)
        finally:
            await engine.dispose()

    return run_async(run())


def test_forgot_password_queues_reset_email_without_account_enumeration(
    test_settings: Settings,
    client_factory: Callable[[Settings | None], TestClient],
    database: Callable[[], psycopg.Connection[Any]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = _reset_settings(test_settings)
    client = client_factory(settings)
    assert register(client).status_code == 201
    caplog.clear()
    caplog.set_level(logging.INFO)

    known = _forgot(client, DEFAULT_EMAIL)
    unknown = _forgot(client, "nobody@example.com")

    for response in (known, unknown):
        assert response.status_code == 202
        assert response.json() == {"message": GENERIC_MESSAGE}
        assert response.headers["cache-control"] == "no-store"
    assert known.json() == unknown.json()

    notifications = _reset_notifications(database)
    assert len(notifications) == 1
    notification = notifications[0]
    assert notification["kind"] == "password_reset"
    assert notification["monitor_id"] is None
    assert notification["incident_id"] is None
    assert notification["recipient_email"] == DEFAULT_EMAIL
    assert notification["status"] == "pending"
    assert "Reset your password" in notification["subject"]
    token = _extract_token(notification["body_text"])
    assert f"{settings.app_base_url}/reset-password?token={token}" in notification["body_text"]
    assert token in notification["body_html"]

    tokens = _reset_token_rows(database)
    assert len(tokens) == 1
    token_row = tokens[0]
    assert token_row["used_at"] is None
    assert bytes(token_row["token_hash"]) == hashlib.sha256(token.encode("utf-8")).digest()
    assert len(token_row["token_hash"]) == 32
    assert (token_row["expires_at"] - token_row["created_at"]).total_seconds() == pytest.approx(
        settings.password_reset_ttl_minutes * 60,
        abs=5,
    )
    assert token.encode("utf-8") not in bytes(token_row["token_hash"])

    # Attempts are recorded for unknown emails too, so throttling cannot enumerate.
    with database() as connection:
        rate_limit_events = connection.execute("SELECT count(*) FROM rate_limit_events").fetchone()[
            0
        ]
    assert rate_limit_events >= 5  # register + two events per forgot attempt

    assert DEFAULT_EMAIL not in caplog.text
    assert "nobody@example.com" not in caplog.text
    assert token not in caplog.text
    assert "cp_pw_" not in caplog.text


def test_reset_password_updates_password_revokes_all_sessions_and_consumes_token(
    test_settings: Settings,
    client_factory: Callable[[Settings | None], TestClient],
    database: Callable[[], psycopg.Connection[Any]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = _reset_settings(test_settings)
    owner = client_factory(settings)
    assert register(owner).status_code == 201
    second_session = client_factory(settings)
    assert login(second_session).status_code == 200
    other_user = client_factory(settings)
    assert register(other_user, email=OTHER_EMAIL).status_code == 201

    assert _forgot(owner).status_code == 202
    token = _extract_token(_reset_notifications(database)[0]["body_text"])
    caplog.clear()
    caplog.set_level(logging.INFO)

    reset = _reset(second_session, token)

    assert reset.status_code == 204
    assert reset.content == b""
    assert reset.headers["cache-control"] == "no-store"
    cleared = "\n".join(reset.headers.get_list("set-cookie"))
    assert "cronpulse_session=" in cleared
    assert "cronpulse_csrf=" in cleared
    assert "Max-Age=0" in cleared

    tokens = _reset_token_rows(database)
    assert len(tokens) == 1
    assert tokens[0]["used_at"] is not None

    with database() as connection:
        sessions = connection.execute(
            "SELECT count(*) FILTER (WHERE revoked_at IS NOT NULL), count(*) FROM sessions "
            "WHERE user_id = (SELECT id FROM users WHERE email = %s)",
            (DEFAULT_EMAIL,),
        ).fetchone()
        assert sessions[0] == 2
        assert sessions[1] == 2
        stored_hash = connection.execute(
            "SELECT password_hash FROM users WHERE email = %s",
            (DEFAULT_EMAIL,),
        ).fetchone()[0]
    assert stored_hash.startswith("$argon2id$")
    assert NEW_PASSWORD not in stored_hash

    notification = _reset_notifications(database)[0]
    assert notification["status"] == "cancelled"
    assert notification["body_text"] == ""
    assert notification["body_html"] == ""

    assert owner.get("/api/v1/auth/me").status_code == 401
    assert second_session.get("/api/v1/auth/me").status_code == 401
    assert other_user.get("/api/v1/auth/me").status_code == 200

    fresh = client_factory(settings)
    assert login(fresh, password=DEFAULT_PASSWORD).status_code == 401
    assert login(fresh, password=NEW_PASSWORD).status_code == 200
    assert fresh.get("/api/v1/auth/me").status_code == 200

    reused = client_factory(settings)
    replay = _reset(reused, token, "another brand new password value")
    assert replay.status_code == 400
    assert replay.json()["error"]["code"] == "invalid_reset_token"
    assert (
        replay.json()["error"]["message"] == "This password reset link is invalid or has expired."
    )
    assert login(client_factory(settings), password=NEW_PASSWORD).status_code == 200

    assert token not in caplog.text
    assert NEW_PASSWORD not in caplog.text
    assert "cp_pw_" not in caplog.text
    assert DEFAULT_EMAIL not in caplog.text


def test_superseded_malformed_and_expired_reset_tokens_are_rejected(
    test_settings: Settings,
    client_factory: Callable[[Settings | None], TestClient],
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    settings = _reset_settings(test_settings)
    client = client_factory(settings)
    assert register(client).status_code == 201

    assert _forgot(client).status_code == 202
    first_token = _extract_token(_reset_notifications(database)[0]["body_text"])
    assert _forgot(client).status_code == 202

    notifications = _reset_notifications(database)
    assert len(notifications) == 2
    assert notifications[0]["status"] == "cancelled"
    assert notifications[0]["body_text"] == ""
    assert notifications[0]["body_html"] == ""
    assert notifications[1]["status"] == "pending"
    second_token = _extract_token(notifications[1]["body_text"])

    rows = _reset_token_rows(database)
    assert len(rows) == 1
    assert bytes(rows[0]["token_hash"]) == hashlib.sha256(second_token.encode()).digest()

    superseded = _reset(client, first_token)
    assert superseded.status_code == 400
    assert superseded.json()["error"]["code"] == "invalid_reset_token"

    for bad_token in ("not-a-token", "cp_pw_" + "a" * 43, "cp_pw_short"):
        response = _reset(client, bad_token, "valid length password here")
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "invalid_reset_token"

    # Short passwords are rejected with validation errors that never echo inputs.
    invalid_password = _reset(client, second_token, "tiny")
    assert invalid_password.status_code == 422
    assert invalid_password.json()["error"]["code"] == "validation_error"
    assert second_token not in invalid_password.text
    assert '"tiny"' not in invalid_password.text
    assert "input" not in invalid_password.json()["error"]["details"][0]

    # Expire the remaining token and verify it cannot be used.
    with database() as connection:
        connection.execute(
            "UPDATE password_reset_tokens SET expires_at = now() - interval '1 second'"
        )
    expired = _reset(client, second_token)
    assert expired.status_code == 400
    assert expired.json()["error"]["code"] == "invalid_reset_token"
    assert login(client_factory(settings), password=DEFAULT_PASSWORD).status_code == 200


def test_password_reset_endpoints_are_rate_limited(
    test_settings: Settings,
    client_factory: Callable[[Settings | None], TestClient],
) -> None:
    settings = _reset_settings(
        test_settings,
        forgot_password_email_rate_limit=2,
        forgot_password_ip_rate_limit=100,
        reset_password_ip_rate_limit=2,
    )
    client = client_factory(settings)
    assert register(client).status_code == 201

    assert _forgot(client).status_code == 202
    assert _forgot(client).status_code == 202
    limited = _forgot(client)
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"
    assert limited.json()["error"]["details"]["retry_after_seconds"] >= 1
    assert int(limited.headers["retry-after"]) >= 1
    assert limited.headers["cache-control"] == "no-store"
    assert DEFAULT_EMAIL not in limited.text

    # Unknown accounts are throttled identically per submitted email.
    for attempt in range(3):
        response = _forgot(client, "ghost@example.com")
        if attempt < 2:
            assert response.status_code == 202
        else:
            assert response.status_code == 429
            assert response.json()["error"]["code"] == "rate_limited"

    first_reset = _reset(client, "not-a-token")
    second_reset = _reset(client, "still-not-a-token")
    limited_reset = _reset(client, "cp_pw_" + "b" * 43)
    assert first_reset.status_code == 400
    assert second_reset.status_code == 400
    assert limited_reset.status_code == 429
    assert limited_reset.json()["error"]["code"] == "rate_limited"
    assert int(limited_reset.headers["retry-after"]) >= 1
    assert limited_reset.headers["cache-control"] == "no-store"


def test_password_reset_attempts_are_throttled_by_ip(
    test_settings: Settings,
    client_factory: Callable[[Settings | None], TestClient],
) -> None:
    settings = _reset_settings(
        test_settings,
        forgot_password_ip_rate_limit=2,
        forgot_password_email_rate_limit=100,
    )
    client = client_factory(settings)
    assert _forgot(client, "one@example.com").status_code == 202
    assert _forgot(client, "two@example.com").status_code == 202
    limited = _forgot(client, "three@example.com")
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"
    assert limited.headers["cache-control"] == "no-store"


def test_reset_email_delivery_scrubs_token_on_send_failure_and_stale_lock(
    test_settings: Settings,
    client_factory: Callable[[Settings | None], TestClient],
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    settings = _reset_settings(test_settings)
    client = client_factory(settings)
    assert register(client).status_code == 201

    assert _forgot(client).status_code == 202
    pending = _reset_notifications(database)[0]
    token = _extract_token(pending["body_text"])
    transport = RecordingTransport()
    result = _dispatch(settings, transport)
    assert result.sent == 1
    assert len(transport.delivered) == 1
    assert token in transport.delivered[0]["body_text"]
    sent_row = _reset_notifications(database)[0]
    assert sent_row["status"] == "sent"
    assert sent_row["body_text"] == ""
    assert sent_row["body_html"] == ""
    assert sent_row["sent_at"] is not None

    assert _forgot(client).status_code == 202
    second = _reset_notifications(database)[1]
    second_token = _extract_token(second["body_text"])
    error = PermanentEmailDeliveryError(
        f"mailbox {DEFAULT_EMAIL} rejected reset link with token={second_token}"
    )
    failed_result = _dispatch(settings, RecordingTransport(error))
    assert failed_result.failed == 1
    failed_row = _reset_notifications(database)[1]
    assert failed_row["status"] == "failed"
    assert failed_row["body_text"] == ""
    assert failed_row["body_html"] == ""
    assert failed_row["last_error"] is not None
    assert second_token not in failed_row["last_error"]
    assert "cp_pw_" not in failed_row["last_error"]
    assert DEFAULT_EMAIL not in failed_row["last_error"]

    assert _forgot(client).status_code == 202
    third = _reset_notifications(database)[2]
    third_token = _extract_token(third["body_text"])
    with database() as connection:
        connection.execute(
            "UPDATE notifications SET status = 'sending', locked_at = now() - interval "
            "'10 minutes', attempts = max_attempts WHERE id = %s",
            (third["id"],),
        )
    batch = _claim(settings)
    assert batch.stale_recovered == 1
    assert batch.notifications == []
    stale_row = _reset_notifications(database)[2]
    assert stale_row["status"] == "failed"
    assert stale_row["last_error"] == "Delivery lock expired"
    assert stale_row["body_text"] == ""
    assert stale_row["body_html"] == ""
    assert third_token not in stale_row["body_text"]


def test_new_reset_request_cancels_previous_email_and_only_latest_works(
    test_settings: Settings,
    client_factory: Callable[[Settings | None], TestClient],
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    settings = _reset_settings(test_settings)
    client = client_factory(settings)
    assert register(client).status_code == 201

    assert _forgot(client).status_code == 202
    first = _reset_notifications(database)[0]
    first_token = _extract_token(first["body_text"])
    assert _forgot(client).status_code == 202
    second = _reset_notifications(database)[1]
    second_token = _extract_token(second["body_text"])

    rows = {row["id"]: row for row in _reset_notifications(database)}
    assert rows[first["id"]]["status"] == "cancelled"
    assert rows[first["id"]]["body_text"] == ""
    assert rows[first["id"]]["body_html"] == ""
    assert rows[second["id"]]["status"] == "pending"
    assert first_token != second_token

    assert _reset(client, first_token).status_code == 400
    assert _reset(client, second_token).status_code == 204
    assert login(client_factory(settings), password=NEW_PASSWORD).status_code == 200


def test_password_reset_endpoints_allow_normal_browser_origin(
    test_settings: Settings,
    client_factory: Callable[[Settings | None], TestClient],
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    settings = _reset_settings(test_settings)
    client = client_factory(settings)
    assert register(client).status_code == 201
    origin = settings.allowed_origin

    allowed = client.post(
        "/api/v1/auth/forgot-password",
        json={"email": DEFAULT_EMAIL},
        headers={"Origin": origin},
    )
    assert allowed.status_code == 202
    token = _extract_token(_reset_notifications(database)[0]["body_text"])
    blocked = client.post(
        "/api/v1/auth/reset-password",
        json={"token": token, "password": NEW_PASSWORD},
        headers={"Origin": "https://evil.example"},
    )
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "origin_not_allowed"

    reset = client.post(
        "/api/v1/auth/reset-password",
        json={"token": token, "password": NEW_PASSWORD},
        headers={"Origin": origin},
    )
    assert reset.status_code == 204


def test_reset_does_not_affect_other_users_or_their_monitors(
    test_settings: Settings,
    client_factory: Callable[[Settings | None], TestClient],
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    settings = _reset_settings(test_settings)
    owner = client_factory(settings)
    other = client_factory(settings)
    assert register(owner).status_code == 201
    assert register(other, email=OTHER_EMAIL).status_code == 201
    created = create_monitor(other, name="Other user's job")
    assert created.status_code == 201
    monitor_id = created.json()["id"]

    assert _forgot(owner).status_code == 202
    token = _extract_token(_reset_notifications(database)[0]["body_text"])
    assert _reset(owner, token).status_code == 204

    assert other.get(f"/api/v1/monitors/{monitor_id}").status_code == 200
    assert (
        other.delete(
            f"/api/v1/monitors/{monitor_id}",
            headers=csrf_headers(other),
        ).status_code
        == 204
    )
