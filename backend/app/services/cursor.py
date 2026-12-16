import base64
import binascii
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.core.errors import AppError

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MAX_CURSOR_LENGTH = 256
_ALLOWED_BASE64_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
)


@dataclass(frozen=True, slots=True)
class TimeIdCursor:
    """Keyset position for lists ordered by ``(created_at DESC, id DESC)``."""

    created_at: datetime
    id: uuid.UUID


def _invalid_cursor_error() -> AppError:
    return AppError(
        status_code=400,
        code="invalid_cursor",
        message="Invalid pagination cursor.",
    )


def encode_time_id_cursor(*, created_at: datetime, id: uuid.UUID) -> str:
    if created_at.tzinfo is None:
        raise ValueError("Cursor timestamp must be timezone-aware")
    micros = (created_at.astimezone(UTC) - _EPOCH) // timedelta(microseconds=1)
    raw = json.dumps([micros, str(id)], separators=(",", ":")).encode("ascii")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def decode_time_id_cursor(value: str) -> TimeIdCursor:
    if not value or len(value) > _MAX_CURSOR_LENGTH:
        raise _invalid_cursor_error()
    if not set(value) <= _ALLOWED_BASE64_CHARS or len(value) % 4 == 1:
        raise _invalid_cursor_error()

    try:
        padded = value + "=" * (-len(value) % 4)
        raw = base64.b64decode(padded, altchars=b"-_", validate=True)
    except binascii.Error, ValueError:
        raise _invalid_cursor_error() from None

    # Reject non-canonical encodings so a cursor has exactly one valid representation.
    canonical = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
    if canonical != value:
        raise _invalid_cursor_error()

    try:
        payload = json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError, json.JSONDecodeError:
        raise _invalid_cursor_error() from None

    if not isinstance(payload, list) or len(payload) != 2:
        raise _invalid_cursor_error()
    micros, raw_id = payload
    if type(micros) is not int or not isinstance(raw_id, str):
        raise _invalid_cursor_error()

    try:
        created_at = _EPOCH + timedelta(microseconds=micros)
        parsed_id = uuid.UUID(raw_id)
    except OverflowError, ValueError:
        raise _invalid_cursor_error() from None
    if str(parsed_id) != raw_id:
        raise _invalid_cursor_error()

    return TimeIdCursor(created_at=created_at, id=parsed_id)
