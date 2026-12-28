"""F6 — GET /admin/usage (AC12, AC13; ADR-0006)."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from fastapi import FastAPI

from app.db.models import UsageEvent
from app.services.usage_report import percentile
from tests.helpers import bearer, login, post_chat


async def user_id(api: httpx.AsyncClient, token: str) -> str:
    return (await api.get("/_probe/whoami", headers=bearer(token))).json()["id"]


async def add_event(app: FastAPI, **overrides: object) -> None:
    values: dict[str, object] = {
        "request_id": "r",
        "route": "chat",
        "provider": "gemini",
        "model": "gemini-3.5-flash-lite",
        "llm_called": True,
        "cache_hit": False,
        "input_tokens": 100,
        "output_tokens": 200,
        "cost_usd": Decimal("0.0001"),
        "latency_ms": 1000,
        "status_code": 200,
    }
    values.update(overrides)
    async with app.state.session_factory() as session:
        session.add(UsageEvent(**values))
        await session.commit()


# ------------------------------------------------------------------ percentile math


@pytest.mark.parametrize(
    ("values", "fraction", "expected"),
    [
        ([], 0.5, 0.0),
        ([7], 0.95, 7.0),
        ([10, 20], 0.5, 15.0),
        ([1, 2, 3, 4, 5], 0.5, 3.0),
        ([1, 2, 3, 4], 0.5, 2.5),
        (list(range(1, 101)), 0.95, 95.05),  # interpolated between 95 and 96
        ([5, 1, 3], 0.5, 3.0),  # unsorted input
    ],
)
def test_percentile_uses_linear_interpolation(
    values: list[int], fraction: float, expected: float
) -> None:
    assert percentile(values, fraction) == pytest.approx(expected)


# ------------------------------------------------------------------ authorization (AC12)


async def test_ac12_only_admin_may_read_usage(api: httpx.AsyncClient) -> None:
    assert (await api.get("/admin/usage")).status_code == 401
    for username in ("alice", "viewer"):
        token = await login(api, username)
        response = await api.get("/admin/usage", headers=bearer(token))
        assert response.status_code == 403
        assert response.json() == {
            "error": "insufficient_scope",
            "error_description": "Requires scope: admin",
        }
    admin = await login(api, "admin")
    assert (await api.get("/admin/usage", headers=bearer(admin))).status_code == 200


async def test_an_empty_ledger_gives_an_empty_report(api: httpx.AsyncClient) -> None:
    admin = await login(api, "admin")
    body = (await api.get("/admin/usage", headers=bearer(admin))).json()
    assert body == {"windowHours": 24, "byUser": [], "byModel": []}


# ------------------------------------------------------------------ the report (AC13)


async def test_ac13_calls_equal_the_number_of_llm_calls(api: httpx.AsyncClient) -> None:
    alice, admin = await login(api, "alice"), await login(api, "admin")
    for _ in range(3):
        await post_chat(api, alice, temperature=0.7)  # 3 real LLM calls (never cached)
    await post_chat(api, admin, temperature=0.7)  # 1 more, another user

    body = (await api.get("/admin/usage", headers=bearer(admin))).json()
    by_user = {g["key"]: g for g in body["byUser"]}
    assert by_user["alice"]["calls"] == 3
    assert by_user["admin"]["calls"] == 1
    assert body["byModel"][0]["key"] == "mock/mock-1"
    assert body["byModel"][0]["calls"] == 4
    assert set(by_user["alice"]) == {
        "key", "calls", "inputTokens", "outputTokens", "costUsd", "p50LatencyMs", "p95LatencyMs",
    }  # fmt: skip


async def test_cache_hits_and_replays_are_not_llm_calls(api: httpx.AsyncClient) -> None:
    alice, admin = await login(api, "alice"), await login(api, "admin")
    for _ in range(5):
        await post_chat(api, alice, temperature=0)  # 1 miss + 4 hits
    body = (await api.get("/admin/usage", headers=bearer(admin))).json()
    assert body["byUser"][0]["key"] == "alice"
    assert body["byUser"][0]["calls"] == 1


async def test_tokens_and_cost_match_the_ledger(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    admin = await login(api, "admin")
    me = await user_id(api, admin)
    for latency, cost in [(100, "0.0001"), (200, "0.0002"), (300, "0.0003")]:
        await add_event(seeded_app, user_id=me, latency_ms=latency, cost_usd=Decimal(cost))

    group = (await api.get("/admin/usage", headers=bearer(admin))).json()["byUser"][0]
    assert group["calls"] == 3
    assert group["inputTokens"] == 300
    assert group["outputTokens"] == 600
    assert group["costUsd"] == pytest.approx(0.0006)
    assert group["p50LatencyMs"] == 200.0
    assert group["p95LatencyMs"] == 290.0  # 200 + 0.9 * (300 - 200)


async def test_the_window_filters_old_rows(api: httpx.AsyncClient, seeded_app: FastAPI) -> None:
    admin = await login(api, "admin")
    me = await user_id(api, admin)
    await add_event(seeded_app, user_id=me)
    await add_event(seeded_app, user_id=me, created_at=datetime.now(UTC) - timedelta(hours=30))

    day = (await api.get("/admin/usage", headers=bearer(admin))).json()
    week = (await api.get("/admin/usage?windowHours=168", headers=bearer(admin))).json()
    assert (day["windowHours"], day["byUser"][0]["calls"]) == (24, 1)
    assert (week["windowHours"], week["byUser"][0]["calls"]) == (168, 2)


async def test_window_hours_is_validated(api: httpx.AsyncClient) -> None:
    admin = await login(api, "admin")
    for bad in (0, -1, 24 * 30 + 1):
        response = await api.get(f"/admin/usage?windowHours={bad}", headers=bearer(admin))
        assert response.status_code == 422


async def test_groups_are_sorted_by_calls_and_split_by_model(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    admin = await login(api, "admin")
    me = await user_id(api, admin)
    for _ in range(2):
        await add_event(seeded_app, user_id=me, model="gemini-3.5-flash-lite")
    await add_event(seeded_app, user_id=me, model="other-model")

    models = (await api.get("/admin/usage", headers=bearer(admin))).json()["byModel"]
    assert [(m["key"], m["calls"]) for m in models] == [
        ("gemini/gemini-3.5-flash-lite", 2),
        ("gemini/other-model", 1),
    ]


async def test_failed_and_cancelled_calls_still_count_as_llm_calls(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    admin = await login(api, "admin")
    me = await user_id(api, admin)
    await add_event(seeded_app, user_id=me, status_code=502, input_tokens=0, output_tokens=0)
    await add_event(seeded_app, user_id=me, status_code=499)
    assert (await api.get("/admin/usage", headers=bearer(admin))).json()["byUser"][0]["calls"] == 2


async def test_admin_usage_is_not_rate_limited(api: httpx.AsyncClient) -> None:
    admin = await login(api, "admin")
    for _ in range(25):
        assert (await api.get("/admin/usage", headers=bearer(admin))).status_code == 200
