"""`GET /admin/usage` aggregation (PRD F6, ADR-0006).

Only ledger rows with `llm_called = true` inside the window count: cache hits and idempotent
replays cost nothing and are not LLM calls. Percentiles are computed in Python with linear
interpolation (so values like 1379.9 are expected) rather than with Postgres `percentile_cont`:
that way SQLite and Postgres report identical numbers (ADR-0006).
"""

import math
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import UsageEvent, User
from app.schemas.admin import UsageGroup, UsageReport


def percentile(values: Sequence[int | float], fraction: float) -> float:
    """Linear interpolation between closest ranks (the common 'inclusive' definition)."""
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower, upper = math.floor(position), math.ceil(position)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def _group(key: str, rows: list[tuple[UsageEvent, str]]) -> UsageGroup:
    latencies = [event.latency_ms for event, _ in rows]
    return UsageGroup(
        key=key,
        calls=len(rows),
        input_tokens=sum(event.input_tokens for event, _ in rows),
        output_tokens=sum(event.output_tokens for event, _ in rows),
        cost_usd=float(sum((event.cost_usd for event, _ in rows), Decimal(0))),
        p50_latency_ms=round(percentile(latencies, 0.50), 1),
        p95_latency_ms=round(percentile(latencies, 0.95), 1),
    )


class UsageReportService:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def report(self, window_hours: int) -> UsageReport:
        cutoff = datetime.now(UTC) - timedelta(hours=window_hours)
        async with self._session_factory() as session:
            result = await session.execute(
                select(UsageEvent, User.username)
                .join(User, User.id == UsageEvent.user_id)
                .where(UsageEvent.llm_called.is_(True), UsageEvent.created_at >= cutoff)
            )
            rows: list[tuple[UsageEvent, str]] = [(event, name) for event, name in result.all()]

        by_user: dict[str, list[tuple[UsageEvent, str]]] = defaultdict(list)
        by_model: dict[str, list[tuple[UsageEvent, str]]] = defaultdict(list)
        for event, username in rows:
            by_user[username].append((event, username))
            by_model[f"{event.provider}/{event.model}"].append((event, username))

        def groups(buckets: dict[str, list[tuple[UsageEvent, str]]]) -> list[UsageGroup]:
            built = [_group(key, bucket) for key, bucket in buckets.items()]
            return sorted(built, key=lambda g: (-g.calls, g.key))

        return UsageReport(
            window_hours=window_hours, by_user=groups(by_user), by_model=groups(by_model)
        )
