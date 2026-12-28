"""The LLM provider interface (ADR-0011).

Only `app/llm/` may import a vendor SDK (CLAUDE.md rule 7). Everything else talks to this
protocol, so switching or adding a provider touches one folder.

M1 defines `generate` and `stream`. `extract` (three structured-output methods plus the repair
call, ADR-0008) is added in M5 together with the `Invoice` schema it needs.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

Role = Literal["user", "assistant"]


@dataclass(frozen=True)
class Message:
    role: Role
    content: str


@dataclass(frozen=True)
class LLMResult:
    text: str
    input_tokens: int
    output_tokens: int
    latency_ms: int


@dataclass(frozen=True)
class LLMChunk:
    """One streamed piece. Text chunks carry `text`; the final chunk carries the usage totals."""

    text: str = ""
    input_tokens: int | None = None
    output_tokens: int | None = None


class ProviderError(Exception):
    """The upstream model failed. The API maps this to 502 `upstream_error` (architecture §4.1)."""


@runtime_checkable
class LLMProvider(Protocol):
    name: str  # "gemini" | "mock"
    model: str

    async def generate(
        self, messages: list[Message], *, temperature: float, system: str | None = None
    ) -> LLMResult: ...

    def stream(
        self, messages: list[Message], *, temperature: float, system: str | None = None
    ) -> AsyncIterator[LLMChunk]: ...
