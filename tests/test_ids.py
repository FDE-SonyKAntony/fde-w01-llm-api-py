import re

from app.core.ids import new_id, short_id

CROCKFORD_ULID = re.compile(r"^[0-7][0-9A-HJKMNP-TV-Z]{25}$")


def test_id_is_a_26_char_crockford_ulid() -> None:
    assert CROCKFORD_ULID.match(new_id())


def test_ids_sort_in_creation_order_even_within_one_millisecond() -> None:
    """Message ordering (user message, then its reply) relies on this (ADR-0012)."""
    ids = [new_id() for _ in range(5000)]
    assert len(set(ids)) == len(ids)
    assert ids == sorted(ids)


def test_short_id_is_the_last_six_characters() -> None:
    assert short_id("01MABKXK4PVRK5X6ABCDEFGHJK") == "EFGHJK"
    assert len(short_id(new_id())) == 6
