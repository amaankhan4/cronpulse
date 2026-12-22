import asyncio
import uuid
from collections.abc import Callable
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from sqlalchemy import select

from app.core.config import Settings
from app.db.models import Notification
from app.db.session import build_engine, build_session_factory
from app.services.email import EmailDeliveryError, PermanentEmailDeliveryError
from app.worker.outbox import (
    DispatchResult,
    PruneResult,
    claim_due_notifications,
    dispatch_due_notifications,
    prune_notification_log,
    sanitize_last_error,
)
from app.worker.runner import Worker
from tests.async_helpers import run_async
from tests.auth_helpers import DEFAULT_EMAIL, register
from tests.monitor_helpers import create_monitor

NOTIFICATION_COLUMNS = (
    "id, dedupe_key, monitor_id, incident_id, kind, recipient_email, subject, body_text, "
    "body_html, status, attempts, max_attempts, next_attempt_at, locked_at, sent_at, "
    "last_error, created_at, updated_at"
)


class FakeTransport:
    def __init__(
        self,
        failures: list[BaseException | None] | None = None,
        *,
        on_send: Callable[[Notification], None] | None = None,
    ) -> None:
        self.failures = list(failures or [])
        self.on_send = on_send
        self.calls = 0
        self.sent_ids: list[int] = []
        self.delivered: list[dict[str, Any]] = []

    async def send(self, notification: Notification) -> None:
        self.calls += 1
        if self.on_send is not None:
            self.on_send(notification)
        if self.failures:
            failure = self.failures.pop(0)
            if failure is not None:
                raise failure
        self.sent_ids.append(notification.id)
        self.delivered.append(
            {
                "id": notification.id,
                "recipient_email": notification.recipient_email,
                "subject": notification.subject,
                "body_text": notification.body_text,
                "body_html": notification.body_html,
            }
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


def _dispatch(
    settings: Settings,
    transport: FakeTransport,
    **kwargs: Any,
) -> DispatchResult:
    async def run() -> DispatchResult:
        engine = build_engine(settings)
        session_factory = build_session_factory(engine)
        try:
            return await dispatch_due_notifications(
                session_factory,
                settings,
                transport,
                **kwargs,
            )
        finally:
            await engine.dispose()

    return run_async(run())


def _create_alerted_monitor(
    client: TestClient,
    *,
    name: str = "Nightly backup",
) -> dict[str, Any]:
    created = create_monitor(client, name=name).json()
    _send(client, created, "fail", {"message": "boom"})
    return created


def test_dispatch_sends_notification_and_marks_it_sent(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert register(auth_client).status_code == 201
    created = _create_alerted_monitor(auth_client)
    before = _notifications(database, created["id"])
    assert len(before) == 1
    assert before[0]["status"] == "pending"

    transport = FakeTransport()
    with caplog.at_level("INFO", logger="app.worker.outbox"):
        result = _dispatch(test_settings, transport)

    assert result == DispatchResult(claimed=1, sent=1, retried=0, failed=0, cancelled=0)
    assert transport.calls == 1
    assert transport.sent_ids == [before[0]["id"]]
    delivered = transport.delivered[0]
    assert delivered["recipient_email"] == DEFAULT_EMAIL
    assert delivered["subject"] == before[0]["subject"]
    assert delivered["body_text"] == before[0]["body_text"]
    assert delivered["body_html"] == before[0]["body_html"]

    row = _notifications(database, created["id"])[0]
    assert row["status"] == "sent"
    assert row["attempts"] == 1
    assert row["sent_at"] is not None
    assert row["locked_at"] is None
    assert row["last_error"] is None
    assert row["updated_at"] >= row["created_at"]
    assert DEFAULT_EMAIL not in caplog.text
    assert "cp_hb_" not in caplog.text

    again = FakeTransport()
    assert _dispatch(test_settings, again) == DispatchResult()
    assert again.calls == 0


def test_transient_failure_schedules_retry_with_jitter_and_sanitized_error(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    created = _create_alerted_monitor(auth_client)
    notification_id = _notifications(database, created["id"])[0]["id"]
    token_text = "cp_hb_" + "A" * 43
    transport = FakeTransport(
        failures=[
            EmailDeliveryError(f"421 temporary for {DEFAULT_EMAIL} {token_text}\nretry later")
        ]
    )

    result = _dispatch(test_settings, transport)

    assert result == DispatchResult(claimed=1, sent=0, retried=1, failed=0, cancelled=0)
    row = _notifications(database, created["id"])[0]
    assert row["status"] == "pending"
    assert row["attempts"] == 1
    assert row["locked_at"] is None
    assert row["sent_at"] is None
    assert row["next_attempt_at"] > row["updated_at"]
    delay = (row["next_attempt_at"] - row["updated_at"]).total_seconds()
    assert 60 <= delay <= 66.1
    assert "[redacted-email]" in row["last_error"]
    assert "[redacted-heartbeat-token]" in row["last_error"]
    assert DEFAULT_EMAIL not in row["last_error"]
    assert "cp_hb_" not in row["last_error"]
    assert "\n" not in row["last_error"]
    assert row["last_error"].startswith("EmailDeliveryError:")

    not_due = FakeTransport()
    assert _dispatch(test_settings, not_due) == DispatchResult()
    assert not_due.calls == 0
    with database() as connection:
        connection.execute(
            "UPDATE notifications SET next_attempt_at = now() - interval '1 second' WHERE id = %s",
            (notification_id,),
        )

    retry_transport = FakeTransport()
    sent_result = _dispatch(test_settings, retry_transport)
    assert sent_result == DispatchResult(claimed=1, sent=1)
    row = _notifications(database, created["id"])[0]
    assert row["status"] == "sent"
    assert row["attempts"] == 2
    assert row["sent_at"] is not None
    assert row["locked_at"] is None
    assert row["last_error"] is None
    assert retry_transport.sent_ids == [notification_id]


def test_permanent_failure_marks_failed_without_retry(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    created = _create_alerted_monitor(auth_client)
    transport = FakeTransport(
        failures=[PermanentEmailDeliveryError(f"550 mailbox unavailable for {DEFAULT_EMAIL}")]
    )

    result = _dispatch(test_settings, transport)

    assert result == DispatchResult(claimed=1, sent=0, retried=0, failed=1, cancelled=0)
    row = _notifications(database, created["id"])[0]
    assert row["status"] == "failed"
    assert row["attempts"] == 1
    assert row["locked_at"] is None
    assert row["sent_at"] is None
    assert "[redacted-email]" in row["last_error"]
    assert DEFAULT_EMAIL not in row["last_error"]

    again = FakeTransport()
    assert _dispatch(test_settings, again) == DispatchResult()
    assert again.calls == 0


def test_unexpected_transport_error_is_retried_not_fatal(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    created = _create_alerted_monitor(auth_client)
    transport = FakeTransport(failures=[RuntimeError("unexpected transport bug")])

    result = _dispatch(test_settings, transport)

    assert result == DispatchResult(claimed=1, sent=0, retried=1, failed=0, cancelled=0)
    row = _notifications(database, created["id"])[0]
    assert row["status"] == "pending"
    assert row["attempts"] == 1
    assert row["last_error"] == "RuntimeError: unexpected transport bug"


def test_max_attempts_marks_notification_failed(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    created = _create_alerted_monitor(auth_client)
    with database() as connection:
        connection.execute(
            "UPDATE notifications SET max_attempts = 3 WHERE monitor_id = %s",
            (uuid.UUID(created["id"]),),
        )
    transport = FakeTransport(
        failures=[
            EmailDeliveryError("451 temporary"),
            EmailDeliveryError("451 temporary"),
            EmailDeliveryError("451 temporary"),
        ]
    )

    results = []
    for attempt in range(3):
        if attempt > 0:
            with database() as connection:
                connection.execute(
                    "UPDATE notifications SET next_attempt_at = now() - interval '1 second' "
                    "WHERE monitor_id = %s",
                    (uuid.UUID(created["id"]),),
                )
        results.append(_dispatch(test_settings, transport))

    assert [result.retried for result in results] == [1, 1, 0]
    assert [result.failed for result in results] == [0, 0, 1]
    assert transport.calls == 3
    row = _notifications(database, created["id"])[0]
    assert row["status"] == "failed"
    assert row["attempts"] == 3
    assert row["max_attempts"] == 3
    assert row["locked_at"] is None
    assert row["sent_at"] is None
    assert row["last_error"] == "EmailDeliveryError: 451 temporary"


def test_stale_sending_locks_are_recovered_or_failed(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    stale_monitor = _create_alerted_monitor(auth_client, name="Stale")
    fresh_monitor = _create_alerted_monitor(auth_client, name="Fresh")
    exhausted_monitor = _create_alerted_monitor(auth_client, name="Exhausted")
    with database() as connection:
        connection.execute(
            "UPDATE notifications SET status = 'sending', locked_at = now() - interval "
            "'10 minutes', attempts = 1, next_attempt_at = now() - interval '1 second' "
            "WHERE monitor_id = %s",
            (uuid.UUID(stale_monitor["id"]),),
        )
        connection.execute(
            "UPDATE notifications SET status = 'sending', locked_at = now(), attempts = 1 "
            "WHERE monitor_id = %s",
            (uuid.UUID(fresh_monitor["id"]),),
        )
        connection.execute(
            "UPDATE notifications SET status = 'sending', locked_at = now() - interval "
            "'10 minutes', attempts = 5, max_attempts = 5 "
            "WHERE monitor_id = %s",
            (uuid.UUID(exhausted_monitor["id"]),),
        )

    transport = FakeTransport()
    result = _dispatch(test_settings, transport)

    assert result == DispatchResult(
        claimed=1,
        sent=1,
        retried=0,
        failed=0,
        cancelled=0,
        stale_recovered=2,
    )
    stale_row = _notifications(database, stale_monitor["id"])[0]
    assert stale_row["status"] == "sent"
    assert stale_row["attempts"] == 2
    assert stale_row["locked_at"] is None
    assert stale_row["sent_at"] is not None
    assert stale_row["last_error"] is None
    assert transport.sent_ids == [stale_row["id"]]

    fresh_row = _notifications(database, fresh_monitor["id"])[0]
    assert fresh_row["status"] == "sending"
    assert fresh_row["locked_at"] is not None
    assert fresh_row["attempts"] == 1

    exhausted_row = _notifications(database, exhausted_monitor["id"])[0]
    assert exhausted_row["status"] == "failed"
    assert exhausted_row["attempts"] == 5
    assert exhausted_row["locked_at"] is None
    assert exhausted_row["sent_at"] is None
    assert exhausted_row["last_error"] == "Delivery lock expired"


def test_claim_due_uses_skip_locked(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    first = _create_alerted_monitor(auth_client, name="First")
    second = _create_alerted_monitor(auth_client, name="Second")
    rows = sorted(
        _notifications(database, first["id"]) + _notifications(database, second["id"]),
        key=lambda row: row["id"],
    )

    async def run() -> None:
        engine = build_engine(test_settings)
        session_factory = build_session_factory(engine)
        try:
            async with session_factory() as holder:
                locked = await holder.scalar(
                    select(Notification).where(Notification.id == rows[0]["id"]).with_for_update()
                )
                assert locked is not None
                batch = await claim_due_notifications(session_factory, test_settings)
                assert [item.id for item in batch.notifications] == [rows[1]["id"]]
                assert batch.stale_recovered == 0
                await holder.rollback()

                next_batch = await claim_due_notifications(session_factory, test_settings)
                assert [item.id for item in next_batch.notifications] == [rows[0]["id"]]
        finally:
            await engine.dispose()

    run_async(run())


def test_two_workers_claim_each_notification_once(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    first = _create_alerted_monitor(auth_client, name="Race one")
    second = _create_alerted_monitor(auth_client, name="Race two")
    rows = _notifications(database, first["id"]) + _notifications(database, second["id"])
    expected_ids = {row["id"] for row in rows}
    transports = [FakeTransport(), FakeTransport()]

    async def run() -> list[DispatchResult]:
        engine = build_engine(test_settings)
        session_factory = build_session_factory(engine)
        try:
            return list(
                await asyncio.gather(
                    *(
                        dispatch_due_notifications(
                            session_factory,
                            test_settings,
                            transport,
                            batch_size=1,
                        )
                        for transport in transports
                    )
                )
            )
        finally:
            await engine.dispose()

    results = run_async(run())
    claimed = sum(result.claimed for result in results)
    sent = sum(result.sent for result in results)
    all_sent_ids = transports[0].sent_ids + transports[1].sent_ids
    assert claimed == 2
    assert sent == 2
    assert len(all_sent_ids) == 2
    assert set(all_sent_ids) == expected_ids
    for created in (first, second):
        row = _notifications(database, created["id"])[0]
        assert row["status"] == "sent"
        assert row["attempts"] == 1


def test_cancellation_during_send_is_recorded_without_sent_at(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    created = _create_alerted_monitor(auth_client)
    notification_id = _notifications(database, created["id"])[0]["id"]

    def cancel_notification(notification: Notification) -> None:
        with database() as connection:
            connection.execute(
                "UPDATE notifications SET status = 'cancelled', locked_at = NULL, "
                "updated_at = now() WHERE id = %s",
                (notification.id,),
            )

    transport = FakeTransport(on_send=cancel_notification)
    result = _dispatch(test_settings, transport)

    assert result == DispatchResult(claimed=1, sent=0, retried=0, failed=0, cancelled=1)
    assert transport.calls == 1
    row = _notifications(database, created["id"])[0]
    assert row["id"] == notification_id
    assert row["status"] == "cancelled"
    assert row["attempts"] == 1
    assert row["locked_at"] is None
    assert row["sent_at"] is None


def test_worker_loop_contains_outbox_failures_and_stops_gracefully(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    created = _create_alerted_monitor(auth_client)
    loop_settings = test_settings.model_copy(
        update={
            "worker_poll_interval_seconds": 1.0,
            "outbox_poll_interval_seconds": 1.0,
        }
    )

    async def run() -> int:
        engine = build_engine(loop_settings)
        session_factory = build_session_factory(engine)
        try:
            stop_event = asyncio.Event()
            transport = FakeTransport(failures=[RuntimeError("smtp crashed")])
            worker = Worker(
                loop_settings,
                session_factory,
                stop_event=stop_event,
                transport=transport,
            )
            task = asyncio.create_task(worker.run())
            try:
                for _ in range(100):
                    async with session_factory() as session:
                        row = await session.scalar(
                            select(Notification).where(
                                Notification.monitor_id == uuid.UUID(created["id"])
                            )
                        )
                    if row is not None and row.attempts == 1:
                        break
                    await asyncio.sleep(0.02)
                else:
                    raise AssertionError("Worker outbox loop did not attempt delivery")
            finally:
                stop_event.set()
            await asyncio.wait_for(task, timeout=3.0)
            assert task.done()
            assert not task.cancelled()
            return transport.calls
        finally:
            await engine.dispose()

    calls = run_async(run())
    assert calls == 1
    row = _notifications(database, created["id"])[0]
    assert row["status"] == "pending"
    assert row["attempts"] == 1
    assert row["last_error"] == "RuntimeError: smtp crashed"


def test_prune_notification_log_removes_only_old_terminal_rows(
    auth_client: TestClient,
    database: Callable[[], psycopg.Connection[Any]],
    test_settings: Settings,
) -> None:
    assert register(auth_client).status_code == 201
    first = create_monitor(auth_client, name="Prune one").json()
    _send(auth_client, first, "fail", {"message": "alert"})
    _send(auth_client, first, "success")
    transport = FakeTransport()
    assert _dispatch(test_settings, transport).sent == 2

    recent_monitor = create_monitor(auth_client, name="Prune recent").json()
    _send(auth_client, recent_monitor, "fail", {"message": "recent"})
    assert _dispatch(test_settings, FakeTransport()).sent == 1
    pending_monitor = create_monitor(auth_client, name="Prune pending").json()
    _send(auth_client, pending_monitor, "fail", {"message": "pending"})

    rows = _notifications(database)
    assert len(rows) == 4
    old_sent_id = rows[0]["id"]
    old_failed_id = rows[1]["id"]
    recent_sent_id = rows[2]["id"]
    old_pending_id = rows[3]["id"]
    with database() as connection:
        connection.execute(
            "UPDATE notifications SET updated_at = now() - interval '31 days' WHERE id = %s",
            (old_sent_id,),
        )
        connection.execute(
            "UPDATE notifications SET status = 'failed', sent_at = NULL, locked_at = NULL, "
            "updated_at = now() - interval '31 days' WHERE id = %s",
            (old_failed_id,),
        )
        connection.execute(
            "UPDATE notifications SET updated_at = now() - interval '31 days' WHERE id = %s",
            (old_pending_id,),
        )

    async def prune(settings: Settings) -> PruneResult:
        engine = build_engine(test_settings)
        session_factory = build_session_factory(engine)
        try:
            return await prune_notification_log(session_factory, settings)
        finally:
            await engine.dispose()

    long_retention = test_settings.model_copy(update={"notification_retention_days": 60})
    assert run_async(prune(long_retention)) == PruneResult(deleted=0)
    assert {row["id"] for row in _notifications(database)} == {
        old_sent_id,
        old_failed_id,
        old_pending_id,
        recent_sent_id,
    }

    assert run_async(prune(test_settings)) == PruneResult(deleted=2)
    remaining = {row["id"] for row in _notifications(database)}
    assert remaining == {old_pending_id, recent_sent_id}


def test_sanitize_last_error_bounds_and_redacts() -> None:
    error = RuntimeError(f"{DEFAULT_EMAIL} cp_hb_{'B' * 43} " + ("x" * 2_000))
    cleaned = sanitize_last_error(error)
    assert cleaned.startswith("RuntimeError:")
    assert "[redacted-email]" in cleaned
    assert "[redacted-heartbeat-token]" in cleaned
    assert DEFAULT_EMAIL not in cleaned
    assert "cp_hb_" not in cleaned
    assert len(cleaned) == 1_000

    empty = sanitize_last_error(Exception(""))
    assert empty == "Exception"
