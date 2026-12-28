"""Pick the provider once at startup from `LLM_PROVIDER` (ADR-0011)."""

from app.config import Settings
from app.llm.base import LLMProvider
from app.llm.mock import MockProvider


def create_provider(settings: Settings) -> LLMProvider:
    if settings.llm_provider == "mock":
        return MockProvider(stream_delay_ms=settings.mock_stream_delay_ms)
    # GeminiProvider is added in M7; Settings already guarantees GEMINI_API_KEY is present.
    raise NotImplementedError(f"LLM_PROVIDER={settings.llm_provider!r} is not implemented yet")
