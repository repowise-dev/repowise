"""Small copy helpers shared by the rules."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime


def code(text: str) -> str:
    """Mark a path or symbol for a mono renderer.

    A C# generic id carries a backtick (``IFoo`1``), so the span is fenced with
    one more backtick than the longest run inside it.
    """
    if "`" not in text:
        return f"`{text}`"
    fence = "`" * (max(len(run) for run in re.findall(r"`+", text)) + 1)
    return f"{fence} {text} {fence}"


def plural(n: int, noun: str) -> str:
    return f"{n:,} {noun}" if n == 1 else f"{n:,} {noun}s"


def few(paths: Sequence[str], shown: int = 3, total: int | None = None) -> str:
    """The first *shown* of *paths* and how many more there are, of *total*."""
    rest = (len(paths) if total is None else total) - min(shown, len(paths))
    named = ", ".join(code(p) for p in paths[:shown])
    return f"{named} and {rest:,} more" if rest > 0 else named


def days_to(anchor: datetime | None, days: int) -> str:
    """A horizon's window by name, as its tab reads: "in the 7 days to Oct 24".

    The window ends at the newest indexed commit, not today, so a repository
    whose last commit is weeks old must not read "in the last 7 days".
    """
    return (
        f"in the {days} days to {anchor:%b} {anchor.day}" if anchor else f"in the last {days} days"
    )


def week_to(anchor: datetime | None) -> str:
    """The week rules' window by name: "in the 7 days to Oct 24"."""
    return days_to(anchor, 7)
