import asyncio
import smtplib
import ssl
import sys
from contextlib import suppress
from email.message import EmailMessage
from email.utils import formataddr
from typing import Protocol, TextIO

from app.core.config import Settings
from app.db.models import Notification
from app.services.notifications import sanitize_subject


class EmailDeliveryError(Exception):
    """Transient delivery failure; the outbox will retry."""


class PermanentEmailDeliveryError(EmailDeliveryError):
    """Permanent delivery failure; the outbox marks the notification failed."""


class EmailTransport(Protocol):
    async def send(self, notification: Notification) -> None: ...


def _single_line_header(value: str, *, label: str) -> str:
    if any(char in value for char in ("\r", "\n", "\x00")):
        raise PermanentEmailDeliveryError(f"Invalid {label} header")
    return value


def build_email_message(notification: Notification, settings: Settings) -> EmailMessage:
    sender = _single_line_header(settings.smtp_from_email, label="sender")
    if not sender:
        raise PermanentEmailDeliveryError("Missing sender address")
    display_name = _single_line_header(settings.app_name, label="sender name")
    recipient = _single_line_header(notification.recipient_email, label="recipient")
    subject = _single_line_header(
        sanitize_subject(notification.subject),
        label="subject",
    )
    message = EmailMessage()
    message["From"] = formataddr((display_name, sender))
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(notification.body_text)
    message.add_alternative(notification.body_html, subtype="html")
    return message


class ConsoleTransport:
    """Development transport that prints rendered emails to stdout."""

    def __init__(self, stream: TextIO | None = None) -> None:
        self._stream = stream if stream is not None else sys.stdout

    async def send(self, notification: Notification) -> None:
        lines = [
            "",
            "--- CronPulse development email ---",
            f"To: {notification.recipient_email}",
            f"Subject: {sanitize_subject(notification.subject)}",
            "",
            notification.body_text,
            "--- End CronPulse development email ---",
            "",
        ]
        self._stream.write("\n".join(lines))
        self._stream.flush()


class SmtpTransport:
    """SMTP transport using stdlib smtplib in a worker thread with bounded timeouts."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def send(self, notification: Notification) -> None:
        message = build_email_message(notification, self.settings)
        await asyncio.to_thread(self._send_sync, message)

    def _send_sync(self, message: EmailMessage) -> None:
        settings = self.settings
        host = settings.smtp_host
        port = settings.smtp_port
        timeout = settings.smtp_timeout_seconds
        client: smtplib.SMTP | None = None
        try:
            if settings.smtp_security == "ssl":
                client = smtplib.SMTP_SSL(
                    host,
                    port,
                    timeout=timeout,
                    context=ssl.create_default_context(),
                )
            else:
                client = smtplib.SMTP(host, port, timeout=timeout)
            client.ehlo()
            if settings.smtp_security == "starttls":
                client.starttls(context=ssl.create_default_context())
                client.ehlo()
            if settings.smtp_username:
                client.login(settings.smtp_username, settings.smtp_password_value)
            client.send_message(message)
        except smtplib.SMTPRecipientsRefused as exc:
            raise PermanentEmailDeliveryError("SMTP recipients refused") from exc
        except smtplib.SMTPResponseException as exc:
            if 500 <= exc.smtp_code < 600:
                raise PermanentEmailDeliveryError(
                    f"SMTP rejected message ({exc.smtp_code})"
                ) from exc
            raise EmailDeliveryError(f"SMTP transient error ({exc.smtp_code})") from exc
        except smtplib.SMTPException as exc:
            raise EmailDeliveryError("SMTP delivery failed") from exc
        except (OSError, TimeoutError) as exc:
            raise EmailDeliveryError("SMTP connection failed") from exc
        finally:
            if client is not None:
                with suppress(Exception):
                    client.quit()
                with suppress(Exception):
                    client.close()


def build_transport(settings: Settings) -> EmailTransport:
    if settings.email_backend == "smtp":
        return SmtpTransport(settings)
    return ConsoleTransport()
