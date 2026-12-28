"""F3 streaming — SSE events, never cached, errors, and Stop/cancel (AC8; ADR-0007)."""

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

import httpx
import pytest
import uvicorn
from alembic import command
from fastapi import FastAPI
from sqlalchemy import select

from app.config import Settings
from app.db.models import Message, UsageEvent
from app.db.seed import seed_users
from app.factory import create_app
from app.llm.mock import MockProvider
from tests.conftest import alembic_config
from tests.helpers import bearer, create_conversation, login, parse_sse, send_message


def provider_of(app: FastAPI) -> MockProvider:
    assert isinstance(app.state.provider, MockProvider)
    return app.state.provider


async def stream(
    api: httpx.AsyncClient, token: str, conversation_id: str, content: str, **kw: object
) -> tuple[httpx.Response, list[tuple[str, dict]]]:  # type: ignore[type-arg]
    response = await send_message(api, token, conversation_id, content, stream=True, **kw)  # type: ignore[arg-type]
    return response, parse_sse(response.text)


async def stored_messages(app: FastAPI, conversation_id: str) -> list[Message]:
    async with app.state.session_factory() as session:
        return list(
            await session.scalars(
                select(Message)
                .where(Message.conversation_id == conversation_id)
                .order_by(Message.id)
            )
        )


async def ledger(app: FastAPI) -> list[UsageEvent]:
    async with app.state.session_factory() as session:
        return list((await session.scalars(select(UsageEvent).order_by(UsageEvent.id))).all())


# ------------------------------------------------------------------ the event stream


