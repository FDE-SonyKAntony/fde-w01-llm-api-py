"""Structured extraction models (PRD F4, ADR-0008).

`Invoice` is the single source of truth: it generates the JSON Schema sent to the provider
(`json_schema`, `tool_call`) AND validates the output of all three methods.
"""

from datetime import date
from typing import Literal

from pydantic import Field

from app.llm.base import ExtractMethod
from app.schemas.base import CamelModel
from app.schemas.chat import Usage

# Part of the cache key: bump when the Invoice model changes so old cached answers are not served.
SCHEMA_VERSION = 1

Number = int | float


class LineItem(CamelModel):
    description: str = Field(min_length=1)
    quantity: Number = Field(gt=0)
    unit_price: Number = Field(ge=0)


class Invoice(CamelModel):
    invoice_number: str = Field(min_length=1)
    vendor_name: str = Field(min_length=1)
    invoice_date: date  # normalised to ISO 8601: 2026-11-03
    currency: str = Field(pattern=r"^[A-Z]{3}$")  # ISO 4217, e.g. INR
    line_items: list[LineItem] = Field(min_length=1)
    subtotal: Number = Field(ge=0)
    tax: Number = Field(ge=0)
    total: Number = Field(ge=0)


class ExtractRequest(CamelModel):
    text: str = Field(min_length=1, max_length=50_000)
    method: ExtractMethod = "json_schema"  # ADR-0008: the strongest guarantee where supported


class ExtractResponse(CamelModel):
    data: dict | None  # type: ignore[type-arg]
    valid: bool
    method: Literal["json_mode", "json_schema", "tool_call"]
    repaired: bool
    errors: list[str]
    warnings: list[str]
    usage: Usage
    cost_usd: float
    latency_ms: int
