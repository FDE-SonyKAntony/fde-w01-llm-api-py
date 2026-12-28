"""Seed the three demo users: `uv run python -m app.db.seed` (run `alembic upgrade head` first).

Idempotent: an existing user is left untouched (its password is never overwritten). Passwords
come from `SEED_PASSWORD_*` in `.env`; Settings refuses placeholders outside `APP_ENV=dev`.
"""

import asyncio

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings, get_settings
from app.core.security import hash_password
from app.db.models import User
from app.db.session import make_engine, make_session_factory

# ADR-0003 role -> scopes mapping.
SEED_USER_SCOPES: dict[str, str] = {
    "viewer": "chat:read",
    "alice": "chat:read chat:write",
    "admin": "chat:read chat:write admin",
}


def _passwords(settings: Settings) -> dict[str, str]:
    return {
        "viewer": settings.seed_password_viewer,
        "alice": settings.seed_password_alice,
        "admin": settings.seed_password_admin,
    }


async def seed_users(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> dict[str, str]:
    """Create missing users. Returns ``{username: "created" | "exists"}``."""
    passwords = _passwords(settings)
    result: dict[str, str] = {}
    async with session_factory() as session:
        for username, scopes in SEED_USER_SCOPES.items():
            existing = await session.scalar(select(User).where(User.username == username))
            if existing is not None:
                result[username] = "exists"
                continue
            session.add(
                User(
                    username=username,
                    password_hash=hash_password(passwords[username]),
                    scopes=scopes,
                )
            )
            result[username] = "created"
        await session.commit()
    return result


async def main() -> None:
    settings = get_settings()
    engine = make_engine(settings.database_url)
    try:
        result = await seed_users(make_session_factory(engine), settings)
    finally:
        await engine.dispose()
    for username, outcome in result.items():
        print(f"{username}: {outcome}")  # noqa: T201 - CLI output


if __name__ == "__main__":
    asyncio.run(main())
