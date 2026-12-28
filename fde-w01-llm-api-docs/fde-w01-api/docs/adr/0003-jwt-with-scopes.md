# ADR-0003: JWT bearer tokens with OAuth2-style scopes

- **Status:** Accepted
- **Date:** 2026-12-21

## Context
Three roles exist (viewer, standard user, admin) with different permissions. Every LLM request must be authenticated and authorized cheaply, **before** any LLM call.

## Options considered

### Token format

| Option | Pros | Cons |
|---|---|---|
| **JWT (signed, self-contained)** | Verified with a secret, no DB/store lookup per request; carries `sub` and `scope`; standard libraries; easy to inspect while learning | Cannot be revoked before expiry without a denylist; scope changes apply only after re-login |
| Opaque token + store lookup | Instant revocation; tiny token | Store lookup on every request; one more moving part |
| Session cookie | Simple for browser apps | Not suited to API clients; CSRF concerns |
| API keys | Simple for machine clients | No expiry by default; no user login flow |

### Authorization model

| Option | Pros | Cons |
|---|---|---|
| **Scopes** (`chat:read`, `chat:write`, `admin`) | Fine-grained, standard OAuth2 vocabulary, checked per route | Slightly more to define than roles |
| Roles only (`viewer`/`user`/`admin`) | Simple | Every route must know every role; adding a role means touching many routes |

## Decision
**We will issue short-lived HS256 JWTs (default 60 min) carrying space-separated OAuth2 scopes, and check scopes per route with a `require_scope()` dependency.** Errors follow RFC 6750: 401 `invalid_token`, 403 `insufficient_scope`.

Role → scopes mapping (seeded):

| User | Scopes |
|---|---|
| viewer | `chat:read` |
| alice | `chat:read chat:write` |
| admin | `chat:read chat:write admin` |

## Reasons
1. No lookup per request keeps auth overhead negligible.
2. Scopes decouple routes from roles: a route says "needs `chat:write`", not "allowed for alice and admin".
3. The 401 vs 403 distinction teaches (and demonstrates) authentication vs authorization.
4. Short expiry limits the revocation weakness.

## Consequences
- **Positive:** fast, standard, easy to test.
- **Negative:** no instant logout/revocation in v1; `JWT_SECRET` must be kept secret and rotated by re-issuing tokens.
- Passwords are hashed with Argon2 (`pwdlib`), never stored in plain text.

## Revisit when
Real users, SSO, or instant revocation are required — move to an identity provider (OIDC) or add a `jti` denylist in the state store.
