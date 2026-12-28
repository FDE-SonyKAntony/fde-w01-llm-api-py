# ADR-0012: ULIDs for identifiers

- **Status:** Accepted
- **Date:** 2026-12-21

## Context
Conversations, messages, chats, and usage events need IDs that are unique without coordination, safe to expose in URLs, and convenient to sort and paginate by time.

## Options considered

| Option | Pros | Cons |
|---|---|---|
| Auto-increment integer | Small, simple | Guessable (enumeration); depends on the DB; leaks volume |
| UUIDv4 | Random, standard | Not sortable — poor index locality; pagination needs a separate timestamp |
| **ULID** | 128-bit, **time-sortable**, URL-safe, 26 chars (Crockford base32) | Less universal than UUID |
| UUIDv7 | Time-sortable, standard UUID format | Library support still uneven in Python 3.12 |

## Decision
**We will use ULIDs (`python-ulid`) for all primary keys, stored as 26-character strings. API IDs may be prefixed by type (e.g. `chat_01MABK...`). The UI shows the last 6 characters as a short display ID.**

## Reasons
1. Sorting by ID equals sorting by creation time, which makes cursor pagination (`GET /conversations?cursor=`) simple.
2. Not guessable in a way that enables enumeration, and ownership is checked anyway.
3. Readable in logs and the console.

## Consequences
- **Positive:** simple pagination; good index locality.
- **Negative:** creation time is visible in the ID (acceptable here). Short display IDs are **not unique** and must never be used for lookups.

## Revisit when
Interoperability with systems that require UUIDs — switch to UUIDv7, which has the same properties.
