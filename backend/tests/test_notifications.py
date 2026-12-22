import io
import random
import smtplib
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from app.core.config import Settings
from app.db.models import IncidentKind, Notification
from app.db.session import build_engine, build_session_factory
from app.services.email import (
    ConsoleTransport,
    EmailDeliveryError,
    PermanentEmailDeliveryError,
    SmtpTransport,
    build_email_message,
    build_transport,
)
from app.services.notifications import (
    render_alert_email,
    render_recovery_email,
    retry_delay_seconds,
    sanitize_subject,
)
from app.worker.detector import sweep_due_monitors
from tests.async_helpers import run_async
from tests.auth_helpers import DEFAULT_EMAIL, csrf_headers, register
from tests.monitor_helpers import create_monitor

NOTIFICATION_COLUMNS = (
    "id, dedupe_key, user_id, monitor_id, incident_id, kind, recipient_email, subject, "
    "body_text, body_html, status, attempts, max_attempts, next_attempt_at, locked_at, "
    "sent_at, last_error, created_at, updated_at"
)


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


def _notifications(
    database: Callable[[], psycopg.Connection[Any]],
    monitor_id: str | None = None,
) -> list[dict[str, Any]]:
    query = f"SELECT {NOTIFICATION_COLUMNS} FROM notifications"  # noqa: S608
    params: tuple[Any, ...] = ()
    if monitor_id is not None:
        query += " WHERE monitor_id = %s"
        params = (uuid.UUID(monitor_id),)
    query += " ORDER BY id ASC"
    with database() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            return list(cursor.execute(query, params).fetchall())


def _make_due(database: Callable[[], psycopg.Connection[Any]], monitor_id: str) -> None:
    with database() as connection:
        connection.execute(
            "UPDATE monitors SET next_due_at = now() - interval '1 second' WHERE id = %s",
            (uuid.UUID(monitor_id),),
        )


def _run_sweep(settings: Settings) -> Any:
    async def run() -> Any:
        engine = build_engine(settings)
        session_factory = build_session_factory(engine)
        try:
            async with session_factory() as session:
                return await sweep_due_monitors(session, settings)
        finally:
            await engine.dispose()

    return run_async(run())


def _smtp_settings(base: Settings, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "app_env": "test",
        "app_secret_key": "test-only-secret-key-with-at-least-32-characters",
        "database_url": base.database_url.get_secret_value(),
        "email_backend": "smtp",
        "smtp_host": "smtp.example.com",
        "smtp_from_email": "alerts@example.com",
    }
    values.update(overrides)
    return Settings(**values)


def _sample_notification(
    *,
    recipient_email: str = "owner@example.com",
    subject: str = "Alert",
) -> Notification:
    return Notification(
        recipient_email=recipient_email,
        subject=subject,
        body_text="Plain body",
        body_html="<p>HTML body</p>",
    )


def test_sanitize_subject_strips_control_characters_and_bounds_length() -> None:
    assert sanitize_subject("Hello\r\nBcc: evil@example.com") == "Hello Bcc: evil@example.com"
    assert sanitize_subject("ok\x00\x07 title") == "ok title"
    assert sanitize_subject("\r\n\x00") == "CronPulse notification"

    truncated = sanitize_subject("a" * 400)
    assert len(truncated) == 255
    assert truncated.endswith("...")
    assert truncated.startswith("a" * 250)


def test_render_emails_escape_html_and_never_include_secrets() -> None:
    monitor = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        name='<b>Nightly & "backup"</b>',
        interval_seconds=3600,
        grace_seconds=300,
        alerts_enabled=True,
    )
    opened_at = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
    failure_message = '<script>alert("x")</script>\r\nBcc: evil@example.com'

    alert = render_alert_email(
        monitor=monitor,
        kind=IncidentKind.failure,
        opened_at=opened_at,
        failure_message=failure_message,
    )

    assert alert.subject.startswith("[CronPulse] Job failed:")
    assert "\r" not in alert.subject
    assert "\n" not in alert.subject
    assert len(alert.subject) <= 255
    assert "&lt;b&gt;Nightly &amp; &quot;backup&quot;&lt;/b&gt;" in alert.body_html
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in alert.body_html
    assert "<script>" not in alert.body_html
    assert "<b>Nightly" not in alert.body_html
    assert "2026-12-22T10:00:00Z" in alert.body_text
    assert "Failure message:" in alert.body_text
    assert "cp_hb_" not in alert.body_text
    assert "/hb/" not in alert.body_text
    assert "http" not in alert.body_text

    recovery = render_recovery_email(
        monitor=monitor,
        incident_kind=IncidentKind.missed.value,
        opened_at=opened_at,
        resolved_at=opened_at + timedelta(minutes=5),
    )

    assert recovery.subject.startswith("[CronPulse] Recovered:")
    assert "&lt;b&gt;Nightly &amp;" in recovery.body_html
    assert "<b>Nightly" not in recovery.body_html
    assert "Failure message:" not in recovery.body_text
    assert "cp_hb_" not in recovery.body_text

    long_monitor = SimpleNamespace(
        id=monitor.id,
        user_id=monitor.user_id,
        name="z" * 300,
        interval_seconds=60,
        grace_seconds=0,
        alerts_enabled=True,
    )
    long_alert = render_alert_email(
        monitor=long_monitor,
        kind=IncidentKind.missed,
        opened_at=opened_at,
    )
    assert len(long_alert.subject) == 255
    assert long_alert.subject.endswith("...")


