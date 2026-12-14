import pytest
from fastapi.testclient import TestClient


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
