# PRD — fde-w01-api: LLM API Gateway with Test Console

| | |
|---|---|
| **Status** | Draft v1.0 |
| **Author** | Sony K Antony |
| **Date** | 2026-12-21 |
| **Related** | [Architecture](architecture.md) · [ADRs](adr/README.md) |

---

## 1. Summary

A Python service that puts a **production-grade API gateway in front of a Large Language Model (LLM)**, plus a Python-built **test console** to exercise it.

The LLM itself is the easy part. The gateway exists to handle what every real LLM deployment needs around the model call: **authentication, scope-based authorization, rate limiting, response caching, idempotent retries, conversation state, streaming, structured data extraction, and cost/usage reporting**.

## 2. Problem

Calling an LLM API directly from an application is simple, but it leaves real problems unsolved:

- **Cost**: every call costs money; identical deterministic requests are paid for repeatedly.
- **Abuse and runaway clients**: one user or a buggy retry loop can exhaust quota for everyone.
- **Access control**: not every user should be allowed to trigger paid LLM calls.
- **Unreliable structured output**: LLMs sometimes return malformed or incomplete JSON.
- **Unsafe retries**: a network timeout followed by a retry can double-charge or duplicate work.
- **No visibility**: nobody knows who is spending what, or how slow the model is.

## 3. Goals and non-goals

### Goals
1. Expose a small, well-defined HTTP API for chat, conversations, and extraction.
2. Enforce auth → scope → rate limit **before** any LLM call, so rejected requests cost nothing.
3. Cut cost and latency for repeated deterministic requests via caching.
4. Make POST retries safe via idempotency keys.
5. Return reliable, validated structured data from unstructured text.
6. Give admins per-user and per-model usage, cost, and latency.
7. Run fully offline (mock LLM, SQLite, in-memory stores) with a one-line switch to real Gemini, Postgres, and Redis.
8. Be built **entirely in Python** — server, backend, and UI.

### Non-goals (v1)
- User sign-up, password reset, or an identity provider (users are seeded).
- Multi-tenant billing or payment.
- Semantic (embedding-based) caching.
- Horizontal autoscaling or a production cloud deployment.
- A polished end-user product UI — the console is a **developer test tool**.

## 4. Users and personas

| Persona | Seeded user | Scopes | Needs |
|---|---|---|---|
| **Viewer** | `viewer` | `chat:read` | Browse conversations and history; **cannot trigger LLM calls** |
| **Standard user** | `alice` | `chat:read chat:write` | Chat, conversations, streaming, extraction |
| **Administrator** | `admin` | `chat:read chat:write admin` | Everything above, plus usage and cost reporting |
| **Developer** (you) | any | — | Exercise every behaviour from the console and see raw status codes and headers |

## 5. Features and requirements

Priority: **P0** = must have for v1, **P1** = should have, **P2** = nice to have.

### F1 — Login (P0)
- `POST /auth/token` accepts username + password and returns a bearer token (JWT) listing the user's scopes.
- Console: user dropdown (alice / viewer / admin), password field, Login button; shows `✓ <user>: <scopes>` on success.
- Missing or invalid token on a protected route → **401** `invalid_token`.
- Valid token without the required scope → **403** `insufficient_scope` naming the required scope.

### F2 — Chat, stateless (P0)
- `POST /chat` with `prompt` and `temperature`; returns the model's text plus metadata (provider, model, tokens in/out, latency, cost, cache status).
- **Only `temperature == 0` requests are cached.** Same prompt twice at temp 0 → the second is a cache hit with no LLM call. Any change to the prompt → new cache key. Temperature > 0 → never cached.
- Response header `X-Cache: HIT | MISS`; temp > 0 is reported as not cacheable.
- Console: prompt box, temperature, **Send**, **Send ×3**, **clear**; running stats (chats, LLM calls, cache hits, hit rate).

### F3 — Conversations, stateful (P0)
- Create a conversation (optional title), list conversations (paginated, `limit` up to 50), read a conversation's messages.
- Send a message: the server replays the conversation history to the model, so the model remembers earlier turns (e.g. "My name is Priya" → later "What's my name?").
- **Streaming** (P0): token-by-token via Server-Sent Events with `start`, `delta`, `done`, `error` events. Streamed replies are **never cached**.
- **Stop** (P0): the client can cancel a streaming reply; the partial reply is saved and marked `cancelled`.
- Non-streamed replies at temp 0 are cacheable (`X-Cache` header).
- Conversations are shown as `<title> · <short id>` (e.g. `BLDC Motors · VRK5X6`).
- Users only see their own conversations.

### F4 — Extract, structured data (P0)
- `POST /extract` turns unstructured text (reference case: an invoice) into validated JSON.
- Three selectable methods: **`json_mode`**, **`json_schema`**, **`tool_call`**.
- Response envelope: `data`, `valid`, `method`, `repaired`, `errors`, `usage`, `costUsd`, `latencyMs`.
- If the first output fails validation, the server makes **one repair attempt**; success sets `repaired: true`, failure returns `valid: false` with `errors`.
- **Idempotency** (P0): optional `Idempotency-Key` header. A repeat with the same key and the same body returns the stored response with `Idempotent-Replayed: true` and **no second LLM call**.
- Business-rule checks (P1): subtotal equals the sum of line items; total equals subtotal + tax. Reported as `warnings`, not failures.
- Extraction runs at temperature 0 and is cacheable.

