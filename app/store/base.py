"""State-store interfaces (ADR-0005).

Rate-limit buckets and the response cache are short-lived key-value state with TTLs. Services
depend only on these protocols; `STORE_BACKEND=memory|redis` picks the implementation at startup
(CLAUDE.md rule 7: only `app/store/` may import `redis`). `IdempotencyStore` (ADR-0010)
completes the set.
"""

from dataclasses import dataclass
from typing import Any, Literal, Protocol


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


@dataclass(frozen=True)
class IdempotencyBegin:
    """Outcome of claiming a key (ADR-0010 table)."""

    kind: Literal["new", "replay", "mismatch", "in_progress"]
    record: dict[str, Any] | None = None  # the stored status/headers/body when kind == "replay"


class IdempotencyStore(Protocol):
    async def begin(self, key: str, request_hash: str) -> IdempotencyBegin:
        """Atomically claim `key` (state=in_progress) if it is new; otherwise report what exists."""
        ...

    async def complete(self, key: str, record: dict[str, Any], ttl_seconds: int) -> None:
        """Store the final response (status, headers, body) for replays."""
        ...

    async def abort(self, key: str) -> None:
        """Forget the key (the request failed) so the client can retry it fresh."""
        ...
