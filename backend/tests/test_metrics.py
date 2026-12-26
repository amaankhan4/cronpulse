import asyncio
import http.client
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.metrics import METRICS, MetricsRegistry, record_http_request
from app.core.metrics_server import MetricsServer
from app.db.session import build_engine, build_session_factory
from app.worker.detector import sweep_due_monitors
from app.worker.outbox import dispatch_due_notifications, update_outbox_metrics
from tests.async_helpers import run_async
from tests.auth_helpers import register
from tests.monitor_helpers import create_monitor

SAMPLE_PATTERN = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')


def _parse_samples(text: str) -> list[tuple[str, dict[str, str], float]]:
    samples: list[tuple[str, dict[str, str], float]] = []
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        sample, raw_value = line.rsplit(" ", 1)
        if "{" in sample:
            name, rest = sample.split("{", 1)
            labels = dict(SAMPLE_PATTERN.findall(rest[:-1]))
        else:
            name, labels = sample, {}
        samples.append((name, labels, float(raw_value)))
    return samples


def _metric_value(text: str, name: str, **labels: str) -> float:
    matches = [
        value
        for sample_name, sample_labels, value in _parse_samples(text)
        if sample_name == name and sample_labels == labels
    ]
    assert matches, f"Missing sample {name}{labels} in metrics:\n{text}"
    return matches[0]


