"""Idempotency keys (AC9, AC10; ADR-0010) — a retry of the SAME request is safe."""

import httpx
from fastapi import FastAPI
from sqlalchemy import select

from app.db.models import Message, UsageEvent
from app.llm.mock import MockProvider
from app.samples import SAMPLE_INVOICE_TEXT
from app.services.idempotency import request_fingerprint
from app.store.memory import MemoryIdempotencyStore
from tests.conftest import FakeClock
from tests.helpers import bearer, create_conversation, login, post_chat, post_extract, send_message


def provider_of(app: FastAPI) -> MockProvider:
    assert isinstance(app.state.provider, MockProvider)
    return app.state.provider


# ------------------------------------------------------------------ the store on its own


async def test_store_walks_through_the_adr_0010_states(clock: FakeClock) -> None:
    store = MemoryIdempotencyStore(clock)
    assert (await store.begin("k", "h1")).kind == "new"
    assert (await store.begin("k", "h1")).kind == "in_progress"  # still processing
    assert (await store.begin("k", "OTHER")).kind == "mismatch"

    await store.complete("k", {"status_code": 200, "headers": {}, "body": {"a": 1}}, 60)
    replay = await store.begin("k", "h1")
    assert replay.kind == "replay"
    assert replay.record is not None and replay.record["body"] == {"a": 1}
    assert (await store.begin("k", "OTHER")).kind == "mismatch"


async def test_store_abort_frees_the_key(clock: FakeClock) -> None:
    store = MemoryIdempotencyStore(clock)
    await store.begin("k", "h")
    await store.abort("k")
    assert (await store.begin("k", "h")).kind == "new"


async def test_store_records_expire(clock: FakeClock) -> None:
    store = MemoryIdempotencyStore(clock)
    await store.begin("k", "h")
    await store.complete("k", {"status_code": 200, "headers": {}, "body": {}}, 60)
    clock.advance(61)
    assert (await store.begin("k", "h")).kind == "new"


async def test_an_abandoned_in_flight_key_does_not_block_forever(clock: FakeClock) -> None:
    store = MemoryIdempotencyStore(clock)
    await store.begin("k", "h")  # the process "crashed" here: never completed or aborted
    clock.advance(121)
    assert (await store.begin("k", "h")).kind == "new"


def test_fingerprint_ignores_key_order_but_not_values() -> None:
    assert request_fingerprint({"a": 1, "b": 2}) == request_fingerprint({"b": 2, "a": 1})
    assert request_fingerprint({"a": 1}) != request_fingerprint({"a": 2})


# ------------------------------------------------------------------ over HTTP


