"""Identifier generation. ULIDs: unique, URL-safe and lexicographically time-sortable."""

from __future__ import annotations

from ulid import ULID


def new_id() -> str:
    return str(ULID())
