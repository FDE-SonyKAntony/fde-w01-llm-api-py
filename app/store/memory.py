"""In-memory backend: zero setup, fastest, perfect for tests (ADR-0005).

Per process only: with more than one Uvicorn worker each worker would get its own buckets and
cache. Hard rule: `STORE_BACKEND=memory` => run ONE worker (a startup warning enforces it).

Both classes take an injectable `clock` so tests can move time without sleeping.
"""

import math
import time
from collections.abc import Callable
from typing import Any

from app.store.base import IdempotencyBegin, RateLimitResult

Clock = Callable[[], float]

_EPSILON = 1e-9  # float refill arithmetic: 3 s * (20/60) must count as a whole token
_IDLE_BUCKET_SECONDS = 3600  # architecture §5.1: idle buckets expire after 1 h
_PURGE_THRESHOLD = 1000
IN_PROGRESS_TTL_SECONDS = 120  # a crashed request must not block its key for 24 h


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


class MemoryIdempotencyStore:
    """`begin` has no `await` between check and claim, so it is atomic on one event loop
    (Redis needs `SET NX`). Records expire so the store cannot grow without bound."""

    def __init__(self, clock: Clock = time.monotonic) -> None:
        self._clock = clock
        self._entries: dict[str, tuple[float, dict[str, Any]]] = {}  # key -> (expires_at, record)

    def _live(self, key: str) -> dict[str, Any] | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        if self._clock() >= entry[0]:
            del self._entries[key]
            return None
        return entry[1]

    async def begin(self, key: str, request_hash: str) -> IdempotencyBegin:
        record = self._live(key)
        if record is None:
            self._entries[key] = (
                self._clock() + IN_PROGRESS_TTL_SECONDS,
                {"state": "in_progress", "request_hash": request_hash},
            )
            return IdempotencyBegin("new")
        if record["request_hash"] != request_hash:
            return IdempotencyBegin("mismatch")
        if record["state"] == "in_progress":
            return IdempotencyBegin("in_progress")
        return IdempotencyBegin("replay", record)

    async def complete(self, key: str, record: dict[str, Any], ttl_seconds: int) -> None:
        current = self._live(key)
        request_hash = current["request_hash"] if current else ""
        self._entries[key] = (
            self._clock() + ttl_seconds,
            {**record, "state": "completed", "request_hash": request_hash},
        )

    async def abort(self, key: str) -> None:
        self._entries.pop(key, None)