def test_build_email_message_sets_safe_headers_and_alternative_bodies(
    test_settings: Settings,
) -> None:
    settings = _smtp_settings(test_settings)
    notification = _sample_notification(
        subject="Alert\r\nBcc: attacker@example.com\r\nX-Injected: yes",
    )

    message = build_email_message(notification, settings)

    assert message["To"] == "owner@example.com"
    assert message["From"] == "CronPulse <alerts@example.com>"
    assert message["Subject"] == "Alert Bcc: attacker@example.com X-Injected: yes"
    assert "\r" not in str(message["Subject"])
    assert "\n" not in str(message["Subject"])
    assert message.get_content_type() == "multipart/alternative"
    content_types = {part.get_content_type() for part in message.walk()}
    assert {"text/plain", "text/html"} <= content_types
    plain_part = message.get_body(preferencelist=("plain",))
    html_part = message.get_body(preferencelist=("html",))
    assert plain_part is not None
    assert html_part is not None
    assert plain_part.get_content().strip() == "Plain body"
    assert html_part.get_content().strip() == "<p>HTML body</p>"

    injected_recipient = _sample_notification(
        recipient_email="victim@example.com\r\nBcc: attacker@example.com",
    )
    with pytest.raises(PermanentEmailDeliveryError, match="recipient"):
        build_email_message(injected_recipient, settings)

    with pytest.raises(PermanentEmailDeliveryError, match="sender"):
        build_email_message(_sample_notification(), test_settings)


def test_retry_delay_schedule_has_bounded_jitter() -> None:
    rng = random.Random(1234)  # noqa: S311 - jitter is not a security decision
    bases = (60, 300, 900, 3_600, 21_600)
    for attempts, base in enumerate(bases, start=1):
        delay = retry_delay_seconds(attempts, rng=rng)
        assert base <= delay <= base * 1.1
    assert retry_delay_seconds(9, rng=rng) <= 21_600 * 1.1
    assert retry_delay_seconds(0, rng=random.Random(7)) == retry_delay_seconds(  # noqa: S311
        1,
        rng=random.Random(7),  # noqa: S311
    )


def test_console_transport_prints_preview_and_build_transport_selection(
    test_settings: Settings,
) -> None:
    buffer = io.StringIO()
    transport = ConsoleTransport(stream=buffer)
    notification = _sample_notification(subject="Hello\r\nBcc: x")

    run_async(transport.send(notification))

    output = buffer.getvalue()
    assert "To: owner@example.com" in output
    assert "Subject: Hello Bcc: x" in output
    assert "Plain body" in output
    assert "\r" not in output
    assert isinstance(build_transport(test_settings), ConsoleTransport)
    assert isinstance(build_transport(_smtp_settings(test_settings)), SmtpTransport)


