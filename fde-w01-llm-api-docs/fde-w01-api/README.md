# fde-w01-api

An **LLM API gateway** in Python — authentication, scopes, token-bucket rate limiting, response caching, idempotent retries, conversations with streaming, structured extraction, and usage/cost reporting — with a **pure-Python test console** (NiceGUI).

> Status: design complete, implementation in progress. Start with the docs.

## Documentation

| Doc | What it covers |
|---|---|
| [PRD](docs/prd.md) | What we build and why: personas, features, acceptance criteria |
| [Architecture](docs/architecture.md) | How it's built: components, request pipeline, API contract, data model |
| [ADRs](docs/adr/README.md) | Every major trade-off: options compared, choice, reasons |
| `/docs` (running app) | Auto-generated OpenAPI reference |

## Tech stack

Python 3.12 · FastAPI · Pydantic v2 · SQLAlchemy 2.0 async + Alembic · SQLite / Postgres · in-memory / Redis · PyJWT · pwdlib (Argon2) · sse-starlette · google-genai · NiceGUI · httpx · pytest · uv · ruff

## Quick start

Prerequisites: Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone <your-repo-url> fde-w01-api
cd fde-w01-api
cp .env.example .env          # edit secrets; leave LLM_PROVIDER=mock to run offline
uv sync
uv run alembic upgrade head   # create the database
uv run python -m app.db.seed  # create alice / viewer / admin
uv run uvicorn app.main:app --reload --port 8000
```

Open:
- **Console:** http://127.0.0.1:8000/
- **API docs:** http://127.0.0.1:8000/docs

### Use real Gemini
In `.env`: `LLM_PROVIDER=gemini` and `GEMINI_API_KEY=...`, then restart.

### Use Postgres + Redis (production-like)
```bash
docker compose up -d
```
In `.env`:
```
DATABASE_URL=postgresql+asyncpg://app:app@localhost:5432/app
STORE_BACKEND=redis
REDIS_URL=redis://localhost:6379/0
```
> With `STORE_BACKEND=memory`, run **one** worker only. Multiple workers need Redis.

## Seeded users

| User | Scopes | Can do |
|---|---|---|
| `viewer` | `chat:read` | Read conversations; **no LLM calls** (403) |
| `alice` | `chat:read chat:write` | All LLM features |
| `admin` | `chat:read chat:write admin` | All, plus `GET /admin/usage` |

Passwords come from `SEED_PASSWORD_*` in `.env`.

## Demo script (console)

1. **Login** as `viewer` → Chat **Send** → `403 insufficient_scope`, no LLM call.
2. **Login** as `alice` → Chat at temp `0`, **Send** twice → `MISS` then `HIT` (much faster).
3. Change one character → `MISS`. Set temp `0.7` → `BYPASS` every time.
4. **Conversation** → Create → stream "My name is Priya. What is a token bucket?" → then "What's my name?" → remembers. Try **Stop** mid-stream.
5. **Extract** → pick each method → `valid: true`. Click **new key**, send twice → second shows `Idempotent-Replayed: true`.
6. **Rate Limit Burst** → Fire 25 → ~1 LLM call, ~19 cache hits, ~5 × `429`.
7. **Login** as `admin` → **GET /admin/usage** → calls, tokens, cost, p50/p95 per user and model.

## Development

```bash
uv run pytest                 # all tests, offline (mock provider)
uv run pytest -m live         # Gemini contract tests (needs GEMINI_API_KEY)
uv run ruff check . && uv run ruff format .
uv run alembic revision --autogenerate -m "message"
```

## Project layout

```
app/          api/ core/ services/ llm/ store/ db/ schemas/ ui/
migrations/   Alembic
tests/        pytest
docs/         prd.md, architecture.md, adr/
```
See [Architecture §10](docs/architecture.md#10-project-layout) for details.
