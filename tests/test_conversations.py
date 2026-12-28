"""F3 — conversations: CRUD, ownership, history replay (AC7, AC15; ADR-0012)."""

import httpx
from fastapi import FastAPI
from sqlalchemy import select

from app.db.models import UsageEvent
from app.llm.mock import MockProvider
from tests.helpers import bearer, create_conversation, login, send_message


def provider_of(app: FastAPI) -> MockProvider:
    assert isinstance(app.state.provider, MockProvider)
    return app.state.provider


async def user_id_of(api: httpx.AsyncClient, token: str) -> str:
    return (await api.get("/_probe/whoami", headers=bearer(token))).json()["id"]


# ------------------------------------------------------------------ create


async def test_create_returns_201_with_a_short_display_id(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    body = await create_conversation(api, token, "BLDC Motors")
    assert set(body) == {"id", "title", "shortId", "createdAt", "updatedAt"}
    assert body["title"] == "BLDC Motors"
    assert len(body["id"]) == 26
    assert body["shortId"] == body["id"][-6:]
    assert body["createdAt"].endswith("+00:00")


async def test_title_is_optional_and_blank_means_none(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    assert (await create_conversation(api, token))["title"] is None
    assert (await create_conversation(api, token, "   "))["title"] is None
    assert (await create_conversation(api, token, "  Trimmed  "))["title"] == "Trimmed"


async def test_title_too_long_is_422(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    response = await api.post("/conversations", json={"title": "x" * 201}, headers=bearer(token))
    assert response.status_code == 422


async def test_create_needs_chat_write_and_a_token(api: httpx.AsyncClient) -> None:
    assert (await api.post("/conversations", json={})).status_code == 401
    viewer = await login(api, "viewer")
    response = await api.post("/conversations", json={}, headers=bearer(viewer))
    assert response.status_code == 403
    assert response.json()["error_description"] == "Requires scope: chat:write"


# ------------------------------------------------------------------ list + pagination


async def test_list_is_newest_first_with_cursor_pagination(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    created = [(await create_conversation(api, token, f"c{i}"))["id"] for i in range(5)]
    newest_first = list(reversed(created))

    page1 = (await api.get("/conversations?limit=2", headers=bearer(token))).json()
    assert [c["id"] for c in page1["items"]] == newest_first[:2]
    assert page1["nextCursor"] == newest_first[1]

    page2 = (
        await api.get(f"/conversations?limit=2&cursor={page1['nextCursor']}", headers=bearer(token))
    ).json()
    assert [c["id"] for c in page2["items"]] == newest_first[2:4]

    page3 = (
        await api.get(f"/conversations?limit=2&cursor={page2['nextCursor']}", headers=bearer(token))
    ).json()
    assert [c["id"] for c in page3["items"]] == newest_first[4:]
    assert page3["nextCursor"] is None


async def test_an_exactly_full_last_page_has_no_next_cursor(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    for i in range(2):
        await create_conversation(api, token, f"c{i}")
    page = (await api.get("/conversations?limit=2", headers=bearer(token))).json()
    assert len(page["items"]) == 2
    assert page["nextCursor"] is None


async def test_limit_is_bounded_to_1_through_50(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    assert (await api.get("/conversations?limit=50", headers=bearer(token))).status_code == 200
    for bad in (0, 51, -1):
        response = await api.get(f"/conversations?limit={bad}", headers=bearer(token))
        assert response.status_code == 422


async def test_you_only_see_your_own_conversations(api: httpx.AsyncClient) -> None:
    alice, admin = await login(api, "alice"), await login(api, "admin")
    mine = await create_conversation(api, alice, "alice's")
    await create_conversation(api, admin, "admin's")
    items = (await api.get("/conversations", headers=bearer(alice))).json()["items"]
    assert [c["id"] for c in items] == [mine["id"]]


async def test_ac15_viewer_can_list_but_only_sees_their_own(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    alice, viewer = await login(api, "alice"), await login(api, "viewer")
    await create_conversation(api, alice, "alice's")
    # The viewer cannot create (no chat:write), so seed one directly.
    own = await seeded_app.state.conversation_service.create(
        await user_id_of(api, viewer), "viewer's own"
    )

    response = await api.get("/conversations", headers=bearer(viewer))
    assert response.status_code == 200
    assert [c["id"] for c in response.json()["items"]] == [own.id]


async def test_list_requires_authentication(api: httpx.AsyncClient) -> None:
    assert (await api.get("/conversations")).status_code == 401


# ------------------------------------------------------------------ messages + ownership


async def test_messages_are_listed_oldest_first(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    conversation = await create_conversation(api, token)
    await send_message(api, token, conversation["id"], "first")
    await send_message(api, token, conversation["id"], "second")

    items = (
        await api.get(f"/conversations/{conversation['id']}/messages", headers=bearer(token))
    ).json()["items"]
    assert [(m["role"], m["content"]) for m in items] == [
        ("user", "first"),
        ("assistant", "Mock reply: first"),
        ("user", "second"),
        ("assistant", "Mock reply: second"),
    ]
    assert all(m["status"] == "complete" for m in items)
    assert items[1]["provider"] == "mock"
    assert items[1]["outputTokens"] > 0
    assert items[0]["provider"] is None  # user messages carry no model metadata


async def test_another_users_conversation_is_404_not_403(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    alice, admin = await login(api, "alice"), await login(api, "admin")
    theirs = await create_conversation(api, alice)

    read = await api.get(f"/conversations/{theirs['id']}/messages", headers=bearer(admin))
    write = await send_message(api, admin, theirs["id"], "hello")
    for response in (read, write):
        assert response.status_code == 404
        assert response.json()["error"] == "not_found"
    assert provider_of(seeded_app).generate_calls == 0
    # ...and the owner's conversation was not touched.
    items = (
        await api.get(f"/conversations/{theirs['id']}/messages", headers=bearer(alice))
    ).json()["items"]
    assert items == []


async def test_unknown_conversation_looks_identical_to_a_foreign_one(
    api: httpx.AsyncClient,
) -> None:
    alice, admin = await login(api, "alice"), await login(api, "admin")
    theirs = await create_conversation(api, alice)
    foreign = await api.get(f"/conversations/{theirs['id']}/messages", headers=bearer(admin))
    unknown = await api.get(
        "/conversations/01ARZ3NDEKTSV4RRFFQ69G5FAV/messages", headers=bearer(admin)
    )
    assert foreign.status_code == unknown.status_code == 404
    assert foreign.json() == unknown.json()


async def test_viewer_can_read_own_messages_but_not_send(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    viewer = await login(api, "viewer")
    own = await seeded_app.state.conversation_service.create(await user_id_of(api, viewer), "mine")
    read = await api.get(f"/conversations/{own.id}/messages", headers=bearer(viewer))
    assert read.status_code == 200
    send = await send_message(api, viewer, own.id, "hi")
    assert send.status_code == 403
    assert provider_of(seeded_app).generate_calls == 0


# ------------------------------------------------------------------ send + history replay


async def test_send_returns_the_reply_envelope(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    conversation = await create_conversation(api, token)
    response = await send_message(api, token, conversation["id"], "Hello there")
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "id", "conversationId", "userMessageId", "text", "provider", "model",
        "temperature", "cached", "usage", "costUsd", "latencyMs",
    }  # fmt: skip
    assert body["conversationId"] == conversation["id"]
    assert body["text"] == "Mock reply: Hello there"
    assert body["userMessageId"] < body["id"]  # ULIDs: the question sorts before its answer
    assert body["cached"] is False


async def test_ac7_the_model_remembers_earlier_turns(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    conversation = await create_conversation(api, token, "Names")
    await send_message(api, token, conversation["id"], "My name is Priya")
    reply = await send_message(api, token, conversation["id"], "What's my name?")
    assert "Priya" in reply.json()["text"]


async def test_history_is_per_conversation(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    first = await create_conversation(api, token)
    second = await create_conversation(api, token)
    await send_message(api, token, first["id"], "My name is Priya")
    reply = await send_message(api, token, second["id"], "What's my name?")
    assert "Priya" not in reply.json()["text"]
    assert "don't know" in reply.json()["text"]


async def test_conversation_replies_at_temp_above_zero_bypass_the_cache(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    conversation = await create_conversation(api, token)
    first = await send_message(api, token, conversation["id"], "hi", temperature=0.7)
    second = await send_message(api, token, conversation["id"], "hi", temperature=0.7)
    assert first.headers["x-cache"] == second.headers["x-cache"] == "BYPASS"
    assert provider_of(seeded_app).generate_calls == 2


async def test_conversation_replies_at_temp_0_are_cached_by_full_history(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    """Same history + message => hit (even in another conversation); other history => miss."""
    token = await login(api, "alice")
    a, b, c = [await create_conversation(api, token) for _ in range(3)]

    first = await send_message(api, token, a["id"], "hi", temperature=0)
    second = await send_message(
        api, token, b["id"], "hi", temperature=0
    )  # identical history (none)
    assert first.headers["x-cache"] == "MISS"
    assert second.headers["x-cache"] == "HIT"
    assert second.json()["cached"] is True
    assert provider_of(seeded_app).generate_calls == 1

    await send_message(api, token, c["id"], "something else", temperature=0)
    third = await send_message(api, token, c["id"], "hi", temperature=0)  # different history
    assert third.headers["x-cache"] == "MISS"


async def test_a_cache_hit_is_still_saved_in_the_conversation(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    a, b = await create_conversation(api, token), await create_conversation(api, token)
    await send_message(api, token, a["id"], "hi", temperature=0)
    await send_message(api, token, b["id"], "hi", temperature=0)  # HIT
    items = (await api.get(f"/conversations/{b['id']}/messages", headers=bearer(token))).json()[
        "items"
    ]
    assert [(m["role"], m["content"]) for m in items] == [
        ("user", "hi"),
        ("assistant", "Mock reply: hi"),
    ]


async def test_a_failed_call_leaves_no_half_turn_behind(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    conversation = await create_conversation(api, token)
    provider_of(seeded_app).fail_next()
    failed = await send_message(api, token, conversation["id"], "hello")
    assert failed.status_code == 502
    assert failed.json()["error"] == "upstream_error"

    messages = f"/conversations/{conversation['id']}/messages"
    assert (await api.get(messages, headers=bearer(token))).json()["items"] == []

    retry = await send_message(api, token, conversation["id"], "hello")
    assert retry.status_code == 200
    items = (await api.get(messages, headers=bearer(token))).json()["items"]
    assert [m["role"] for m in items] == ["user", "assistant"]


async def test_sending_is_rate_limited_and_reports_headers(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    conversation = await create_conversation(api, token)  # creating is not rate limited
    first = await send_message(api, token, conversation["id"], "hi")
    assert first.headers["ratelimit-limit"] == "20"
    assert first.headers["ratelimit-remaining"] == "19"
    for _ in range(19):
        await send_message(api, token, conversation["id"], "hi")
    rejected = await send_message(api, token, conversation["id"], "hi")
    assert rejected.status_code == 429
    assert rejected.headers["retry-after"] == "3"


async def test_the_ledger_records_conversation_calls(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    conversation = await create_conversation(api, token)
    await send_message(api, token, conversation["id"], "hi")
    async with seeded_app.state.session_factory() as session:
        (row,) = (await session.scalars(select(UsageEvent))).all()
    assert (row.route, row.llm_called, row.cache_hit, row.status_code) == (
        "conversation",
        True,
        False,
        200,
    )


async def test_send_validates_the_body(api: httpx.AsyncClient, seeded_app: FastAPI) -> None:
    token = await login(api, "alice")
    conversation = await create_conversation(api, token)
    for body in [
        {},
        {"content": ""},
        {"content": "x", "temperature": 5},
        {"content": "x" * 20_001},
    ]:
        response = await api.post(
            f"/conversations/{conversation['id']}/messages", json=body, headers=bearer(token)
        )
        assert response.status_code == 422, body
    assert provider_of(seeded_app).generate_calls == 0
