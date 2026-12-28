# ADR-0001: FastAPI as the API framework

- **Status:** Accepted
- **Date:** 2026-12-21

## Context
The gateway must handle many slow, I/O-bound LLM calls concurrently, stream responses, validate request and response bodies, enforce auth per route, and publish an API contract. The whole project must be Python.

## Options considered

| Option | Pros | Cons |
|---|---|---|
| **FastAPI** | Async-native; Pydantic validation built in; dependency injection fits auth/scope/rate-limit chains; auto-generated OpenAPI at `/docs`; streaming responses; NiceGUI runs on top of it | Fewer batteries than Django (no built-in admin/ORM) |
| Flask | Simple, huge ecosystem | Sync by default; validation, OpenAPI and DI are add-ons; awkward for streaming many concurrent LLM calls |
| Django + DRF | ORM, admin, auth included | Heavy for an API gateway; async support is partial; slower to iterate |
| Litestar | Async, fast, good DI | Smaller community and fewer examples; NiceGUI does not mount on it |

## Decision
**We will use FastAPI on Uvicorn.**

## Reasons
1. LLM calls take 1–7 seconds; async lets one process serve many in parallel without threads.
2. **Dependencies** express the pipeline directly: `Depends(current_user)`, `Depends(require_scope("chat:write"))`, `Depends(rate_limit)` — a route cannot forget a check.
3. Pydantic models serve as validation, documentation, and the extraction schema (one source of truth).
4. OpenAPI is generated for free — the API contract stays in sync with the code.
5. NiceGUI is built on FastAPI, so UI and API share one app (see [ADR-0002](0002-nicegui-for-ui.md)).

## Consequences
- **Positive:** small, explicit code; strong typing; free docs.
- **Negative:** we assemble pieces ourselves (SQLAlchemy, Alembic, auth); async code must avoid blocking calls (use async DB and HTTP clients only).

## Revisit when
The project needs a full admin back-office or server-rendered product pages — Django would then be worth reconsidering.
