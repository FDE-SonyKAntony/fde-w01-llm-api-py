from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.core.security import verify_password
from app.db.models import User
from app.db.seed import SEED_USER_SCOPES, seed_users


async def _users(session_factory: async_sessionmaker[AsyncSession]) -> dict[str, User]:
    async with session_factory() as session:
        rows = (await session.scalars(select(User))).all()
    return {u.username: u for u in rows}


async def test_seeds_the_three_users_with_the_adr_0003_scopes(
    session_factory: async_sessionmaker[AsyncSession], migrated_settings: Settings
) -> None:
    result = await seed_users(session_factory, migrated_settings)
    assert result == {"viewer": "created", "alice": "created", "admin": "created"}

    users = await _users(session_factory)
    assert users["viewer"].scopes == "chat:read"
    assert users["alice"].scopes == "chat:read chat:write"
    assert users["admin"].scopes == "chat:read chat:write admin"
    assert {name: u.scopes for name, u in users.items()} == SEED_USER_SCOPES


async def test_passwords_are_argon2_hashed_never_plaintext(
    session_factory: async_sessionmaker[AsyncSession], migrated_settings: Settings
) -> None:
    await seed_users(session_factory, migrated_settings)
    alice = (await _users(session_factory))["alice"]

    assert alice.password_hash.startswith("$argon2")
    assert migrated_settings.seed_password_alice not in alice.password_hash
    assert verify_password(migrated_settings.seed_password_alice, alice.password_hash)
    assert not verify_password("wrong-password", alice.password_hash)


async def test_seed_is_idempotent_and_never_overwrites_a_password(
    session_factory: async_sessionmaker[AsyncSession], migrated_settings: Settings
) -> None:
    await seed_users(session_factory, migrated_settings)
    original = (await _users(session_factory))["alice"]

    changed = migrated_settings.model_copy(update={"seed_password_alice": "a-different-password"})
    result = await seed_users(session_factory, changed)

    assert result == {"viewer": "exists", "alice": "exists", "admin": "exists"}
    async with session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(User)) == 3
    after = (await _users(session_factory))["alice"]
    assert after.id == original.id
    assert after.password_hash == original.password_hash
