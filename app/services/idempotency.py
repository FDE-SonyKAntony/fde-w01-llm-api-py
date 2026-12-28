"""Idempotency keys for POST LLM routes (ADR-0010, architecture §6.3).

A client that times out cannot know whether the server finished. Sending the same
`Idempotency-Key` with the same body makes the retry safe: it replays the stored answer instead
of paying for (and possibly duplicating) the work. This is not the cache: it works at any
temperature and the CLIENT decides.

    new key               -> run the handler, store the response
    same key, same body   -> replay, `Idempotent-Replayed: true`, NO LLM call
    same key, other body  -> 422 idempotency_key_mismatch
    same key, in flight   -> 409 idempotency_in_progress
    handler failed        -> key forgotten, so the retry runs fresh

Records are scoped to (user, route, key). Replays still cost a rate-limit token (that
dependency already ran).
"""

import hashlib
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from fastapi.responses import JSONResponse

from app.core.errors import ApiError
from app.services.cache_keys import canonical_json
from app.store.base import IdempotencyStore


@dataclass(frozen=True)
class HandlerResult:
    body: dict[str, Any]
    headers: dict[str, str]
    status_code: int = 200


Handler = Callable[[], Awaitable[HandlerResult]]


def request_fingerprint(request_body: Any) -> str:
    """SHA-256 of the canonical request body: tells a retry apart from a reused key."""
    return hashlib.sha256(canonical_json(request_body).encode("utf-8")).hexdigest()


async def run_idempotent(
    store: IdempotencyStore,
    ttl_seconds: int,
    *,
    user_id: str,
    route: str,
    key: str | None,
    request_body: Any,
    handler: Handler,
    response_headers: Mapping[str, str],
) -> JSONResponse:
    """Run `handler` (at most once per key) and wrap the result as a JSON response.

    `response_headers` (the RateLimit-* headers of THIS request) are added to every response,
    including replays, because FastAPI does not merge them into a Response we return ourselves.
    """
    if key is None:
        result = await handler()
        return _respond(result.status_code, result.body, {**result.headers, **response_headers})

    store_key = f"{user_id}:{route}:{key}"
    begin = await store.begin(store_key, request_fingerprint(request_body))

    if begin.kind == "mismatch":
        raise ApiError(
            422,
            "idempotency_key_mismatch",
            "This Idempotency-Key was already used with a different request body",
        )
    if begin.kind == "in_progress":
        raise ApiError(
            409,
            "idempotency_in_progress",
            "A request with this Idempotency-Key is still being processed",
        )
    if begin.kind == "replay":
        assert begin.record is not None
        record = begin.record
        headers = {**record["headers"], **response_headers, "Idempotent-Replayed": "true"}
        return _respond(record["status_code"], record["body"], headers)

    try:
        result = await handler()
    except BaseException:
        await store.abort(store_key)  # 4xx/5xx/cancel: never store a failure
        raise
    await store.complete(
        store_key,
        {"status_code": result.status_code, "headers": result.headers, "body": result.body},
        ttl_seconds,
    )
    return _respond(result.status_code, result.body, {**result.headers, **response_headers})


def _respond(status_code: int, body: dict[str, Any], headers: Mapping[str, str]) -> JSONResponse:
    return JSONResponse(body, status_code=status_code, headers=dict(headers))
