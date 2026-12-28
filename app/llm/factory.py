"""Pick the provider once at startup from `LLM_PROVIDER` (ADR-0011)."""

from app.config import Settings
from app.llm.base import LLMProvider
from app.llm.mock import MockProvider


def create_provider(settings: Settings) -> LLMProvider:
    if settings.llm_provider == "mock":
        return MockProvider(stream_delay_ms=settings.mock_stream_delay_ms)
    # Settings already guarantees GEMINI_API_KEY is present. Imported lazily so mock-only runs
    # (and every test) never load the Google SDK.
    from app.llm.gemini import GeminiProvider, make_client

    assert settings.gemini_api_key is not None
    return GeminiProvider(make_client(settings.gemini_api_key), settings.gemini_model)
