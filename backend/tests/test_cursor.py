import base64
import json
import uuid
from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.core.errors import AppError
from app.services.cursor import (
    decode_time_id_cursor,
    decode_time_int_cursor,
    encode_time_id_cursor,
    encode_time_int_cursor,
)


def _encode_raw(value: object) -> str:
    raw = json.dumps(value, separators=(",", ":")).encode("ascii")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def test_cursor_round_trips_microsecond_timestamp_and_uuid() -> None:
    created_at = datetime(2026, 12, 16, 12, 34, 56, 789123, tzinfo=UTC)
    monitor_id = uuid.uuid4()

    encoded = encode_time_id_cursor(created_at=created_at, id=monitor_id)
    decoded = decode_time_id_cursor(encoded)

    assert decoded.created_at == created_at
    assert decoded.id == monitor_id
    assert str(monitor_id) not in encoded
    assert created_at.isoformat() not in encoded


def test_cursor_normalizes_non_utc_offsets() -> None:
    offset = timezone(timedelta(hours=5, minutes=30))
    created_at = datetime(2026, 12, 16, 18, 4, 56, 123456, tzinfo=offset)
    monitor_id = uuid.uuid4()

    decoded = decode_time_id_cursor(encode_time_id_cursor(created_at=created_at, id=monitor_id))

    assert decoded.created_at.tzinfo == UTC
    assert decoded.created_at == created_at.astimezone(UTC)


def test_cursor_encoding_requires_timezone_aware_timestamp() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        encode_time_id_cursor(created_at=datetime(2026, 12, 16, 12, 0), id=uuid.uuid4())


@pytest.mark.parametrize(
    "value",
    [
        "",
        "not-a-cursor!",
        "a",
        "A" * 257,
        "e30",  # {}
        _encode_raw({}),
        _encode_raw([0]),
        _encode_raw([0, str(uuid.uuid4()), "extra"]),
        _encode_raw([True, str(uuid.uuid4())]),
        _encode_raw([0, "not-a-uuid"]),
        _encode_raw([10**30, str(uuid.uuid4())]),
        _encode_raw([0, uuid.uuid4().hex]),  # non-canonical UUID form
        base64.urlsafe_b64encode(b"not json").rstrip(b"=").decode("ascii"),
        "e30=",  # padding is not part of the canonical encoding
    ],
)
def test_invalid_cursors_raise_invalid_cursor_error(value: str) -> None:
    with pytest.raises(AppError) as exc_info:
        decode_time_id_cursor(value)

    assert exc_info.value.status_code == 400
    assert exc_info.value.code == "invalid_cursor"


def test_time_int_cursor_round_trips_and_validates() -> None:
    timestamp = datetime(2026, 12, 16, 12, 34, 56, 789123, tzinfo=UTC)
    encoded = encode_time_int_cursor(timestamp=timestamp, id=42)
    decoded = decode_time_int_cursor(encoded)

    assert decoded.timestamp == timestamp
    assert decoded.id == 42
    with pytest.raises(ValueError, match="positive bigint"):
        encode_time_int_cursor(timestamp=timestamp, id=0)
    with pytest.raises(ValueError, match="positive bigint"):
        encode_time_int_cursor(timestamp=timestamp, id=True)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "value",
    [
        "",
        "not-a-cursor!",
        _encode_raw([0, 0]),
        _encode_raw([0, -1]),
        _encode_raw([0, "1"]),
        _encode_raw([0, True]),
        _encode_raw([0, 2**63]),
        _encode_raw([0, 1.5]),
        _encode_raw([10**30, 1]),
    ],
)
def test_invalid_time_int_cursors_are_rejected(value: str) -> None:
    with pytest.raises(AppError) as exc_info:
        decode_time_int_cursor(value)

    assert exc_info.value.status_code == 400
    assert exc_info.value.code == "invalid_cursor"
