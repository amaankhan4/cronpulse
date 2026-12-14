import json
import logging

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

    response = client.get(f"/api/v1/hb/{token}/success")

    assert response.status_code == 404
    access_records = [r for r in caplog.records if r.name == "app.access"]
    latest = access_records[-1]
    assert latest.path == "<heartbeat-path-redacted>"  # type: ignore[attr-defined]
    assert token not in str(latest.__dict__)
