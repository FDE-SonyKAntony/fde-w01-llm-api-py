"""Application factory. `create_app(settings)` takes settings explicitly so tests can build an
isolated app with a temporary database and the mock provider.

Heavy objects (provider, engine, stores) are created once here and shared through `app.state`;
nothing connects to the database until the first query. `app/main.py` only calls this once, so
importing the factory (as tests do) never mounts the console or reads `.env` by itself.
"""

import logging
import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import admin, auth, chat, conversations, extract, health
from app.config import Settings, get_settings
from app.core.errors import install_error_handlers
from app.core.request_id import RequestIdMiddleware, configure_logging
from app.db.repositories import ConversationRepository
from app.db.session import make_engine, make_session_factory
from app.llm.factory import create_provider
from app.services.chat import ChatService
from app.services.completion import CompletionService
from app.services.conversations import ConversationService
from app.services.extract import ExtractService
from app.services.usage import UsageService
from app.services.usage_report import UsageReportService
from app.store.factory import create_stores
from app.store.memory import Clock

logger = logging.getLogger(__name__)


def _warn_if_memory_store_with_many_workers(settings: Settings) -> None:
    """ADR-0005 hard rule: STORE_BACKEND=memory is per process, so run ONE worker."""
    try:
        workers = int(os.environ.get("WEB_CONCURRENCY", "1") or 1)
    except ValueError:
        return
    if settings.store_backend == "memory" and workers > 1:
        logger.warning(
            "STORE_BACKEND=memory with WEB_CONCURRENCY=%d: every worker has its own rate-limit "
            "buckets and cache. Use STORE_BACKEND=redis or run a single worker.",
            workers,
        )


def create_app(settings: Settings | None = None, *, clock: Clock = time.monotonic) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    _warn_if_memory_store_with_many_workers(settings)

    engine = make_engine(settings.database_url)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await engine.dispose()
        redis_client = getattr(app.state, "redis", None)
        if redis_client is not None:
            await redis_client.aclose()

    app = FastAPI(title="fde-w01-api", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    provider = create_provider(settings)
    session_factory = make_session_factory(engine)
    stores = create_stores(settings, clock)
    usage = UsageService(session_factory)
    completions = CompletionService(settings, provider, stores.cache, usage)

    app.state.provider = provider
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.rate_limiter = stores.rate_limiter
    app.state.redis = stores.client
    app.state.idempotency = stores.idempotency
    app.state.usage_report_service = UsageReportService(session_factory)
    app.state.extract_service = ExtractService(settings, provider, stores.cache, usage)
    app.state.chat_service = ChatService(completions)
    app.state.conversation_service = ConversationService(
        settings, provider, ConversationRepository(session_factory), completions, usage
    )

    app.add_middleware(RequestIdMiddleware)
    install_error_handlers(app)

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(chat.router)
    app.include_router(conversations.router)
    app.include_router(extract.router)
    app.include_router(admin.router)

    if settings.ui_enabled:
        # Mounted LAST: NiceGUI owns `/`, so every API route must already be registered.
        from app.ui.console import mount_console  # lazy: tests and API-only runs skip NiceGUI

        mount_console(app, settings)
    return app
