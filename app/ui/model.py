"""Pure console logic: no NiceGUI, no HTTP. Everything the page *decides* lives here so it can be
unit-tested; `console.py` only draws it.

The Responses-log "source" column (architecture §8, mockup):
    X-Cache: HIT          -> "cache hit"
    X-Cache: MISS         -> "LLM · miss"
    X-Cache: BYPASS       -> "LLM · no cache"      (temperature > 0)
    text/event-stream     -> "LLM · stream"
    Idempotent-Replayed   -> "replay"
    4xx                   -> "rejected"
    5xx                   -> "error"
    anything else         -> "no LLM"
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

# ------------------------------------------------------------------ source classification


@dataclass(frozen=True)
class Source:
    label: str
    kind: str  # no_llm | rejected | cache_hit | miss | stream | replay | no_cache | error


def describe_source(status: int, headers: Mapping[str, str]) -> Source:
    h = {k.lower(): v for k, v in headers.items()}
    if status == 0:
        return Source("no response", "error")
    if status >= 500:
        return Source("error", "error")
    if status >= 400:
        return Source("rejected", "rejected")
    if h.get("idempotent-replayed") == "true":
        return Source("replay", "replay")
    if h.get("content-type", "").startswith("text/event-stream"):
        return Source("LLM · stream", "stream")
    return {
        "HIT": Source("cache hit", "cache_hit"),
        "MISS": Source("LLM · miss", "miss"),
        "BYPASS": Source("LLM · no cache", "no_cache"),
    }.get(h.get("x-cache", ""), Source("no LLM", "no_llm"))


_CONVERSATION_PATH = re.compile(r"^/conversations/[^/]+(/.*)$")


def short_path(path: str) -> str:
    """`/conversations/01MAB…/messages` -> `/conv…/messages` (the mockup's compact form)."""
    match = _CONVERSATION_PATH.match(path.split("?")[0])
    return f"/conv…{match.group(1)}" if match else path


# ------------------------------------------------------------------ the Responses log


@dataclass(frozen=True)
class LogEntry:
    time: datetime
    request: str  # "POST /chat"
    status: int
    source: Source
    ms: int
    headers: Mapping[str, str] = field(default_factory=dict)
    body: Any = None
    count: int = 1  # >1 for a collapsed burst: "POST /chat ×19"

    @property
    def label(self) -> str:
        return f"{self.request} ×{self.count}" if self.count > 1 else self.request


def group_entries(entries: Sequence[LogEntry]) -> list[LogEntry]:
    """Collapse consecutive identical rows (same request, status and source) into one `×N` row.

    The burst panel fires up to hundreds of requests; one row per group keeps the log readable.
    `ms` becomes the average and the headers/body are those of the group's last request.
    """
    grouped: list[LogEntry] = []
    totals: list[int] = []
    for entry in entries:
        if (
            grouped
            and grouped[-1].request == entry.request
            and grouped[-1].status == entry.status
            and grouped[-1].source == entry.source
        ):
            previous = grouped[-1]
            totals[-1] += entry.ms
            count = previous.count + entry.count
            grouped[-1] = replace(
                entry,
                time=previous.time,
                count=count,
                ms=round(totals[-1] / count),
            )
        else:
            grouped.append(entry)
            totals.append(entry.ms * entry.count)
    return grouped


# ------------------------------------------------------------------ chat panel stats


@dataclass
class ChatStats:
    """`6 chats · 3 LLM calls · 3 cache hits (50%)` — only successful chats are counted."""

    chats: int = 0
    llm_calls: int = 0
    cache_hits: int = 0

    def record(self, status: int, source: Source) -> None:
        if status != 200:
            return
        self.chats += 1
        if source.kind == "cache_hit":
            self.cache_hits += 1
        elif source.kind in {"miss", "no_cache", "replay"}:
            # A replay returns a stored answer, so it is not a new LLM call.
            self.llm_calls += 0 if source.kind == "replay" else 1

    @property
    def hit_rate(self) -> int:
        return round(100 * self.cache_hits / self.chats) if self.chats else 0

    def summary(self) -> str:
        return (
            f"{self.chats} chats · {self.llm_calls} LLM calls · "
            f"{self.cache_hits} cache hits ({self.hit_rate}%)"
        )


def burst_summary(entries: Sequence[LogEntry]) -> str:
    """`1 LLM · 19 hits · 5 × 429` for the Rate Limit Burst panel (expects ungrouped rows)."""
    llm = sum(1 for e in entries if e.status == 200 and e.source.kind in {"miss", "no_cache"})
    hits = sum(1 for e in entries if e.source.kind == "cache_hit")
    rejected: dict[int, int] = {}
    for e in entries:
        if e.status >= 400:
            rejected[e.status] = rejected.get(e.status, 0) + 1
    parts = [f"{llm} LLM", f"{hits} hits"]
    parts += [f"{n} × {status}" for status, n in sorted(rejected.items())]
    return " · ".join(parts)


# ------------------------------------------------------------------ panel messages


def explain_failure(
    status: int, body: Any, headers: Mapping[str, str], username: str | None
) -> str | None:
    """A short, human hint when an action is not allowed or failed (PRD F7). None if it worked."""
    if status < 400 and status != 0:
        return None
    h = {k.lower(): v for k, v in headers.items()}
    error = body.get("error") if isinstance(body, dict) else None
    description = body.get("error_description", "") if isinstance(body, dict) else ""
    if status == 0:
        return "Cannot reach the API — is the server running?"
    if status == 401:
        return "Not logged in, or the token expired — log in first."
    if status == 403:
        needed = description.removeprefix("Requires scope: ") or "a scope you do not have"
        who = f"{username} lacks" if username else "You lack"
        return f"Not allowed: {who} the '{needed}' scope."
    if status == 404:
        return "Not found (or not yours)."
    if status == 409:
        return "A request with this idempotency key is still running."
    if status == 422:
        if error == "idempotency_key_mismatch":
            return "This idempotency key was already used with a different body — click 'new key'."
        if error == "method_not_supported":
            return description or "The provider does not support this method."
        details = body.get("details") if isinstance(body, dict) else None
        if details:
            first = details[0]
            return f"Invalid input: {'.'.join(first.get('loc', [])[1:])} — {first.get('msg', '')}"
        return description or "Invalid input."
    if status == 429:
        return f"Rate limited — retry in {h.get('retry-after', '?')} s."
    if status >= 500:
        return "The LLM provider failed (502). Try again."
    return description or f"Request failed ({status})."


def summarize_extract(body: dict[str, Any], replayed: bool) -> tuple[bool, str]:
    """-> (valid?, `total 9263 INR · repaired: false`)."""
    valid = bool(body.get("valid"))
    data = body.get("data") or {}
    pieces = []
    if valid:
        pieces.append(f"total {data.get('total')} {data.get('currency')}")
    else:
        errors = body.get("errors") or []
        pieces.append(f"{len(errors)} error(s): {errors[0]}" if errors else "invalid")
    pieces.append(f"repaired: {str(bool(body.get('repaired'))).lower()}")
    if warnings := body.get("warnings"):
        pieces.append(f"{len(warnings)} warning(s)")
    if replayed:
        pieces.append("replayed")
    return valid, " · ".join(pieces)


def summarize_admin(report: dict[str, Any]) -> str:
    """`admin: 3 calls · 860 tokens · $0.000201 · p95 1380 ms` (one segment per user)."""
    groups = report.get("byUser") or []
    if not groups:
        return f"no LLM calls in the last {report.get('windowHours', 24)} h"
    return " | ".join(
        f"{g['key']}: {g['calls']} calls · {g['inputTokens'] + g['outputTokens']} tokens · "
        f"${g['costUsd']:.6f} · p95 {g['p95LatencyMs']:.0f} ms"
        for g in groups
    )


def conversation_label(conversation: Mapping[str, Any]) -> str:
    """`BLDC Motors · VRK5X6` (untitled ones read `Untitled · VRK5X6`)."""
    return f"{conversation.get('title') or 'Untitled'} · {conversation['shortId']}"


def title_from_message(message: str, limit: int = 30) -> str:
    text = " ".join(message.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
