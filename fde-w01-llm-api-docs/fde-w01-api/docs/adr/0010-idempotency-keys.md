# ADR-0010: Idempotency keys with request fingerprinting

- **Status:** Accepted
- **Date:** 2026-12-21

## Context
Networks fail. A client that times out on `POST /extract` does not know whether the server finished. Retrying blindly can pay for the LLM twice or create duplicate records. This is different from caching:

| | Cache | Idempotency |
|---|---|---|
| Purpose | Save cost on **identical inputs** | Make a **retry of the same request** safe |
| Who decides | Server (temp 0 only) | Client (sends a key) |
| Applies at temp > 0 | No | **Yes** — a retry returns the original answer, not a new one |
| Scope | Shared | Per user + route + key |

## Options considered

| Option | Pros | Cons |
|---|---|---|
| **Client `Idempotency-Key` header + stored response + request hash** | Industry pattern (Stripe; IETF draft); detects key misuse; works at any temperature | Needs storage with TTL; concurrent-duplicate handling |
| Rely on the cache | No new mechanism | Doesn't cover temp > 0 or streaming; not client-controlled |
| Server-side dedupe by body hash | No client work | Can't tell a retry from a deliberate second request |

## Decision
**We will accept an optional `Idempotency-Key` header on POST LLM routes. Records are scoped to (user, route, key), store a SHA-256 of the request body, and keep the final status, headers, and body for 24 hours.**

| Situation | Result |
|---|---|
| New key | Process normally; save the response |
| Same key, same body, completed | Replay stored response, `Idempotent-Replayed: true`, **no LLM call** |
| Same key, different body | **422** `idempotency_key_mismatch` |
| Same key, still processing | **409** `idempotency_in_progress` |
| Original failed with 5xx | Record deleted, so the retry runs fresh |

## Reasons
1. Proven, widely understood pattern.
2. The body hash prevents a key from silently returning the wrong response.
3. The in-progress state stops two concurrent retries from both calling the LLM.
4. Not storing 5xx lets clients recover from transient failures.

## Consequences
- **Positive:** safe retries; demonstrable in the console ("new key" button).
- **Negative:** storage per keyed request; record creation must be atomic (`SET NX` in Redis, lock in memory).
- Replays still consume a rate-limit token.

## Revisit when
Streaming endpoints need idempotency — that requires storing the full streamed result and replaying it as events.
