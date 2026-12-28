"""Application factory: `uv run uvicorn app.main:app --reload --port 8000`.

`create_app(settings)` takes settings explicitly so tests can build an isolated app with a
temporary database and the mock provider. Heavy objects (provider, engine) are created once here
and shared through `app.state`; nothing connects to the database until the first query.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import auth, health
from app.config import Settings, get_settings
from app.core.errors import install_error_handlers
from app.core.request_id import RequestIdMiddleware, configure_logging
from app.db.session import make_engine, make_session_factory
from app.llm.factory import create_provider


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    engine = make_engine(settings.database_url)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await engine.dispose()

    app = FastAPI(title="fde-w01-api", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.provider = create_provider(settings)
    app.state.engine = engine
    app.state.session_factory = make_session_factory(engine)

    app.add_middleware(RequestIdMiddleware)
    install_error_handlers(app)

    app.include_router(health.router)
    app.include_router(auth.router)
    return app


app = create_app()
