"""Compare two index stores row by row, leaving out clocks and random ids."""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from contextlib import closing, suppress
from pathlib import Path
from typing import Any

#: A random row id (``uuid4().hex``), whole or inside stored JSON.
RANDOM_ID = re.compile(r"\b[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}\b")
#: A time read from the clock. Dates out of git have no fraction of a second.
CLOCK = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d\.(?!000000)\d{6}(\+00:00)?")
#: A date out of git, or one of a million clock times.
WHOLE = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d\.000000(\+00:00)?")


def differences(before: Path, after: Path) -> list[str]:
    """One line per table whose rows differ between the two stores."""
    with closing(_open(before)) as old, closing(_open(after)) as new:
        tables, new_tables = _tables(old), _tables(new)
        found = [f"{name}: in one store only" for name in sorted(tables ^ new_tables)]
        for name in sorted(tables & new_tables):
            was, now = _rows(old, name), _rows(new, name)
            if was != now:
                gone, added = (was - now).total(), (now - was).total()
                found.append(f"{name}: {gone} rows gone, {added} new, of {was.total()}")
    return found


def _open(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)


def _tables(store: sqlite3.Connection) -> set[str]:
    """Ordinary tables: a full-text index and SQLite's own tables follow from them."""
    rows = store.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'").fetchall()
    virtual = tuple(name for name, sql in rows if sql and sql.startswith("CREATE VIRTUAL"))
    return {name for name, _sql in rows if not name.startswith(("sqlite_", *virtual))}


def _rows(store: sqlite3.Connection, table: str) -> Counter[tuple[Any, ...]]:
    columns = [row[1] for row in store.execute(f'PRAGMA table_info("{table}")')]
    kept = ", ".join(f'"{name}"' for name in columns if name != "id")
    if not kept:  # only ids: their number is all there is to compare
        return Counter(() for _ in store.execute(f'SELECT 1 FROM "{table}"'))
    rows = [tuple(map(_value, row)) for row in store.execute(f'SELECT {kept} FROM "{table}"')]
    return Counter(zip(*map(_clocks, zip(*rows, strict=True)), strict=True))


def _clocks(column: tuple[Any, ...]) -> tuple[Any, ...]:
    """*column* without the whole seconds, if its other times are read from the clock."""
    if "<clock>" not in column:
        return column
    return tuple("<clock>" if isinstance(v, str) and WHOLE.fullmatch(v) else v for v in column)


def _value(value: Any) -> Any:
    """Floats to 10 digits, JSON by what it says, and no clock times or random ids."""
    if isinstance(value, float):
        return float(f"{value:.10g}")
    if not isinstance(value, str):
        return value
    if value[:1] in ("{", "["):
        with suppress(ValueError):
            value = json.dumps(json.loads(value), sort_keys=True)
    return CLOCK.sub("<clock>", RANDOM_ID.sub("<id>", value))
