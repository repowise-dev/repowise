"""The ``scope`` of one search_codebase call, read where its paths are gated.

A search has many legs (pages, symbols, paths, line scans), each with its own
path gate, and runs them per repo. The scope is one canonical union of path
prefixes for the whole call (``tool_answer.scope``), so it is set once and
every gate reads it here instead of taking it through each stage's signature.
Unset, as in every other tool, a gate lets every path through.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from sqlalchemy import func, or_, true

from repowise.server.mcp_server._page_paths import SCOPE_SEPARATOR, in_scope, scope_label

_SCOPE: ContextVar[str | None] = ContextVar("search_scope", default=None)


@contextmanager
def searching_in(scope: str | None) -> Iterator[None]:
    """Limit every search stage run inside the block, tasks and threads too, to *scope*."""
    token = _SCOPE.set(scope)
    try:
        yield
    finally:
        _SCOPE.reset(token)


def search_scope() -> str | None:
    """The canonical scope of the running search, ``None`` when it has none."""
    return _SCOPE.get()


def scope_phrase() -> str:
    """The running search's scope as a note names it (`` under pkg/a/``), else ``""``."""
    return f" under {scope_label(scope)}" if (scope := _SCOPE.get()) else ""


def searched(path: str | None) -> bool:
    """Whether the running search covers *path*."""
    return in_scope(path or "", _SCOPE.get())


def path_under(column: Any, prefix: str) -> Any:
    """*column* is *prefix* or a path under it as a directory, exact case."""
    under = f"{prefix}/"
    return or_(column == prefix, func.substr(column, 1, len(under)) == under)


def searched_clause(column: Any) -> Any:
    """:func:`searched` as a condition on *column*, for a query that caps its rows."""
    scope = _SCOPE.get()
    if not scope:
        return true()
    return or_(*(path_under(column, p) for p in scope.split(SCOPE_SEPARATOR)))
