# fde-w01-api — LLM API gateway (FastAPI) + NiceGUI test console

A small, production-shaped HTTP gateway in front of an LLM. It issues JWTs, enforces scopes and a
per-user rate limit, caches deterministic answers, streams tokens over SSE (with a working Stop
button), extracts validated JSON, supports idempotency keys, and records every LLM call so an admin
can see cost and latency. A built-in NiceGUI console exercises all of it.

The spec lives in [`fde-w01-llm-api-docs/fde-w01-api/`](fde-w01-llm-api-docs/fde-w01-api/)
(`docs/prd.md`, `docs/architecture.md`, `docs/adr/`). The code is at the repo root.

## Quick start (offline: no keys, no accounts)

```bash
uv sync                               # Python 3.12 + dependencies
cp .env.example .env                  # mock LLM, SQLite, in-memory stores
uv run alembic upgrade head           # create the tables
uv run python -m app.db.seed          # alice / viewer / admin (password: change-me)
uv run uvicorn app.main:app --reload --reload-dir app --port 8000
```

- Console: <http://127.0.0.1:8000/>   ·  API docs: <http://127.0.0.1:8000/docs>
- Run **one** worker while `STORE_BACKEND=memory` (a warning is logged otherwise).

| User   | Scopes                         | What it shows                      |
| ------ | ------------------------------ | ---------------------------------- |
| alice  | `chat:read chat:write`         | normal use                         |
| viewer | `chat:read`                    | 403 on chat, extract               |
| admin  | `chat:read chat:write admin`   | everything, incl. `/admin/usage`   |

## Real services (all have free tiers)

Edit `.env` (never commit it), restart the server, and run `alembic upgrade head` + the seed once
against a new database.

| Concern  | Setting                                                                                   |
| -------- | ----------------------------------------------------------------------------------------- |
| Gemini   | `LLM_PROVIDER=gemini`, `GEMINI_API_KEY=…` (<https://aistudio.google.com/apikey>), `GEMINI_MODEL`; confirm prices in `PRICE_*_PER_MTOK` |
| Postgres | Neon: `DATABASE_URL=postgresql://USER:PASS@HOST/neondb?sslmode=require` (pasted as shown) |
| Redis    | Upstash: `STORE_BACKEND=redis`, `REDIS_URL=rediss://default:PASS@HOST:6379`               |

With `STORE_BACKEND=redis` the rate limiter, cache and idempotency keys are shared across workers
and survive restarts (atomic Lua scripts). In `APP_ENV=prod` the app refuses placeholder secrets.

## Endpoints

| Method | Path                             | Auth                   | Notes                                              |
| ------ | -------------------------------- | ---------------------- | -------------------------------------------------- |
| GET    | `/healthz`                       | none                   | `{status, provider, model}`                        |
| POST   | `/auth/token`                    | none                   | username + password → JWT                          |
| POST   | `/chat`                          | `chat:write`           | stateless; cached at temperature 0; idempotent     |
| POST   | `/conversations`, GET list       | `chat:write` / `read`  | newest first, cursor pagination                    |
| POST   | `/conversations/{id}/messages`   | `chat:write`           | `stream: true` → SSE `start/delta/done/error`      |
| GET    | `/conversations/{id}/messages`   | `chat:read`            | someone else's id → 404                            |
| POST   | `/extract`                       | `chat:write`           | `json_mode` / `json_schema` / `tool_call`          |
| GET    | `/admin/usage?windowHours=24`    | `admin`                | per user + per model: calls, tokens, cost, p50/p95 |

Request pipeline: **401** auth → **403** scope → **429** rate limit → idempotency → cache → LLM →
usage ledger. Every error is `{"error", "error_description"}`.

## Demo script (≈5 minutes, in the console)

1. **Login** as `viewer`, press Chat *Send* → **403** "lacks the 'chat:write' scope". Log in as `admin`.
2. **Chat**: *Send ×3* at temp 0 → one `LLM · miss`, then `cache hit`s (stats: 67 %).
3. **Conversation**: tick *stream*, *Send*, watch tokens arrive; press *Stop* mid-way → the partial
   reply is kept (*Messages* shows it).
4. **Extract**: *Send* twice with the same key → `LLM · miss`, then `replay` (no second LLM call);
   *new key* + *Send* → `cache hit`. Change the text but keep the key → **422** mismatch.
5. **Burst**: *Fire* 25 → 1 LLM, hits, then `429`s. Click a row for `Retry-After` and `RateLimit-*`.
6. **Admin**: *GET /admin/usage* → calls, tokens, cost, p95 per user.

## Development

```bash
uv run ruff format . && uv run ruff check .   # lint
uv run pytest                                 # 250+ tests, offline, ~20 s
uv run pytest -m live                         # real Gemini contract tests (needs GEMINI_API_KEY)
```

- `TEST_REDIS_URL=rediss://…` runs the Redis store tests against a real (throw-away) Redis.
- `UI_ENABLED=false` serves the API only. The UI calls the API over HTTP and never imports services.

```
app/
  factory.py main.py config.py      app wiring, ASGI entry, settings
  api/                              thin routers (auth, chat, conversations, extract, admin)
  services/                         completion, conversations, extract, idempotency, usage report
  llm/                              provider protocol, mock, gemini
  store/                            rate limit / cache / idempotency: memory + redis
  db/ core/ schemas/                models + repositories, security + errors + deps, DTOs
  ui/                               NiceGUI console (model.py = pure logic, console.py = layout)
migrations/                         Alembic (works on SQLite and Postgres)
```