### F5 — Rate limiting (P0)
- **Token bucket per user**: capacity 20, refilling continuously (default 20 per minute). Both are configurable.
- Applied to every LLM route (`/chat`, conversation messages, `/extract`). Not applied to `/auth/token` or read-only routes.
- **Every request counts, including cache hits and idempotent replays.** Caching saves cost; it does not bypass the limit.
- Headers on limited routes: `RateLimit-Limit`, `RateLimit-Remaining`; on rejection **429** with `Retry-After`.
- Console **Rate Limit Burst** panel: fire N sequential `POST /chat` calls (temp 0, one fixed prompt). Expected with N = 25: about 1 LLM call, about 19 cache hits, about 5 × 429.

### F6 — Admin usage (P0)
- `GET /admin/usage?windowHours=24` — `admin` scope only; others get **403**.
- Returns `byUser` and `byModel` groups, each with `calls`, `inputTokens`, `outputTokens`, `costUsd`, `p50LatencyMs`, `p95LatencyMs`.
- Counts **actual LLM calls** only (cache hits and replays cost nothing and are not counted as calls).

### F7 — Test console UI (P0)
- Built in Python (NiceGUI), one page with six panels: Login, Chat, Conversation, Extract, Rate Limit Burst, Admin.
- A **Responses log** table: time, request, status, source (`LLM CALL · cache miss`, `CACHE HIT · no LLM call`, `— no LLM`, `REJECTED (4xx)`), latency, and key headers (expandable to all headers).
- Shows a clear hint when a panel's action is not allowed for the logged-in user.

### F8 — Provider switch (P0)
- `LLM_PROVIDER=gemini | mock` in `.env`. The mock needs no API key, is deterministic, supports streaming and all three extract methods, and is used by the test suite.

## 6. Acceptance criteria

Each line is a testable statement; the test suite should cover all P0 items.

| # | Given / When | Then |
|---|---|---|
| AC1 | No `Authorization` header on `POST /chat` | 401, `{"error":"invalid_token","error_description":"Missing bearer token"}`, no LLM call |
| AC2 | Logged in as `viewer`, `POST /chat` | 403 `insufficient_scope`, "Requires scope: chat:write", no LLM call |
| AC3 | `alice`, same prompt twice at temp 0 | 1st `X-Cache: MISS` (LLM call), 2nd `X-Cache: HIT` (no LLM call, much faster) |
| AC4 | `alice`, same prompt at temp 0.7 twice | Two LLM calls; never cached |
| AC5 | `alice`, prompt changed by one character at temp 0 | Cache miss |
| AC6 | 25 sequential identical temp-0 chats | First 20 succeed (1 LLM call + cache hits), remaining 5 return 429 with `Retry-After` |
| AC7 | Conversation: "My name is Priya", then "What's my name?" | Reply contains "Priya" |
| AC8 | Streamed message, client presses Stop mid-stream | Upstream call cancelled; partial message stored with status `cancelled` |
| AC9 | `POST /extract` with key K, then retried with key K and identical body | Same body returned, `Idempotent-Replayed: true`, one LLM call total |
| AC10 | Key K reused with a different body | 422 `idempotency_key_mismatch` |
| AC11 | Extract on the sample invoice, each of the 3 methods | `valid: true`; numbers match the invoice; date normalised to ISO `2026-11-03` |
| AC12 | `alice` or `viewer` calls `GET /admin/usage` | 403 |
| AC13 | `admin` calls `GET /admin/usage` after N LLM calls | `calls` equals N; tokens and cost match the usage ledger |
| AC14 | `LLM_PROVIDER=mock`, no API key, run `pytest` | All tests pass offline |
| AC15 | `viewer` lists conversations | 200 (read is allowed), only the viewer's own conversations |

## 7. Non-functional requirements

| Area | Requirement |
|---|---|
| **Latency** | Gateway overhead under 20 ms p95 excluding the LLM; cache hit under 100 ms end-to-end locally |
| **Security** | Passwords hashed (Argon2); JWT signed and expiring (default 60 min); secrets only in `.env`; the bearer token is held server-side by the UI, never in browser JavaScript |
| **Reliability** | Rejected requests (401/403/429) never reach the LLM; LLM errors return 502 with a clear `error` and are logged in the usage ledger |
| **Cost visibility** | Every LLM call records tokens, cost (USD), latency, user, model |
| **Portability** | Runs with zero external services by default; Postgres and Redis are opt-in via `.env` |
| **Testability** | All P0 behaviour covered by automated tests using the mock provider |
| **Observability** | Each request gets an `X-Request-ID`; structured logs include it |

## 8. Success metrics (for the demo)

- 100% of P0 acceptance criteria pass in the automated suite.
- Cache hit visibly faster than miss (reference: about 1,500 ms miss vs about 50 ms hit).
- Burst panel shows exactly `capacity` successes before 429s.
- Extract returns `valid: true` on the reference invoice in all three methods.

## 9. Release plan

| Phase | Scope |
|---|---|
| **M1 — Skeleton** | Project setup, config, health check, mock provider, DB models, seeded users |
| **M2 — Security** | Login, JWT, scopes, error format |
| **M3 — Chat** | `/chat`, caching, rate limiting, usage ledger |
| **M4 — Conversations** | CRUD, history replay, SSE streaming, cancel |
| **M5 — Extract** | Three methods, validation, repair, idempotency |
| **M6 — Admin + UI** | `/admin/usage`, NiceGUI console with all six panels and the Responses log |
| **M7 — Hardening** | Gemini provider, Postgres/Redis via Docker Compose, full test pass, docs refresh |

## 10. Open questions

1. Should the cache be shared across users (higher hit rate) or per user (stricter isolation)? **v1 decision: shared for `/chat` and `/extract`**, see [ADR-0009](adr/0009-cache-key-design.md).
2. Should idempotency also apply to `/chat` and conversation messages? v1: supported on all POST LLM routes, demonstrated on Extract.
3. Exact Gemini pricing must be confirmed against Google's pricing page before relying on `costUsd`.
