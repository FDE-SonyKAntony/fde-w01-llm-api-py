"""F2 + F5 — POST /chat, caching, rate limiting, usage ledger (AC1-AC6; ADR-0004, ADR-0009)."""

import httpx
from fastapi import FastAPI
from sqlalchemy import select

from app.db.models import UsageEvent
from app.llm.mock import MockProvider
from tests.conftest import FakeClock
from tests.helpers import bearer, login, post_chat


def provider_of(app: FastAPI) -> MockProvider:
    provider = app.state.provider
    assert isinstance(provider, MockProvider)
    return provider


async def ledger(app: FastAPI) -> list[UsageEvent]:
    async with app.state.session_factory() as session:
        return list((await session.scalars(select(UsageEvent).order_by(UsageEvent.id))).all())


# ------------------------------------------------------------------ happy path & contract


async def test_chat_returns_the_documented_envelope(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    response = await post_chat(api, token, "What is a token bucket? One sentence.")
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "id", "text", "provider", "model", "temperature",
        "cached", "usage", "costUsd", "latencyMs",
    }  # fmt: skip
    assert body["id"].startswith("chat_")
    assert body["text"] == "Mock reply: What is a token bucket? One sentence."
    assert (body["provider"], body["model"], body["temperature"]) == ("mock", "mock-1", 0)
    assert body["cached"] is False
    assert set(body["usage"]) == {"inputTokens", "outputTokens"}
    assert body["usage"]["inputTokens"] > 0
    assert body["costUsd"] == 0  # the mock is free
    assert body["latencyMs"] >= 0


