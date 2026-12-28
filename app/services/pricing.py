"""Cost of one LLM call: `input_tokens x input_price + output_tokens x output_price`.

M3 reads the two prices from the environment (USD per 1M tokens). A per-model table can replace
this later without touching callers. The mock provider is free.
"""

from decimal import Decimal

from app.config import Settings

_PER_MILLION = Decimal(1_000_000)
_PRECISION = Decimal("0.00000001")  # matches Numeric(18, 8) in the usage ledger


def compute_cost(
    settings: Settings, provider_name: str, input_tokens: int, output_tokens: int
) -> Decimal:
    if provider_name == "mock":
        return Decimal(0)
    cost = (
        Decimal(input_tokens) * Decimal(str(settings.price_input_per_mtok))
        + Decimal(output_tokens) * Decimal(str(settings.price_output_per_mtok))
    ) / _PER_MILLION
    return cost.quantize(_PRECISION)
