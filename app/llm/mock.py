"""Deterministic offline provider (ADR-0011): no key, no network, no cost.

It exists so the whole test suite and every demo run offline, and because it can be *scripted*:
- streams in small chunks with a pause between them, so the Stop button / cancellation can be
  tested (a real model cannot be made to stream slowly on demand);
- `fail_next()` makes upcoming calls raise `ProviderError`, to exercise the 502 path;
- it remembers a name from the conversation, which is how the multi-turn test works
  ("My name is Priya" ... "What's my name?" -> "Your name is Priya.").
"""

import asyncio
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable

from app.llm.base import LLMChunk, LLMResult, Message, ProviderError

NAME_STATEMENT = re.compile(r"\bmy name is ([A-Za-z][\w'-]*)", re.IGNORECASE)
NAME_ONLY = re.compile(r"^\s*my name is [A-Za-z][\w'-]*\s*[.!]?\s*$", re.IGNORECASE)
NAME_QUESTION = re.compile(r"\bwhat(?:'s| is| was) my name\b", re.IGNORECASE)
CHUNK = re.compile(r"\S+\s*")  # one word plus trailing whitespace


def count_tokens(text: str) -> int:
    """Mock tokenizer: one token per whitespace-separated word."""
    return len(text.split())


class MockProvider:
    name = "mock"
    model = "mock-1"

    def __init__(
        self,
        stream_delay_ms: int = 30,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._delay = stream_delay_ms / 1000
        self._sleep = sleep
        self._failures_left = 0
        self.generate_calls = 0  # tests assert on these: 'rejected/cached => no LLM call'
        self.stream_calls = 0

    def fail_next(self, times: int = 1) -> None:
        """Script the next `times` calls to raise ProviderError."""
        self._failures_left = times

    def _maybe_fail(self) -> None:
        if self._failures_left > 0:
            self._failures_left -= 1
            raise ProviderError("mock provider scripted failure")

    @staticmethod
    def _reply(messages: list[Message]) -> str:
        last = messages[-1].content
        # Look in the new message first, then back through earlier user turns.
        name = None
        for message in reversed(messages):
            if message.role == "user" and (found := NAME_STATEMENT.search(message.content)):
                name = found.group(1)
                break

        parts: list[str] = []
        if NAME_STATEMENT.search(last) and name:
            parts.append(f"Nice to meet you, {name}.")
        if NAME_QUESTION.search(last):
            parts.append(f"Your name is {name}." if name else "I don't know your name yet.")
        elif not NAME_ONLY.match(last):
            parts.append(f"Mock reply: {last}")
        return " ".join(parts)

    @staticmethod
    def _input_tokens(messages: list[Message], system: str | None) -> int:
        return sum(count_tokens(m.content) for m in messages) + count_tokens(system or "")

    async def generate(
        self, messages: list[Message], *, temperature: float, system: str | None = None
    ) -> LLMResult:
        started = time.perf_counter()
        self.generate_calls += 1
        self._maybe_fail()
        text = self._reply(messages)
        return LLMResult(
            text=text,
            input_tokens=self._input_tokens(messages, system),
            output_tokens=count_tokens(text),
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    async def stream(
        self, messages: list[Message], *, temperature: float, system: str | None = None
    ) -> AsyncIterator[LLMChunk]:
        self.stream_calls += 1
        self._maybe_fail()
        text = self._reply(messages)
        for piece in CHUNK.findall(text):
            await self._sleep(self._delay)  # cancellation point: the client pressed Stop here
            yield LLMChunk(text=piece)
        yield LLMChunk(
            input_tokens=self._input_tokens(messages, system),
            output_tokens=count_tokens(text),
        )
