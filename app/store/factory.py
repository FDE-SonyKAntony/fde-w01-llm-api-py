"""Pick the state-store backend once at startup from `STORE_BACKEND` (ADR-0005)."""

from dataclasses import dataclass

from app.config import Settings
from app.store.base import RateLimiter, ResponseCache
from app.store.memory import Clock, MemoryRateLimiter, MemoryResponseCache


@dataclass(frozen=True)
class Stores:
    rate_limiter: RateLimiter
    cache: ResponseCache


def create_stores(settings: Settings, clock: Clock) -> Stores:
    if settings.store_backend == "memory":
        return Stores(
            rate_limiter=MemoryRateLimiter(
                settings.rate_limit_capacity, settings.rate_limit_refill_per_minute, clock
            ),
            cache=MemoryResponseCache(clock),
        )
    # The Redis backend (Upstash) is added in M7; Settings already guarantees REDIS_URL is set.
    raise NotImplementedError(f"STORE_BACKEND={settings.store_backend!r} is not implemented yet")
