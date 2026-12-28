"""Method-specific instructions for `/extract` (ADR-0008)."""

import json

from app.llm.base import ExtractMethod
from app.schemas.extract import Invoice

BASE = (
    "You extract structured data from invoice text. Return ONLY a JSON object, no prose and no "
    "markdown. Dates must be ISO 8601 (YYYY-MM-DD). currency is a 3-letter ISO 4217 code in upper "
    "case. All amounts are plain numbers: no currency symbols, no thousands separators. "
    "quantity and unitPrice are per line item; subtotal is the sum of the line items before tax. "
    "Never invent values that are not in the text."
)

TOOL_NAME = "record_invoice"


def instructions_for(method: ExtractMethod) -> str:
    if method == "json_mode":
        # The API only guarantees valid JSON, so the shape must be spelled out in the prompt.
        schema = json.dumps(Invoice.model_json_schema(by_alias=True), indent=2)
        return f"{BASE}\n\nThe JSON object must match this JSON Schema exactly:\n{schema}"
    if method == "tool_call":
        return f"{BASE}\n\nCall the function `{TOOL_NAME}` with the extracted invoice."
    return BASE  # json_schema: the provider enforces the shape, the prompt stays short