async def test_stream_emits_start_deltas_then_done(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    conversation = await create_conversation(api, token)
    response, events = await stream(api, token, conversation["id"], "Tell me about BLDC motors")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    names = [name for name, _ in events]
    assert names[0] == "start"
    assert names[-1] == "done"
    assert names.count("delta") > 1  # genuinely token-by-token
    assert set(names) == {"start", "delta", "done"}

    start = events[0][1]
    assert set(start) == {"id", "conversationId", "userMessageId", "provider", "model"}
    assert start["id"].startswith("chat_")
    assert start["conversationId"] == conversation["id"]
    assert (start["provider"], start["model"]) == ("mock", "mock-1")

    text = "".join(data["text"] for name, data in events if name == "delta")
    assert text == "Mock reply: Tell me about BLDC motors"
    done = events[-1][1]
    assert done["usage"]["outputTokens"] == len(text.split())
    assert done["latencyMs"] >= 0
    assert done["costUsd"] == 0


async def test_stream_headers(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    conversation = await create_conversation(api, token)
    response, _ = await stream(api, token, conversation["id"], "hi")
    assert response.headers["x-cache"] == "BYPASS"
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["ratelimit-limit"] == "20"
    assert response.headers["ratelimit-remaining"] == "19"
    assert response.headers["x-request-id"]


async def test_stream_saves_both_messages_with_the_pre_announced_id(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    conversation = await create_conversation(api, token)
    _, events = await stream(api, token, conversation["id"], "hello world")

    user_msg, assistant_msg = await stored_messages(seeded_app, conversation["id"])
    assert (user_msg.role, user_msg.content, user_msg.status) == ("user", "hello world", "complete")
    assert (assistant_msg.role, assistant_msg.status) == ("assistant", "complete")
    assert assistant_msg.content == "Mock reply: hello world"
    assert assistant_msg.provider == "mock"
    assert assistant_msg.output_tokens == events[-1][1]["usage"]["outputTokens"]
    assert events[0][1]["userMessageId"] == user_msg.id
    assert events[0][1]["id"] == f"chat_{assistant_msg.id}"  # `start` named it before it existed


async def test_streamed_replies_are_never_cached(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    conversation = await create_conversation(api, token)
    for _ in range(2):
        response, events = await stream(api, token, conversation["id"], "same", temperature=0)
        assert response.headers["x-cache"] == "BYPASS"
        assert events[-1][0] == "done"
    assert provider_of(seeded_app).stream_calls == 2  # even at temperature 0


async def test_a_streamed_reply_is_replayed_as_history(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    conversation = await create_conversation(api, token)
    await stream(api, token, conversation["id"], "My name is Priya")
    reply = await send_message(api, token, conversation["id"], "What's my name?")
    assert "Priya" in reply.json()["text"]


async def test_stream_is_recorded_in_the_ledger(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    conversation = await create_conversation(api, token)
    response, events = await stream(api, token, conversation["id"], "hi there")
    (row,) = await ledger(seeded_app)
    assert (row.route, row.llm_called, row.cache_hit, row.status_code) == (
        "conversation_stream",
        True,
        False,
        200,
    )
    assert row.output_tokens == events[-1][1]["usage"]["outputTokens"]
    assert row.request_id == response.headers["x-request-id"]


# ------------------------------------------------------------------ failures


async def test_errors_before_streaming_are_plain_json(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    alice = await login(api, "alice")
    admin = await login(api, "admin")
    viewer = await login(api, "viewer")
    theirs = await create_conversation(api, alice)

    cases = [
        (await send_message(api, admin, theirs["id"], "hi", stream=True), 404, "not_found"),
        (
            await send_message(api, viewer, theirs["id"], "hi", stream=True),
            403,
            "insufficient_scope",
        ),
        (
            await api.post(
                f"/conversations/{theirs['id']}/messages",
                json={"stream": True},
                headers=bearer(alice),
            ),
            422,
            "validation_error",
        ),
    ]
    for response, status, error in cases:
        assert response.status_code == status
        assert response.headers["content-type"].startswith("application/json")
        assert response.json()["error"] == error
    assert provider_of(seeded_app).stream_calls == 0


async def test_streaming_without_a_token_is_401(api: httpx.AsyncClient) -> None:
    response = await api.post(
        "/conversations/01ARZ3NDEKTSV4RRFFQ69G5FAV/messages", json={"content": "x", "stream": True}
    )
    assert response.status_code == 401


async def test_streaming_is_rate_limited_before_it_starts(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    conversation = await create_conversation(api, token)
    for _ in range(20):
        await stream(api, token, conversation["id"], "hi")
    response = await send_message(api, token, conversation["id"], "hi", stream=True)
    assert response.status_code == 429
    assert response.headers["content-type"].startswith("application/json")
    assert response.headers["retry-after"] == "3"


async def test_a_provider_failure_mid_stream_becomes_an_error_event(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    conversation = await create_conversation(api, token)
    provider_of(seeded_app).fail_next()
    response, events = await stream(api, token, conversation["id"], "hi")

    assert response.status_code == 200  # headers were already sent
    assert [name for name, _ in events] == ["start", "error"]
    assert events[-1][1] == {
        "error": "upstream_error",
        "error_description": "The LLM provider failed",
    }
    assert "scripted" not in response.text

    _, assistant = await stored_messages(seeded_app, conversation["id"])
    assert assistant.status == "error"
    (row,) = await ledger(seeded_app)
    assert (row.llm_called, row.status_code) == (True, 502)


# ------------------------------------------------------------------ Stop (AC8)


async def test_closing_the_stream_saves_the_partial_reply_as_cancelled(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    """Service level: what the server does the moment the client's connection goes away."""
    token = await login(api, "alice")
    conversation = await create_conversation(api, token)
    service = seeded_app.state.conversation_service
    me = (await api.get("/_probe/whoami", headers=bearer(token))).json()["id"]

    prepared = await service.prepare_stream(
        user_id=me,
        request_id="req-1",
        conversation_id=conversation["id"],
        content="one two three four five six",
        temperature=0.7,
    )
    events = service.stream_events(prepared)
    assert (await anext(events))["event"] == "start"
    assert (await anext(events))["event"] == "delta"  # "Mock "
    assert (await anext(events))["event"] == "delta"  # "reply: "
    await events.aclose()  # the client pressed Stop

    _, assistant = await stored_messages(seeded_app, conversation["id"])
    assert assistant.status == "cancelled"
    assert assistant.content == "Mock reply: "  # exactly what was produced, nothing more
    assert assistant.id == prepared.assistant_message_id
    (row,) = await ledger(seeded_app)
    assert (row.llm_called, row.status_code) == (True, 499)
    assert row.output_tokens == 2  # tokens actually produced
    assert row.request_id == "req-1"


async def test_a_cancelled_reply_is_not_replayed_to_the_model(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    conversation = await create_conversation(api, token)
    service = seeded_app.state.conversation_service
    me = (await api.get("/_probe/whoami", headers=bearer(token))).json()["id"]
    prepared = await service.prepare_stream(
        user_id=me,
        request_id="r",
        conversation_id=conversation["id"],
        content="My name is Priya and I like motors",
        temperature=0.7,
    )
    events = service.stream_events(prepared)
    await anext(events)
    await events.aclose()

    history = await seeded_app.state.conversation_service._repo.history(conversation["id"])
    assert [m.role for m in history] == ["user"]  # the partial assistant reply is excluded


@dataclass(frozen=True)
class LiveServer:
    url: str
    app: FastAPI


@pytest.fixture
async def live(make_settings: Callable[..., Settings]) -> AsyncIterator[LiveServer]:
    """A REAL uvicorn server (random port) on a migrated DB, with a slow mock stream.

    ASGITransport cannot disconnect mid-response, so AC8 needs a real socket.
    """
    settings = make_settings(mock_stream_delay_ms=60)
    await asyncio.to_thread(command.upgrade, alembic_config(settings.database_url), "head")
    app = create_app(settings)
    await seed_users(app.state.session_factory, settings)

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    task = asyncio.create_task(server.serve())
    while not server.started:  # noqa: ASYNC110 - uvicorn exposes no awaitable "started" event
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield LiveServer(f"http://127.0.0.1:{port}", app)
    server.should_exit = True
    await task
    await app.state.engine.dispose()


async def test_ac8_client_disconnect_cancels_the_upstream_and_saves_the_partial(
    live: LiveServer,
) -> None:
    app = live.app
    long_prompt = " ".join(f"word{i}" for i in range(30))  # ~32 chunks x 60 ms ~ 2 s if not stopped
    expected_full = f"Mock reply: {long_prompt}"

    async with httpx.AsyncClient(base_url=live.url, timeout=10) as client:
        token = await login(client, "alice")
        conversation = await create_conversation(client, token)

        received: list[str] = []
        async with client.stream(
            "POST",
            f"/conversations/{conversation['id']}/messages",
            json={"content": long_prompt, "stream": True, "temperature": 0.7},
            headers=bearer(token),
        ) as response:
            async for line in response.aiter_lines():
                if line.startswith("data:") and '"text"' in line:
                    received.append(line)
                if len(received) == 3:
                    break  # press Stop: leaving the block closes the connection

    # The server notices the disconnect, stops reading the provider and saves what it had.
    assistant = None
    for _ in range(100):
        await asyncio.sleep(0.05)
        rows = await stored_messages(app, conversation["id"])
        if len(rows) == 2:
            assistant = rows[1]
            break
    assert assistant is not None, "partial reply was never saved"
    assert assistant.status == "cancelled"
    assert assistant.content
    assert expected_full.startswith(assistant.content)
    assert assistant.content != expected_full  # it really stopped early

    # ...and nothing more is produced or saved afterwards.
    await asyncio.sleep(0.5)
    again = await stored_messages(app, conversation["id"])
    assert len(again) == 2
    assert again[1].content == assistant.content

    (row,) = await ledger(app)
    assert (row.llm_called, row.status_code) == (True, 499)
    assert 0 < row.output_tokens < len(expected_full.split())