def _http_request(
    port: int,
    method: str,
    path: str,
) -> tuple[int, dict[str, str], bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request(method, path)
        response = connection.getresponse()
        body = response.read()
        headers = {key.lower(): value for key, value in response.getheaders()}
        return response.status, headers, body
    finally:
        connection.close()


def _worker_async(settings: Settings, *, due_monitor_id: uuid.UUID | None = None) -> dict[str, Any]:
    async def run() -> dict[str, Any]:
        engine = build_engine(settings)
        session_factory = build_session_factory(engine)
        transport = RecordingTransport()
        try:
            sweep_result = None
            if due_monitor_id is not None:
                async with session_factory() as session:
                    sweep_result = await sweep_due_monitors(session, settings)
            await update_outbox_metrics(session_factory)
            before_dispatch = METRICS.render()
            dispatch_result = await dispatch_due_notifications(
                session_factory,
                settings,
                transport,
            )
            return {
                "sweep": sweep_result,
                "before_dispatch": before_dispatch,
                "dispatch": dispatch_result,
                "delivered": transport.delivered,
            }
        finally:
            await engine.dispose()

    return run_async(run())


class RecordingTransport:
    def __init__(self) -> None:
        self.delivered: list[Any] = []

    async def send(self, notification: Any) -> None:
        self.delivered.append(notification)


def test_metrics_registry_renders_counter_gauge_and_histogram() -> None:
    registry = MetricsRegistry()
    registry.define_counter("test_requests_total", "Total requests.", ("method", "status"))
    registry.define_gauge("test_in_flight", "In flight.")
    registry.define_histogram(
        "test_latency_seconds",
        "Latency.",
        ("route",),
        buckets=(0.1, 1.0),
    )
    registry.inc("test_requests_total", {"method": "GET", "status": "200"})
    registry.inc("test_requests_total", {"method": "GET", "status": "200"}, amount=2)
    registry.set("test_in_flight", 0)
    registry.observe("test_latency_seconds", 0.05, {"route": "/a"})
    registry.observe("test_latency_seconds", 0.5, {"route": "/a"})
    registry.observe("test_latency_seconds", 2.0, {"route": "/a"})

    text = registry.render()

    assert "# HELP test_requests_total Total requests." in text
    assert "# TYPE test_requests_total counter" in text
    assert _metric_value(text, "test_requests_total", method="GET", status="200") == 3
    assert _metric_value(text, "test_in_flight") == 0
    assert "# TYPE test_latency_seconds histogram" in text
    assert _metric_value(text, "test_latency_seconds_bucket", route="/a", le="0.1") == 1
    assert _metric_value(text, "test_latency_seconds_bucket", route="/a", le="1") == 2
    assert _metric_value(text, "test_latency_seconds_bucket", route="/a", le="+Inf") == 3
    assert _metric_value(text, "test_latency_seconds_count", route="/a") == 3
    assert _metric_value(text, "test_latency_seconds_sum", route="/a") == pytest.approx(2.55)

    # Resetting samples keeps definitions so the registry remains usable.
    registry.reset()
    assert "test_requests_total{" not in registry.render()
    assert "# TYPE test_requests_total counter" in registry.render()


def test_metrics_registry_escapes_labels_and_validates_usage() -> None:
    registry = MetricsRegistry()
    registry.define_counter("escaped_total", "Escaped.", ("value",))
    registry.inc("escaped_total", {"value": 'a"b\\c\nd'})
    text = registry.render()
    assert 'escaped_total{value="a\\"b\\\\c\\nd"} 1' in text

    registry.define_counter("escaped_total", "Escaped.", ("value",))
    with pytest.raises(ValueError, match="already defined"):
        registry.define_counter("escaped_total", "Different help.", ("value",))
    with pytest.raises(ValueError, match="expects labels"):
        registry.inc("escaped_total", {"other": "x"})
    with pytest.raises(ValueError, match="Unknown counter metric"):
        registry.inc("missing_total")
    with pytest.raises(ValueError, match="Unknown gauge metric"):
        registry.set("escaped_total", 1)
    with pytest.raises(ValueError, match="strictly increasing"):
        registry.define_histogram("bad_hist", "Bad.", buckets=(1.0, 0.5))


def test_record_http_request_normalizes_method_route_and_duration() -> None:
    METRICS.reset()
    record_http_request(
        method="BREW",
        route="not-a-route",
        status=418,
        duration_seconds=-3.0,
    )
    record_http_request(
        method="post",
        route="/api/v1/auth/login",
        status=200,
        duration_seconds=0.25,
    )
    text = METRICS.render()
    assert (
        _metric_value(
            text,
            "cronpulse_http_requests_total",
            method="OTHER",
            route="unmatched",
            status="418",
        )
        == 1
    )
    assert (
        _metric_value(
            text,
            "cronpulse_http_requests_total",
            method="POST",
            route="/api/v1/auth/login",
            status="200",
        )
        == 1
    )
    assert (
        _metric_value(
            text,
            "cronpulse_http_request_duration_seconds_sum",
            method="OTHER",
            route="unmatched",
        )
        == 0
    )
    assert (
        _metric_value(
            text,
            "cronpulse_http_request_duration_seconds_count",
            method="POST",
            route="/api/v1/auth/login",
        )
        == 1
    )


def test_metrics_server_endpoint_contract() -> None:
    async def run() -> None:
        server = MetricsServer(
            host="127.0.0.1",
            port=0,
            render=lambda: 'demo_metric{kind="ok"} 1\n',
        )
        await server.start()
        try:
            assert server.bound_port is not None
            reader, writer = await asyncio.open_connection("127.0.0.1", server.bound_port)
            writer.write(b"GET /metrics HTTP/1.1\r\nHost: localhost\r\n\r\n")
            await writer.drain()
            response = await reader.read()
            writer.close()
            await writer.wait_closed()
            assert response.startswith(b"HTTP/1.1 200 OK\r\n")
            assert b"Content-Type: text/plain; version=0.0.4; charset=utf-8" in response
            assert b"Cache-Control: no-store" in response
            assert response.endswith(b'demo_metric{kind="ok"} 1\n')
        finally:
            await server.stop()
            assert server.bound_port is None

    run_async(run())


def test_metrics_served_only_on_internal_port(
    test_settings: Settings,
    client_factory: Callable[[Settings | None], TestClient],
) -> None:
    settings = test_settings.model_copy(update={"metrics_enabled": True, "metrics_port": 0})
    client = client_factory(settings)
    port = client.app.state.metrics_port
    assert isinstance(port, int)
    assert port > 0

    # The public API app must not expose metrics.
    public = client.get("/metrics")
    assert public.status_code == 404
    assert "cronpulse_http_requests_total" not in public.text

    status, headers, body = _http_request(port, "GET", "/metrics")
    assert status == 200
    assert headers["content-type"] == "text/plain; version=0.0.4; charset=utf-8"
    assert headers["cache-control"] == "no-store"
    text = body.decode("utf-8")
    assert "# HELP cronpulse_http_requests_total" in text
    assert "# TYPE cronpulse_http_request_duration_seconds histogram" in text
    for state in ("checked_out", "checked_in", "overflow", "size"):
        assert (
            _metric_value(
                text,
                "cronpulse_db_pool_connections",
                state=state,
            )
            >= 0
        )

    head_status, head_headers, head_body = _http_request(port, "HEAD", "/metrics")
    assert head_status == 200
    assert head_body == b""
    assert int(head_headers["content-length"]) > 0

    post_status, post_headers, _ = _http_request(port, "POST", "/metrics")
    assert post_status == 405
    assert post_headers["allow"] == "GET, HEAD"
    assert post_headers["cache-control"] == "no-store"

    missing_status, _, _ = _http_request(port, "GET", "/other")
    assert missing_status == 404

    query_status, _, _ = _http_request(port, "GET", "/metrics?debug=1")
    assert query_status == 200


def test_metrics_can_be_disabled(
    test_settings: Settings,
    client_factory: Callable[[Settings | None], TestClient],
) -> None:
    settings = test_settings.model_copy(update={"metrics_enabled": False, "metrics_port": 0})
    client = client_factory(settings)
    assert client.app.state.metrics_port is None
    assert client.app.state.metrics_server is None
    assert client.get("/health/live").status_code == 200


def test_http_metrics_use_route_templates_and_exclude_sensitive_values(
    test_settings: Settings,
    client_factory: Callable[[Settings | None], TestClient],
) -> None:
    METRICS.reset()
    settings = test_settings.model_copy(update={"metrics_enabled": True, "metrics_port": 0})
    client = client_factory(settings)
    email = "metrics-owner@example.com"
    password = "correct horse battery staple"
    assert register(client, email=email, password=password).status_code == 201
    created_response = create_monitor(client, name="Metrics job")
    assert created_response.status_code == 201
    created = created_response.json()
    monitor_id = created["id"]
    token = created["heartbeat_url"].rsplit("/", 1)[-1]
    assert client.post(f"/api/v1/hb/{token}/success").status_code == 200
    assert client.get(f"/api/v1/monitors/{monitor_id}").status_code == 200
    assert client.get("/api/v1/dashboard/summary").status_code == 200
    secret_path = f"/api/v1/does-not-exist-{uuid.uuid4().hex}"
    assert client.get(secret_path).status_code == 404

    port = client.app.state.metrics_port
    status, _, body = _http_request(port, "GET", "/metrics")
    assert status == 200
    text = body.decode("utf-8")

    for sensitive in (email, password, token, monitor_id, secret_path):
        assert sensitive not in text
    assert "cp_hb_" not in text

    assert (
        _metric_value(
            text,
            "cronpulse_http_requests_total",
            method="POST",
            route="/auth/register",
            status="201",
        )
        == 1
    )
    assert (
        _metric_value(
            text,
            "cronpulse_http_requests_total",
            method="POST",
            route="/monitors",
            status="201",
        )
        == 1
    )
    assert (
        _metric_value(
            text,
            "cronpulse_http_requests_total",
            method="POST",
            route="/hb/{token}/success",
            status="200",
        )
        == 1
    )
    assert (
        _metric_value(
            text,
            "cronpulse_http_requests_total",
            method="GET",
            route="/monitors/{monitor_id}",
            status="200",
        )
        == 1
    )
    assert (
        _metric_value(
            text,
            "cronpulse_http_requests_total",
            method="GET",
            route="/dashboard/summary",
            status="200",
        )
        == 1
    )
    assert (
        _metric_value(
            text,
            "cronpulse_http_requests_total",
            method="GET",
            route="unmatched",
            status="404",
        )
        == 1
    )
    assert (
        _metric_value(
            text,
            "cronpulse_http_request_duration_seconds_count",
            method="POST",
            route="/hb/{token}/success",
        )
        == 1
    )
    assert (
        _metric_value(
            text,
            "cronpulse_heartbeats_total",
            signal="success",
            result="accepted",
        )
        == 1
    )

    http_series = [
        (name, labels)
        for name, labels, _value in _parse_samples(text)
        if name == "cronpulse_http_requests_total"
    ]
    assert len(http_series) == 6
    assert {labels["route"] for _name, labels in http_series} == {
        "/auth/register",
        "/monitors",
        "/hb/{token}/success",
        "/monitors/{monitor_id}",
        "/dashboard/summary",
        "unmatched",
    }


def test_worker_detection_and_outbox_metrics(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    METRICS.reset()
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    with database() as connection:
        connection.execute(
            "UPDATE monitors SET next_due_at = %s WHERE id = %s",
            (datetime.now(UTC) - timedelta(seconds=5), uuid.UUID(created["id"])),
        )

    outcome = _worker_async(test_settings, due_monitor_id=uuid.UUID(created["id"]))

    sweep = outcome["sweep"]
    assert sweep.monitors_marked_late == 1
    assert sweep.alerts_enqueued == 1
    before = outcome["before_dispatch"]
    assert _metric_value(before, "cronpulse_monitors_due_backlog") == 1
    assert _metric_value(before, "cronpulse_detection_lag_seconds") >= 4.0
    assert (
        _metric_value(
            before,
            "cronpulse_notifications_enqueued_total",
            kind="missed",
        )
        == 1
    )
    assert _metric_value(before, "cronpulse_outbox_pending") == 1
    assert _metric_value(before, "cronpulse_outbox_oldest_pending_age_seconds") >= 0

    dispatch = outcome["dispatch"]
    assert dispatch.sent == 1
    assert len(outcome["delivered"]) == 1
    after = METRICS.render()
    assert (
        _metric_value(
            after,
            "cronpulse_notifications_delivery_total",
            result="sent",
        )
        == 1
    )
    assert _metric_value(after, "cronpulse_outbox_pending") == 0
    assert _metric_value(after, "cronpulse_outbox_oldest_pending_age_seconds") == 0
