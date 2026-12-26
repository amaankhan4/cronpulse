"""Bounded in-process token-bucket rate limiting for heartbeat endpoints.

Heartbeats are unauthenticated by cookie and can arrive at high volume, so each
API replica enforces per-token and per-IP token buckets. State is bounded with LRU
eviction and is intentionally process-local; across N replicas the effective burst
is N times the configured limit (documented residual risk, no Redis dependency).
"""

from __future__ import annotations

import math
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

from app.core.config import Settings
from app.core.security import hash_heartbeat_token, rate_limit_key


@dataclass(slots=True)
class _Bucket:
    tokens: float
    updated_at: float


class TokenBucketLimiter:
    """LRU-bounded token bucket keyed by an opaque digest string."""

    def __init__(
        self,
        *,
        capacity: int,
        refill_per_minute: int,
        max_keys: int,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if capacity < 1:
            raise ValueError("capacity must be at least 1")
        if refill_per_minute < 1:
            raise ValueError("refill_per_minute must be at least 1")
        if max_keys < 1:
            raise ValueError("max_keys must be at least 1")
        self.capacity = capacity
        self.refill_per_second = refill_per_minute / 60.0
        self.max_keys = max_keys
        self._clock = clock if clock is not None else time.monotonic
        self._buckets: OrderedDict[str, _Bucket] = OrderedDict()

    @property
    def key_count(self) -> int:
        return len(self._buckets)

    def check(self, key: str, *, now: float | None = None) -> tuple[bool, float]:
        """Consume one token if available.

        Returns ``(allowed, retry_after_seconds)``. Denied calls do not consume
        a token and report how long until one token will be available.
        """

        current = self._clock() if now is None else now
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = _Bucket(tokens=float(self.capacity), updated_at=current)
            self._buckets[key] = bucket
            while len(self._buckets) > self.max_keys:
                self._buckets.popitem(last=False)
        else:
            elapsed = max(current - bucket.updated_at, 0.0)
            if elapsed > 0:
                bucket.tokens = min(
                    float(self.capacity),
                    bucket.tokens + elapsed * self.refill_per_second,
                )
                bucket.updated_at = current
            self._buckets.move_to_end(key)

        if bucket.tokens >= 1.0:
            bucket.tokens -= 1.0
            return True, 0.0

        deficit = 1.0 - bucket.tokens
        retry_after = max(deficit / self.refill_per_second, 0.0)
        return False, retry_after


class HeartbeatRateLimiter:
    """Per-token and per-IP buckets plus opaque key derivation."""

    IP_ACTION = "heartbeat_ip"

    def __init__(
        self,
        settings: Settings,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.token_buckets = TokenBucketLimiter(
            capacity=settings.heartbeat_token_burst,
            refill_per_minute=settings.heartbeat_token_rate_limit_per_minute,
            max_keys=settings.heartbeat_rate_limit_max_keys,
            clock=clock,
        )
        self.ip_buckets = TokenBucketLimiter(
            capacity=settings.heartbeat_ip_burst,
            refill_per_minute=settings.heartbeat_ip_rate_limit_per_minute,
            max_keys=settings.heartbeat_rate_limit_max_keys,
            clock=clock,
        )

    def check(
        self,
        *,
        token_key: str,
        ip_key: str,
    ) -> tuple[bool, float]:
        token_allowed, token_retry = self.token_buckets.check(token_key)
        ip_allowed, ip_retry = self.ip_buckets.check(ip_key)
        if not token_allowed:
            return False, token_retry
        if not ip_allowed:
            return False, ip_retry
        return True, 0.0

    @staticmethod
    def keys_for_request(
        settings: Settings,
        *,
        token: str,
        client_ip: str,
    ) -> tuple[str, str]:
        token_key = hash_heartbeat_token(token).hex()
        ip_key = rate_limit_key(
            settings.app_secret_key,
            action=HeartbeatRateLimiter.IP_ACTION,
            value=client_ip,
        ).hex()
        return token_key, ip_key


def retry_after_header_value(retry_after_seconds: float) -> int:
    return max(1, math.ceil(retry_after_seconds))
