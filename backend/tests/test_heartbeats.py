import asyncio
import logging
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from app.core.config import Settings
from app.core.errors import AppError
from app.core.logging import JsonFormatter
from app.core.platform import compatible_loop_factory
from app.db.session import build_engine, build_session_factory
from app.main import create_app
from app.schemas.heartbeat import HeartbeatSignal
from app.services.heartbeats import record_heartbeat
from tests.auth_helpers import csrf_headers, register
from tests.conftest import testclient_kwargs as custom_client_options
from tests.monitor_helpers import create_monitor


def _parse_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _send(
    client: TestClient,
    created: dict[str, Any],
    action: str,
    payload: dict[str, Any] | None = None,
    *,
    token: str | None = None,
) -> Response:
    if token is None:
        token = created["heartbeat_url"].rsplit("/", 1)[-1]
    url = f"/api/v1/hb/{token}/{action}"
    if payload is None:
        return client.post(url)
    return client.post(url, json=payload)


def test_start_then_success_records_running_execution_and_resets_deadline(
    auth_client: TestClient,
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client, interval_seconds=3600, grace_seconds=300).json()
    execution_id = str(uuid.uuid4())

    started = _send(auth_client, created, "start", {"execution_id": execution_id})

    assert started.status_code == 200
    assert started.headers["cache-control"] == "no-store"
    started_body = started.json()
    assert started_body == {
        "execution_id": execution_id,
        "signal": "start",
        "result": "accepted",
        "monitor_status": "pending",
    }
    after_start = auth_client.get(f"/api/v1/monitors/{created['id']}").json()
    assert after_start["status"] == "pending"
    assert after_start["next_due_at"] == created["next_due_at"]
    assert _parse_datetime(after_start["last_heartbeat_at"]) >= _parse_datetime(
        created["updated_at"]
    )

    history = auth_client.get(f"/api/v1/monitors/{created['id']}/executions").json()
    assert len(history["items"]) == 1
    running = history["items"][0]
    assert running["execution_id"] == execution_id
    assert running["status"] == "running"
    assert running["completed_at"] is None
    assert running["duration_ms"] is None
    assert running["failure_message"] is None

    succeeded = _send(auth_client, created, "success", {"execution_id": execution_id})

    assert succeeded.status_code == 200
    succeeded_body = succeeded.json()
    assert succeeded_body["result"] == "accepted"
    assert succeeded_body["monitor_status"] == "healthy"
    after_success = auth_client.get(f"/api/v1/monitors/{created['id']}").json()
    assert after_success["status"] == "healthy"
    assert (
        _parse_datetime(after_success["next_due_at"]) - _parse_datetime(after_success["updated_at"])
    ).total_seconds() == 3900
    assert after_success["last_heartbeat_at"] is not None
    assert after_success["next_due_at"] != created["next_due_at"]

    history = auth_client.get(f"/api/v1/monitors/{created['id']}/executions").json()
    completed = history["items"][0]
    assert completed["status"] == "succeeded"
    assert completed["completed_at"] is not None
    assert completed["duration_ms"] is not None
    assert completed["duration_ms"] >= 0
    assert completed["failure_message"] is None


