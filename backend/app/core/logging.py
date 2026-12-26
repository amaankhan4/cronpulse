import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any, Final

from app.core.request_context import get_request_id

_RESERVED_LOG_KEYS = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
        "color_message",
    }
)


_REDACTION_PATTERNS: Final = (
    (re.compile(r"\$argon2(?:id|i|d)\$[^\s\"',)\]]+"), "[redacted-argon2-hash]"),
    (re.compile(r"cp_hb_[A-Za-z0-9_-]+"), "[redacted-heartbeat-token]"),
    (re.compile(r"cp_pw_[A-Za-z0-9_-]+"), "[redacted-password-reset-token]"),
    (
        re.compile(r"\bv1\.[0-9a-fA-F-]{36}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"),
        "[redacted-csrf-token]",
    ),
    (
        re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b"),
        "[redacted-email]",
    ),
)


def redact_sensitive_text(value: str) -> str:
    """Remove secrets and account identifiers from log messages and tracebacks."""

    for pattern, replacement in _REDACTION_PATTERNS:
        value = pattern.sub(replacement, value)
    return value


class JsonFormatter(logging.Formatter):
    """Emit one JSON object per log line, suitable for log aggregation."""

    def __init__(self, *, service: str) -> None:
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_sensitive_text(record.getMessage()),
            "service": self.service,
        }

        request_id = getattr(record, "request_id", None) or get_request_id()
        if request_id:
            payload["request_id"] = request_id

        for key, value in record.__dict__.items():
            if key in _RESERVED_LOG_KEYS or key.startswith("_") or key in payload:
                continue
            payload[key] = redact_sensitive_text(value) if isinstance(value, str) else value

        if record.exc_info:
            payload["exception"] = redact_sensitive_text(self.formatException(record.exc_info))

        return json.dumps(payload, default=str, ensure_ascii=False)


def configure_logging(level: str, *, service: str) -> None:
    """Configure process-wide JSON logging once."""

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(service=service))

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)

    # Access logging is emitted by our own middleware, which uses route templates and
    # redacts heartbeat paths. Avoid a second, raw-path access log.
    uvicorn_access = logging.getLogger("uvicorn.access")
    uvicorn_access.handlers.clear()
    uvicorn_access.disabled = True
    uvicorn_access.propagate = False

    for name in ("uvicorn", "uvicorn.error"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True