@pytest.mark.parametrize(
    ("error", "permanent"),
    (
        (smtplib.SMTPResponseException(550, b"5.1.1 rejected"), True),
        (smtplib.SMTPRecipientsRefused({"owner@example.com": (550, b"no")}), True),
        (smtplib.SMTPResponseException(451, b"4.3.0 temporary"), False),
        (smtplib.SMTPException("generic smtp failure"), False),
        (smtplib.SMTPServerDisconnected("closed"), False),
        (OSError("connection lost"), False),
    ),
)
def test_smtp_transport_classifies_delivery_errors(
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    permanent: bool,
) -> None:
    calls: list[str] = []

    class FakeSMTP:
        def __init__(self, host: str, port: int, timeout: int | None = None) -> None:
            calls.append(f"connect:{host}:{port}:{timeout}")

        def ehlo(self) -> None:
            calls.append("ehlo")

        def starttls(self, *, context: object) -> None:
            calls.append("starttls")

        def login(self, username: str, password: str) -> None:
            calls.append(f"login:{username}:{password}")

        def send_message(self, message: EmailMessage) -> None:
            calls.append("send_message")
            raise error

        def quit(self) -> None:
            calls.append("quit")

        def close(self) -> None:
            calls.append("close")

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    settings = _smtp_settings(
        test_settings,
        smtp_username="mailer",
        smtp_password="smtp-secret",
    )
    transport = SmtpTransport(settings)

    if permanent:
        with pytest.raises(PermanentEmailDeliveryError):
            run_async(transport.send(_sample_notification()))
    else:
        with pytest.raises(EmailDeliveryError) as raised:
            run_async(transport.send(_sample_notification()))
        assert not isinstance(raised.value, PermanentEmailDeliveryError)

    assert "connect:smtp.example.com:587:10" in calls
    assert "starttls" in calls
    assert "login:mailer:smtp-secret" in calls
    assert "send_message" in calls


def test_smtp_transport_uses_implicit_tls_when_configured(
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    class FakeSMTPSSL:
        def __init__(self, host: str, port: int, timeout: int | None = None, **kwargs: object):
            calls.append(f"ssl:{host}:{port}:{timeout}")
            assert "context" in kwargs

        def ehlo(self) -> None:
            calls.append("ehlo")

        def send_message(self, message: EmailMessage) -> None:
            calls.append("send_message")

        def quit(self) -> None:
            calls.append("quit")

        def close(self) -> None:
            pass

    def fail_smtp(*args: object, **kwargs: object) -> None:
        raise AssertionError("plain SMTP should not be used for implicit TLS")

    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTPSSL)
    monkeypatch.setattr(smtplib, "SMTP", fail_smtp)
    settings = _smtp_settings(test_settings, smtp_security="ssl", smtp_port=465)

    run_async(SmtpTransport(settings).send(_sample_notification()))

    assert calls == ["ssl:smtp.example.com:465:10", "ehlo", "send_message", "quit"]


