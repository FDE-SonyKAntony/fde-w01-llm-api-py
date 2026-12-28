# ADR-0007: Server-Sent Events for streaming

- **Status:** Accepted
- **Date:** 2026-12-21

## Context
LLM replies take seconds. Showing tokens as they arrive improves perceived latency. The client must be able to **Stop** a reply mid-stream, and the server must then stop paying for tokens.

## Options considered

| Option | Pros | Cons |
|---|---|---|
| **SSE (`text/event-stream`) over a normal HTTP POST response** | One-way server→client fits LLM output exactly; plain HTTP (works with proxies, auth headers, rate limiting); named events (`start`/`delta`/`done`/`error`); industry norm for LLM APIs | One direction only; browser `EventSource` can't POST or send headers (not an issue — our client is `httpx`) |
| WebSocket | Two-way; low overhead | Extra protocol and connection lifecycle; harder to apply HTTP middleware (auth, rate limit) per message; overkill for one-way output |
| Long polling | Works everywhere | Laggy, wasteful |
| Chunked plain text | Simplest | No event types — can't carry `start`/`done` metadata cleanly |

## Decision
**We will stream with SSE (`sse-starlette`) on `POST /conversations/{id}/messages` when `stream: true`, using events `start`, `delta`, `done`, `error`. Cancellation = client closes the connection.**

## Reasons
1. Matches the problem (one-way token flow) and how major LLM APIs stream.
2. It is still a normal HTTP request, so the auth → scope → rate-limit pipeline applies unchanged.
3. Disconnect detection gives clean cancellation without a separate "stop" endpoint.

## Consequences
- **Positive:** simple; standard; testable with `httpx`.
- **Negative:** streamed replies are **never cached** (the response isn't complete until `done`, and cancelled replies must not poison the cache).
- On disconnect the server must cancel the upstream task and save the partial message with `status = cancelled`, recording usage for tokens actually produced.

## Revisit when
The client needs to send messages mid-stream (e.g. voice, real-time collaboration) — then WebSocket.
