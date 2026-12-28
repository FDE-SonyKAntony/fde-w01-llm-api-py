"""Structured extraction (PRD F4, ADR-0008).

    prompt (per method) -> LLM -> parse JSON -> validate with Pydantic `Invoice`
        -> if invalid: ONE repair call that sends the errors back
        -> business-rule checks (warnings) -> uniform envelope

At most two LLM calls, so cost and latency are bounded. Both are accounted for: usage and cost in
the response are the sum, and the ledger has one row per call (`extract`, `extract_repair`).
Only VALID results are cached (extraction runs at temperature 0).
"""

import json
import logging
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from pydantic import ValidationError

from app.config import Settings
from app.core.errors import ApiError
from app.llm.base import ExtractMethod, LLMProvider, LLMResult, MethodNotSupported, ProviderError
from app.schemas.chat import Usage
from app.schemas.extract import SCHEMA_VERSION, ExtractResponse, Invoice
from app.services.business_rules import check_invoice
from app.services.cache_keys import cache_key
from app.services.completion import CacheStatus
from app.services.extract_prompts import instructions_for
from app.services.pricing import compute_cost
from app.services.usage import UsageService
from app.store.base import ResponseCache

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ExtractOutcome:
    response: ExtractResponse
    cache_status: CacheStatus


def _validate(raw: str) -> tuple[Invoice | None, Any, list[str]]:
    """-> (invoice if valid, parsed JSON if it parsed at all, error messages)."""
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        return None, None, [f"Output is not valid JSON: {exc.msg} (line {exc.lineno})"]
    try:
        return Invoice.model_validate(parsed), parsed, []
    except ValidationError as exc:
        errors = [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()]
        return None, parsed, errors


class ExtractService:
    def __init__(
        self,
        settings: Settings,
        provider: LLMProvider,
        cache: ResponseCache,
        usage: UsageService,
    ) -> None:
        self._settings = settings
        self._provider = provider
        self._cache = cache
        self._usage = usage

    async def extract(
        self, *, user_id: str, request_id: str, text: str, method: ExtractMethod
    ) -> ExtractOutcome:
        started = time.perf_counter()
        provider = self._provider

        def elapsed_ms() -> int:
            return int((time.perf_counter() - started) * 1000)

        key = cache_key(
            route="extract",
            provider=provider.name,
            model=provider.model,
            temperature=0.0,
            input={"text": text, "method": method, "schema_version": SCHEMA_VERSION},
        )
        if (hit := await self._cache.get(key)) is not None:
            latency = elapsed_ms()
            await self._usage.record(
                user_id=user_id,
                request_id=request_id,
                route="extract",
                provider=provider.name,
                model=provider.model,
                llm_called=False,
                cache_hit=True,
                input_tokens=0,
                output_tokens=0,
                cost_usd=Decimal(0),
                latency_ms=latency,
                status_code=200,
            )
            stored = ExtractResponse.model_validate(hit)
            return ExtractOutcome(
                stored.model_copy(update={"cost_usd": 0.0, "latency_ms": latency}), "HIT"
            )

        instructions = instructions_for(method)
        first = await self._call(
            user_id, request_id, "extract", text, method, instructions, None, None
        )
        invoice, parsed, errors = _validate(first.text)
        calls = [first]

        repaired = False
        if errors:  # ONE repair attempt, sending the errors back (never a retry loop)
            second = await self._call(
                user_id,
                request_id,
                "extract_repair",
                text,
                method,
                instructions,
                first.text,
                errors,
            )
            calls.append(second)
            invoice, parsed, errors = _validate(second.text)
            repaired = not errors

        valid = invoice is not None
        input_tokens = sum(c.input_tokens for c in calls)
        output_tokens = sum(c.output_tokens for c in calls)
        cost = sum(
            (
                compute_cost(self._settings, provider.name, c.input_tokens, c.output_tokens)
                for c in calls
            ),
            Decimal(0),
        )
        response = ExtractResponse(
            data=(
                invoice.model_dump(by_alias=True, mode="json")
                if invoice is not None
                else (parsed if isinstance(parsed, dict) else None)
            ),
            valid=valid,
            method=method,
            repaired=repaired,
            errors=errors,
            warnings=check_invoice(invoice) if invoice is not None else [],
            usage=Usage(input_tokens=input_tokens, output_tokens=output_tokens),
            cost_usd=float(cost),
            latency_ms=elapsed_ms(),
        )
        if valid:  # never cache a failure
            await self._cache.set(
                key,
                response.model_dump(by_alias=True, mode="json"),
                self._settings.cache_ttl_seconds,
            )
        return ExtractOutcome(response, "MISS")

    async def _call(
        self,
        user_id: str,
        request_id: str,
        route: str,
        text: str,
        method: ExtractMethod,
        instructions: str,
        previous_output: str | None,
        errors: list[str] | None,
    ) -> LLMResult:
        provider = self._provider
        started = time.perf_counter()
        try:
            result = await provider.extract(
                text,
                method=method,
                schema=Invoice,
                instructions=instructions,
                previous_output=previous_output,
                errors=errors,
            )
        except ProviderError as exc:
            logger.exception("LLM provider failed on route %s", route)
            await self._usage.record(
                user_id=user_id,
                request_id=request_id,
                route=route,
                provider=provider.name,
                model=provider.model,
                llm_called=True,
                cache_hit=False,
                input_tokens=0,
                output_tokens=0,
                cost_usd=Decimal(0),
                latency_ms=int((time.perf_counter() - started) * 1000),
                status_code=422 if isinstance(exc, MethodNotSupported) else 502,
            )
            if isinstance(exc, MethodNotSupported):
                raise ApiError(
                    422,
                    "method_not_supported",
                    f"The {provider.name} provider does not support the {method!r} method",
                ) from None
            raise ApiError(502, "upstream_error", "The LLM provider failed") from None

        await self._usage.record(
            user_id=user_id,
            request_id=request_id,
            route=route,
            provider=provider.name,
            model=provider.model,
            llm_called=True,
            cache_hit=False,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            cost_usd=compute_cost(
                self._settings, provider.name, result.input_tokens, result.output_tokens
            ),
            latency_ms=result.latency_ms,
            status_code=200,
        )
        return result
