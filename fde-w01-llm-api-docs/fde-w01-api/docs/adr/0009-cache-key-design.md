# ADR-0009: Exact-match response cache, temperature 0 only

- **Status:** Accepted
- **Date:** 2026-12-21

## Context
Identical deterministic requests should not pay for a second LLM call. The cache must never return a stale or wrong answer for a request that differs in any way that matters.

## Options considered

### What to cache

| Option | Pros | Cons |
|---|---|---|
| **Only temperature 0, non-streamed** | Output is (near-)deterministic, so a cached answer is a fair answer | Fewer hits |
| Any temperature | More hits | Breaks the contract: callers asking for variety get the same answer |

### Matching

| Option | Pros | Cons |
|---|---|---|
| **Exact match on a canonical key (SHA-256)** | Simple, predictable, never wrong | One-character change = miss |
| Normalised match (trim / lower-case) | Slightly more hits | Can change meaning (e.g. code, names); surprising |
| Semantic cache (embeddings) | Many more hits | Can return an answer to a *different* question; needs a vector store; out of scope |

### Scope

| Option | Pros | Cons |
|---|---|---|
| **Shared across users** | Highest hit rate for common prompts | If prompts contain personal data, a user could receive a response computed for another user's identical input |
| Per user | Strict isolation | Lower hit rate |

## Decision
**We will cache only non-streamed temperature-0 responses, keyed by SHA-256 of canonical JSON containing: key version, route, provider, model, temperature, system-prompt version, and the input (prompt, full conversation history, or extract text + method + schema version). The cache is shared across users. TTL defaults to 1 hour.**

## Reasons
1. Temperature 0 is the caller's signal that they want the deterministic answer.
2. Including provider, model, and prompt versions means changing any of them can never serve an outdated answer.
3. A key **version** field lets us invalidate everything by bumping one constant.
4. Exact match is the only option that is never wrong — the PRD requires one changed character to miss.
5. Sharing is safe enough here: identical inputs only; conversation keys include full history, which is effectively user-specific.

## Consequences
- **Positive:** visible cost and latency wins (~1,500 ms → ~50 ms in the reference run); trivial to reason about.
- **Negative:** hit rate depends on exact repetition; shared scope is a privacy trade-off.
- `X-Cache: HIT | MISS | BYPASS` makes behaviour observable.
- Cache hits still consume a rate-limit token ([ADR-0004](0004-token-bucket-rate-limiting.md)) and are recorded in the ledger with `llm_called = false`.

## Revisit when
Prompts may contain personal or tenant data (switch to per-user or per-tenant keys), or hit rates are too low to matter (consider semantic caching with a similarity threshold).
