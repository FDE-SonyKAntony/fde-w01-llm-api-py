"""The LLM provider interface (ADR-0011).

Only `app/llm/` may import a vendor SDK (CLAUDE.md rule 7). Everything else talks to this
protocol, so switching or adding a provider touches one folder.

`extract` (ADR-0008) returns the model's RAW JSON text; parsing, validation and the single repair
call belong to the service layer, so every provider is judged by the same rules.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel

Role = Literal["user", "assistant"]
ExtractMethod = Literal["json_mode", "json_schema", "tool_call"]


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


class MethodNotSupported(ProviderError):  # noqa: N818 - reads better than "...Error" here
    """The provider/model rejects this structured-output method -> 422 `method_not_supported`."""


def build_repair_prompt(previous_output: str, errors: list[str]) -> str:
    """The follow-up message for the single repair attempt (ADR-0008)."""
    bullet_list = "\n".join(f"- {e}" for e in errors)
    return (
        "Your previous answer was not valid.\n\n"
        f"Previous answer:\n{previous_output}\n\n"
        f"Problems found:\n{bullet_list}\n\n"
        "Return the corrected JSON object only."
    )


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
        """Structured extraction at temperature 0. `previous_output`/`errors` => the repair call."""
        ...
