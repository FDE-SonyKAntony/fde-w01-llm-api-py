"""The whole HTTP pipeline on STORE_BACKEND=redis (fakeredis + real Lua), not just the stores."""

from collections.abc import AsyncIterator

import fakeredis
import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis

from app.config import Settings
from app.db.seed import seed_users
from app.factory import create_app
from app.llm.mock import MockProvider
from app.samples import SAMPLE_INVOICE_TEXT
from tests.helpers import bearer, login, post_chat, post_extract


@pytest.fixture
async def redis_app(
    migrated_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[FastAPI]:
    fake = fakeredis.FakeAsyncRedis()
    monkeypatch.setattr(Redis, "from_url", classmethod(lambda cls, *a, **k: fake))
    settings = migrated_settings.model_copy(
        update={"store_backend": "redis", "redis_url": "redis://fake:6379/0"}
    )
    app = create_app(settings)
    await seed_users(app.state.session_factory, settings)
    yield app
    await app.state.engine.dispose()
    await fake.aclose()


@pytest.fixture
async def rapi(redis_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=redis_app), base_url="http://test"
    ) as http:
        yield http


async def test_the_app_wires_the_redis_client(redis_app: FastAPI) -> None:
    assert redis_app.state.redis is not None


async def test_cache_headers_and_rate_limit_come_from_redis(rapi: httpx.AsyncClient) -> None:
    token = await login(rapi, "alice")
    first = await post_chat(rapi, token, temperature=0)
    again = await post_chat(rapi, token, temperature=0)
    assert [first.headers["x-cache"], again.headers["x-cache"]] == ["MISS", "HIT"]
    assert (first.headers["ratelimit-remaining"], again.headers["ratelimit-remaining"]) == (
        "19",
        "18",
    )


async def test_the_bucket_runs_out_in_redis_too(rapi: httpx.AsyncClient) -> None:
    token = await login(rapi, "alice")
    statuses = [(await post_chat(rapi, token, temperature=0)).status_code for _ in range(21)]
    assert statuses == [200] * 20 + [429]


async def test_idempotent_replay_comes_from_redis(
    rapi: httpx.AsyncClient, redis_app: FastAPI
) -> None:
    token = await login(rapi, "alice")
    first = await post_extract(rapi, token, SAMPLE_INVOICE_TEXT, idempotency_key="K1")
    retry = await post_extract(rapi, token, SAMPLE_INVOICE_TEXT, idempotency_key="K1")
    assert retry.headers["idempotent-replayed"] == "true"
    assert retry.json() == first.json()
    assert isinstance(redis_app.state.provider, MockProvider)
    assert redis_app.state.provider.extract_calls == 1
    other = await rapi.post(
        "/extract",
        json={"text": SAMPLE_INVOICE_TEXT + "!", "method": "json_schema"},
        headers={**bearer(token), "Idempotency-Key": "K1"},
    )
    assert other.status_code == 422
