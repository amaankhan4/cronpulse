import base64
import binascii
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.errors import AppError

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MAX_CURSOR_LENGTH = 256
_MAX_BIGINT = 2**63 - 1
_ALLOWED_BASE64_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
)


@dataclass(frozen=True, slots=True)
class TimeIdCursor:
    """Keyset position for lists ordered by ``(created_at DESC, id DESC)``."""

    created_at: datetime
    id: uuid.UUID


@dataclass(frozen=True, slots=True)
class TimeIntCursor:
    """Keyset position for lists ordered by ``(timestamp DESC, id DESC)``."""

    timestamp: datetime
    id: int


def _invalid_cursor_error() -> AppError:
    return AppError(
        status_code=400,
        code="invalid_cursor",
        message="Invalid pagination cursor.",
    )


def _encode_payload(payload: list[object], *, timestamp: datetime) -> str:
    if timestamp.tzinfo is None:
        raise ValueError("Cursor timestamp must be timezone-aware")
    micros = (timestamp.astimezone(UTC) - _EPOCH) // timedelta(microseconds=1)
    encoded_payload: list[object] = [micros, *payload]
    raw = json.dumps(encoded_payload, separators=(",", ":")).encode("ascii")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _decode_payload(value: str) -> tuple[datetime, Any]:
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
    if type(micros) is not int:
        raise _invalid_cursor_error()

    try:
        timestamp = _EPOCH + timedelta(microseconds=micros)
    except OverflowError:
        raise _invalid_cursor_error() from None
    return timestamp, raw_id


def encode_time_id_cursor(*, created_at: datetime, id: uuid.UUID) -> str:
    return _encode_payload([str(id)], timestamp=created_at)


def decode_time_id_cursor(value: str) -> TimeIdCursor:
    created_at, raw_id = _decode_payload(value)
    if not isinstance(raw_id, str):
        raise _invalid_cursor_error()

    try:
        parsed_id = uuid.UUID(raw_id)
    except ValueError:
        raise _invalid_cursor_error() from None
    if str(parsed_id) != raw_id:
        raise _invalid_cursor_error()

    return TimeIdCursor(created_at=created_at, id=parsed_id)


def encode_time_int_cursor(*, timestamp: datetime, id: int) -> str:
    if type(id) is not int or id <= 0 or id > _MAX_BIGINT:
        raise ValueError("Cursor integer id must be a positive bigint")
    return _encode_payload([id], timestamp=timestamp)


def decode_time_int_cursor(value: str) -> TimeIntCursor:
    timestamp, raw_id = _decode_payload(value)
    if type(raw_id) is not int or raw_id <= 0 or raw_id > _MAX_BIGINT:
        raise _invalid_cursor_error()
    return TimeIntCursor(timestamp=timestamp, id=raw_id)