def test_failure_alert_and_recovery_notifications_are_rendered_and_deduped(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    user = register(auth_client).json()
    created = create_monitor(
        auth_client,
        name='<script>alert("x")</script> nightly backup',
        interval_seconds=3600,
        grace_seconds=300,
    ).json()
    monitor_id = created["id"]
    token = created["heartbeat_url"].rsplit("/", 1)[-1]
    assert token.startswith("cp_hb_")

    _send(
        auth_client,
        created,
        "fail",
        {"message": "<img src=x onerror=alert(1)>\r\nBcc: evil@example.com"},
    )

    incidents = auth_client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"]
    assert len(incidents) == 1
    incident = incidents[0]
    assert incident["kind"] == "failure"
    assert incident["alert_enqueued_at"] is not None

    rows = _notifications(database, monitor_id)
    assert len(rows) == 1
    alert = rows[0]
    assert alert["dedupe_key"] == f"incident:{incident['id']}:alert"
    assert alert["user_id"] == uuid.UUID(user["id"])
    assert alert["incident_id"] == incident["id"]
    assert alert["kind"] == "failure"
    assert alert["recipient_email"] == DEFAULT_EMAIL
    assert alert["status"] == "pending"
    assert alert["attempts"] == 0
    assert alert["max_attempts"] == test_settings.notification_max_attempts
    assert alert["locked_at"] is None
    assert alert["sent_at"] is None
    assert alert["last_error"] is None
    assert "\r" not in alert["subject"]
    assert "\n" not in alert["subject"]
    assert len(alert["subject"]) <= 255
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in alert["body_html"]
    assert "&lt;img src=x onerror=alert(1)&gt;" in alert["body_html"]
    assert "<script>" not in alert["body_html"]
    assert "<img" not in alert["body_html"]
    assert "Failure message:" in alert["body_text"]
    for payload in (alert["subject"], alert["body_text"], alert["body_html"]):
        assert token not in payload
        assert "cp_hb_" not in payload
        assert created["heartbeat_url"] not in payload

    with database() as connection:
        last_alert_at = connection.execute(
            "SELECT last_alert_enqueued_at FROM monitors WHERE id = %s",
            (uuid.UUID(monitor_id),),
        ).fetchone()[0]
    assert last_alert_at is not None

    _send(auth_client, created, "fail", {"message": "repeated failure"})
    assert len(_notifications(database, monitor_id)) == 1

    _send(auth_client, created, "success", {"duration_ms": 25})
    rows = _notifications(database, monitor_id)
    assert len(rows) == 2
    recovery = rows[1]
    assert recovery["dedupe_key"] == f"incident:{incident['id']}:recovery"
    assert recovery["kind"] == "recovery"
    assert recovery["recipient_email"] == DEFAULT_EMAIL
    assert recovery["status"] == "pending"
    assert recovery["subject"].startswith("[CronPulse] Recovered:")
    assert "&lt;script&gt;" in recovery["body_html"]
    assert "<script>" not in recovery["body_html"]
    assert "Repeated failure" not in recovery["body_text"]
    assert "repeated failure" not in recovery["body_text"]
    for payload in (recovery["subject"], recovery["body_text"], recovery["body_html"]):
        assert token not in payload
        assert "cp_hb_" not in payload


def test_missed_incident_alert_and_recovery_are_enqueued(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(
        auth_client,
        name="Missed <job>",
        interval_seconds=3600,
        grace_seconds=300,
    ).json()
    monitor_id = created["id"]
    token = created["heartbeat_url"].rsplit("/", 1)[-1]
    _make_due(database, monitor_id)

    result = _run_sweep(test_settings)
    assert result.monitors_marked_late == 1
    assert result.incidents_opened == 1
    assert result.alerts_enqueued == 1

    incident = auth_client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"][0]
    assert incident["kind"] == "missed"
    assert incident["alert_enqueued_at"] is not None
    rows = _notifications(database, monitor_id)
    assert len(rows) == 1
    alert = rows[0]
    assert alert["kind"] == "missed"
    assert alert["dedupe_key"] == f"incident:{incident['id']}:alert"
    assert alert["subject"].startswith("[CronPulse] Missed run:")
    assert "missed its deadline" in alert["body_text"]
    assert "&lt;job&gt;" in alert["body_html"]
    assert "<job>" not in alert["body_html"]
    assert token not in alert["body_text"]
    assert "cp_hb_" not in alert["body_html"]

    _send(auth_client, created, "success", {"duration_ms": 10})
    rows = _notifications(database, monitor_id)
    assert len(rows) == 2
    assert rows[1]["kind"] == "recovery"
    assert rows[1]["dedupe_key"] == f"incident:{incident['id']}:recovery"


def test_silent_incidents_and_toggled_alerts_never_send_email(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    alerts_off = create_monitor(
        auth_client,
        name="Alerts off",
        alerts_enabled=False,
    ).json()
    _send(auth_client, alerts_off, "fail", {"message": "silent failure"})
    assert _notifications(database, alerts_off["id"]) == []
    incidents = auth_client.get(f"/api/v1/monitors/{alerts_off['id']}/incidents").json()["items"]
    assert incidents[0]["alert_enqueued_at"] is None

    enabled_mid_incident = auth_client.patch(
        f"/api/v1/monitors/{alerts_off['id']}",
        json={"alerts_enabled": True},
        headers=csrf_headers(auth_client),
    )
    assert enabled_mid_incident.status_code == 200
    _send(auth_client, alerts_off, "fail", {"message": "same silent incident"})
    assert _notifications(database, alerts_off["id"]) == []
    _send(auth_client, alerts_off, "success")
    assert _notifications(database, alerts_off["id"]) == []

    disabled_after_alert = create_monitor(auth_client, name="Disabled later").json()
    _send(auth_client, disabled_after_alert, "fail", {"message": "alerted failure"})
    assert len(_notifications(database, disabled_after_alert["id"])) == 1
    disabled = auth_client.patch(
        f"/api/v1/monitors/{disabled_after_alert['id']}",
        json={"alerts_enabled": False},
        headers=csrf_headers(auth_client),
    )
    assert disabled.status_code == 200
    _send(auth_client, disabled_after_alert, "success")
    assert len(_notifications(database, disabled_after_alert["id"])) == 1


def test_cooldown_silent_incident_gets_no_alert_or_recovery_email(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    monitor_id = created["id"]

    _send(auth_client, created, "fail", {"message": "first"})
    _send(auth_client, created, "success")
    assert [row["kind"] for row in _notifications(database, monitor_id)] == [
        "failure",
        "recovery",
    ]

    _send(auth_client, created, "fail", {"message": "within cooldown"})
    incidents = auth_client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"]
    assert len(incidents) == 2
    assert incidents[0]["alert_enqueued_at"] is None
    assert len(_notifications(database, monitor_id)) == 2

    _send(auth_client, created, "success")
    assert (
        incidents[0]["id"]
        == auth_client.get(f"/api/v1/monitors/{monitor_id}/incidents").json()["items"][0]["id"]
    )
    assert len(_notifications(database, monitor_id)) == 2


def test_pause_cancels_pending_and_sending_notifications(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    sending_monitor = create_monitor(auth_client, name="Sending").json()
    pending_monitor = create_monitor(auth_client, name="Pending").json()
    _send(auth_client, sending_monitor, "fail", {"message": "in flight"})
    _send(auth_client, pending_monitor, "fail", {"message": "queued"})

    with database() as connection:
        connection.execute(
            "UPDATE notifications SET status = 'sending', locked_at = now(), attempts = 1 "
            "WHERE monitor_id = %s",
            (uuid.UUID(sending_monitor["id"]),),
        )

    for monitor in (sending_monitor, pending_monitor):
        paused = auth_client.post(
            f"/api/v1/monitors/{monitor['id']}/pause",
            headers=csrf_headers(auth_client),
        )
        assert paused.status_code == 200
        assert paused.json()["status"] == "paused"
        rows = _notifications(database, monitor["id"])
        assert len(rows) == 1
        assert rows[0]["status"] == "cancelled"
        assert rows[0]["locked_at"] is None
        assert rows[0]["sent_at"] is None
        incidents = auth_client.get(f"/api/v1/monitors/{monitor['id']}/incidents").json()["items"]
        assert incidents[0]["resolution"] == "paused"
        assert incidents[0]["resolved_at"] is not None

    _send(auth_client, sending_monitor, "success")
    rows = _notifications(database, sending_monitor["id"])
    assert len(rows) == 1
    assert rows[0]["status"] == "cancelled"
    incidents = auth_client.get(f"/api/v1/monitors/{sending_monitor['id']}/incidents").json()[
        "items"
    ]
    assert incidents[0]["resolution"] == "paused"


def test_delete_monitor_cascades_notifications_and_incidents(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    deleted = create_monitor(auth_client, name="To delete").json()
    kept = create_monitor(auth_client, name="Kept").json()
    _send(auth_client, deleted, "fail", {"message": "bye"})
    _send(auth_client, kept, "fail", {"message": "stay"})
    assert len(_notifications(database, deleted["id"])) == 1

    response = auth_client.delete(
        f"/api/v1/monitors/{deleted['id']}",
        headers=csrf_headers(auth_client),
    )
    assert response.status_code == 204
    assert _notifications(database, deleted["id"]) == []
    assert len(_notifications(database, kept["id"])) == 1
    with database() as connection:
        incident_count = connection.execute(
            "SELECT count(*) FROM incidents WHERE monitor_id = %s",
            (uuid.UUID(deleted["id"]),),
        ).fetchone()[0]
    assert incident_count == 0


def test_notification_schema_dedupe_and_check_constraints(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
) -> None:
    assert register(auth_client).status_code == 201
    created = create_monitor(auth_client).json()
    _send(auth_client, created, "fail", {"message": "constraint seed"})
    seed = _notifications(database, created["id"])[0]

    def insert(**overrides: Any) -> None:
        values: dict[str, Any] = {
            "dedupe_key": f"test:{uuid.uuid4()}",
            "user_id": seed["user_id"],
            "monitor_id": seed["monitor_id"],
            "incident_id": seed["incident_id"],
            "kind": "failure",
            "recipient_email": "owner@example.com",
            "subject": "Subject",
            "body_text": "Text",
            "body_html": "<p>Html</p>",
            "status": "pending",
            "attempts": 0,
            "max_attempts": 5,
            "locked_at": None,
            "sent_at": None,
        }
        values.update(overrides)
        columns = ", ".join(values)
        placeholders = ", ".join(["%s"] * len(values))
        with database() as connection:
            connection.execute(
                f"INSERT INTO notifications ({columns}) VALUES ({placeholders})",  # noqa: S608
                tuple(values.values()),
            )

    with pytest.raises(psycopg.errors.UniqueViolation):
        insert(dedupe_key=seed["dedupe_key"])

    with pytest.raises(psycopg.errors.CheckViolation):
        insert(kind="bogus")
    with pytest.raises(psycopg.errors.CheckViolation):
        insert(status="bogus")
    with pytest.raises(psycopg.errors.CheckViolation):
        insert(status="sending", locked_at=None)
    with pytest.raises(psycopg.errors.CheckViolation):
        insert(status="sent", locked_at=None, sent_at=None)
    with pytest.raises(psycopg.errors.CheckViolation):
        insert(attempts=6, max_attempts=5)
    with pytest.raises(psycopg.errors.CheckViolation):
        insert(attempts=-1, max_attempts=5)
    with pytest.raises(psycopg.errors.CheckViolation):
        insert(max_attempts=0)
