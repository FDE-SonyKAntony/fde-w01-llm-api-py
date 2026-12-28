"""Async engine + session factory (ADR-0006: same code on SQLite and Postgres)."""

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


def normalize_database_url(url: str) -> str:
    """Accept the URL exactly as Neon shows it and make it work with SQLAlchemy + asyncpg.

    Neon gives `postgresql://user:pass@host/db?sslmode=require&channel_binding=require`.
    SQLAlchemy needs the async driver in the scheme (`postgresql+asyncpg://`), and asyncpg does
    not understand libpq's `sslmode`/`channel_binding` — it takes `ssl=require` instead.
    SQLite URLs and URLs that are already normalised pass through unchanged.
    """
    if not url.startswith(("postgres://", "postgresql://")):
        return url
    parts = urlsplit(url)
    query = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if key == "channel_binding":
            continue
        query.append(("ssl", value) if key == "sslmode" else (key, value))
    return urlunsplit(
        ("postgresql+asyncpg", parts.netloc, parts.path, urlencode(query), parts.fragment)
    )


def make_engine(database_url: str) -> AsyncEngine:
    engine = create_async_engine(normalize_database_url(database_url))

    if engine.dialect.name == "sqlite":
        # SQLite ignores foreign keys unless told otherwise, per connection.
        @event.listens_for(engine.sync_engine, "connect")
        def _enable_foreign_keys(dbapi_connection, _record) -> None:  # noqa: ANN001
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    return engine


def make_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    # expire_on_commit=False: objects stay readable after commit without a lazy reload,
    # which would be a blocking-style surprise in async code.
    return async_sessionmaker(engine, expire_on_commit=False)
