"""Pick the state-store backend once at startup from `STORE_BACKEND` (ADR-0005)."""

from dataclasses import dataclass
from typing import Any

from app.config import Settings
from app.store.base import IdempotencyStore, RateLimiter, ResponseCache
from app.store.memory import (
    Clock,
    MemoryIdempotencyStore,
    MemoryRateLimiter,
    MemoryResponseCache,
)


@dataclass(frozen=True)
class Stores:
    rate_limiter: RateLimiter
    cache: ResponseCache
    idempotency: IdempotencyStore
    client: Any = None  # the Redis client when STORE_BACKEND=redis (closed at shutdown)


def create_stores(settings: Settings, clock: Clock) -> Stores:
    if settings.store_backend == "memory":
        return Stores(
            rate_limiter=MemoryRateLimiter(
                settings.rate_limit_capacity, settings.rate_limit_refill_per_minute, clock
            ),
            cache=MemoryResponseCache(clock),
            idempotency=MemoryIdempotencyStore(clock),
        )
    # Settings already guarantees REDIS_URL is set. The client connects lazily on first use.
    from redis.asyncio import Redis

    from app.store.redis_store import RedisIdempotencyStore, RedisRateLimiter, RedisResponseCache

    assert settings.redis_url is not None
    client = Redis.from_url(settings.redis_url)
    return Stores(
        rate_limiter=RedisRateLimiter(
            client, settings.rate_limit_capacity, settings.rate_limit_refill_per_minute
        ),
        cache=RedisResponseCache(client),
        idempotency=RedisIdempotencyStore(client),
        client=client,
    )
