# ADR-0005: Pluggable state store — in-memory default, Redis optional

- **Status:** Accepted
- **Date:** 2026-12-21

## Context
Rate-limit buckets, the response cache, and idempotency records are short-lived key-value state with TTLs. The project must run with zero external services for learning and testing, but should show a production-ready path.

## Options considered

| Option | Pros | Cons |
|---|---|---|
| **In-memory (Python dicts + locks)** | Zero setup; fastest; perfect for tests | Lost on restart; **per process** — wrong with >1 worker or >1 server |
| **Redis** | Shared across workers and servers; TTLs built in; atomic ops/Lua; industry standard for this job | Extra service to run; network hop (~1 ms) |
| Database table | No new service | Slower; TTL cleanup jobs; row contention on hot buckets |
| Memcached | Fast cache | No atomic scripts for rate limiting; no persistence |
| `cachetools` / `diskcache` | Simple local libraries | Still per process (cachetools) or per machine (diskcache) |

## Decision
**We will define three small interfaces — `RateLimiter`, `ResponseCache`, `IdempotencyStore` — with an in-memory backend (default) and a Redis backend, selected by `STORE_BACKEND=memory|redis`.**

## Reasons
1. Offline-by-default keeps setup to `uv sync && uv run ...`.
2. The interface is the real lesson: the service code does not change when the backend does.
3. Redis is the standard answer once there are multiple workers, and Docker Compose makes it a one-command switch.

## Consequences
- **Positive:** fast tests; clear upgrade path; demonstrates the stateless-app principle.
- **Negative:** two implementations to keep behaviourally identical — **the same test suite runs against both** (Redis tests skipped if Redis is not available).
- **Hard rule:** `STORE_BACKEND=memory` ⇒ run a **single** Uvicorn worker. Documented in README and enforced by a startup warning when `WEB_CONCURRENCY > 1`.

## Revisit when
Deploying to more than one process or machine — switch to Redis (managed, e.g. Upstash or ElastiCache).
