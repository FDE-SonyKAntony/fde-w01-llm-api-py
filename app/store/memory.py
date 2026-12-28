"""In-memory backend: zero setup, fastest, perfect for tests (ADR-0005).

Per process only: with more than one Uvicorn worker each worker would get its own buckets and
cache. Hard rule: `STORE_BACKEND=memory` => run ONE worker (a startup warning enforces it).

Both classes take an injectable `clock` so tests can move time without sleeping.
"""

import math
import time
from collections.abc import Callable
from typing import Any

from app.store.base import RateLimitResult

Clock = Callable[[], float]

_EPSILON = 1e-9  # float refill arithmetic: 3 s * (20/60) must count as a whole token
_IDLE_BUCKET_SECONDS = 3600  # architecture §5.1: idle buckets expire after 1 h
_PURGE_THRESHOLD = 1000


class MemoryRateLimiter:
    """Token bucket per user (architecture §6.1).

    No `await` between reading and writing a bucket, so on a single event loop the
    read-refill-take sequence is already atomic. (The Redis backend needs a Lua script.)
    """

    def __init__(self, capacity: int, refill_per_minute: float, clock: Clock = time.monotonic):
        self._capacity = capacity
        self._rate = refill_per_minute / 60  # tokens per second
        self._clock = clock
        self._buckets: dict[str, tuple[float, float]] = {}  # user_id -> (tokens, updated_at)

    async def take(self, user_id: str) -> RateLimitResult:
        now = self._clock()
        tokens, updated_at = self._buckets.get(user_id, (float(self._capacity), now))
        tokens = min(float(self._capacity), tokens + (now - updated_at) * self._rate)

        allowed = tokens >= 1 - _EPSILON
        if allowed:
            tokens = max(0.0, tokens - 1)
            retry_after = 0
        else:
            retry_after = max(1, math.ceil((1 - tokens) / self._rate))

        self._buckets[user_id] = (tokens, now)
        self._purge_idle(now)
        return RateLimitResult(
            allowed=allowed,
            limit=self._capacity,
            remaining=math.floor(tokens + _EPSILON),
            retry_after=retry_after,
        )

    def _purge_idle(self, now: float) -> None:
        if len(self._buckets) < _PURGE_THRESHOLD:
            return
        self._buckets = {
            user: (tokens, updated)
            for user, (tokens, updated) in self._buckets.items()
            if now - updated < _IDLE_BUCKET_SECONDS
        }


class MemoryResponseCache:
    def __init__(self, clock: Clock = time.monotonic, max_entries: int = 10_000):
        self._clock = clock
        self._max_entries = max_entries
        self._entries: dict[str, tuple[float, dict[str, Any]]] = {}  # key -> (expires_at, value)

    async def get(self, key: str) -> dict[str, Any] | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if self._clock() >= expires_at:
            del self._entries[key]
            return None
        return value

    async def set(self, key: str, value: dict[str, Any], ttl_seconds: int) -> None:
        if key not in self._entries and len(self._entries) >= self._max_entries:
            self._entries.pop(next(iter(self._entries)))  # evict the oldest insertion
        self._entries[key] = (self._clock() + ttl_seconds, value)
