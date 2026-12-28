"""GeminiProvider against a fake SDK client: request shape, parsing, usage and error mapping.

No network and no key. The real thing is covered by tests/test_live_gemini.py (marker `live`).
"""

import json
from types import SimpleNamespace
from typing import Any

import pytest
from google.genai import errors

from app.llm.base import Message, MethodNotSupported, ProviderError
from app.llm.gemini import TOOL_NAME, GeminiProvider
from app.samples import SAMPLE_INVOICE_DATA
from app.schemas.extract import Invoice


def usage(prompt: int = 11, answer: int = 7, thoughts: int | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        prompt_token_count=prompt, response_token_count=answer, thoughts_token_count=thoughts
    )


class FakeModels:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.response: Any = SimpleNamespace(text="hello", usage_metadata=usage())
        self.chunks: list[Any] = []
        self.error: Exception | None = None

    async def generate_content(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.response

    async def generate_content_stream(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error:
            raise self.error

        async def iterate() -> Any:
            for chunk in self.chunks:
                yield chunk

        return iterate()


@pytest.fixture
def models() -> FakeModels:
    return FakeModels()


@pytest.fixture
def provider(models: FakeModels) -> GeminiProvider:
    return GeminiProvider(SimpleNamespace(aio=SimpleNamespace(models=models)), "gemini-test")


async def test_generate_maps_roles_system_prompt_and_usage(
    provider: GeminiProvider, models: FakeModels
) -> None:
    messages = [Message("user", "hi"), Message("assistant", "hello"), Message("user", "again")]
    result = await provider.generate(messages, temperature=0.3, system="Be brief.")

    call = models.calls[0]
    assert call["model"] == "gemini-test"
    assert [c.role for c in call["contents"]] == ["user", "model", "user"]  # not "assistant"
    assert call["contents"][2].parts[0].text == "again"
    assert call["config"].system_instruction == "Be brief."
    assert call["config"].temperature == 0.3
    assert (result.text, result.input_tokens, result.output_tokens) == ("hello", 11, 7)


async def test_thinking_tokens_count_as_output(
    provider: GeminiProvider, models: FakeModels
) -> None:
    models.response = SimpleNamespace(text="x", usage_metadata=usage(5, 10, thoughts=30))
    result = await provider.generate([Message("user", "hi")], temperature=0)
    assert result.output_tokens == 40  # billed, so counted


async def test_stream_yields_text_then_a_final_usage_chunk(
    provider: GeminiProvider, models: FakeModels
) -> None:
    models.chunks = [
        SimpleNamespace(text="Hel", usage_metadata=None),
        SimpleNamespace(text="lo", usage_metadata=usage(9, 4)),
    ]
    chunks = [c async for c in provider.stream([Message("user", "hi")], temperature=0.5)]
    assert [c.text for c in chunks] == ["Hel", "lo", ""]
    assert (chunks[-1].input_tokens, chunks[-1].output_tokens) == (9, 4)


@pytest.mark.parametrize("method", ["json_mode", "json_schema"])
async def test_json_modes_request_json_and_read_the_text(
    provider: GeminiProvider, models: FakeModels, method: str
) -> None:
    models.response = SimpleNamespace(text=json.dumps(SAMPLE_INVOICE_DATA), usage_metadata=usage())
    result = await provider.extract(
        "invoice text",
        method=method,
        schema=Invoice,
        instructions="Extract.",  # type: ignore[arg-type]
    )
    config = models.calls[0]["config"]
    assert config.response_mime_type == "application/json"
    assert config.temperature == 0.0
    assert config.system_instruction == "Extract."
    # Only json_schema asks Gemini to ENFORCE the shape.
    assert (config.response_json_schema is not None) == (method == "json_schema")
    assert json.loads(result.text) == SAMPLE_INVOICE_DATA


async def test_tool_call_forces_the_function_and_returns_its_arguments(
    provider: GeminiProvider, models: FakeModels
) -> None:
    call = SimpleNamespace(args=dict(SAMPLE_INVOICE_DATA))
    part = SimpleNamespace(function_call=call)
    models.response = SimpleNamespace(
        text=None,
        usage_metadata=usage(),
        candidates=[SimpleNamespace(content=SimpleNamespace(parts=[part]))],
    )
    result = await provider.extract(
        "invoice text", method="tool_call", schema=Invoice, instructions="Extract."
    )
    config = models.calls[0]["config"]
    assert config.tools[0].function_declarations[0].name == TOOL_NAME
    assert config.tool_config.function_calling_config.allowed_function_names == [TOOL_NAME]
    assert json.loads(result.text) == SAMPLE_INVOICE_DATA


async def test_repair_call_replays_the_bad_answer_and_the_errors(
    provider: GeminiProvider, models: FakeModels
) -> None:
    models.response = SimpleNamespace(text="{}", usage_metadata=usage())
    await provider.extract(
        "invoice text",
        method="json_mode",
        schema=Invoice,
        instructions="Extract.",
        previous_output='{"total": "x"}',
        errors=["total: Input should be a valid number"],
    )
    contents = models.calls[0]["contents"]
    assert [c.role for c in contents] == ["user", "model", "user"]
    assert contents[1].parts[0].text == '{"total": "x"}'
    assert "total: Input should be a valid number" in contents[2].parts[0].text


def api_error(code: int, body: str = "SECRET-PROMPT-ECHO key=abc") -> errors.APIError:
    return errors.APIError(code, {"error": {"message": body}})


async def test_http_400_on_extract_means_method_not_supported(
    provider: GeminiProvider, models: FakeModels
) -> None:
    models.error = api_error(400)
    with pytest.raises(MethodNotSupported):
        await provider.extract("t", method="tool_call", schema=Invoice, instructions="x")


@pytest.mark.parametrize("code", [429, 500, 503])
async def test_other_failures_are_provider_errors_without_leaking_the_body(
    provider: GeminiProvider, models: FakeModels, code: int
) -> None:
    models.error = api_error(code)
    with pytest.raises(ProviderError) as info:
        await provider.generate([Message("user", "hi")], temperature=0)
    assert not isinstance(info.value, MethodNotSupported)
    assert "SECRET" not in str(info.value) and "abc" not in str(info.value)


async def test_stream_errors_are_provider_errors(
    provider: GeminiProvider, models: FakeModels
) -> None:
    models.error = api_error(503)
    with pytest.raises(ProviderError):
        _ = [c async for c in provider.stream([Message("user", "hi")], temperature=0)]
