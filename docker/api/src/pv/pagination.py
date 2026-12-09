"""Cursor pagination of the public API (contract K6).

A list answers ``{"data": [...], "next_cursor": "<opaque>" | null}``. The
cursor is the sort position of the last row returned, so a page is stable
while rows are being added. ``?limit=`` is 1–200 (default 50).
"""
from __future__ import annotations

import base64
from typing import Any, Callable, Optional, Sequence

import orjson
from fastapi import Query

from pv.errors import PVError

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
_MAX_CURSOR_LENGTH = 512


class Page:
    """``?limit=`` and ``?cursor=`` of a list route (a FastAPI dependency)."""

    def __init__(
        self,
        limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT,
                           description="Rows per page (1–200)."),
        cursor: Optional[str] = Query(None, max_length=_MAX_CURSOR_LENGTH,
                                      description="`next_cursor` of the previous page."),
    ):
        self.limit = limit
        self.position: Optional[list] = decode_cursor(cursor) if cursor else None


def encode_cursor(position: Sequence[Any]) -> str:
    return base64.urlsafe_b64encode(orjson.dumps(list(position))).decode("ascii").rstrip("=")


def decode_cursor(cursor: str) -> list:
    """The sort position inside a cursor. 400 ``invalid_cursor`` for anything
    this API did not issue."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        position = orjson.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except (ValueError, TypeError, UnicodeError):
        raise PVError("invalid_cursor") from None
    if not isinstance(position, list) or not position or len(position) > 4:
        raise PVError("invalid_cursor")
    if not all(isinstance(p, (str, int)) and not isinstance(p, bool) for p in position):
        raise PVError("invalid_cursor")
    return position


def paged(rows: Sequence[Any], limit: int, position_of: Callable[[Any], Sequence[Any]],
          render: Callable[[Any], Any]) -> dict:
    """Build the list body from ``limit + 1`` fetched rows."""
    has_more = len(rows) > limit
    shown = list(rows[:limit])
    return {
        "data": [render(r) for r in shown],
        "next_cursor": encode_cursor(position_of(shown[-1])) if has_more and shown else None,
    }
