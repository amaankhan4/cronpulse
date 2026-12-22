import html
import random
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    IncidentKind,
    Monitor,
    NotificationKind,
    User,
)
from app.repositories.notifications import NotificationRepository

RETRY_BACKOFF_SECONDS: tuple[int, ...] = (60, 300, 900, 3_600, 21_600)
_MAX_SUBJECT_LENGTH = 255
_MAX_MESSAGE_LENGTH = 500
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]+")
_WHITESPACE = re.compile(r"\s+")

_KIND_LABELS = {
    IncidentKind.missed.value: "Missed run",
    IncidentKind.failure.value: "Job failure",
}


@dataclass(frozen=True, slots=True)
class NotificationContent:
    subject: str
    body_text: str
    body_html: str


def _single_line(value: str) -> str:
    return _WHITESPACE.sub(" ", _CONTROL_CHARS.sub(" ", value)).strip()


def sanitize_subject(value: str) -> str:
    """Remove CR/LF and control characters from a subject and bound its length."""

    cleaned = _single_line(value)
    if len(cleaned) > _MAX_SUBJECT_LENGTH:
        cleaned = cleaned[: _MAX_SUBJECT_LENGTH - 3].rstrip() + "..."
    return cleaned or "CronPulse notification"


def _format_timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _escaped(value: str) -> str:
    return html.escape(value, quote=True)


def _build_content(
    *,
    subject: str,
    heading: str,
    summary: str,
    detail_rows: list[tuple[str, str]],
    failure_message: str | None,
) -> NotificationContent:
    safe_subject = sanitize_subject(subject)
    text_lines = [
        heading,
        "",
        summary,
        "",
        *(f"{label}: {value}" for label, value in detail_rows),
    ]
    if failure_message:
        text_lines.extend(["", "Failure message:", failure_message])
    text_lines.extend(
        [
            "",
            "You are receiving this because alerts are enabled for this monitor.",
            "Manage notification settings in your CronPulse dashboard.",
        ]
    )

    html_rows = "".join(
        f"<li><strong>{_escaped(label)}:</strong> {_escaped(value)}</li>"
        for label, value in detail_rows
    )
    failure_html = (
        f'<p><strong>Failure message</strong></p><pre style="white-space: pre-wrap">'
        f"{_escaped(failure_message)}</pre>"
        if failure_message
        else ""
    )
    body_html = (
        "<!doctype html><html><body>"
        f"<h1>{_escaped(heading)}</h1>"
        f"<p>{_escaped(summary)}</p>"
        f"<ul>{html_rows}</ul>"
        f"{failure_html}"
        "<hr>"
        '<p style="color:#555">You are receiving this because alerts are enabled for this '
        "monitor. Manage notification settings in your CronPulse dashboard.</p>"
        "</body></html>"
    )
    return NotificationContent(
        subject=safe_subject,
        body_text="\n".join(text_lines),
        body_html=body_html,
    )


def render_alert_email(
    *,
    monitor: Monitor,
    kind: IncidentKind,
    opened_at: datetime,
    failure_message: str | None = None,
) -> NotificationContent:
    label = _KIND_LABELS[kind.value]
    prefix = "Missed run" if kind is IncidentKind.missed else "Job failed"
    summary = (
        "CronPulse detected that this monitor missed its deadline."
        if kind is IncidentKind.missed
        else "CronPulse received a failure heartbeat for this monitor."
    )
    message = None
    if kind is IncidentKind.failure and failure_message:
        cleaned = _CONTROL_CHARS.sub(" ", failure_message).strip()[:_MAX_MESSAGE_LENGTH]
        message = cleaned or None
    return _build_content(
        subject=f"[CronPulse] {prefix}: {_single_line(monitor.name)}",
        heading=f"CronPulse {label.lower()} alert",
        summary=summary,
        detail_rows=[
            ("Monitor", _single_line(monitor.name)),
            ("Incident", label),
            ("Opened at (UTC)", _format_timestamp(opened_at)),
            (
                "Schedule",
                f"every {monitor.interval_seconds}s with {monitor.grace_seconds}s grace",
            ),
        ],
        failure_message=message,
    )


