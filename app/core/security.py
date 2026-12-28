"""Password hashing (Argon2 via pwdlib) and JWT helpers (ADR-0003).

Argon2 is deliberately slow and CPU-bound. Request paths must run it in a worker thread so the
event loop is never blocked (CLAUDE.md rule 10) — see `app/api/auth.py`.

JWT: HS256, signed with `JWT_SECRET`. Claims: `sub` (user id), `scope` (space-separated),
`iat`, `exp`, `jti`. Verification pins the algorithm list — never trust the token's own `alg`
header (that is how the classic `alg: none` and key-confusion attacks work) — and requires
every claim to be present.
"""

import uuid
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Any

import jwt
from pwdlib import PasswordHash

from app.config import Settings

ALGORITHM = "HS256"
REQUIRED_CLAIMS = ["exp", "iat", "sub", "scope", "jti"]

_hasher = PasswordHash.recommended()  # Argon2id


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    return _hasher.verify(password, password_hash)


@cache
def dummy_hash() -> str:
    """A throwaway hash verified when the username is unknown.

    Without it, "no such user" returns measurably faster than "wrong password" (no Argon2 run),
    which lets an attacker enumerate valid usernames by timing.
    """
    return hash_password("not-a-real-password")


def create_access_token(settings: Settings, *, user_id: str, scopes: str) -> tuple[str, int]:
    """Returns ``(token, expires_in_seconds)``."""
    expires_in = settings.jwt_expires_minutes * 60
    now = datetime.now(UTC)
    claims: dict[str, Any] = {
        "sub": user_id,
        "scope": scopes,
        "iat": now,
        "exp": now + timedelta(seconds=expires_in),
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(claims, settings.jwt_secret, algorithm=ALGORITHM), expires_in


def decode_access_token(settings: Settings, token: str) -> dict[str, Any]:
    """Raises `jwt.ExpiredSignatureError` / `jwt.PyJWTError` when the token is not acceptable."""
    return jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=[ALGORITHM],
        options={"require": REQUIRED_CLAIMS},
    )
