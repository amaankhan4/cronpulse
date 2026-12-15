from collections.abc import Callable

from fastapi.testclient import TestClient

from app.core.config import Settings
from tests.auth_helpers import DEFAULT_PASSWORD, OTHER_EMAIL, login, register


def test_login_email_limit_returns_retry_after(
    test_settings: Settings,
    client_factory: Callable[[Settings | None], TestClient],
) -> None:
    settings = test_settings.model_copy(
        update={"login_email_rate_limit": 2, "login_ip_rate_limit": 1000}
    )
    client = client_factory(settings)
    assert register(client).status_code == 201

    first = login(client, password="wrong password one")
    second = login(client, password="wrong password two")
    limited = login(client)

    assert first.status_code == 401
    assert second.status_code == 401
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"
    assert limited.json()["error"]["details"]["retry_after_seconds"] >= 1
    assert int(limited.headers["retry-after"]) >= 1


def test_login_ip_limit_applies_across_different_emails(
    test_settings: Settings,
    client_factory: Callable[[Settings | None], TestClient],
) -> None:
    settings = test_settings.model_copy(
        update={"login_email_rate_limit": 100, "login_ip_rate_limit": 2}
    )
    client = client_factory(settings)

    assert login(client, email="one@example.com").status_code == 401
    assert login(client, email="two@example.com").status_code == 401
    limited = login(client, email="three@example.com")

    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"


def test_registration_ip_limit_counts_successful_signups(
    test_settings: Settings,
    client_factory: Callable[[Settings | None], TestClient],
) -> None:
    settings = test_settings.model_copy(update={"register_ip_rate_limit": 1})
    client = client_factory(settings)

    assert register(client).status_code == 201
    limited = register(client, email=OTHER_EMAIL, password=DEFAULT_PASSWORD)

    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"
