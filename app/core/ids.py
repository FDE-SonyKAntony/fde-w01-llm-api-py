"""ULID identifiers (ADR-0012).

ULIDs are 26-character, URL-safe and time-sortable, so sorting by id equals sorting by creation
time — that is what makes cursor pagination (`GET /conversations?cursor=`) simple.

`python-ulid` (>= 4) is monotonic inside one process: two ids created in the same millisecond
still sort in creation order. tests/test_ids.py guards that property, because message ordering
(user message, then its reply) silently depends on it.
"""

from ulid import ULID

SHORT_ID_LENGTH = 6


def new_id() -> str:
    """A new primary key, e.g. ``01MABKYCV4XXXXXXXXXXXXXXXX``."""
    return str(ULID())


def short_id(ulid: str) -> str:
    """Last 6 characters, for display only (``VRK5X6``). NOT unique — never use it for lookups."""
    return ulid[-SHORT_ID_LENGTH:]
