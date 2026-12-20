from datetime import datetime

_MAX_INT32 = 2_147_483_647


def elapsed_ms(started_at: datetime, completed_at: datetime) -> int:
    """Return non-negative whole milliseconds clamped to PostgreSQL integer range."""

    delta = completed_at - started_at
    elapsed = delta.days * 86_400_000 + delta.seconds * 1_000 + delta.microseconds // 1_000
    return min(max(elapsed, 0), _MAX_INT32)
