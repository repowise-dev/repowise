"""Name an index file SQLite cannot read, and the way out.

``persistence.database.create_engine`` marks the errors of the store it opens, so
another damaged SQLite file (a coverage report, say) is never taken for the index.
Stdlib only: the CLI's root group asks about every failure.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

#: Told by result code: a locked or busy store has another one.
_DAMAGED = (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def mark_damage(exc: BaseException, path: str) -> None:
    """Note on driver error *exc* that the store at *path* is damaged, if it says so.

    A store opened read-only is given as a ``file:`` URI.
    """
    if getattr(exc, "sqlite_errorcode", 0) & 0xFF in _DAMAGED:
        if path.startswith("file:"):
            from urllib.parse import urlsplit
            from urllib.request import url2pathname

            path = url2pathname(urlsplit(path).path)
        exc.damaged_index = path  # type: ignore[attr-defined]


def way_out(name: str = "wiki.db", where: str = "") -> str:
    """What to do about a damaged index file called *name*."""
    return (
        f"Move {name}, {name}-wal and {name}-shm (those that exist) to another folder, "
        f"then run `repowise init` again{where}. Wiki pages and decisions stored only in "
        "that file are not carried over."
    )


def damaged_index(exc: BaseException) -> tuple[str, str] | None:
    """``(what is wrong, what to do)`` when *exc* comes from a damaged index, else None."""
    link: BaseException | None = exc
    seen: set[int] = set()
    while link is not None and id(link) not in seen:
        seen.add(id(link))
        if path := getattr(link, "damaged_index", None):
            wrong = f"The index at {Path(path)} is damaged and cannot be read ({link})."
            return wrong, way_out(Path(path).name)
        earlier = None if link.__suppress_context__ else link.__context__
        link = getattr(link, "orig", None) or link.__cause__ or earlier
    return None
