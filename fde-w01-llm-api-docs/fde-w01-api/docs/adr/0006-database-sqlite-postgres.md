# ADR-0006: SQLAlchemy async with SQLite default, Postgres optional

- **Status:** Accepted
- **Date:** 2026-12-21

## Context
We persist users, conversations, messages, and a usage ledger. The admin report aggregates the ledger over a time window. Setup must be trivial locally, with a realistic production option.

## Options considered

### Database

| Option | Pros | Cons |
|---|---|---|
| **SQLite** | A single file, no server, ships with Python | One writer at a time; not for multi-server deployments |
| **PostgreSQL** | Production standard; concurrency; percentile functions; JSONB | Needs a server (Docker locally, managed in cloud) |
| MongoDB | Flexible documents | Relational data (users → conversations → messages) fits SQL better; another query language |

### Data access

| Option | Pros | Cons |
|---|---|---|
| **SQLAlchemy 2.0 (async) + Alembic** | Same code on SQLite and Postgres; mature; migrations | More verbose than lighter ORMs |
| SQLModel | Pydantic + SQLAlchemy in one class | Thin layer, lags SQLAlchemy features; mixes API and DB models |
| Raw SQL (asyncpg / aiosqlite) | Full control | Two SQL dialects to maintain; no migrations |
| Tortoise ORM | Async, Django-like | Smaller ecosystem |

## Decision
**We will use SQLAlchemy 2.0 async with Alembic migrations. `DATABASE_URL` defaults to SQLite (`aiosqlite`); Postgres (`asyncpg`) is available via Docker Compose.**

## Reasons
1. Zero-setup start, production-shaped option, **one codebase** for both.
2. Alembic gives versioned schema changes from day one — a good habit to show.
3. Keeping DB models separate from Pydantic API schemas avoids leaking columns (e.g. `password_hash`) into responses.

## Consequences
- **Positive:** portable; realistic.
- **Negative:** must avoid dialect-specific SQL. **p50/p95 latency is computed in Python** over the window's rows (fine at this scale) rather than with Postgres `percentile_cont`, so both databases behave the same.

## Revisit when
Usage rows reach millions — move percentile computation into Postgres or a metrics system (Prometheus / OpenTelemetry).
