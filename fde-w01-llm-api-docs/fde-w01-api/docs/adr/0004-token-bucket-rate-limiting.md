# ADR-0004: Token bucket rate limiting, applied before cache

- **Status:** Accepted
- **Date:** 2026-12-21

## Context
One user or a buggy retry loop must not exhaust shared LLM quota. Users should be allowed short bursts (e.g. Send ×3) but not sustained floods. The console exposes `RateLimit-Limit: 20` and a burst test.

## Options considered

### Algorithm

| Option | Pros | Cons |
|---|---|---|
| **Token bucket** | Allows controlled bursts up to capacity, then a steady rate; O(1) state (tokens + timestamp); smooth recovery | Two parameters to tune |
| Fixed window counter | Simplest | Boundary burst: 2× limit possible across a window edge; abrupt reset |
| Sliding window log | Exact | Stores every timestamp — memory grows with traffic |
| Sliding window counter | Good approximation, small state | Approximate; harder to explain `Remaining` |
| Leaky bucket (queue) | Perfectly smooth output | Adds queueing latency; poor fit for interactive chat |

### Placement in the pipeline

| Option | Pros | Cons |
|---|---|---|
| **Before cache and idempotency** | Limit protects the whole service, not just the LLM; behaviour is predictable — every request costs one token | Cache hits can still be rate-limited |
| After cache (only LLM calls count) | Cache hits are free | A client hammering cached responses is never limited; limit no longer protects the API itself |

## Decision
**We will use a per-user token bucket — capacity 20, refill 20 tokens per minute (both configurable) — on all LLM routes, enforced as a FastAPI dependency after auth/scope and before cache/idempotency.** Responses carry `RateLimit-Limit` and `RateLimit-Remaining`; rejections return **429** with `Retry-After`.

## Reasons
1. Bursts are natural in chat UIs; token bucket allows them while capping sustained rate.
2. State is two numbers per user — trivial in memory or Redis.
3. Counting every request (including cache hits) is the honest model: **caching saves cost, it does not grant extra throughput.** This is exactly what the Burst panel demonstrates (25 requests → ~1 LLM call, ~19 cache hits, ~5 × 429).
4. Placing it after auth means the bucket key is the authenticated user, not a spoofable IP.

## Consequences
- **Positive:** predictable, cheap, easy to visualise.
- **Negative:** in-memory buckets are per process — multiple workers need the Redis backend (see [ADR-0005](0005-state-store-memory-vs-redis.md)). Redis implementation must be atomic (Lua script).
- Unauthenticated routes (`/auth/token`) are not limited in v1 — brute-force protection is out of scope.

## Revisit when
Limits must vary by plan or route, or cost-based limiting (tokens per minute rather than requests per minute) is needed.
