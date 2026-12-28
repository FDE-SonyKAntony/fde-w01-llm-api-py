"""The console's decisions (app/ui/model.py): pure functions, no browser needed (PRD F7)."""

from datetime import datetime

import pytest

from app.ui.model import (
    ChatStats,
    LogEntry,
    Source,
    burst_summary,
    conversation_label,
    describe_source,
    explain_failure,
    group_entries,
    short_path,
    summarize_admin,
    summarize_extract,
    title_from_message,
)

NOW = datetime(2026, 12, 28, 13, 41, 0)


def entry(
    status: int, headers: dict[str, str], ms: int = 10, request: str = "POST /chat"
) -> LogEntry:
    return LogEntry(NOW, request, status, describe_source(status, headers), ms, headers)


@pytest.mark.parametrize(
    ("status", "headers", "label", "kind"),
    [
        (200, {}, "no LLM", "no_llm"),
        (200, {"X-Cache": "HIT"}, "cache hit", "cache_hit"),
        (200, {"x-cache": "MISS"}, "LLM · miss", "miss"),
        (200, {"x-cache": "BYPASS"}, "LLM · no cache", "no_cache"),
        (200, {"content-type": "text/event-stream; charset=utf-8"}, "LLM · stream", "stream"),
        (200, {"x-cache": "MISS", "idempotent-replayed": "true"}, "replay", "replay"),
        (401, {}, "rejected", "rejected"),
        (429, {"x-cache": "HIT"}, "rejected", "rejected"),
        (502, {}, "error", "error"),
        (0, {}, "no response", "error"),
    ],
)
def test_source_pill(status: int, headers: dict[str, str], label: str, kind: str) -> None:
    assert describe_source(status, headers) == Source(label, kind)


def test_short_path_compacts_conversation_urls() -> None:
    assert short_path("/conversations/01JABCDEF/messages") == "/conv…/messages"
    assert short_path("/conversations/01JABCDEF/messages?limit=5") == "/conv…/messages"
    assert short_path("/conversations") == "/conversations"
    assert short_path("/chat") == "/chat"


def test_consecutive_identical_rows_collapse_into_one_with_a_count() -> None:
    rows = [entry(200, {"x-cache": "HIT"}, ms=m) for m in (2, 4, 6)] + [entry(429, {}, ms=1)]
    grouped = group_entries(rows)
    assert [(g.label, g.status) for g in grouped] == [("POST /chat ×3", 200), ("POST /chat", 429)]
    assert grouped[0].ms == 4  # the average


def test_different_sources_are_not_merged() -> None:
    rows = [entry(200, {"x-cache": "MISS"}), entry(200, {"x-cache": "HIT"})]
    assert len(group_entries(rows)) == 2


def test_chat_stats_count_only_successes_and_report_the_hit_rate() -> None:
    stats = ChatStats()
    for status, cache in [(200, "MISS"), (200, "HIT"), (200, "HIT"), (429, "")]:
        stats.record(status, describe_source(status, {"x-cache": cache}))
    assert stats.summary() == "3 chats · 1 LLM calls · 2 cache hits (67%)"
    assert ChatStats().summary() == "0 chats · 0 LLM calls · 0 cache hits (0%)"


def test_burst_summary_matches_the_mockup_format() -> None:
    rows = [entry(200, {"x-cache": "MISS"})]
    rows += [entry(200, {"x-cache": "HIT"}) for _ in range(19)]
    rows += [entry(429, {}) for _ in range(5)]
    assert burst_summary(rows) == "1 LLM · 19 hits · 5 × 429"


def test_failure_hints_are_human_readable() -> None:
    forbidden = {"error": "insufficient_scope", "error_description": "Requires scope: chat:write"}
    assert explain_failure(200, {}, {}, "alice") is None
    assert explain_failure(403, forbidden, {}, "viewer") == (
        "Not allowed: viewer lacks the 'chat:write' scope."
    )
    assert "log in" in (explain_failure(401, {}, {}, None) or "")
    assert explain_failure(429, {}, {"retry-after": "3"}, "a") == "Rate limited — retry in 3 s."
    assert "new key" in (explain_failure(422, {"error": "idempotency_key_mismatch"}, {}, "a") or "")
    assert "running" in (explain_failure(0, {}, {}, "a") or "")


def test_extract_summary() -> None:
    ok = {"valid": True, "data": {"total": 9263, "currency": "INR"}, "repaired": False}
    assert summarize_extract(ok, False) == (True, "total 9263 INR · repaired: false")
    assert summarize_extract({**ok, "repaired": True, "warnings": ["x"]}, True) == (
        True,
        "total 9263 INR · repaired: true · 1 warning(s) · replayed",
    )
    valid, text = summarize_extract({"valid": False, "errors": ["total: bad"]}, False)
    assert not valid and text.startswith("1 error(s): total: bad")


def test_admin_summary() -> None:
    group = {
        "key": "admin", "calls": 3, "inputTokens": 400, "outputTokens": 460,
        "costUsd": 0.000201, "p95LatencyMs": 1380.0,
    }  # fmt: skip
    assert summarize_admin({"byUser": [group]}) == (
        "admin: 3 calls · 860 tokens · $0.000201 · p95 1380 ms"
    )
    assert "no LLM calls" in summarize_admin({"windowHours": 24, "byUser": []})


def test_labels() -> None:
    assert (
        conversation_label({"title": "BLDC Motors", "shortId": "VRK5X6"}) == "BLDC Motors · VRK5X6"
    )
    assert conversation_label({"title": None, "shortId": "ABC123"}) == "Untitled · ABC123"
    assert title_from_message("  hello   world ") == "hello world"
    assert title_from_message("x" * 50).endswith("…") and len(title_from_message("x" * 50)) == 30