def render_recovery_email(
    *,
    monitor: Monitor,
    incident_kind: str,
    opened_at: datetime,
    resolved_at: datetime,
) -> NotificationContent:
    incident_kind_enum = IncidentKind(incident_kind)
    label = _KIND_LABELS[incident_kind_enum.value]
    return _build_content(
        subject=f"[CronPulse] Recovered: {_single_line(monitor.name)}",
        heading="CronPulse incident recovered",
        summary="A successful heartbeat was received and the incident was closed.",
        detail_rows=[
            ("Monitor", _single_line(monitor.name)),
            ("Incident", label),
            ("Opened at (UTC)", _format_timestamp(opened_at)),
            ("Recovered at (UTC)", _format_timestamp(resolved_at)),
        ],
        failure_message=None,
    )


async def _recipient_email(db: AsyncSession, monitor: Monitor) -> str:
    email = await db.scalar(select(User.email).where(User.id == monitor.user_id))
    if email is None:
        raise RuntimeError("Monitor owner no longer exists")
    return email


async def enqueue_incident_alert(
    db: AsyncSession,
    monitor: Monitor,
    *,
    incident_id: int,
    kind: IncidentKind,
    opened_at: datetime,
    failure_message: str | None,
    max_attempts: int,
) -> bool:
    recipient = await _recipient_email(db, monitor)
    content = render_alert_email(
        monitor=monitor,
        kind=kind,
        opened_at=opened_at,
        failure_message=failure_message,
    )
    notification_id = await NotificationRepository(db).insert_if_absent(
        dedupe_key=f"incident:{incident_id}:alert",
        user_id=monitor.user_id,
        monitor_id=monitor.id,
        incident_id=incident_id,
        kind=kind.value,
        recipient_email=recipient,
        subject=content.subject,
        body_text=content.body_text,
        body_html=content.body_html,
        max_attempts=max_attempts,
    )
    return notification_id is not None


async def enqueue_recovery_notification(
    db: AsyncSession,
    monitor: Monitor,
    *,
    incident_id: int,
    incident_kind: str,
    opened_at: datetime,
    resolved_at: datetime,
    max_attempts: int,
) -> bool:
    recipient = await _recipient_email(db, monitor)
    content = render_recovery_email(
        monitor=monitor,
        incident_kind=incident_kind,
        opened_at=opened_at,
        resolved_at=resolved_at,
    )
    notification_id = await NotificationRepository(db).insert_if_absent(
        dedupe_key=f"incident:{incident_id}:recovery",
        user_id=monitor.user_id,
        monitor_id=monitor.id,
        incident_id=incident_id,
        kind=NotificationKind.recovery.value,
        recipient_email=recipient,
        subject=content.subject,
        body_text=content.body_text,
        body_html=content.body_html,
        max_attempts=max_attempts,
    )
    return notification_id is not None


async def cancel_pending_notifications(
    db: AsyncSession,
    monitor: Monitor,
    *,
    now: datetime,
) -> int:
    return await NotificationRepository(db).cancel_pending_for_monitor(
        user_id=monitor.user_id,
        monitor_id=monitor.id,
        now=now,
    )


def retry_delay_seconds(attempts: int, *, rng: random.Random | None = None) -> float:
    """Return the delay before the next attempt with up to 10% positive jitter.

    ``attempts`` is the number of delivery attempts already made (>= 1).
    """

    index = min(max(attempts, 1) - 1, len(RETRY_BACKOFF_SECONDS) - 1)
    base = RETRY_BACKOFF_SECONDS[index]
    jitter_source = rng if rng is not None else random
    return base + jitter_source.uniform(0, base * 0.1)
