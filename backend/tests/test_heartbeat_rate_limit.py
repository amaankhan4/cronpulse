import hashlib
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import Settings
from app.core.metrics import METRICS
from app.services.heartbeat_rate_limit import (
    HeartbeatRateLimiter,
    TokenBucketLimiter,
    retry_after_header_value,
)
from tests.auth_helpers import OTHER_EMAIL, register
from tests.monitor_helpers import create_monitor

TOKEN = "cp_hb_" + "z" * 43


class FakeClock:
    def __init__(self, now: float = 0.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _heartbeat(client: TestClient, created: dict[str, Any], action: str = "success") -> Any:
    token = created["heartbeat_url"].rsplit("/", 1)[-1]
    return client.post(f"/api/v1/hb/{token}/{action}")


def test_token_bucket_burst_refill_and_cap() -> None:
    clock = FakeClock()
    limiter = TokenBucketLimiter(
        capacity=2,
        refill_per_minute=60,
        max_keys=10,
        clock=clock,
    )

    assert limiter.check("key") == (True, 0.0)
    assert limiter.check("key") == (True, 0.0)
    allowed, retry_after = limiter.check("key")
    assert allowed is False
    assert retry_after == pytest.approx(1.0)

    clock.now += 0.5
    allowed, retry_after = limiter.check("key")
    assert allowed is False
    assert retry_after == pytest.approx(0.5)

    clock.now += 0.5
    assert limiter.check("key") == (True, 0.0)
    allowed, retry_after = limiter.check("key")
    assert allowed is False
    assert retry_after == pytest.approx(1.0)

    # Refill never exceeds the configured burst capacity.
    clock.now += 10_000
    assert limiter.check("key") == (True, 0.0)
    assert limiter.check("key") == (True, 0.0)
    assert limiter.check("key")[0] is False


def test_token_bucket_isolates_keys_and_evicts_least_recently_used() -> None:
    clock = FakeClock()
    limiter = TokenBucketLimiter(
        capacity=1,
        refill_per_minute=1,
        max_keys=2,
        clock=clock,
    )

    assert limiter.check("a")[0] is True
    assert limiter.check("b")[0] is True
    assert limiter.key_count == 2
    assert limiter.check("c")[0] is True
    assert limiter.key_count == 2

    # "a" was evicted, so it comes back with a fresh bucket even though it was
    # previously exhausted at this clock time.
    assert limiter.check("a")[0] is True
    assert limiter.check("a")[0] is False

    # Separate keys do not share buckets.
    assert limiter.check("b")[0] is True


def test_token_bucket_lru_access_keeps_recently_used_key() -> None:
    clock = FakeClock()
    limiter = TokenBucketLimiter(
        capacity=1,
        refill_per_minute=1,
        max_keys=2,
        clock=clock,
    )
    assert limiter.check("a")[0] is True
    assert limiter.check("b")[0] is True
    # Touch "a" so "b" becomes the least recently used key.
    assert limiter.check("a")[0] is False
    assert limiter.check("c")[0] is True
    # "a" is still tracked and depleted; "b" was evicted and starts fresh.
    assert limiter.check("a")[0] is False
    assert limiter.check("b")[0] is True


def test_token_bucket_rejects_invalid_configuration() -> None:
    with pytest.raises(ValueError, match="capacity"):
        TokenBucketLimiter(capacity=0, refill_per_minute=1, max_keys=1)
    with pytest.raises(ValueError, match="refill_per_minute"):
        TokenBucketLimiter(capacity=1, refill_per_minute=0, max_keys=1)
    with pytest.raises(ValueError, match="max_keys"):
        TokenBucketLimiter(capacity=1, refill_per_minute=1, max_keys=0)


def test_heartbeat_limiter_derives_opaque_keys(test_settings: Settings) -> None:
    settings = test_settings
    token_key, ip_key = HeartbeatRateLimiter.keys_for_request(
        settings,
        token=TOKEN,
        client_ip="203.0.113.7",
    )
    again_token_key, again_ip_key = HeartbeatRateLimiter.keys_for_request(
        settings,
        token=TOKEN,
        client_ip="203.0.113.7",
    )
    other_ip_token_key, other_ip_key = HeartbeatRateLimiter.keys_for_request(
        settings,
        token=TOKEN,
        client_ip="203.0.113.8",
    )
    other_token_key, _ = HeartbeatRateLimiter.keys_for_request(
        settings,
        token="cp_hb_" + "y" * 43,
        client_ip="203.0.113.7",
    )

    assert token_key == hashlib.sha256(TOKEN.encode("utf-8")).hexdigest()
    assert len(token_key) == 64
    assert len(ip_key) == 64
    assert (token_key, ip_key) == (again_token_key, again_ip_key)
    assert TOKEN not in token_key
    assert "203.0.113.7" not in ip_key
    assert token_key == other_ip_token_key
    assert ip_key != other_ip_key
    assert token_key != other_token_key

    other_secret = settings.model_copy(
        update={"app_secret_key": SecretStr("another-test-only-secret-key-with-32-plus-characters")}
    )
    _, key_with_other_secret = HeartbeatRateLimiter.keys_for_request(
        other_secret,
        token=TOKEN,
        client_ip="203.0.113.7",
    )
    assert key_with_other_secret != ip_key


def test_heartbeat_limiter_checks_token_and_ip_buckets_independently() -> None:
    settings = Settings(
        _env_file=None,
        app_env="test",
        app_secret_key="test-only-secret-key-with-at-least-32-characters",
        database_url="postgresql+psycopg://cronpulse:cronpulse_dev_password@localhost:5432/cronpulse_test",
        heartbeat_token_burst=1,
        heartbeat_token_rate_limit_per_minute=60,
        heartbeat_ip_burst=5,
        heartbeat_ip_rate_limit_per_minute=60,
    )
    limiter = HeartbeatRateLimiter(settings)
    assert limiter.check(token_key="t1", ip_key="ip")[0] is True
    assert limiter.check(token_key="t1", ip_key="ip")[0] is False
    assert limiter.check(token_key="t2", ip_key="ip")[0] is True
    assert retry_after_header_value(0.0) == 1
    assert retry_after_header_value(1.01) == 2


def test_heartbeat_endpoint_returns_429_when_token_bucket_exhausted(
    test_settings: Settings,
    client_factory: Callable[[Settings | None], TestClient],
) -> None:
    settings = test_settings.model_copy(
        update={
            "heartbeat_token_burst": 2,
            "heartbeat_token_rate_limit_per_minute": 1,
            "heartbeat_ip_burst": 100,
            "heartbeat_ip_rate_limit_per_minute": 1_000,
        }
    )
    client = client_factory(settings)
    assert register(client).status_code == 201
    created = create_monitor(client).json()
    METRICS.reset()

    first = _heartbeat(client, created)
    second = _heartbeat(client, created)
    limited = _heartbeat(client, created)

    assert first.status_code == 200
    assert second.status_code == 200
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"
    assert limited.json()["error"]["message"] == "Too many heartbeat requests. Try again later."
    assert limited.json()["error"]["details"]["retry_after_seconds"] >= 1
    assert int(limited.headers["retry-after"]) >= 1
    assert limited.headers["cache-control"] == "no-store"
    assert "cp_hb_" not in limited.text

    metrics = METRICS.render()
    assert 'cronpulse_heartbeats_total{signal="success",result="accepted"} 2' in metrics
    assert 'cronpulse_heartbeats_total{signal="success",result="rate_limited"} 1' in metrics


def test_heartbeat_endpoint_isolates_token_buckets_and_limits_by_ip(
    test_settings: Settings,
    client_factory: Callable[[Settings | None], TestClient],
) -> None:
    token_settings = test_settings.model_copy(
        update={
            "heartbeat_token_burst": 1,
            "heartbeat_token_rate_limit_per_minute": 1,
            "heartbeat_ip_burst": 100,
            "heartbeat_ip_rate_limit_per_minute": 1_000,
        }
    )
    client = client_factory(token_settings)
    assert register(client).status_code == 201
    first = create_monitor(client, name="First").json()
    second = create_monitor(client, name="Second").json()

    assert _heartbeat(client, first).status_code == 200
    assert _heartbeat(client, second).status_code == 200
    assert _heartbeat(client, first).status_code == 429

    # A fresh app (fresh in-memory limiter) with IP bucketing enforces per-IP limits.
    ip_settings = test_settings.model_copy(
        update={
            "heartbeat_token_burst": 100,
            "heartbeat_token_rate_limit_per_minute": 10_000,
            "heartbeat_ip_burst": 2,
            "heartbeat_ip_rate_limit_per_minute": 1,
        }
    )
    ip_client = client_factory(ip_settings)
    assert register(ip_client, email=OTHER_EMAIL).status_code == 201
    one = create_monitor(ip_client, name="One").json()
    two = create_monitor(ip_client, name="Two").json()
    assert _heartbeat(ip_client, one).status_code == 200
    assert _heartbeat(ip_client, two).status_code == 200
    blocked = _heartbeat(ip_client, one)
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "rate_limited"
    assert blocked.headers["cache-control"] == "no-store"

    # Invalid tokens are throttled before token lookup, avoiding DB work floods.
    invalid = ip_client.post(f"/api/v1/hb/cp_hb_{uuid.uuid4().hex}/success")
    assert invalid.status_code == 429
    assert invalid.json()["error"]["code"] == "rate_limited"


def test_bounded_heartbeat_limiter_evicts_keys(
    test_settings: Settings,
) -> None:
    settings = test_settings.model_copy(
        update={
            "heartbeat_token_burst": 1,
            "heartbeat_ip_burst": 1,
            "heartbeat_rate_limit_max_keys": 2,
        }
    )
    limiter = HeartbeatRateLimiter(settings)
    for index in range(5):
        allowed, _retry = limiter.check(token_key=f"token-{index}", ip_key=f"ip-{index}")
        assert allowed is True
        assert limiter.token_buckets.key_count <= 2
        assert limiter.ip_buckets.key_count <= 2
    assert limiter.token_buckets.key_count == 2
    assert limiter.ip_buckets.key_count == 2
