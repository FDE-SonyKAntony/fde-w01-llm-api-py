"""Shared fixtures. Tests are offline: mock LLM provider + a temporary SQLite file."""

from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.config import Settings
from app.core import security
from app.db.seed import seed_users
from app.db.session import make_engine, make_session_factory
from app.factory import create_app
from tests.probe import router as probe_router

ROOT = Path(__file__).resolve().parent.parent

# TESTS ONLY: Argon2 at production strength costs ~0.3 s per login and the suite logs in hundreds
# of times. Weaker parameters keep every behaviour identical (the hash still encodes its params,
# so verification, "$argon2" format and timing-defence tests are unaffected) but ~20x faster.
# The real app keeps `PasswordHash.recommended()` in app/core/security.py.
security._hasher = PasswordHash((Argon2Hasher(time_cost=1, memory_cost=1024, parallelism=1),))

STRONG_SECRET = "s" * 48
TEST_PASSWORDS = {
    "seed_password_alice": "alice-test-password",
    "seed_password_viewer": "viewer-test-password",
    "seed_password_admin": "admin-test-password",
}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make sure the developer's shell / .env can never leak into a test."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


class FakeClock:
    """Injectable time source: rate-limit refill and cache TTL tests never sleep."""

    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def make_settings(tmp_path: Path) -> Callable[..., Settings]:
    def _make(**overrides: object) -> Settings:
        values: dict[str, object] = {
            "app_env": "dev",
            "ui_enabled": False,
            "database_url": f"sqlite+aiosqlite:///{(tmp_path / 'test.db').as_posix()}",
            "llm_provider": "mock",
            "mock_stream_delay_ms": 0,
            "jwt_secret": STRONG_SECRET,
            **TEST_PASSWORDS,
        }
        values.update(overrides)
        return Settings(_env_file=None, **values)  # type: ignore[arg-type]

    return _make


def alembic_config(database_url: str) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    return cfg


@pytest.fixture
def migrated_settings(make_settings: Callable[..., Settings]) -> Settings:
    """Settings pointing at a temp SQLite DB that already has the schema (`alembic upgrade head`).

    Sync fixture on purpose: Alembic's async env.py calls asyncio.run(), which cannot run inside
    an already-running event loop.
    """
    settings = make_settings()
    command.upgrade(alembic_config(settings.database_url), "head")
    return settings


@pytest.fixture
async def engine(migrated_settings: Settings) -> AsyncIterator[AsyncEngine]:
    engine = make_engine(migrated_settings.database_url)
    yield engine
    await engine.dispose()


@pytest.fixture
def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return make_session_factory(engine)


@pytest.fixture
async def client(make_settings: Callable[..., Settings]) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(make_settings())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client
    await app.state.engine.dispose()


@pytest.fixture
async def seeded_app(migrated_settings: Settings, clock: FakeClock) -> AsyncIterator[FastAPI]:
    """Full app on a migrated temp DB with alice / viewer / admin seeded + the /_probe routes."""
    app = create_app(migrated_settings, clock=clock)
    await seed_users(app.state.session_factory, migrated_settings)
    app.include_router(probe_router)
    yield app
    await app.state.engine.dispose()


@pytest.fixture
async def api(seeded_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=seeded_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


@pytest.fixture
def tables_in() -> Iterator[Callable[[str], set[str]]]:
    """Helper: names of the tables present in a SQLite DB file (sync, for assertions)."""
    import sqlalchemy as sa

    def _tables(database_url: str) -> set[str]:
        sync_url = database_url.replace("+aiosqlite", "")
        engine = sa.create_engine(sync_url)
        try:
            return set(sa.inspect(engine).get_table_names())
        finally:
            engine.dispose()

    yield _tables
