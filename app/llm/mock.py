"""Deterministic offline provider (ADR-0011): no key, no network, no cost.

It exists so the whole test suite and every demo run offline, and because it can be *scripted*:
- streams in small chunks with a pause between them, so the Stop button / cancellation can be
  tested (a real model cannot be made to stream slowly on demand);
- `fail_next()` makes upcoming calls raise `ProviderError`, to exercise the 502 path;
- it remembers a name from the conversation, which is how the multi-turn test works
  ("My name is Priya" ... "What's my name?" -> "Your name is Priya.").
"""

import asyncio
import json
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel

from app.llm.base import (
    ExtractMethod,
    LLMChunk,
    LLMResult,
    Message,
    MethodNotSupported,
    ProviderError,
)

NAME_STATEMENT = re.compile(r"\bmy name is ([A-Za-z][\w'-]*)", re.IGNORECASE)
NAME_ONLY = re.compile(r"^\s*my name is [A-Za-z][\w'-]*\s*[.!]?\s*$", re.IGNORECASE)
NAME_QUESTION = re.compile(r"\bwhat(?:'s| is| was) my name\b", re.IGNORECASE)
CHUNK = re.compile(r"\S+\s*")  # one word plus trailing whitespace


_DATE_FORMATS = ("%Y-%m-%d", "%d %B %Y", "%d %b %Y", "%B %d, %Y", "%d/%m/%Y", "%d-%m-%Y")
_AMOUNT = r"[^\d\n]*([\d,]+(?:\.\d+)?)"
_ITEM = re.compile(
    r"^\s*[-*\u2022]\s*(.+?)\s*[:\-\u2013\u2014]\s*(\d+(?:\.\d+)?)\s*[x\u00d7@]\s*"
    + _AMOUNT
    + r"\s*$",
    re.IGNORECASE,
)
_CURRENCY_SYMBOLS = {"\u20b9": "INR", "$": "USD", "\u20ac": "EUR", "\u00a3": "GBP"}


def _number(raw: str) -> int | float:
    value = float(raw.replace(",", ""))
    return int(value) if value.is_integer() else value


def _iso_date(raw: str) -> str:
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(raw.strip(), fmt).date().isoformat()  # noqa: DTZ007
        except ValueError:
            continue
    return raw  # leave it as written: schema validation will flag it and trigger the repair


def parse_invoice_text(text: str) -> dict[str, Any]:
    """A tiny rule-based invoice reader standing in for the model. Missing fields are omitted
    (not guessed) so garbage input fails validation exactly like a confused real model would."""
    flags = re.IGNORECASE | re.MULTILINE
    out: dict[str, Any] = {}
    if m := re.search(r"invoice\s*(?:number|no\.?|#)\s*[:\-]?\s*(\S+)", text, re.IGNORECASE):
        out["invoiceNumber"] = m.group(1)
    if m := re.search(r"^\s*(?:vendor|supplier|from)\s*:\s*(.+?)\s*$", text, flags):
        out["vendorName"] = m.group(1)
    if m := re.search(r"^\s*date\s*:\s*(.+?)\s*$", text, flags):
        out["invoiceDate"] = _iso_date(m.group(1))
    if m := re.search(r"currency\s*:\s*([A-Za-z]{3})\b", text, re.IGNORECASE):
        out["currency"] = m.group(1).upper()
    else:
        for symbol, code in _CURRENCY_SYMBOLS.items():
            if symbol in text:
                out["currency"] = code
                break
    items = [
        {
            "description": m.group(1),
            "quantity": _number(m.group(2)),
            "unitPrice": _number(m.group(3)),
        }
        for line in text.splitlines()
        if (m := _ITEM.match(line))
    ]
    if items:
        out["lineItems"] = items
    for key, pattern in (
        ("subtotal", r"^\s*sub\s*-?total\s*:\s*"),
        ("tax", r"^\s*(?:gst|vat|tax|igst|cgst|sgst)[^:\n]*:\s*"),
        ("total", r"^\s*(?:grand\s+)?total\s*:\s*"),
    ):
        if m := re.search(pattern + _AMOUNT, text, flags):
            out[key] = _number(m.group(1))
    return out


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
        self.extract_calls = 0
        self.unsupported_methods: set[str] = set()
        self._break_left = 0
        self._break_kind: Literal["malformed", "invalid"] = "malformed"

    def fail_next(self, times: int = 1) -> None:
        """Script the next `times` calls to raise ProviderError."""
        self._failures_left = times

    def break_next_extract(
        self, times: int = 1, kind: Literal["malformed", "invalid"] = "malformed"
    ) -> None:
        """Script the next `times` extract calls to return bad output, to exercise validation and
        the single repair call: `malformed` = truncated JSON, `invalid` = JSON with wrong types.
        times=1: the first answer is bad and the repair succeeds. times=2: the repair fails too."""
        self._break_left, self._break_kind = times, kind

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

    async def extract(
        self,
        text: str,
        *,
        method: ExtractMethod,
        schema: type[BaseModel],
        instructions: str,
        previous_output: str | None = None,
        errors: list[str] | None = None,
    ) -> LLMResult:
        started = time.perf_counter()
        self.extract_calls += 1
        self._maybe_fail()
        if method in self.unsupported_methods:
            raise MethodNotSupported(f"mock: method {method!r} is switched off")

        data = parse_invoice_text(text)
        if self._break_left > 0:
            self._break_left -= 1
            if self._break_kind == "malformed":
                raw = '{"invoiceNumber": "' + str(data.get("invoiceNumber", ""))  # cut off
            else:
                raw = json.dumps({**data, "invoiceDate": "03/11/2026", "total": "n/a"})
        else:
            raw = json.dumps(data)
        return LLMResult(
            text=raw,
            input_tokens=count_tokens(text)
            + count_tokens(instructions)
            + count_tokens(previous_output or "")
            + count_tokens(" ".join(errors or [])),
            output_tokens=count_tokens(raw),
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
