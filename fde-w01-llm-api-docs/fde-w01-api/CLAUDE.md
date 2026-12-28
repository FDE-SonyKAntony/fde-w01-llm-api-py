# CLAUDE.md — guidance for AI coding assistants on this repo

## What this is
An LLM API gateway (FastAPI) with a pure-Python test console (NiceGUI). Read these before writing code:
- `docs/prd.md` — requirements and **acceptance criteria (AC1–AC15)**; tests must cover all P0 items
- `docs/architecture.md` — pipeline, API contract, data model, layout
- `docs/adr/` — decisions; do not contradict an Accepted ADR. If a change is needed, propose a new ADR that supersedes it.

## Commands
```bash
uv sync                                         # install
uv run uvicorn app.main:app --reload --port 8000  # run API + console
uv run pytest                                   # tests (offline, mock LLM)
uv run ruff check . && uv run ruff format .     # lint + format
uv run alembic revision --autogenerate -m "..." # new migration
uv run alembic upgrade head
```

## Non-negotiable rules
1. **Pure Python.** No hand-written HTML/JS/CSS files. UI is NiceGUI only.
2. **Pipeline order on LLM routes:** auth (401) → scope (403) → rate limit (429) → idempotency → cache → LLM → record usage. Steps 1–3 are FastAPI dependencies.
3. **Every request consumes a rate-limit token**, including cache hits and idempotent replays.
4. **Cache only when `temperature == 0` and not streaming.** Cache key = SHA-256 of canonical JSON (see architecture §6.2). Never normalise prompt text.
5. **Streamed responses are never cached.** On client disconnect: cancel upstream, save partial message with `status="cancelled"`.
6. **Errors** use `{"error": ..., "error_description": ...}` with the codes in architecture §4.1.
7. **Layering:** routers do HTTP only; services do logic; only `app/llm/` imports vendor SDKs; only `app/store/` imports `redis`.
8. **The UI calls the API over HTTP** via `app/ui/api_client.py` (httpx). Never import services into the UI.
9. **The JWT lives in NiceGUI server-side storage** (`app.storage.user`), never in the browser.
10. Use async everywhere (SQLAlchemy async, httpx.AsyncClient). No blocking I/O in request paths.
11. Secrets only from `.env` via `app/config.py`. Never hard-code keys or passwords.
12. `STORE_BACKEND=memory` assumes a single worker.

## Conventions
- Python 3.12, type hints everywhere, Pydantic v2 models in `app/schemas/`, SQLAlchemy models in `app/db/models.py`.
- IDs are ULIDs (strings). Short display ID = last 6 chars, display only.
- JSON field names in API responses are **camelCase** (`inputTokens`, `costUsd`, `latencyMs`); Python code is snake_case — use Pydantic aliases.
- Tests: `tests/` mirrors `app/`; use the mock provider and a temp SQLite DB; inject a fake clock for rate-limit tests. Mark real-Gemini tests `@pytest.mark.live`.
- Keep functions small; prefer explicit code over clever abstractions.

## Build order (see PRD §9)
M1 skeleton → M2 auth → M3 chat + cache + rate limit + usage → M4 conversations + SSE → M5 extract + idempotency → M6 admin + NiceGUI console → M7 Gemini, Postgres/Redis, hardening.
Finish each milestone with passing tests before starting the next.
