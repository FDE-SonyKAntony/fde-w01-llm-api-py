"""The console's HTTP client (ADR-0002): the UI calls the API exactly like any other client, over
HTTP, so the log shows real status codes and headers. It never imports services (CLAUDE.md rule 8).
"""

import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx


@dataclass(frozen=True)
class ApiResult:
    method: str
    path: str
    status: int  # 0 = no response at all (network error)
    headers: dict[str, str]  # lower-case names
    body: Any
    elapsed_ms: int


class SseParser:
    """Feed it lines of a `text/event-stream`; it returns an event when a blank line ends one."""

    def __init__(self) -> None:
        self._event = ""
        self._data: list[str] = []

    def feed(self, line: str) -> tuple[str, Any] | None:
        line = line.rstrip("\r")
        if line == "":
            event, data = self._event, "\n".join(self._data)
            self._event, self._data = "", []
            if not event and not data:
                return None
            try:
                return event or "message", json.loads(data) if data else None
            except json.JSONDecodeError:
                return event or "message", data
        if line.startswith(":"):  # comment, e.g. the `: ping` heartbeat
            return None
        field, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if field == "event":
            self._event = value
        elif field == "data":
            self._data.append(value)
        return None


@dataclass
class StreamHandle:
    status: int
    headers: dict[str, str]
    started: float
    _response: httpx.Response

    @property
    def is_event_stream(self) -> bool:
        return self.headers.get("content-type", "").startswith("text/event-stream")

    async def events(self) -> AsyncIterator[tuple[str, Any]]:
        parser = SseParser()
        async for line in self._response.aiter_lines():
            if (event := parser.feed(line)) is not None:
                yield event

    async def json_body(self) -> Any:
        """The body of a non-stream response (a JSON error raised before streaming began)."""
        raw = await self._response.aread()
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw.decode(errors="replace")

    @property
    def elapsed_ms(self) -> int:
        return int((time.perf_counter() - self.started) * 1000)


class ApiClient:
    def __init__(self, http: httpx.AsyncClient) -> None:
        self._http = http

    @staticmethod
    def _headers(token: str | None, extra: dict[str, str] | None) -> dict[str, str]:
        headers = dict(extra or {})
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def call(
        self,
        method: str,
        path: str,
        *,
        token: str | None = None,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
    ) -> ApiResult:
        started = time.perf_counter()
        try:
            response = await self._http.request(
                method, path, json=json_body, headers=self._headers(token, headers)
            )
        except httpx.HTTPError as exc:
            return ApiResult(
                method, path, 0, {}, {"error": "network_error", "error_description": str(exc)}, 0
            )
        elapsed = int((time.perf_counter() - started) * 1000)
        try:
            body: Any = response.json()
        except ValueError:
            body = response.text
        return ApiResult(
            method,
            path,
            response.status_code,
            {k.lower(): v for k, v in response.headers.items()},
            body,
            elapsed,
        )

    @asynccontextmanager
    async def stream(
        self, method: str, path: str, *, token: str | None, json_body: Any
    ) -> AsyncIterator[StreamHandle]:
        """Leaving the `async with` closes the connection — that IS the Stop button: the server
        sees the disconnect, cancels the upstream call and saves the partial reply."""
        started = time.perf_counter()
        async with self._http.stream(
            method, path, json=json_body, headers=self._headers(token, None)
        ) as response:
            yield StreamHandle(
                response.status_code,
                {k.lower(): v for k, v in response.headers.items()},
                started,
                response,
            )
