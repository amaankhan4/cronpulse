import signal

import pytest
from fastapi.testclient import TestClient

from app.__main__ import build_server
from app.core.config import Settings


def test_liveness_does_not_require_database(client: TestClient) -> None:
    response = client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["x-request-id"]


@pytest.mark.integration
def test_readiness_checks_database_and_migrations(ready_client: TestClient) -> None:
    response = ready_client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "checks": {"database": "ok", "migrations": "ok"},
    }
    assert response.headers["cache-control"] == "no-store"


def test_readiness_fails_safely_without_database(
    unavailable_db_client: TestClient,
) -> None:
    response = unavailable_db_client.get("/health/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "checks": {"database": "unavailable", "migrations": "unknown"},
    }
    assert "not-the-real-password" not in response.text
    assert response.headers["cache-control"] == "no-store"


def test_readiness_fails_during_graceful_shutdown(ready_client: TestClient) -> None:
    ready_client.app.state.shutting_down = True

    response = ready_client.get("/health/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "checks": {"shutdown": "in_progress"},
    }
    assert response.headers["cache-control"] == "no-store"


def test_server_sets_shutdown_drain_flag_and_hardened_uvicorn_options(
    ready_client: TestClient,
    test_settings: Settings,
) -> None:
    server = build_server(ready_client.app, test_settings)

    assert server.config.timeout_graceful_shutdown == test_settings.graceful_shutdown_seconds
    assert server.config.access_log is False
    assert server.config.server_header is False
    assert server.config.date_header is False
    assert server.config.proxy_headers is False

    ready_client.app.state.shutting_down = False
    server.handle_exit(signal.SIGTERM, None)

    assert ready_client.app.state.shutting_down is True
    assert server.should_exit is True
    assert ready_client.get("/health/ready").status_code == 503
