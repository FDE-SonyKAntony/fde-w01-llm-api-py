"""Unit tests for the in-memory state store: token bucket math and cache TTL (no sleeping)."""

import pytest

from app.store.memory import MemoryRateLimiter, MemoryResponseCache
from tests.conftest import FakeClock


async def test_bucket_allows_a_burst_up_to_capacity_then_denies(clock: FakeClock) -> None:
    limiter = MemoryRateLimiter(capacity=3, refill_per_minute=60, clock=clock)
    results = [await limiter.take("u") for _ in range(4)]
    assert [r.allowed for r in results] == [True, True, True, False]
    assert [r.remaining for r in results] == [2, 1, 0, 0]
    assert all(r.limit == 3 for r in results)


async def test_denied_request_reports_when_a_token_will_be_available(clock: FakeClock) -> None:
    limiter = MemoryRateLimiter(capacity=20, refill_per_minute=20, clock=clock)  # 1 token / 3 s
    for _ in range(20):
        await limiter.take("u")
    denied = await limiter.take("u")
    assert not denied.allowed
    assert denied.retry_after == 3


async def test_tokens_refill_continuously(clock: FakeClock) -> None:
    limiter = MemoryRateLimiter(capacity=20, refill_per_minute=20, clock=clock)
    for _ in range(20):
        await limiter.take("u")
    clock.advance(2.9)
    assert not (await limiter.take("u")).allowed  # not quite a whole token yet
    clock.advance(0.1)
    assert (await limiter.take("u")).allowed


async def test_refill_never_exceeds_capacity(clock: FakeClock) -> None:
    limiter = MemoryRateLimiter(capacity=5, refill_per_minute=60, clock=clock)
    await limiter.take("u")
    clock.advance(10_000)
    result = await limiter.take("u")
    assert result.allowed
    assert result.remaining == 4  # capped at 5, minus the one just taken


async def test_buckets_are_per_user(clock: FakeClock) -> None:
    limiter = MemoryRateLimiter(capacity=1, refill_per_minute=1, clock=clock)
    assert (await limiter.take("alice")).allowed
    assert not (await limiter.take("alice")).allowed
    assert (await limiter.take("admin")).allowed


async def test_cache_returns_what_was_stored(clock: FakeClock) -> None:
    cache = MemoryResponseCache(clock)
    assert await cache.get("k") is None
    await cache.set("k", {"text": "hi"}, ttl_seconds=60)
    assert await cache.get("k") == {"text": "hi"}


async def test_cache_entries_expire(clock: FakeClock) -> None:
    cache = MemoryResponseCache(clock)
    await cache.set("k", {"text": "hi"}, ttl_seconds=60)
    clock.advance(59)
    assert await cache.get("k") is not None
    clock.advance(1)
    assert await cache.get("k") is None


async def test_cache_evicts_the_oldest_entry_when_full(clock: FakeClock) -> None:
    cache = MemoryResponseCache(clock, max_entries=2)
    for key in ("a", "b", "c"):
        await cache.set(key, {"k": key}, ttl_seconds=60)
    assert await cache.get("a") is None
    assert await cache.get("b") is not None
    assert await cache.get("c") is not None


@pytest.mark.parametrize(("capacity", "refill"), [(0, 20), (20, 0)])
def test_settings_reject_a_bucket_that_can_never_work(capacity: int, refill: float) -> None:
    from pydantic import ValidationError

    from app.config import Settings

    with pytest.raises(ValidationError):
        Settings(_env_file=None, rate_limit_capacity=capacity, rate_limit_refill_per_minute=refill)
