from app.schemas.base import CamelModel


class UsageGroup(CamelModel):
    key: str  # a username, or "provider/model"
    calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: float
    p50_latency_ms: float
    p95_latency_ms: float


class UsageReport(CamelModel):
    window_hours: int
    by_user: list[UsageGroup]
    by_model: list[UsageGroup]
