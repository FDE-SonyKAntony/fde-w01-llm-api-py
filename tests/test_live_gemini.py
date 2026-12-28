"""Contract tests against the REAL Gemini API. Skipped unless GEMINI_API_KEY is set.

    uv run pytest -m live

They spend a few free-tier tokens. Run them before a demo to confirm the key, the model name and
all three extraction methods still work (model names and structured-output support do change).
"""

import os

import pytest

from app.llm.base import Message, MethodNotSupported
from app.llm.gemini import GeminiProvider, make_client
from app.samples import SAMPLE_INVOICE_DATA, SAMPLE_INVOICE_TEXT
from app.schemas.extract import Invoice
from app.services.extract import _validate
from app.services.extract_prompts import instructions_for

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not os.environ.get("GEMINI_API_KEY"), reason="GEMINI_API_KEY not set"),
]


@pytest.fixture
def provider() -> GeminiProvider:
    return GeminiProvider(
        make_client(os.environ["GEMINI_API_KEY"]),
        os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite"),
    )


async def test_generate(provider: GeminiProvider) -> None:
    result = await provider.generate(
        [Message("user", "Reply with the single word: pong")], temperature=0
    )
    assert "pong" in result.text.lower()
    assert result.input_tokens > 0 and result.output_tokens > 0


async def test_stream(provider: GeminiProvider) -> None:
    chunks = [
        c async for c in provider.stream([Message("user", "Count from 1 to 5.")], temperature=0)
    ]
    assert "".join(c.text for c in chunks).strip()
    assert chunks[-1].output_tokens


@pytest.mark.parametrize("method", ["json_mode", "json_schema", "tool_call"])
async def test_extract_reference_invoice(provider: GeminiProvider, method: str) -> None:
    try:
        result = await provider.extract(
            SAMPLE_INVOICE_TEXT,
            method=method,  # type: ignore[arg-type]
            schema=Invoice,
            instructions=instructions_for(method),  # type: ignore[arg-type]
        )
    except MethodNotSupported:
        pytest.skip(f"model does not support {method}")
    invoice, _, problems = _validate(result.text)
    assert not problems, problems
    assert invoice is not None
    assert invoice.model_dump(by_alias=True, mode="json") == SAMPLE_INVOICE_DATA
