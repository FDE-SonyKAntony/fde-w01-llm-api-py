"""The usage ledger: one `usage_events` row per LLM-route request (PRD F6, NFR "Cost visibility").

`llm_called=False` rows (cache hits, replays) cost nothing and are not counted as LLM calls by
the admin report. A ledger write failure is logged but never fails the request: the user
already got (and we already paid for) the answer.
"""

import logging
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import UsageEvent

logger = logging.getLogger(__name__)


class UsageService:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def record(
        self,
        *,
        user_id: str,
        request_id: str,
        route: str,
        provider: str,
        model: str,
        llm_called: bool,
        cache_hit: bool,
        input_tokens: int,
        output_tokens: int,
        cost_usd: Decimal,
        latency_ms: int,
        status_code: int,
    ) -> None:
        try:
            async with self._session_factory() as session:
                session.add(
                    UsageEvent(
                        user_id=user_id,
                        request_id=request_id,
                        route=route,
                        provider=provider,
                        model=model,
                        llm_called=llm_called,
                        cache_hit=cache_hit,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        cost_usd=cost_usd,
                        latency_ms=latency_ms,
                        status_code=status_code,
                    )
                )
                await session.commit()
        except Exception:
            logger.exception("failed to record usage event for route %s", route)