def test_terminal_without_execution_id_and_supplied_duration(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()

    response = _send(auth_client, created, "success", {"duration_ms": 1234})

    assert response.status_code == 200
    body = response.json()
    assert body["result"] == "accepted"
    assert body["monitor_status"] == "healthy"
    assert uuid.UUID(body["execution_id"])
    history = auth_client.get(f"/api/v1/monitors/{created['id']}/executions").json()
    execution = history["items"][0]
    assert execution["execution_id"] == body["execution_id"]
    assert execution["status"] == "succeeded"
    assert execution["duration_ms"] == 1234
    assert (
        _parse_datetime(execution["completed_at"]) - _parse_datetime(execution["started_at"])
    ).total_seconds() == pytest.approx(1.234)


def test_terminal_without_duration_sets_started_equal_completed_and_null_duration(
    auth_client: TestClient,
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()

    response = _send(auth_client, created, "fail", {"message": "  disk full  "})

    assert response.status_code == 200
    body = response.json()
    assert body["monitor_status"] == "failed"
    execution = auth_client.get(f"/api/v1/monitors/{created['id']}/executions").json()["items"][0]
    assert execution["status"] == "failed"
    assert execution["duration_ms"] is None
    assert execution["started_at"] == execution["completed_at"]
    assert execution["failure_message"] == "disk full"
    monitor = auth_client.get(f"/api/v1/monitors/{created['id']}").json()
    assert monitor["status"] == "failed"
    assert (
        _parse_datetime(monitor["next_due_at"]) - _parse_datetime(monitor["updated_at"])
    ).total_seconds() == 3900


def test_success_accepts_no_body(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()

    response = auth_client.post(created["heartbeat_url"] + "/success")

    assert response.status_code == 200
    assert response.json()["result"] == "accepted"
    assert response.json()["monitor_status"] == "healthy"


def test_duplicate_signals_are_noops(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client, interval_seconds=3600, grace_seconds=300).json()
    execution_id = str(uuid.uuid4())

    started = _send(auth_client, created, "start", {"execution_id": execution_id})
    duplicate_start = _send(auth_client, created, "start", {"execution_id": execution_id})
    assert started.status_code == 200
    assert duplicate_start.status_code == 200
    assert duplicate_start.json()["result"] == "duplicate"

    failed = _send(
        auth_client,
        created,
        "fail",
        {"execution_id": execution_id, "duration_ms": 500, "message": "boom"},
    )
    assert failed.status_code == 200
    assert failed.json()["result"] == "accepted"
    monitor_after_fail = auth_client.get(f"/api/v1/monitors/{created['id']}").json()

    duplicate_fail = _send(
        auth_client,
        created,
        "fail",
        {"execution_id": execution_id, "duration_ms": 9999, "message": "ignored"},
    )

    assert duplicate_fail.status_code == 200
    duplicate_body = duplicate_fail.json()
    assert duplicate_body["result"] == "duplicate"
    assert duplicate_body["monitor_status"] == "failed"
    monitor_after_duplicate = auth_client.get(f"/api/v1/monitors/{created['id']}").json()
    assert monitor_after_duplicate["next_due_at"] == monitor_after_fail["next_due_at"]
    assert monitor_after_duplicate["updated_at"] == monitor_after_fail["updated_at"]
    history = auth_client.get(f"/api/v1/monitors/{created['id']}/executions").json()
    assert len(history["items"]) == 1
    execution = history["items"][0]
    assert execution["status"] == "failed"
    assert execution["duration_ms"] == 500
    assert execution["failure_message"] == "boom"


def test_conflicting_and_closed_executions_return_409(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    closed_id = str(uuid.uuid4())
    assert _send(auth_client, created, "success", {"execution_id": closed_id}).status_code == 200

    conflicting_events = [
        ("start", {"execution_id": closed_id}),
        ("fail", {"execution_id": closed_id}),
    ]
    for action, payload in conflicting_events:
        response = _send(auth_client, created, action, payload)
        assert response.status_code == 409, action
        assert response.json()["error"]["code"] == "execution_closed"
        assert response.headers["cache-control"] == "no-store"

    success_closed_id = str(uuid.uuid4())
    assert (
        _send(auth_client, created, "success", {"execution_id": success_closed_id}).status_code
        == 200
    )
    wrong_terminal = _send(auth_client, created, "fail", {"execution_id": success_closed_id})
    assert wrong_terminal.status_code == 409
    assert wrong_terminal.json()["error"]["code"] == "execution_closed"

    failed_id = str(uuid.uuid4())
    assert _send(auth_client, created, "fail", {"execution_id": failed_id}).status_code == 200
    conflicting_success = _send(auth_client, created, "success", {"execution_id": failed_id})
    assert conflicting_success.status_code == 409
    assert conflicting_success.json()["error"]["code"] == "execution_closed"
    history = auth_client.get(f"/api/v1/monitors/{created['id']}/executions").json()
    statuses = {item["execution_id"]: item["status"] for item in history["items"]}
    assert statuses[closed_id] == "succeeded"
    assert statuses[success_closed_id] == "succeeded"
    assert statuses[failed_id] == "failed"


def test_terminal_on_abandoned_execution_returns_409(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    abandoned_id = uuid.uuid4()
    started = _send(auth_client, created, "start", {"execution_id": str(abandoned_id)})
    assert started.status_code == 200
    with database() as connection:
        connection.execute(
            "UPDATE executions SET status = 'abandoned', completed_at = now(), "
            "failure_message = 'Missed deadline' WHERE execution_id = %s",
            (abandoned_id,),
        )

    for action, payload in (
        ("start", {"execution_id": str(abandoned_id)}),
        ("success", {"execution_id": str(abandoned_id)}),
        ("fail", {"execution_id": str(abandoned_id)}),
    ):
        response = _send(auth_client, created, action, payload)
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "execution_closed"


def test_terminal_state_transitions(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client, interval_seconds=600, grace_seconds=60).json()
    monitor_id = created["id"]

    def set_late() -> None:
        with database() as connection:
            connection.execute(
                "UPDATE monitors SET status = 'late', status_changed_at = now(), "
                "updated_at = now() WHERE id = %s",
                (monitor_id,),
            )

    # Late -> success recovers to healthy with a fresh deadline.
    set_late()
    response = _send(
        auth_client,
        created,
        "success",
        {"execution_id": str(uuid.uuid4())},
    )
    assert response.status_code == 200
    assert response.json()["monitor_status"] == "healthy"
    late_monitor = auth_client.get(f"/api/v1/monitors/{monitor_id}").json()
    assert late_monitor["status"] == "healthy"
    assert (
        _parse_datetime(late_monitor["next_due_at"]) - _parse_datetime(late_monitor["updated_at"])
    ).total_seconds() == 660

    # Late -> fail becomes failed and sets a fresh deadline.
    set_late()
    failed_from_late = _send(
        auth_client,
        created,
        "fail",
        {"execution_id": str(uuid.uuid4()), "message": "failed after late"},
    )
    assert failed_from_late.status_code == 200
    assert failed_from_late.json()["monitor_status"] == "failed"
    failed_monitor = auth_client.get(f"/api/v1/monitors/{monitor_id}").json()
    assert failed_monitor["status"] == "failed"
    assert (
        _parse_datetime(failed_monitor["next_due_at"])
        - _parse_datetime(failed_monitor["updated_at"])
    ).total_seconds() == 660

    # Failed -> fail records another terminal execution without changing state.
    failed_again = _send(
        auth_client,
        created,
        "fail",
        {"execution_id": str(uuid.uuid4()), "message": "still failing"},
    )
    assert failed_again.status_code == 200
    assert failed_again.json()["monitor_status"] == "failed"

    # Failed -> success recovers to healthy.
    recovered = _send(
        auth_client,
        created,
        "success",
        {"execution_id": str(uuid.uuid4())},
    )
    assert recovered.status_code == 200
    assert recovered.json()["monitor_status"] == "healthy"
    assert auth_client.get(f"/api/v1/monitors/{monitor_id}").json()["status"] == "healthy"


def test_paused_monitor_records_heartbeats_without_health_or_deadline_changes(
    auth_client: TestClient,
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client, interval_seconds=3600, grace_seconds=300).json()
    headers = csrf_headers(auth_client)
    paused = auth_client.post(f"/api/v1/monitors/{created['id']}/pause", headers=headers).json()

    start_id = str(uuid.uuid4())
    start = _send(auth_client, created, "start", {"execution_id": start_id})
    success = _send(auth_client, created, "success", {"execution_id": start_id})
    replayed = _send(auth_client, created, "success", {"execution_id": start_id})
    fail = _send(auth_client, created, "fail", {"message": "paused failure"})

    assert start.status_code == 200
    assert start.json()["monitor_status"] == "paused"
    assert success.status_code == 200
    assert success.json()["monitor_status"] == "paused"
    assert replayed.status_code == 200
    assert replayed.json()["result"] == "duplicate"
    assert fail.status_code == 200
    assert fail.json()["monitor_status"] == "paused"

    detail = auth_client.get(f"/api/v1/monitors/{created['id']}").json()
    assert detail["status"] == "paused"
    assert detail["paused_at"] == paused["paused_at"]
    assert detail["next_due_at"] is None
    assert detail["status_changed_at"] == paused["status_changed_at"]
    history = auth_client.get(f"/api/v1/monitors/{created['id']}/executions").json()["items"]
    statuses = sorted(item["status"] for item in history)
    assert statuses == ["failed", "succeeded"]


def test_invalid_and_rotated_heartbeat_tokens_return_401(auth_client: TestClient) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    token = created["heartbeat_url"].rsplit("/", 1)[-1]

    invalid_values = [
        "not-a-token",
        "cp_hb_short",
        "cp_hb_" + "A" * 44,
        "cp_hb_" + "!" * 43,
        token[:-1] + ("A" if token[-1] != "A" else "B"),
    ]
    for invalid in invalid_values:
        response = _send(auth_client, created, "success", token=invalid)
        assert response.status_code == 401, invalid
        error = response.json()["error"]
        assert error["code"] == "invalid_heartbeat_token"
        assert error["message"] == "Invalid heartbeat token."
        assert response.headers["cache-control"] == "no-store"
        assert invalid not in response.text

    rotated = auth_client.post(
        f"/api/v1/monitors/{created['id']}/rotate-heartbeat",
        headers=csrf_headers(auth_client),
    )
    assert rotated.status_code == 200
    old_attempt = _send(auth_client, created, "start", {"execution_id": str(uuid.uuid4())})
    assert old_attempt.status_code == 401
    assert old_attempt.json()["error"]["code"] == "invalid_heartbeat_token"
    new_token = rotated.json()["heartbeat_url"].rsplit("/", 1)[-1]
    new_attempt = _send(
        auth_client,
        created,
        "start",
        {"execution_id": str(uuid.uuid4())},
        token=new_token,
    )
    assert new_attempt.status_code == 200


def test_heartbeat_validation_errors_are_422_without_echoing_input(
    auth_client: TestClient,
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    sensitive = "secret-message-value-should-not-echo"

    invalid_cases: list[tuple[str, Any]] = [
        ("start", {"duration_ms": 1}),
        ("start", {"message": sensitive}),
        ("start", {"execution_id": "not-a-uuid"}),
        ("start", {"execution_id": 123}),
        ("start", {"execution_id": "bad\x00id"}),
        ("start", {"execution_id": str(uuid.uuid4()), "extra": sensitive}),
        ("success", {"duration_ms": -1}),
        ("success", {"duration_ms": 604_800_001}),
        ("success", {"duration_ms": "10"}),
        ("success", {"duration_ms": True}),
        ("success", {"duration_ms": 1.5}),
        ("success", {"message": sensitive}),
        ("success", {"execution_id": "not-a-uuid"}),
        ("fail", {"duration_ms": -1}),
        ("fail", {"duration_ms": 604_800_001}),
        ("fail", {"duration_ms": "10"}),
        ("fail", {"duration_ms": False}),
        ("fail", {"message": "x" * 501}),
        ("fail", {"message": "bad\x00message"}),
        ("fail", {"message": 123}),
        ("fail", {"execution_id": "not-a-uuid"}),
        ("fail", {"unexpected": sensitive}),
    ]
    for action, payload in invalid_cases:
        response = _send(auth_client, created, action, payload)
        assert response.status_code == 422, (action, payload)
        error = response.json()["error"]
        assert error["code"] == "validation_error"
        assert error["request_id"]
        assert sensitive not in response.text

    invalid_json = auth_client.post(
        created["heartbeat_url"] + "/success",
        content=b'{"execution_id":',
        headers={"Content-Type": "application/json"},
    )
    assert invalid_json.status_code == 422
    assert invalid_json.json()["error"]["code"] == "validation_error"

    history = auth_client.get(f"/api/v1/monitors/{created['id']}/executions").json()
    assert history["items"] == []
    detail = auth_client.get(f"/api/v1/monitors/{created['id']}").json()
    assert detail["status"] == "pending"
    assert detail["last_heartbeat_at"] is None


def test_heartbeat_secret_never_appears_in_errors_or_logs(
    auth_client: TestClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    token = created["heartbeat_url"].rsplit("/", 1)[-1]
    execution_id = str(uuid.uuid4())

    assert _send(auth_client, created, "start", {"execution_id": execution_id}).status_code == 200
    assert _send(auth_client, created, "success", {"execution_id": execution_id}).status_code == 200
    assert _send(auth_client, created, "fail", {"execution_id": execution_id}).status_code == 409
    invalid = _send(auth_client, created, "success", token="cp_hb_" + "A" * 43)
    assert invalid.status_code == 401
    assert token not in invalid.text
    assert "cp_hb_" + "A" * 43 not in invalid.text

    app_records = [record for record in caplog.records if record.name.startswith("app.")]
    raw_logs = "\n".join(f"{record.getMessage()} {record.__dict__}" for record in app_records)
    formatted_logs = "\n".join(
        JsonFormatter(service="api").format(record) for record in app_records
    )
    for logs in (raw_logs, formatted_logs):
        assert token not in logs
        assert "cp_hb_" + "A" * 43 not in logs
        assert execution_id not in logs


def test_source_cidr_allowlist_blocks_disallowed_heartbeat_without_state_change(
    auth_client: TestClient,
    test_settings: Settings,
    migrated_database: None,
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(
        auth_client,
        allowed_source_cidrs=[" 203.0.113.7/24 ", "203.0.113.0/24", "2001:db8::/32"],
    ).json()
    assert created["allowed_source_cidrs"] == ["203.0.113.0/24", "2001:db8::/32"]
    token = created["heartbeat_url"].rsplit("/", 1)[-1]

    with (
        _client_with_ip(test_settings, "198.51.100.10") as denied_client,
        _client_with_ip(test_settings, "203.0.113.99") as allowed_client,
        _client_with_ip(test_settings, "2001:db8::5") as ipv6_client,
        _client_with_ip(test_settings, "testclient") as non_ip_client,
    ):
        execution_id = str(uuid.uuid4())
        denied = denied_client.post(
            f"/api/v1/hb/{token}/success",
            json={"execution_id": execution_id},
        )
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "forbidden"
        assert denied.json()["error"]["message"] == "Request is not allowed."
        detail = auth_client.get(f"/api/v1/monitors/{created['id']}").json()
        assert detail["status"] == "pending"
        assert detail["last_heartbeat_at"] is None
        assert detail["next_due_at"] == created["next_due_at"]
        history = auth_client.get(f"/api/v1/monitors/{created['id']}/executions").json()
        assert history["items"] == []

        for client in (allowed_client, ipv6_client):
            response = client.post(
                f"/api/v1/hb/{token}/success",
                json={"execution_id": str(uuid.uuid4())},
            )
            assert response.status_code == 200
            assert response.json()["result"] == "accepted"

        non_ip_response = non_ip_client.post(
            f"/api/v1/hb/{token}/success",
            json={"execution_id": str(uuid.uuid4())},
        )
        assert non_ip_response.status_code == 403


def test_source_cidr_allowlist_uses_trusted_proxy_header_only_when_configured(
    auth_client: TestClient,
    test_settings: Settings,
    migrated_database: None,
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client, allowed_source_cidrs=["203.0.113.0/24"]).json()
    token = created["heartbeat_url"].rsplit("/", 1)[-1]
    proxy_settings = test_settings.model_copy(update={"trusted_proxy_cidrs": "10.0.0.0/8"})
    with _client_with_ip(proxy_settings, "10.0.0.5") as proxy_client:
        allowed = proxy_client.post(
            f"/api/v1/hb/{token}/success",
            json={"execution_id": str(uuid.uuid4())},
            headers={"X-Forwarded-For": "198.51.100.2, 203.0.113.8"},
        )
        assert allowed.status_code == 200

    untrusted_settings = test_settings.model_copy(update={"trusted_proxy_cidrs": ""})
    with _client_with_ip(untrusted_settings, "198.51.100.5") as untrusted_client:
        spoofed = untrusted_client.post(
            f"/api/v1/hb/{token}/success",
            json={"execution_id": str(uuid.uuid4())},
            headers={"X-Forwarded-For": "203.0.113.8"},
        )
        assert spoofed.status_code == 403


def test_concurrent_terminal_signals_with_same_execution_id_keep_one_row(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
    migrated_database: None,
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    token = created["heartbeat_url"].rsplit("/", 1)[-1]
    execution_id = uuid.uuid4()

    async def run_concurrent() -> list[object]:
        engine = build_engine(test_settings)
        session_factory = build_session_factory(engine)

        async def send() -> object:
            async with session_factory() as session:
                return await record_heartbeat(
                    session,
                    token=token,
                    signal=HeartbeatSignal.success,
                    execution_id=execution_id,
                    duration_ms=1500,
                    message=None,
                    client_ip="testclient",
                )

        try:
            return list(await asyncio.gather(send(), send(), return_exceptions=True))
        finally:
            await engine.dispose()

    loop_factory = compatible_loop_factory()
    if loop_factory is None:
        results = asyncio.run(run_concurrent())
    else:
        results = asyncio.run(run_concurrent(), loop_factory=loop_factory)

    assert all(not isinstance(result, BaseException) for result in results), results
    result_values = sorted(str(result.result) for result in results)  # type: ignore[attr-defined]
    assert result_values == ["accepted", "duplicate"]
    with database() as connection:
        row_count = connection.execute(
            "SELECT count(*) FROM executions WHERE execution_id = %s", (execution_id,)
        ).fetchone()[0]
    assert row_count == 1


def test_concurrent_conflicting_terminal_signals_do_not_overwrite_result(
    auth_client: TestClient,
    test_settings: Settings,
    migrated_database: None,
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    token = created["heartbeat_url"].rsplit("/", 1)[-1]
    execution_id = uuid.uuid4()

    async def run_concurrent() -> list[object]:
        engine = build_engine(test_settings)
        session_factory = build_session_factory(engine)

        async def send(signal: HeartbeatSignal) -> object:
            async with session_factory() as session:
                return await record_heartbeat(
                    session,
                    token=token,
                    signal=signal,
                    execution_id=execution_id,
                    duration_ms=100,
                    message="boom" if signal is HeartbeatSignal.fail else None,
                    client_ip="testclient",
                )

        try:
            return list(
                await asyncio.gather(
                    send(HeartbeatSignal.success),
                    send(HeartbeatSignal.fail),
                    return_exceptions=True,
                )
            )
        finally:
            await engine.dispose()

    loop_factory = compatible_loop_factory()
    if loop_factory is None:
        results = asyncio.run(run_concurrent())
    else:
        results = asyncio.run(run_concurrent(), loop_factory=loop_factory)

    errors = [result for result in results if isinstance(result, AppError)]
    accepted = [result for result in results if not isinstance(result, BaseException)]
    assert len(errors) == 1
    assert errors[0].status_code == 409
    assert errors[0].code == "execution_closed"
    assert len(accepted) == 1
    history = auth_client.get(f"/api/v1/monitors/{created['id']}/executions").json()
    assert len(history["items"]) == 1


@contextmanager
def _client_with_ip(settings: Settings, ip: str) -> Iterator[TestClient]:
    with TestClient(
        create_app(settings),
        raise_server_exceptions=False,
        client=(ip, 50000),
        **custom_client_options(),
    ) as client:
        yield client
