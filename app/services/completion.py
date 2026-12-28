"""The shared non-streaming LLM step: cache -> call -> cost -> usage ledger.

Steps 5-7 of the request pipeline (architecture §3). Auth, scope and rate limit (steps 1-3) are
FastAPI dependencies that already ran; idempotency (step 4) arrives in M5. Used by `/chat` now
and by conversations and `/extract` later, so the caching and accounting rules live in one place.
"""

import logging
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from app.config import Settings
from app.core.errors import ApiError
from app.llm.base import LLMProvider, Message, ProviderError
from app.services.cache_keys import SYSTEM_PROMPT, cache_key
from app.services.pricing import compute_cost
from app.services.usage import UsageService
from app.store.base import ResponseCache

logger = logging.getLogger(__name__)

CacheStatus = Literal["HIT", "MISS", "BYPASS"]


@dataclass(frozen=True)
class Completion:
    text: str
    provider: str
    model: str
    temperature: float
    cache_status: CacheStatus
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal  # what THIS request cost: zero for a cache hit
    latency_ms: int

    @property
    def cached(self) -> bool:
        return self.cache_status == "HIT"


class CompletionService:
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

    async def complete(
        self,
        *,
        user_id: str,
        request_id: str,
        route: str,
        messages: list[Message],
        temperature: float,
        cache_input: Any,
    ) -> Completion:
        started = time.perf_counter()
        provider = self._provider

        def elapsed_ms() -> int:
            return int((time.perf_counter() - started) * 1000)

        # ADR-0009: only temperature 0 means "give me the deterministic answer".
        cacheable = temperature == 0
        key = (
            cache_key(
                route=route,
                provider=provider.name,
                model=provider.model,
                temperature=temperature,
                input=cache_input,
            )
            if cacheable
            else None
        )

        if key is not None and (hit := await self._cache.get(key)) is not None:
            latency = elapsed_ms()
            await self._usage.record(
                user_id=user_id,
                request_id=request_id,
                route=route,
                provider=hit["provider"],
                model=hit["model"],
                llm_called=False,
                cache_hit=True,
                input_tokens=0,
                output_tokens=0,
                cost_usd=Decimal(0),
                latency_ms=latency,
                status_code=200,
            )
            return Completion(
                text=hit["text"],
                provider=hit["provider"],
                model=hit["model"],
                temperature=temperature,
                cache_status="HIT",
                input_tokens=hit["input_tokens"],
                output_tokens=hit["output_tokens"],
                cost_usd=Decimal(0),
                latency_ms=latency,
            )

        try:
            result = await provider.generate(
                messages, temperature=temperature, system=SYSTEM_PROMPT
            )
        except ProviderError:
            # Log the real cause; the client only ever sees a generic 502 (never upstream detail).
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
                latency_ms=elapsed_ms(),
                status_code=502,
            )
            raise ApiError(502, "upstream_error", "The LLM provider failed") from None

        cost = compute_cost(
            self._settings, provider.name, result.input_tokens, result.output_tokens
        )
        latency = elapsed_ms()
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
            cost_usd=cost,
            latency_ms=latency,
            status_code=200,
        )
        if key is not None:
            await self._cache.set(
                key,
                {
                    "text": result.text,
                    "provider": provider.name,
                    "model": provider.model,
                    "input_tokens": result.input_tokens,
                    "output_tokens": result.output_tokens,
                },
                self._settings.cache_ttl_seconds,
            )
        return Completion(
            text=result.text,
            provider=provider.name,
            model=provider.model,
            temperature=temperature,
            cache_status="MISS" if cacheable else "BYPASS",
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            cost_usd=cost,
            latency_ms=latency,
        )
