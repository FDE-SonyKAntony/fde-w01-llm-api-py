# ADR-0002: NiceGUI for a pure-Python test console

- **Status:** Accepted
- **Date:** 2026-12-21

## Context
The console is a **developer test tool**. It must show raw HTTP behaviour (status codes, `X-Cache`, `RateLimit-*`, `Idempotent-Replayed`), stream text live, support a Stop button, and keep a running Responses log. **Requirement: the UI must be written purely in Python — no hand-written HTML or JavaScript.**

## Options considered

| Option | Pros | Cons |
|---|---|---|
| **NiceGUI** | Built on FastAPI → same app/process; async event handlers; live updates over WebSocket (good for streaming and Stop); ready components (tables, selects, expansion, markdown); server-side per-user storage | Smaller community than Streamlit; layout styling via Quasar/Tailwind classes |
| Streamlit | Very popular, fast to start | Re-runs the whole script on every interaction — awkward for streaming, cancel, and a persistent log; separate server process |
| Gradio | Great chat/ML demo components | Opinionated layout; multi-panel console with a request log fights the Blocks model |
| Reflex | Full-featured, React output | Requires Node.js at build time — not purely Python in practice |
| Dash | Mature, good for dashboards | Callback model suits charts, not request/response consoles; streaming is clumsy |
| Flet | Flutter widgets, desktop/mobile | Web mode less natural; separate runtime |
| Plain HTML + JS | Zero abstraction, fully transparent | Violates the pure-Python requirement |

## Decision
**We will build the console with NiceGUI, mounted on the FastAPI app, calling the API over HTTP with `httpx`.**

## Reasons
1. **One stack, one process, one command** — NiceGUI runs on FastAPI.
2. Async handlers + WebSocket push make streaming deltas and the Stop button straightforward.
3. Calling the API **over HTTP** (not by importing services) keeps the API independent and lets the log show real status codes and headers — the console stays an honest client.
4. The JWT lives in server-side session storage, so it never reaches browser JavaScript — safer than the original HTML console.

## Consequences
- **Positive:** no JavaScript to write or maintain; console and API share config and deploy.
- **Negative:** NiceGUI ships its own prebuilt Vue/Quasar bundle to the browser (unavoidable for any Python web UI); the UI and API share one process, so heavy UI load affects API capacity (irrelevant for a test tool).
- The API must be reachable at `API_BASE_URL` from the server (default `http://127.0.0.1:8000`).

## Revisit when
A customer-facing UI is needed — then a separate frontend (e.g. React/TypeScript) consuming the same API would be the better fit.
