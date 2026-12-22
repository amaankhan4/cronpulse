import uuid
from collections.abc import Callable
from typing import Any

import psycopg
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import Settings
from tests.auth_helpers import (
    DEFAULT_EMAIL,
    OTHER_EMAIL,
    csrf_headers,
    register,
)
from tests.monitor_helpers import create_monitor


def _send(
    client: TestClient,
    created: dict[str, Any],
    action: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    url = f"{created['heartbeat_url']}/{action}"
    response = client.post(url, json=payload) if payload is not None else client.post(url)
    assert response.status_code == 200, response.text
    return response.json()


def _notification_count(
    database: Callable[[], psycopg.Connection[Any]],
    monitor_id: str,
) -> int:
    with database() as connection:
        return connection.execute(
            "SELECT count(*) FROM notifications WHERE monitor_id = %s",
            (uuid.UUID(monitor_id),),
        ).fetchone()[0]


def test_notification_settings_get_auth_tenant_and_no_secrets(
    auth_client: TestClient,
    client_factory: Callable[[Settings | None], TestClient],
    test_settings: Settings,
) -> None:
    anonymous = client_factory()
    anonymous_response = anonymous.get("/api/v1/settings/notifications")
    assert anonymous_response.status_code == 401

    assert register(auth_client).status_code == 201
    alerting = create_monitor(auth_client, name="Alerting").json()
    silent = create_monitor(auth_client, name="Silent", alerts_enabled=False).json()

    response = auth_client.get("/api/v1/settings/notifications")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["account_email"] == DEFAULT_EMAIL
    assert body["alert_cooldown_seconds"] == test_settings.alert_cooldown_seconds
    assert body["email_backend"] == "console"
    assert body["smtp_configured"] is False
    monitors = {item["id"]: item for item in body["monitors"]}
    assert set(monitors) == {alerting["id"], silent["id"]}
    assert monitors[alerting["id"]] == {
        "id": alerting["id"],
        "name": "Alerting",
        "alerts_enabled": True,
    }
    assert monitors[silent["id"]]["alerts_enabled"] is False
    assert "password" not in response.text.lower()

    other = client_factory()
    assert register(other, email=OTHER_EMAIL).status_code == 201
    foreign = create_monitor(other, name="Other monitor").json()
    other_settings = other.get("/api/v1/settings/notifications").json()
    assert other_settings["account_email"] == OTHER_EMAIL
    assert [item["id"] for item in other_settings["monitors"]] == [foreign["id"]]

    smtp_settings = test_settings.model_copy(
        update={
            "email_backend": "smtp",
            "smtp_host": "smtp.internal.example",
            "smtp_from_email": "alerts@example.com",
            "smtp_username": "mailer-login",
            "smtp_password": SecretStr("super-secret-smtp-password"),
            "alert_cooldown_seconds": 0,
        }
    )
    smtp_client = client_factory(smtp_settings)
    assert register(smtp_client, email="smtp-owner@example.com").status_code == 201
    smtp_response = smtp_client.get("/api/v1/settings/notifications")
    assert smtp_response.status_code == 200
    smtp_body = smtp_response.json()
    assert smtp_body["account_email"] == "smtp-owner@example.com"
    assert smtp_body["email_backend"] == "smtp"
    assert smtp_body["smtp_configured"] is True
    assert smtp_body["alert_cooldown_seconds"] == 0
    assert smtp_body["monitors"] == []
    for forbidden in (
        "super-secret-smtp-password",
        "mailer-login",
        "smtp.internal.example",
        "alerts@example.com",
        "password",
    ):
        assert forbidden not in smtp_response.text


def test_patch_notification_settings_requires_csrf_and_validates(
    auth_client: TestClient,
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    url = "/api/v1/settings/notifications"

    assert auth_client.patch(url, json={"alerts_enabled": False}).status_code == 403
    assert (
        auth_client.patch(
            url,
            json={"alerts_enabled": False},
            headers={"X-CSRF-Token": "not-the-token"},
        ).status_code
        == 403
    )

    headers = csrf_headers(auth_client)
    invalid_payloads: list[dict[str, Any]] = [
        {},
        {"alerts_enabled": None},
        {"monitors": []},
        {"monitors": None},
        {
            "monitors": [
                {"id": created["id"], "alerts_enabled": False},
                {"id": created["id"], "alerts_enabled": True},
            ]
        },
        {"alerts_enabled": False, "unknown": True},
        {"monitors": [{"id": "not-a-uuid", "alerts_enabled": False}]},
    ]
    for payload in invalid_payloads:
        response = auth_client.patch(url, json=payload, headers=headers)
        assert response.status_code == 422, (payload, response.text)
    assert auth_client.get(url).json()["monitors"][0]["alerts_enabled"] is True


def test_patch_notification_settings_bulk_per_monitor_and_tenant_isolation(
    auth_client: TestClient,
    client_factory: Callable[[Settings | None], TestClient],
) -> None:
    assert register(auth_client).status_code == 201
    first = create_monitor(auth_client, name="First").json()
    second = create_monitor(auth_client, name="Second").json()
    third = create_monitor(auth_client, name="Third", alerts_enabled=False).json()
    url = "/api/v1/settings/notifications"
    headers = csrf_headers(auth_client)

    bulk_off = auth_client.patch(url, json={"alerts_enabled": False}, headers=headers)
    assert bulk_off.status_code == 200
    assert bulk_off.headers["cache-control"] == "no-store"
    assert all(item["alerts_enabled"] is False for item in bulk_off.json()["monitors"])
    for monitor in (first, second, third):
        detail = auth_client.get(f"/api/v1/monitors/{monitor['id']}").json()
        assert detail["alerts_enabled"] is False

    one_on = auth_client.patch(
        url,
        json={"monitors": [{"id": first["id"], "alerts_enabled": True}]},
        headers=headers,
    )
    assert one_on.status_code == 200
    states = {item["id"]: item["alerts_enabled"] for item in one_on.json()["monitors"]}
    assert states == {first["id"]: True, second["id"]: False, third["id"]: False}

    combined = auth_client.patch(
        url,
        json={
            "alerts_enabled": True,
            "monitors": [{"id": second["id"], "alerts_enabled": False}],
        },
        headers=headers,
    )
    assert combined.status_code == 200
    states = {item["id"]: item["alerts_enabled"] for item in combined.json()["monitors"]}
    assert states == {first["id"]: True, second["id"]: False, third["id"]: True}
    assert auth_client.get(url).headers["cache-control"] == "no-store"

    other = client_factory()
    assert register(other, email=OTHER_EMAIL).status_code == 201
    foreign = create_monitor(other, name="Foreign").json()
    foreign_before = other.get(f"/api/v1/monitors/{foreign['id']}").json()["alerts_enabled"]

    rejected = auth_client.patch(
        url,
        json={
            "monitors": [
                {"id": first["id"], "alerts_enabled": False},
                {"id": foreign["id"], "alerts_enabled": False},
            ]
        },
        headers=headers,
    )
    assert rejected.status_code == 404
    assert rejected.json()["error"]["code"] == "monitor_not_found"
    assert auth_client.get(f"/api/v1/monitors/{first['id']}").json()["alerts_enabled"] is True
    assert other.get(f"/api/v1/monitors/{foreign['id']}").json()["alerts_enabled"] == foreign_before

    rejected_foreign = auth_client.patch(
        url,
        json={"alerts_enabled": False, "monitors": [{"id": foreign["id"], "alerts_enabled": True}]},
        headers=headers,
    )
    assert rejected_foreign.status_code == 404
    assert auth_client.get(f"/api/v1/monitors/{first['id']}").json()["alerts_enabled"] is True
    assert auth_client.get(f"/api/v1/monitors/{second['id']}").json()["alerts_enabled"] is False
    assert other.get(f"/api/v1/monitors/{foreign['id']}").json()["alerts_enabled"] == foreign_before

    missing = auth_client.patch(
        url,
        json={"monitors": [{"id": str(uuid.uuid4()), "alerts_enabled": True}]},
        headers=headers,
    )
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "monitor_not_found"


def test_settings_toggles_control_future_alert_and_recovery_notifications(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    monitor_id = created["id"]
    url = "/api/v1/settings/notifications"
    headers = csrf_headers(auth_client)

    disabled = auth_client.patch(
        url,
        json={"monitors": [{"id": monitor_id, "alerts_enabled": False}]},
        headers=headers,
    )
    assert disabled.status_code == 200
    _send(auth_client, created, "fail", {"message": "silent"})
    assert _notification_count(database, monitor_id) == 0
    incident = auth_client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"][0]
    assert incident["alert_enqueued_at"] is None

    enabled = auth_client.patch(
        url,
        json={"monitors": [{"id": monitor_id, "alerts_enabled": True}]},
        headers=headers,
    )
    assert enabled.status_code == 200
    _send(auth_client, created, "success")
    assert _notification_count(database, monitor_id) == 0

    _send(auth_client, created, "fail", {"message": "now alerting"})
    assert _notification_count(database, monitor_id) == 1
    incidents = auth_client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"]
    assert len(incidents) == 2
    assert incidents[0]["alert_enqueued_at"] is not None


def test_new_account_without_monitors_can_read_and_update_settings(
    auth_client: TestClient,
) -> None:
    assert register(auth_client).status_code == 201
    url = "/api/v1/settings/notifications"
    assert auth_client.get(url).json()["monitors"] == []
    updated = auth_client.patch(
        url,
        json={"alerts_enabled": True},
        headers=csrf_headers(auth_client),
    )
    assert updated.status_code == 200
    assert updated.json()["monitors"] == []
    rejected = auth_client.patch(
        url,
        json={"monitors": [{"id": str(uuid.uuid4()), "alerts_enabled": True}]},
        headers=csrf_headers(auth_client),
    )
    assert rejected.status_code == 404