async def test_ac9_a_retried_extract_replays_without_a_second_llm_call(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    first = await post_extract(api, token, SAMPLE_INVOICE_TEXT, idempotency_key="K1")
    retry = await post_extract(api, token, SAMPLE_INVOICE_TEXT, idempotency_key="K1")

    assert first.status_code == retry.status_code == 200
    assert "idempotent-replayed" not in first.headers
    assert retry.headers["idempotent-replayed"] == "true"
    assert retry.json() == first.json()  # the same body, byte for byte
    assert provider_of(seeded_app).extract_calls == 1  # one LLM call in total


async def test_replays_still_cost_a_rate_limit_token(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    first = await post_extract(api, token, SAMPLE_INVOICE_TEXT, idempotency_key="K1")
    retry = await post_extract(api, token, SAMPLE_INVOICE_TEXT, idempotency_key="K1")
    assert first.headers["ratelimit-remaining"] == "19"
    assert retry.headers["ratelimit-remaining"] == "18"  # current headers, not the stored ones
    assert retry.headers["x-cache"] == first.headers["x-cache"] == "MISS"  # the original's


async def test_replays_are_not_ledgered_as_llm_calls(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    for _ in range(3):
        await post_extract(api, token, SAMPLE_INVOICE_TEXT, idempotency_key="K1")
    async with seeded_app.state.session_factory() as session:
        rows = (await session.scalars(select(UsageEvent))).all()
    assert len(rows) == 1  # the handler ran once


async def test_ac10_reusing_a_key_with_a_different_body_is_422(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    await post_extract(api, token, SAMPLE_INVOICE_TEXT, idempotency_key="K1")
    other = await post_extract(
        api, token, SAMPLE_INVOICE_TEXT + "\nNote: changed", idempotency_key="K1"
    )
    assert other.status_code == 422
    assert other.json()["error"] == "idempotency_key_mismatch"
    assert provider_of(seeded_app).extract_calls == 1


async def test_a_different_method_counts_as_a_different_body(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    await post_extract(api, token, SAMPLE_INVOICE_TEXT, "json_mode", idempotency_key="K1")
    other = await post_extract(api, token, SAMPLE_INVOICE_TEXT, "tool_call", idempotency_key="K1")
    assert other.status_code == 422


async def test_a_key_that_is_still_in_flight_is_409(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    me = (await api.get("/_probe/whoami", headers=bearer(token))).json()["id"]
    body = {"text": SAMPLE_INVOICE_TEXT, "method": "json_schema"}
    # Another request claimed the key and has not finished yet.
    await seeded_app.state.idempotency.begin(f"{me}:extract:K1", request_fingerprint(body))

    response = await post_extract(api, token, SAMPLE_INVOICE_TEXT, idempotency_key="K1")
    assert response.status_code == 409
    assert response.json()["error"] == "idempotency_in_progress"
    assert provider_of(seeded_app).extract_calls == 0


async def test_keys_are_scoped_to_the_user_and_the_route(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    alice, admin = await login(api, "alice"), await login(api, "admin")
    await post_extract(api, alice, SAMPLE_INVOICE_TEXT, idempotency_key="K1")
    # Same key, same body, different user: NOT a replay.
    other_user = await post_extract(api, admin, SAMPLE_INVOICE_TEXT, idempotency_key="K1")
    assert "idempotent-replayed" not in other_user.headers
    # Same user + key on another route: not a replay either.
    chat = await api.post(
        "/chat", json={"prompt": "hi"}, headers={**bearer(alice), "Idempotency-Key": "K1"}
    )
    assert chat.status_code == 200
    assert "idempotent-replayed" not in chat.headers


async def test_a_server_error_is_not_stored_so_the_retry_runs_fresh(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    provider_of(seeded_app).fail_next()
    failed = await post_extract(api, token, SAMPLE_INVOICE_TEXT, idempotency_key="K1")
    assert failed.status_code == 502

    retry = await post_extract(api, token, SAMPLE_INVOICE_TEXT, idempotency_key="K1")
    assert retry.status_code == 200
    assert "idempotent-replayed" not in retry.headers  # a fresh run, not a replayed 502
    assert retry.json()["valid"] is True


async def test_a_client_error_is_not_stored_either(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    me = (await api.get("/_probe/whoami", headers=bearer(token))).json()["id"]
    bad = await api.post(
        "/extract",
        json={"text": "x", "method": "magic"},
        headers={**bearer(token), "Idempotency-Key": "K1"},
    )
    assert bad.status_code == 422  # rejected before the handler: nothing was claimed
    assert (await _claim(api, me)).kind == "new"


async def _claim(api: httpx.AsyncClient, user_id: str):  # type: ignore[no-untyped-def]
    app = api._transport.app  # type: ignore[attr-defined]
    return await app.state.idempotency.begin(f"{user_id}:extract:K1", "any")


async def test_records_expire_after_24_hours(
    api: httpx.AsyncClient, seeded_app: FastAPI, clock: FakeClock
) -> None:
    token = await login(api, "alice")
    await post_extract(api, token, SAMPLE_INVOICE_TEXT, idempotency_key="K1")
    clock.advance(seeded_app.state.settings.idempotency_ttl_seconds + 1)
    again = await post_extract(api, token, SAMPLE_INVOICE_TEXT, idempotency_key="K1")
    assert "idempotent-replayed" not in again.headers


async def test_the_key_header_is_length_checked(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    too_long = await post_extract(api, token, SAMPLE_INVOICE_TEXT, idempotency_key="k" * 256)
    assert too_long.status_code == 422


async def test_without_a_key_nothing_is_stored_and_repeats_run_again(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    await post_chat(api, token, temperature=0.7)
    await post_chat(api, token, temperature=0.7)
    assert provider_of(seeded_app).generate_calls == 2


# ------------------------------------------------------------------ other routes


async def test_chat_replay_returns_the_original_answer_even_above_temperature_zero(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    """The difference from the cache: it works at any temperature, and the client decides."""
    token = await login(api, "alice")
    headers = {**bearer(token), "Idempotency-Key": "chat-1"}
    body = {"prompt": "What is a token bucket?", "temperature": 0.9}
    first = await api.post("/chat", json=body, headers=headers)
    retry = await api.post("/chat", json=body, headers=headers)

    assert first.headers["x-cache"] == "BYPASS"  # not cacheable...
    assert retry.headers["idempotent-replayed"] == "true"  # ...but safely retryable
    assert retry.json() == first.json()  # same id too
    assert provider_of(seeded_app).generate_calls == 1


async def test_a_replayed_conversation_message_is_saved_only_once(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    conversation = await create_conversation(api, token)
    headers = {**bearer(token), "Idempotency-Key": "msg-1"}
    body = {"content": "hello", "temperature": 0.7}
    url = f"/conversations/{conversation['id']}/messages"
    first = await api.post(url, json=body, headers=headers)
    retry = await api.post(url, json=body, headers=headers)

    assert retry.headers["idempotent-replayed"] == "true"
    assert retry.json() == first.json()
    async with seeded_app.state.session_factory() as session:
        rows = (await session.scalars(select(Message))).all()
    assert [m.role for m in rows] == ["user", "assistant"]  # not duplicated by the retry
    assert provider_of(seeded_app).generate_calls == 1


async def test_the_same_key_in_two_conversations_is_independent(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    a, b = await create_conversation(api, token), await create_conversation(api, token)
    headers = {**bearer(token), "Idempotency-Key": "same"}
    body = {"content": "hello", "temperature": 0.7}
    await api.post(f"/conversations/{a['id']}/messages", json=body, headers=headers)
    other = await api.post(f"/conversations/{b['id']}/messages", json=body, headers=headers)
    assert other.status_code == 200
    assert "idempotent-replayed" not in other.headers


async def test_streaming_ignores_the_key(api: httpx.AsyncClient, seeded_app: FastAPI) -> None:
    token = await login(api, "alice")
    conversation = await create_conversation(api, token)
    headers = {**bearer(token), "Idempotency-Key": "s-1"}
    body = {"content": "hi", "stream": True}
    for _ in range(2):
        response = await api.post(
            f"/conversations/{conversation['id']}/messages", json=body, headers=headers
        )
        assert response.status_code == 200
        assert "idempotent-replayed" not in response.headers
    assert provider_of(seeded_app).stream_calls == 2
    _ = send_message  # (imported for symmetry with the other test modules)
