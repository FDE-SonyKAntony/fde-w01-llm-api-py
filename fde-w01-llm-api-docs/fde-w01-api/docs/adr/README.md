# Architecture Decision Records (ADRs)

An ADR records **one** significant decision: the context, the options compared, the choice, and why.

**Rules**
- One decision per file, numbered `NNNN-short-title.md`.
- ADRs are **never rewritten** after they are accepted. If a decision changes, write a new ADR that says `Supersedes ADR-NNNN` and set the old one's status to `Superseded by ADR-MMMM`.
- Status values: `Proposed` → `Accepted` → (`Deprecated` | `Superseded`).
- Start new ones from [`0000-template.md`](0000-template.md).

| # | Title | Status |
|---|---|---|
| [0001](0001-fastapi-as-api-framework.md) | FastAPI as the API framework | Accepted |
| [0002](0002-nicegui-for-ui.md) | NiceGUI for a pure-Python test console | Accepted |
| [0003](0003-jwt-with-scopes.md) | JWT bearer tokens with OAuth2-style scopes | Accepted |
| [0004](0004-token-bucket-rate-limiting.md) | Token bucket rate limiting, applied before cache | Accepted |
| [0005](0005-state-store-memory-vs-redis.md) | Pluggable state store: in-memory default, Redis optional | Accepted |
| [0006](0006-database-sqlite-postgres.md) | SQLAlchemy async with SQLite default, Postgres optional | Accepted |
| [0007](0007-sse-for-streaming.md) | Server-Sent Events for streaming | Accepted |
| [0008](0008-structured-extraction-methods.md) | Three extraction methods with validation and one repair | Accepted |
| [0009](0009-cache-key-design.md) | Exact-match response cache, temperature 0 only | Accepted |
| [0010](0010-idempotency-keys.md) | Idempotency keys with request fingerprinting | Accepted |
| [0011](0011-llm-provider-abstraction.md) | LLM provider interface with Gemini and mock | Accepted |
| [0012](0012-ulid-identifiers.md) | ULIDs for identifiers | Accepted |
