from decimal import Decimal

import pytest

from app.config import Settings
from app.services import cache_keys
from app.services.cache_keys import cache_key, canonical_json
from app.services.pricing import compute_cost

BASE = {
    "route": "chat",
    "provider": "gemini",
    "model": "gemini-3.5-flash-lite",
    "temperature": 0.0,
    "input": "What is a token bucket?",
}


def test_canonical_json_ignores_key_order_and_whitespace() -> None:
    assert canonical_json({"b": 1, "a": [1, 2]}) == canonical_json({"a": [1, 2], "b": 1})
    assert canonical_json({"a": 1}) == '{"a":1}'


def test_key_is_a_stable_sha256_hex_digest() -> None:
    key = cache_key(**BASE)
    assert key == cache_key(**BASE)
    assert len(key) == 64
    int(key, 16)


@pytest.mark.parametrize(
    "change",
    [
        {"route": "extract"},
        {"provider": "mock"},
        {"model": "gemini-other"},
        {"temperature": 0.7},
        {"input": "What is a token bucket?!"},  # one character
        {"input": "what is a token bucket?"},  # case matters: never normalised
        {"input": " What is a token bucket?"},  # whitespace matters: never trimmed
    ],
)
def test_any_difference_that_matters_is_a_different_key(change: dict[str, object]) -> None:
    assert cache_key(**{**BASE, **change}) != cache_key(**BASE)  # type: ignore[arg-type]


def test_bumping_the_key_version_invalidates_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    before = cache_key(**BASE)
    monkeypatch.setattr(cache_keys, "CACHE_KEY_VERSION", cache_keys.CACHE_KEY_VERSION + 1)
    assert cache_key(**BASE) != before


def test_changing_the_system_prompt_version_invalidates_everything(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = cache_key(**BASE)
    monkeypatch.setattr(cache_keys, "SYSTEM_PROMPT_VERSION", "v2")
    assert cache_key(**BASE) != before


def test_cost_follows_the_per_million_token_prices() -> None:
    settings = Settings(_env_file=None, price_input_per_mtok=0.10, price_output_per_mtok=0.40)
    assert compute_cost(settings, "gemini", 1_000_000, 0) == Decimal("0.10000000")
    assert compute_cost(settings, "gemini", 0, 1_000_000) == Decimal("0.40000000")


def test_cost_matches_the_reference_run_in_the_architecture_doc() -> None:
    """architecture §4.3: 7 input + 508 output tokens cost about $0.000204."""
    settings = Settings(_env_file=None)
    assert float(compute_cost(settings, "gemini", 7, 508)) == pytest.approx(0.000204, abs=1e-6)


def test_the_mock_provider_is_free() -> None:
    assert compute_cost(Settings(_env_file=None), "mock", 10_000, 10_000) == Decimal(0)
