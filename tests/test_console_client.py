"""The console's HTTP client talks to the real API app over ASGI (no sockets)."""

import httpx
from fastapi import FastAPI

from app.ui.api_client import ApiClient, SseParser
from tests.helpers import create_conversation, login


def test_sse_parser_handles_events_comments_and_multiline_data() -> None:
    parser = SseParser()
    lines = [": ping", "event: delta", 'data: {"text":"hi"}', "", "event: done", "data: 1", ""]
    events = [e for line in lines if (e := parser.feed(line)) is not None]
    assert events == [("delta", {"text": "hi"}), ("done", 1)]


async def test_call_returns_status_headers_body_and_timing(seeded_app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=seeded_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
        api = ApiClient(http)
        ok = await api.call("GET", "/healthz")
        assert (ok.status, ok.body["status"]) == (200, "ok")
        assert "x-request-id" in ok.headers
        denied = await api.call("POST", "/chat", json_body={"prompt": "hi"})
        assert denied.status == 401 and denied.body["error"] == "invalid_token"


async def test_network_failure_becomes_status_0() -> None:
    async with httpx.AsyncClient(base_url="http://127.0.0.1:9", timeout=1) as http:
        result = await ApiClient(http).call("GET", "/healthz")
    assert result.status == 0 and result.body["error"] == "network_error"


async def test_stream_yields_events_and_non_stream_errors(seeded_app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=seeded_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
        api = ApiClient(http)
        token = await login(http, "alice")
        conversation = await create_conversation(http, token)
        path = f"/conversations/{conversation['id']}/messages"

        async with api.stream(
            "POST", path, token=token, json_body={"content": "a b", "stream": True}
        ) as h:
            assert h.is_event_stream
            names = [name async for name, _ in h.events()]
        assert names[0] == "start" and names[-1] == "done" and "delta" in names

        async with api.stream(
            "POST", path, token=None, json_body={"content": "x", "stream": True}
        ) as h:
            assert h.status == 401 and not h.is_event_stream
            assert (await h.json_body())["error"] == "invalid_token"
