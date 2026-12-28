"""F4 — POST /extract: three methods, validation, one repair, warnings (AC11; ADR-0008)."""

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.db.models import UsageEvent
from app.llm.mock import MockProvider
from app.samples import SAMPLE_INVOICE_DATA, SAMPLE_INVOICE_TEXT
from tests.helpers import bearer, login, post_extract

METHODS = ["json_mode", "json_schema", "tool_call"]


def provider_of(app: FastAPI) -> MockProvider:
    assert isinstance(app.state.provider, MockProvider)
    return app.state.provider


async def ledger(app: FastAPI) -> list[UsageEvent]:
    async with app.state.session_factory() as session:
        return list((await session.scalars(select(UsageEvent).order_by(UsageEvent.id))).all())


@pytest.mark.parametrize("method", METHODS)
async def test_ac11_the_reference_invoice_is_valid_with_every_method(
    api: httpx.AsyncClient, method: str
) -> None:
    token = await login(api, "alice")
    response = await post_extract(api, token, SAMPLE_INVOICE_TEXT, method)

    assert response.status_code == 200
    body = response.json()
    assert body["valid"] is True
    assert body["method"] == method
    assert body["repaired"] is False
    assert body["errors"] == []
    assert body["warnings"] == []
    assert body["data"] == SAMPLE_INVOICE_DATA  # numbers match; date normalised to ISO
    assert body["data"]["invoiceDate"] == "2026-11-03"
    assert body["data"]["total"] == 9263


