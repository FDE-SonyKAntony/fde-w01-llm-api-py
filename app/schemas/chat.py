from pydantic import Field

from app.schemas.base import CamelModel


class ChatRequest(CamelModel):
    prompt: str = Field(min_length=1, max_length=20_000)
    # Default 0 = deterministic and cacheable. Gemini accepts 0..2.
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)


class Usage(CamelModel):
    input_tokens: int
    output_tokens: int


class ChatResponse(CamelModel):
    id: str
    text: str
    provider: str
    model: str
    temperature: float
    cached: bool
    usage: Usage
    cost_usd: float
    latency_ms: int
