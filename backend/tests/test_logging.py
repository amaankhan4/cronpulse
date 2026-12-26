import json
import logging
import sys

import pytest
from fastapi.testclient import TestClient

from app.core.logging import JsonFormatter


def test_json_formatter_emits_structured_record() -> None:
    record = logging.LogRecord(
        name="app.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=10,
        msg="processed %s",
        args=("event",),
        exc_info=None,
    )
    record.request_id = "request-123"
    record.monitor_id = "monitor-456"

    payload = json.loads(JsonFormatter(service="api").format(record))

    assert payload["level"] == "INFO"
    assert payload["message"] == "processed event"
    assert payload["service"] == "api"
    assert payload["request_id"] == "request-123"
    assert payload["monitor_id"] == "monitor-456"
    assert payload["timestamp"].endswith("Z")


def test_formatter_redacts_emails_hashes_and_tokens() -> None:
    email = "owner@example.com"
    argon_hash = (
        "$argon2id$v=19$m=65536,t=3,p=4$c2FsdHNhbHRzYWx0c2FsdA$hashhashhashhashhashhashhashhashhash"
    )
    heartbeat_token = "cp_hb_secret-token-value"
    csrf_token = "v1.123e4567-e89b-12d3-a456-426614174000.nonce.signature"
    reset_token = "cp_pw_reset-token-value_123"
    record = logging.LogRecord(
        name="app.test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=10,
        msg="failed for %s with %s and %s and %s and %s",
        args=(email, argon_hash, heartbeat_token, csrf_token, reset_token),
        exc_info=None,
    )

    payload = json.loads(JsonFormatter(service="api").format(record))

    assert email not in payload["message"]
    assert argon_hash not in payload["message"]
    assert heartbeat_token not in payload["message"]
    assert csrf_token not in payload["message"]
    assert reset_token not in payload["message"]
    assert "[redacted-email]" in payload["message"]
    assert "[redacted-argon2-hash]" in payload["message"]
    assert "[redacted-password-reset-token]" in payload["message"]


def test_formatter_redacts_password_reset_links_in_messages_and_fields() -> None:
    token = "cp_pw_" + "A" * 43
    reset_url = f"https://cronpulse.example/reset-password?token={token}"
    record = logging.LogRecord(
        name="app.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=10,
        msg="queued reset for %s",
        args=(reset_url,),
        exc_info=None,
    )
    record.reset_url = reset_url

    payload = json.loads(JsonFormatter(service="api").format(record))

    assert token not in payload["message"]
    assert token not in payload["reset_url"]
    assert "[redacted-password-reset-token]" in payload["message"]
    assert "[redacted-password-reset-token]" in payload["reset_url"]


def test_formatter_redacts_exception_text() -> None:
    try:
        raise RuntimeError("owner@example.com failed with $argon2id$secret-hash")
    except RuntimeError:
        exc_info = sys.exc_info()

    record = logging.LogRecord(
        name="app.test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=10,
        msg="unhandled exception",
        args=(),
        exc_info=exc_info,
    )

    payload = json.loads(JsonFormatter(service="api").format(record))

    assert "owner@example.com" not in payload["exception"]
    assert "$argon2id$secret-hash" not in payload["exception"]
    assert "[redacted-email]" in payload["exception"]
    assert "[redacted-argon2-hash]" in payload["exception"]


def test_access_log_uses_route_template_without_path_value(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.access")
    secret_value = "top-secret-path-value"

    response = client.get(f"/test/items/{secret_value}")

    assert response.status_code == 200
    access_records = [r for r in caplog.records if r.name == "app.access"]
    assert access_records
    latest = access_records[-1]
    assert latest.path == "/test/items/{secret}"  # type: ignore[attr-defined]
    assert secret_value not in str(latest.__dict__)


def test_unmatched_heartbeat_path_is_redacted(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.access")
    token = "cp_hb_never-log-this-token"

    response = client.post(f"/api/v1/hb/{token}/success")

    assert response.status_code == 401
    access_records = [r for r in caplog.records if r.name == "app.access"]
    latest = access_records[-1]
    assert latest.path == "/hb/{token}/success"  # type: ignore[attr-defined]
    assert token not in str(latest.__dict__)