async def test_the_envelope_has_the_documented_fields(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    body = (await post_extract(api, token, SAMPLE_INVOICE_TEXT)).json()
    assert set(body) == {
        "data", "valid", "method", "repaired", "errors", "warnings",
        "usage", "costUsd", "latencyMs",
    }  # fmt: skip
    assert set(body["usage"]) == {"inputTokens", "outputTokens"}
    assert body["usage"]["inputTokens"] > 0


async def test_method_defaults_to_json_schema(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    response = await api.post("/extract", json={"text": SAMPLE_INVOICE_TEXT}, headers=bearer(token))
    assert response.json()["method"] == "json_schema"


# ------------------------------------------------------------------ caching


async def test_extraction_is_cached_per_text_and_method(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    first = await post_extract(api, token, SAMPLE_INVOICE_TEXT, "json_schema")
    again = await post_extract(api, token, SAMPLE_INVOICE_TEXT, "json_schema")
    other_method = await post_extract(api, token, SAMPLE_INVOICE_TEXT, "tool_call")

    assert [r.headers["x-cache"] for r in (first, again, other_method)] == ["MISS", "HIT", "MISS"]
    assert provider_of(seeded_app).extract_calls == 2
    assert again.json()["data"] == first.json()["data"]
    assert again.json()["costUsd"] == 0


async def test_a_failed_extraction_is_never_cached(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    provider_of(seeded_app).break_next_extract(times=2)
    assert (await post_extract(api, token, SAMPLE_INVOICE_TEXT)).json()["valid"] is False
    retry = await post_extract(api, token, SAMPLE_INVOICE_TEXT)
    assert retry.headers["x-cache"] == "MISS"
    assert retry.json()["valid"] is True


# ------------------------------------------------------------------ validate -> one repair


@pytest.mark.parametrize("kind", ["malformed", "invalid"])
async def test_a_bad_first_answer_is_repaired_with_one_extra_call(
    api: httpx.AsyncClient, seeded_app: FastAPI, kind: str
) -> None:
    provider_of(seeded_app).break_next_extract(times=1, kind=kind)  # type: ignore[arg-type]
    token = await login(api, "alice")
    body = (await post_extract(api, token, SAMPLE_INVOICE_TEXT)).json()

    assert body["valid"] is True
    assert body["repaired"] is True
    assert body["errors"] == []
    assert body["data"] == SAMPLE_INVOICE_DATA
    assert provider_of(seeded_app).extract_calls == 2  # the original + exactly one repair


async def test_usage_and_cost_include_the_repair_call_and_both_are_ledgered(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    token = await login(api, "alice")
    clean = (await post_extract(api, token, SAMPLE_INVOICE_TEXT, "json_mode")).json()
    provider_of(seeded_app).break_next_extract(times=1)
    # Same method and (cache-distinct) near-identical text: the only difference is the repair call.
    repaired = (await post_extract(api, token, SAMPLE_INVOICE_TEXT + "\n", "json_mode")).json()

    assert repaired["usage"]["inputTokens"] > clean["usage"]["inputTokens"]  # two calls' worth
    rows = await ledger(seeded_app)
    assert [(r.route, r.llm_called) for r in rows] == [
        ("extract", True),
        ("extract", True),
        ("extract_repair", True),
    ]
    assert sum(r.input_tokens for r in rows[1:]) == repaired["usage"]["inputTokens"]
    assert sum(r.output_tokens for r in rows[1:]) == repaired["usage"]["outputTokens"]


async def test_when_the_repair_fails_too_the_result_is_invalid_with_errors(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    provider_of(seeded_app).break_next_extract(times=2, kind="invalid")
    token = await login(api, "alice")
    response = await post_extract(api, token, SAMPLE_INVOICE_TEXT)

    assert response.status_code == 200  # a result, not a server error
    body = response.json()
    assert body["valid"] is False
    assert body["repaired"] is False
    assert any("invoiceDate" in e for e in body["errors"])
    assert any("total" in e for e in body["errors"])
    assert body["warnings"] == []
    assert provider_of(seeded_app).extract_calls == 2  # never a retry loop


async def test_malformed_json_that_stays_malformed_reports_data_null(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    provider_of(seeded_app).break_next_extract(times=2, kind="malformed")
    token = await login(api, "alice")
    body = (await post_extract(api, token, SAMPLE_INVOICE_TEXT)).json()
    assert body["valid"] is False
    assert body["data"] is None
    assert "not valid JSON" in body["errors"][0]


async def test_text_that_is_not_an_invoice_is_invalid_not_invented(
    api: httpx.AsyncClient,
) -> None:
    token = await login(api, "alice")
    body = (await post_extract(api, token, "Hello, how are you today?")).json()
    assert body["valid"] is False
    assert body["errors"]
    assert body["data"] == {}  # nothing was made up


# ------------------------------------------------------------------ business rules -> warnings


async def test_arithmetic_mistakes_are_warnings_not_failures(api: httpx.AsyncClient) -> None:
    wrong = SAMPLE_INVOICE_TEXT.replace("Subtotal: 7850", "Subtotal: 7000").replace(
        "Total: 9263", "Total: 9999"
    )
    token = await login(api, "alice")
    body = (await post_extract(api, token, wrong)).json()

    assert body["valid"] is True  # the shape is right...
    assert body["repaired"] is False  # ...and warnings are never repaired
    assert body["data"]["subtotal"] == 7000
    assert len(body["warnings"]) == 2
    assert "Subtotal 7000.00 does not equal the sum of line items 7850.00" in body["warnings"][0]
    assert "Total 9999.00 does not equal subtotal + tax 8413.00" in body["warnings"][1]


# ------------------------------------------------------------------ pipeline & errors


async def test_unsupported_method_is_422_method_not_supported(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    provider_of(seeded_app).unsupported_methods.add("tool_call")
    token = await login(api, "alice")
    response = await post_extract(api, token, SAMPLE_INVOICE_TEXT, "tool_call")
    assert response.status_code == 422
    assert response.json()["error"] == "method_not_supported"
    assert "tool_call" in response.json()["error_description"]


async def test_provider_failure_is_502(api: httpx.AsyncClient, seeded_app: FastAPI) -> None:
    provider_of(seeded_app).fail_next()
    token = await login(api, "alice")
    response = await post_extract(api, token, SAMPLE_INVOICE_TEXT)
    assert response.status_code == 502
    assert response.json()["error"] == "upstream_error"
    assert "scripted" not in response.text


async def test_rejected_requests_never_reach_the_llm(
    api: httpx.AsyncClient, seeded_app: FastAPI
) -> None:
    no_token = await api.post("/extract", json={"text": "x"})
    viewer = await post_extract(api, await login(api, "viewer"), SAMPLE_INVOICE_TEXT)
    alice = await login(api, "alice")
    bad_method = await api.post(
        "/extract", json={"text": "x", "method": "magic"}, headers=bearer(alice)
    )
    empty = await api.post("/extract", json={"text": ""}, headers=bearer(alice))

    assert [r.status_code for r in (no_token, viewer, bad_method, empty)] == [401, 403, 422, 422]
    assert provider_of(seeded_app).extract_calls == 0


async def test_extract_is_rate_limited(api: httpx.AsyncClient) -> None:
    token = await login(api, "alice")
    first = await post_extract(api, token, SAMPLE_INVOICE_TEXT)
    assert first.headers["ratelimit-limit"] == "20"
    assert first.headers["ratelimit-remaining"] == "19"
    for _ in range(19):
        await post_extract(api, token, SAMPLE_INVOICE_TEXT)
    rejected = await post_extract(api, token, SAMPLE_INVOICE_TEXT)
    assert rejected.status_code == 429
    assert rejected.headers["retry-after"] == "3"
