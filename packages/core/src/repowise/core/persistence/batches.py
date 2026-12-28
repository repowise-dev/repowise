"""Fixed-size pieces for the ``IN`` lists a batched read is built from."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from typing import Any, TypeVar

# SQLite caps bound parameters per statement, so every ``IN`` list is issued in
# fixed-size pieces rather than one query per item.
_IN_CLAUSE_CHUNK = 500

T = TypeVar("T")


def chunked(items: Sequence[T]) -> Iterator[Sequence[T]]:
    """Slice *items* into pieces of at most ``_IN_CLAUSE_CHUNK``, in order."""
    for start in range(0, len(items), _IN_CLAUSE_CHUNK):
        yield items[start : start + _IN_CLAUSE_CHUNK]


async def rows_in(
    session: Any, query: Any, column: Any, values: Iterable[Any] | None = None
) -> list[Any]:
    """The rows of *query* narrowed to ``column IN values``, one statement per piece.

    ``values=None`` reads *query* unnarrowed, in one statement. An ``ORDER BY``
    or ``LIMIT`` on *query* holds within each piece only, so a caller that
    needs one over the whole result applies it again.
    """
    if values is None:
        return list((await session.execute(query)).all())
    rows: list[Any] = []
    for piece in chunked(list(dict.fromkeys(values))):
        rows.extend((await session.execute(query.where(column.in_(piece)))).all())
    return rows


async def scalars_in(
    session: Any, query: Any, column: Any, values: Iterable[Any] | None = None
) -> list[Any]:
    """:func:`rows_in` for a query that selects one entity or column."""
    return [row[0] for row in await rows_in(session, query, column, values)]
