"""The Redis backend honours the same contract as the memory one (ADR-0005).

Runs against `fakeredis` with a real Lua engine, so the actual scripts execute — no server needed.
Set `TEST_REDIS_URL` (e.g. your Upstash `rediss://` URL, use a throw-away database!) to run the
very same tests against a real Redis.
"""

import os

import fakeredis
import pytest
from redis.asyncio import Redis

from app.store.base import IdempotencyStore, RateLimiter, ResponseCache
from app.store.redis_store import RedisIdempotencyStore, RedisRateLimiter, RedisResponseCache


@pytest.fixture
async def client():  # type: ignore[no-untyped-def]
    url = os.environ.get("TEST_REDIS_URL")
    redis: Redis = Redis.from_url(url) if url else fakeredis.FakeAsyncRedis()
    await redis.flushdb()
    yield redis
    await redis.flushdb()
    await redis.aclose()


async def test_rate_limiter_spends_the_bucket_then_rejects(client: Redis) -> None:
    limiter: RateLimiter = RedisRateLimiter(client, capacity=3, refill_per_minute=6)
    results = [await limiter.take("u1") for _ in range(4)]

    assert [r.allowed for r in results] == [True, True, True, False]
    assert [r.remaining for r in results] == [2, 1, 0, 0]
    assert all(r.limit == 3 for r in results)
    assert results[3].retry_after >= 1  # 6/min => one token per 10 s


async def test_rate_limiter_buckets_are_per_user(client: Redis) -> None:
    limiter = RedisRateLimiter(client, capacity=1, refill_per_minute=1)
    assert (await limiter.take("a")).allowed
    assert not (await limiter.take("a")).allowed
    assert (await limiter.take("b")).allowed


async def test_rate_limit_bucket_expires_when_idle(client: Redis) -> None:
    await RedisRateLimiter(client, capacity=2, refill_per_minute=2).take("u1")
    assert 0 < await client.ttl("rl:u1") <= 3600


async def test_cache_round_trip_and_ttl(client: Redis) -> None:
    cache: ResponseCache = RedisResponseCache(client)
    assert await cache.get("k") is None
    await cache.set("k", {"text": "héllo", "n": [1, 2]}, 60)
    assert await cache.get("k") == {"text": "héllo", "n": [1, 2]}
    assert 0 < await client.ttl("cache:k") <= 60


async def test_idempotency_walks_through_the_adr_0010_states(client: Redis) -> None:
    store: IdempotencyStore = RedisIdempotencyStore(client)
    assert (await store.begin("k", "h1")).kind == "new"
    assert (await store.begin("k", "h1")).kind == "in_progress"
    assert (await store.begin("k", "OTHER")).kind == "mismatch"

    await store.complete(
        "k", {"status_code": 200, "headers": {"X-Cache": "MISS"}, "body": {"a": 1}}, 60
    )
    replay = await store.begin("k", "h1")
    assert replay.kind == "replay"
    assert replay.record is not None
    assert replay.record["body"] == {"a": 1}
    assert replay.record["headers"] == {"X-Cache": "MISS"}
    assert (await store.begin("k", "OTHER")).kind == "mismatch"
    assert 0 < await client.ttl("idem:k") <= 60


async def test_idempotency_abort_frees_the_key(client: Redis) -> None:
    store = RedisIdempotencyStore(client)
    await store.begin("k", "h")
    await store.abort("k")
    assert (await store.begin("k", "h")).kind == "new"


async def test_an_in_flight_claim_expires_so_a_crash_cannot_block_forever(client: Redis) -> None:
    store = RedisIdempotencyStore(client)
    await store.begin("k", "h")
    assert 0 < await client.ttl("idem:k") <= 120


async def test_two_claims_race_and_exactly_one_wins(client: Redis) -> None:
    import asyncio

    store = RedisIdempotencyStore(client)
    outcomes = await asyncio.gather(*(store.begin("k", "h") for _ in range(10)))
    assert sorted(o.kind for o in outcomes) == ["in_progress"] * 9 + ["new"]