async def test_each_response_gets_a_fresh_id(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    first, second = await post_chat(api, token), await post_chat(api, token)
    assert first.json()["id"] != second.json()["id"]


async def test_invalid_bodies_are_422_and_never_reach_the_llm(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    for body in [{}, {"prompt": ""}, {"prompt": "x" * 20_001}, {"prompt": "x", "temperature": 3}]:
        response = await api.post("/chat", json=body, headers=bearer(token))
        assert response.status_code == 422, body
        assert response.json()["error"] == "validation_error"
    assert provider_of(seeded_app).generate_calls == 0


# ------------------------------------------------------------------ AC1, AC2: rejected = free


async def test_ac1_no_token_is_401_and_no_llm_call(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    response = await api.post("/chat", json={"prompt": "hi"})
    assert response.status_code == 401
    assert response.json() == {
        "error": "invalid_token",
        "error_description": "Missing bearer token",
    }
    assert provider_of(seeded_app).generate_calls == 0


async def test_ac2_viewer_is_403_and_no_llm_call(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "viewer")
    response = await post_chat(api, token)
    assert response.status_code == 403
    assert response.json() == {
        "error": "insufficient_scope",
        "error_description": "Requires scope: chat:write",
    }
    assert provider_of(seeded_app).generate_calls == 0
    assert await ledger(seeded_app) == []


# ------------------------------------------------------------------ AC3 - AC5: the cache


async def test_ac3_same_prompt_at_temp_0_is_a_miss_then_a_hit(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    first = await post_chat(api, token)
    second = await post_chat(api, token)

    assert first.headers["x-cache"] == "MISS"
    assert second.headers["x-cache"] == "HIT"
    assert provider_of(seeded_app).generate_calls == 1  # the hit made no LLM call
    assert second.json()["cached"] is True
    assert second.json()["text"] == first.json()["text"]
    assert second.json()["costUsd"] == 0


async def test_ac4_temperature_above_zero_is_never_cached(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    first = await post_chat(api, token, temperature=0.7)
    second = await post_chat(api, token, temperature=0.7)

    assert first.headers["x-cache"] == second.headers["x-cache"] == "BYPASS"
    assert provider_of(seeded_app).generate_calls == 2
    assert first.json()["cached"] is second.json()["cached"] is False


async def test_ac5_one_changed_character_is_a_cache_miss(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    await post_chat(api, token, "What is a token bucket?")
    changed = await post_chat(api, token, "What is a token bucket!")
    assert changed.headers["x-cache"] == "MISS"
    assert provider_of(seeded_app).generate_calls == 2


async def test_cache_entries_expire_after_the_ttl(
    api: httpx.AsyncClient, seeded_app: FastAPI, clock: FakeClock
) -> None:
    token = await login(api, "alice")
    await post_chat(api, token)
    clock.advance(seeded_app.state.settings.cache_ttl_seconds + 1)
    assert (await post_chat(api, token)).headers["x-cache"] == "MISS"


async def test_the_cache_is_shared_across_users(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    """ADR-0009: identical deterministic inputs share an answer, whoever asks."""
    alice, admin = await login(api, "alice"), await login(api, "admin")
    await post_chat(api, alice)
    assert (await post_chat(api, admin)).headers["x-cache"] == "HIT"
    assert provider_of(seeded_app).generate_calls == 1


# ------------------------------------------------------------------ AC6, F5: rate limiting


async def test_ac6_burst_of_25_identical_requests(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    """20 succeed (1 LLM call + 19 cache hits), the other 5 are 429 — hits still cost a token."""
    token = await login(api, "alice")
    responses = [await post_chat(api, token) for _ in range(25)]
    statuses = [r.status_code for r in responses]

    assert statuses == [200] * 20 + [429] * 5
    assert [r.headers["x-cache"] for r in responses[:20]] == ["MISS"] + ["HIT"] * 19
    assert provider_of(seeded_app).generate_calls == 1  # the 429s never reached the LLM
    for rejected in responses[20:]:
        assert rejected.json()["error"] == "rate_limited"
        assert rejected.headers["retry-after"] == "3"  # 20/min = one token per 3 s


async def test_ratelimit_headers_count_down(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    first, second = await post_chat(api, token), await post_chat(api, token)
    assert first.headers["ratelimit-limit"] == "20"
    assert first.headers["ratelimit-remaining"] == "19"
    assert second.headers["ratelimit-remaining"] == "18"


async def test_a_rejected_request_reports_zero_remaining(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    for _ in range(20):
        await post_chat(api, token)
    rejected = await post_chat(api, token)
    assert rejected.status_code == 429
    assert rejected.headers["ratelimit-limit"] == "20"
    assert rejected.headers["ratelimit-remaining"] == "0"


async def test_the_bucket_refills_over_time(api: httpx.AsyncClient, clock: FakeClock) -> None:
    token = await login(api, "alice")
    for _ in range(20):
        await post_chat(api, token)
    assert (await post_chat(api, token)).status_code == 429
    clock.advance(3)
    assert (await post_chat(api, token)).status_code == 200
    assert (await post_chat(api, token)).status_code == 429


async def test_buckets_are_per_user(api: httpx.AsyncClient) -> None:
    alice, admin = await login(api, "alice"), await login(api, "admin")
    for _ in range(20):
        await post_chat(api, alice)
    assert (await post_chat(api, alice)).status_code == 429
    assert (await post_chat(api, admin)).status_code == 200


async def test_rejected_auth_requests_do_not_consume_tokens(api: httpx.AsyncClient) -> None:
    alice = await login(api, "alice")
    viewer = await login(api, "viewer")
    for _ in range(30):
        await api.post("/chat", json={"prompt": "x"})  # 401
        await post_chat(api, viewer)  # 403
    assert (await post_chat(api, alice)).headers["ratelimit-remaining"] == "19"


async def test_login_is_not_rate_limited(api: httpx.AsyncClient) -> None:
    for _ in range(25):
        assert await login(api, "alice")


# ------------------------------------------------------------------ upstream failure


async def test_provider_failure_is_a_502_that_leaks_nothing(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    provider_of(seeded_app).fail_next()
    token = await login(api, "alice")
    response = await post_chat(api, token)

    assert response.status_code == 502
    assert response.json() == {
        "error": "upstream_error",
        "error_description": "The LLM provider failed",
    }
    assert "scripted" not in response.text  # the upstream message stays in the server log


async def test_a_failed_call_is_not_cached(api: httpx.AsyncClient, seeded_app: FastAPI) -> None:
    provider_of(seeded_app).fail_next()
    token = await login(api, "alice")
    assert (await post_chat(api, token)).status_code == 502
    retry = await post_chat(api, token)
    assert retry.status_code == 200
    assert retry.headers["x-cache"] == "MISS"


# ------------------------------------------------------------------ usage ledger


async def test_ledger_records_a_miss_then_a_hit(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    miss = await post_chat(api, token)
    hit = await post_chat(api, token)

    miss_row, hit_row = await ledger(seeded_app)
    assert (miss_row.llm_called, miss_row.cache_hit) == (True, False)
    assert (hit_row.llm_called, hit_row.cache_hit) == (False, True)
    assert miss_row.route == hit_row.route == "chat"
    assert (miss_row.provider, miss_row.model) == ("mock", "mock-1")
    assert miss_row.input_tokens == miss.json()["usage"]["inputTokens"]
    assert miss_row.output_tokens == miss.json()["usage"]["outputTokens"]
    assert miss_row.status_code == hit_row.status_code == 200
    assert (hit_row.input_tokens, hit_row.output_tokens) == (0, 0)  # a hit costs nothing
    assert miss_row.request_id == miss.headers["x-request-id"]
    assert hit_row.request_id == hit.headers["x-request-id"]


async def test_ledger_attributes_calls_to_the_right_user(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    alice_token = await login(api, "alice")
    await post_chat(api, alice_token)
    me = (await api.get("/_probe/whoami", headers=bearer(alice_token))).json()
    (row,) = await ledger(seeded_app)
    assert row.user_id == me["id"]


async def test_ledger_records_a_failed_call_as_a_502(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    provider_of(seeded_app).fail_next()
    token = await login(api, "alice")
    await post_chat(api, token)
    (row,) = await ledger(seeded_app)
    assert (row.llm_called, row.status_code) == (True, 502)
    assert (row.input_tokens, row.output_tokens) == (0, 0)


async def test_temperature_above_zero_is_ledgered_as_a_real_llm_call(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    await post_chat(api, token, temperature=0.7)
    await post_chat(api, token, temperature=0.7)
    rows = await ledger(seeded_app)
    assert [(r.llm_called, r.cache_hit) for r in rows] == [(True, False), (True, False)]
