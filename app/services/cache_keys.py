"""Cache key design (ADR-0009, architecture §6.2).

    sha256( canonical_json({v, route, provider, model, temperature, system_prompt_version, input}) )

Canonical JSON = sorted keys, no extra whitespace, UTF-8. The prompt text is used EXACTLY as
sent: no trimming, no lower-casing, so one changed character is a different key (AC5).
Changing the provider, model, system prompt or CACHE_KEY_VERSION can never serve an outdated
answer. Bump CACHE_KEY_VERSION to invalidate everything at once.
"""

import hashlib
import json
from typing import Any

CACHE_KEY_VERSION = 1
SYSTEM_PROMPT_VERSION = "v1"
SYSTEM_PROMPT = "You are a helpful assistant."


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def cache_key(*, route: str, provider: str, model: str, temperature: float, input: Any) -> str:  # noqa: A002 - mirrors the ADR's field name
    payload = {
        "v": CACHE_KEY_VERSION,
        "route": route,
        "provider": provider,
        "model": model,
        "temperature": float(temperature),
        "system_prompt_version": SYSTEM_PROMPT_VERSION,
        "input": input,
    }
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
