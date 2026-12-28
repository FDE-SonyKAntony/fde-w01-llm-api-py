"""Google Gemini provider via the `google-genai` SDK (ADR-0011). Free-tier friendly.

Everything vendor-specific stays in this file: message roles (`model`, not `assistant`), the
system prompt as `system_instruction`, usage field names, and how each structured-output method
is requested:

    json_mode    response_mime_type="application/json"   (valid JSON; shape is in the prompt)
    json_schema  + response_json_schema=<Invoice schema>  (the API enforces the shape)
    tool_call    one forced function declaration          (the arguments ARE the result)

The SDK client is injected so tests drive this class with a fake and never touch the network.
Errors never leak the upstream body or the API key: they become a short `ProviderError`.
"""

import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

from google import genai
from google.genai import errors, types
from pydantic import BaseModel

from app.llm.base import (
    ExtractMethod,
    LLMChunk,
    LLMResult,
    Message,
    MethodNotSupported,
    ProviderError,
    build_repair_prompt,
)

logger = logging.getLogger(__name__)

TOOL_NAME = "record_invoice"
REQUEST_TIMEOUT_MS = 60_000


def make_client(api_key: str) -> genai.Client:
    return genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_MS))


def _contents(messages: list[Message]) -> list[types.Content]:
    return [
        types.Content(
            role="model" if m.role == "assistant" else "user", parts=[types.Part(text=m.content)]
        )
        for m in messages
    ]


def _usage(response: Any) -> tuple[int, int]:
    """(input, output) tokens. Hidden "thinking" tokens are billed as output, so they count."""
    meta = getattr(response, "usage_metadata", None)
    if meta is None:
        return 0, 0
    answer = getattr(meta, "response_token_count", None) or getattr(
        meta, "candidates_token_count", None
    )
    output = (answer or 0) + (getattr(meta, "thoughts_token_count", None) or 0)
    return getattr(meta, "prompt_token_count", None) or 0, output


def _tool_arguments(response: Any) -> str | None:
    """The JSON arguments of the forced function call, if the model made one."""
    for candidate in getattr(response, "candidates", None) or []:
        for part in getattr(getattr(candidate, "content", None), "parts", None) or []:
            call = getattr(part, "function_call", None)
            if call is not None and call.args is not None:
                return json.dumps(dict(call.args))
    return None


class GeminiProvider:
    name = "gemini"

    def __init__(self, client: Any, model: str) -> None:
        self._client = client
        self.model = model

    # ------------------------------------------------------------------ generate / stream

    async def generate(
        self, messages: list[Message], *, temperature: float, system: str | None = None
    ) -> LLMResult:
        config = types.GenerateContentConfig(temperature=temperature, system_instruction=system)
        started = time.perf_counter()
        response = await self._call(contents=_contents(messages), config=config)
        input_tokens, output_tokens = _usage(response)
        return LLMResult(
            text=response.text or "",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    async def stream(
        self, messages: list[Message], *, temperature: float, system: str | None = None
    ) -> AsyncIterator[LLMChunk]:
        config = types.GenerateContentConfig(temperature=temperature, system_instruction=system)
        last: Any = None
        try:
            stream = await self._client.aio.models.generate_content_stream(
                model=self.model, contents=_contents(messages), config=config
            )
            async for chunk in stream:
                last = chunk
                if chunk.text:
                    yield LLMChunk(text=chunk.text)
        except errors.APIError as exc:
            raise self._wrap(exc) from None
        # Cancellation (client pressed Stop) is a CancelledError and passes straight through.
        input_tokens, output_tokens = _usage(last)
        yield LLMChunk(input_tokens=input_tokens, output_tokens=output_tokens)

    # ------------------------------------------------------------------ extract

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
        config = self._extract_config(method, schema, instructions)
        contents = [types.Content(role="user", parts=[types.Part(text=text)])]
        if previous_output is not None:
            contents += [
                types.Content(role="model", parts=[types.Part(text=previous_output)]),
                types.Content(
                    role="user",
                    parts=[types.Part(text=build_repair_prompt(previous_output, errors or []))],
                ),
            ]
        started = time.perf_counter()
        response = await self._call(contents=contents, config=config)
        input_tokens, output_tokens = _usage(response)
        raw = _tool_arguments(response) if method == "tool_call" else response.text
        return LLMResult(
            text=raw or "",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    @staticmethod
    def _extract_config(
        method: ExtractMethod, schema: type[BaseModel], instructions: str
    ) -> types.GenerateContentConfig:
        base: dict[str, Any] = {"temperature": 0.0, "system_instruction": instructions}
        json_schema = schema.model_json_schema(by_alias=True)
        if method == "json_mode":
            return types.GenerateContentConfig(**base, response_mime_type="application/json")
        if method == "json_schema":
            return types.GenerateContentConfig(
                **base, response_mime_type="application/json", response_json_schema=json_schema
            )
        declaration = types.FunctionDeclaration(
            name=TOOL_NAME,
            description="Record the structured data extracted from the invoice.",
            parameters_json_schema=json_schema,
        )
        return types.GenerateContentConfig(
            **base,
            tools=[types.Tool(function_declarations=[declaration])],
            tool_config=types.ToolConfig(
                function_calling_config=types.FunctionCallingConfig(
                    mode=types.FunctionCallingConfigMode.ANY, allowed_function_names=[TOOL_NAME]
                )
            ),
        )

    # ------------------------------------------------------------------ errors

    async def _call(self, *, contents: list[types.Content], config: Any) -> Any:
        try:
            return await self._client.aio.models.generate_content(
                model=self.model, contents=contents, config=config
            )
        except errors.APIError as exc:
            raise self._wrap(exc) from None

    def _wrap(self, exc: errors.APIError) -> ProviderError:
        """HTTP 400 on a structured request means the model rejects that method; everything else
        is an upstream failure. Only the status code is kept: bodies can echo the prompt."""
        code = getattr(exc, "code", None)
        logger.warning("Gemini call failed with HTTP %s", code)
        if code == 400:
            return MethodNotSupported(f"Gemini rejected the request (HTTP {code})")
        return ProviderError(f"Gemini call failed (HTTP {code})")
