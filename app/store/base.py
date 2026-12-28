"""State-store interfaces (ADR-0005).

Rate-limit buckets and the response cache are short-lived key-value state with TTLs. Services
depend only on these protocols; `STORE_BACKEND=memory|redis` picks the implementation at startup
(CLAUDE.md rule 7: only `app/store/` may import `redis`). The idempotency store joins in M5.
"""

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    limit: int  # bucket capacity -> RateLimit-Limit
    remaining: int  # whole tokens left -> RateLimit-Remaining
    retry_after: int  # seconds until one token is available (0 when allowed) -> Retry-After


class RateLimiter(Protocol):
    async def take(self, user_id: str) -> RateLimitResult:
        """Consume one token for this user, refilling first. Must be atomic."""
        ...


class ResponseCache(Protocol):
    async def get(self, key: str) -> dict[str, Any] | None: ...

    async def set(self, key: str, value: dict[str, Any], ttl_seconds: int) -> None: ...
