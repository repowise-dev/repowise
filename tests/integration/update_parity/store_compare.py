"""Every row and value that differs between two ``.repowise`` stores.

A difference is ``(label, row, left, right)``. The label names the table, the kind of row
where the table has kinds, and the column: ``health_findings[dry_violation].severity``,
and the key inside a JSON object: ``wiki_pages[file_page].metadata_json/backlinks``.
The page of a file the commit changed has a kind of its own: ``wiki_pages[changed file_page]``.
``-row`` is a row only the left store has, ``+row`` one only the right store has. A table or
file nobody named here is compared, so a new one is covered from its first day. The vector
store is not compared: these runs embed nothing.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from contextlib import closing, suppress
from pathlib import Path
from typing import Any, NamedTuple

from .fixture_repo import LAST_COMMIT_AT


class Difference(NamedTuple):
    label: str
    row: str
    left: Any
    right: Any


# One row per run or per earlier version: an update has more of them than a fresh index.
RUN_TABLES = frozenset(
    {
        "alembic_version",
        "generation_jobs",
        "pipeline_jobs",
        "snapshot_runs",
        "wiki_page_versions",
        "page_archive",
        "page_version_archive",
        "symbol_lineage_events",
        "refactoring_payoffs",
        "git_commit_health_deltas",
        "git_commit_health_findings",
        "git_commit_health_scans",
    }
)
# An update keeps resolved rows and the pages of deleted files as history, and adds a
# snapshot. A fresh index has none of them.
CURRENT_ROWS = {
    "refactoring_suggestions": "WHERE status = 'open'",
    "health_findings": "WHERE status = 'open'",
    "wiki_pages": "WHERE freshness_status != 'tombstone'",
    "health_snapshots": "WHERE taken_at = (SELECT max(taken_at) FROM health_snapshots)",
    "component_snapshots": (
        "WHERE run_id = (SELECT id FROM snapshot_runs ORDER BY taken_at DESC LIMIT 1)"
    ),
}
# When the row was written, not what it says.
CLOCKS = frozenset(
    {
        "created_at",
        "updated_at",
        "taken_at",
        "analyzed_at",
        "detected_at",
        "computed_at",
        "first_seen_at",
        "last_seen_at",
        "resolved_at",
        "indexed_at",
        "generated_at",
        "extracted_at",
        "started_at",
        "finished_at",
    }
)
# Drawn at random, or where the test put the repository.
ARBITRARY = frozenset({"repository_id", "local_path", "run_id", "lineage_id"})
# Tables without a unique index that names the row. Rows of one name compare as a group.
ROW_KEYS: dict[str, tuple[str, ...]] = {
    "health_findings": ("file_path", "biomarker_type", "function_name", "line_start", "dimension"),
    "dead_code_findings": ("file_path", "kind", "symbol_name"),
    "repositories": ("name",),
    "wiki_pages": ("id",),
    "page_fts": ("page_id",),
    "health_snapshots": (),
    "component_snapshots": ("component",),
}
KINDS = ("biomarker_type", "node_type", "page_type")
# Tables with a row per page: the page's id starts with its kind.
PAGE_IDS = {"wiki_pages": "id", "page_fts": "page_id"}

FILES = (
    "contracts.json",
    "events.jsonl",
    "knowledge-graph.json",
    "run_view.json",
    "state.json",
    "skipped_files.txt",
    "reports/first-look.json",
)
# How the run went, not what it stored.
STATE_RUN_KEYS = frozenset(
    {"phase_timings", "phase_cpu_seconds", "pages_rendered", "graph_update", "decision_mining"}
)
# Read by later runs only. A stale one shows as stale rows after a later step.
CACHE_FILE = re.compile(
    r".*\.pkl|.*_cache\.json|.*\.lock|\.gitignore|config\.yaml|setup\.json|mcp\.json|events\.key"
    r"|cleanup-debt\.json|dynamic_hint_scans\.json|rationale_harvest\.json|wiki\.db.*"
    r"|(change_health|episodes|omissions|jobs|lancedb[^/]*)/.*|reports/repo-report\..*"
)

_RANDOM_ID = re.compile(
    r"(?<![0-9a-f])(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})(?![0-9a-f])"
)
_TIME = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|\+00:00)?")


class _Store:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.db = sqlite3.connect(folder / "wiki.db")
        found = dict(self.db.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'"))
        shadows = tuple(f"{t}_" for t, sql in found.items() if sql.startswith("CREATE VIRTUAL"))
        self.columns = {
            table: [row[1] for row in self.db.execute(f'PRAGMA table_info("{table}")')]
            for table in sorted(found)
            if not table.startswith(("sqlite_", *shadows)) and table not in RUN_TABLES
        }
        self.names = self._names()

    def key(self, table: str) -> tuple[str, ...] | None:
        """The columns that name a row, ``None`` when only the whole row does."""
        if table in ROW_KEYS:
            return ROW_KEYS[table]
        unique = [
            tuple(
                column
                for (_, _, column) in self.db.execute(f'PRAGMA index_info("{index[1]}")')
                if column != "repository_id"
            )
            for index in self.db.execute(f'PRAGMA index_list("{table}")').fetchall()
            if index[2]
        ]
        return min((k for k in unique if k != ("id",)), key=len, default=None)

    def _names(self) -> dict[str, str]:
        """What each random id stands for, so that a reference to it compares too."""
        names = {}
        for table, columns in self.columns.items():
            key = [c for c in self.key(table) or () if c != "id"]
            if "id" not in columns or not key:
                continue
            for row_id, *values in self.db.execute(f"SELECT id, {_quoted(key)} FROM {table}"):
                if isinstance(row_id, str) and _RANDOM_ID.fullmatch(row_id):
                    names[row_id] = re.sub(r'["\\]', "", f"{table}:{'|'.join(map(str, values))}")
        for (row_id,) in self.db.execute(
            f"SELECT id FROM health_snapshots {CURRENT_ROWS['health_snapshots']}"
        ):
            names[row_id] = "the current health snapshot"
        return names

    def value(self, raw: Any) -> Any:
        if isinstance(raw, float):
            return _rounded(raw)
        if not isinstance(raw, str):
            return raw
        if raw[:1] in ("{", "["):
            with suppress(ValueError):
                raw = json.dumps(_without_clocks(json.loads(raw)), sort_keys=True)
        raw = _TIME.sub(lambda m: "<now>" if _is_run_time(m.group()) else m.group(), raw)
        return _RANDOM_ID.sub(lambda m: self.names.get(m.group(), m.group()), raw)

    def rows(self, table: str) -> tuple[list[str], dict[tuple, Counter[tuple]]]:
        key = self.key(table)
        columns = [
            c
            for c in self.columns[table]
            if c not in CLOCKS | ARBITRARY and (c != "id" or c in (key or ()))
        ]
        rows: dict[tuple, Counter[tuple]] = defaultdict(Counter)
        where = CURRENT_ROWS.get(table, "")
        for raw in self.db.execute(f"SELECT {_quoted(columns)} FROM {table} {where}"):
            row = tuple(map(self.value, raw))
            name = row if key is None else tuple(row[columns.index(c)] for c in key)
            rows[name][row] += 1
        return columns, rows

    def file(self, name: str) -> list[tuple[str, str]] | None:
        path = self.folder / name
        if not path.exists():
            return None
        text = path.read_text(encoding="utf-8")
        if not name.endswith(".json"):
            return [("", line) for line in text.splitlines()]
        data = _without_clocks(json.loads(text))
        if name == "state.json":
            data = {k: v for k, v in data.items() if k not in STATE_RUN_KEYS}
        return [(where, self.value(leaf)) for where, leaf in _leaves(data)]


def _quoted(columns: Iterable[str]) -> str:
    return ", ".join(f'"{c}"' for c in columns)


def _rounded(number: float) -> float:
    return float(f"{number:.10g}")


def _is_run_time(text: str) -> bool:
    """Runs happen after the fixture's last commit, which lies in the past."""
    return text[:10] > LAST_COMMIT_AT.date().isoformat()


def _without_clocks(data: Any) -> Any:
    if isinstance(data, dict):
        return {k: _without_clocks(v) for k, v in data.items() if k not in CLOCKS}
    if isinstance(data, list):
        return [_without_clocks(v) for v in data]
    return _rounded(data) if isinstance(data, float) else data


def _leaves(data: Any, path: str = "") -> Iterator[tuple[str, str]]:
    """Every leaf with its path. The items of a list stay whole."""
    if data in ({}, []):
        yield path, json.dumps(data)
    elif isinstance(data, dict):
        for key, value in sorted(data.items()):
            yield from _leaves(value, f"{path}/{key}")
    elif isinstance(data, list):
        yield from ((f"{path}[]", json.dumps(item, sort_keys=True)) for item in data)
    else:
        yield path, json.dumps(data)


def _parts(left: Any, right: Any) -> Iterator[tuple[str, Any, Any]]:
    """The keys that differ when both values are JSON objects, else the pair itself."""
    pair = []
    for value in (left, right):
        try:
            pair.append(json.loads(value) if str(value)[:1] == "{" else None)
        except ValueError:
            pair.append(None)
    if None in pair:
        yield "", left, right
        return
    a, b = pair
    for key in sorted(a.keys() | b.keys()):
        if a.get(key, ...) != b.get(key, ...):
            yield f"/{key}", a.get(key), b.get(key)


def _page_kind(page_id: str, changed: frozenset[str]) -> str:
    kind, _, target = page_id.partition(":")
    return f"changed {kind}" if target.partition("::")[0] in changed else kind


def _table_differences(
    table: str, left: _Store, right: _Store, changed: frozenset[str]
) -> Iterator[Difference]:
    columns, ours = left.rows(table)
    their_columns, theirs = right.rows(table)
    assert columns == their_columns, table
    kind = next((columns.index(k) for k in KINDS if k in columns), None)
    page = PAGE_IDS.get(table)

    def label(values: tuple, column: str) -> str:
        if page is not None:
            return f"{table}[{_page_kind(values[columns.index(page)], changed)}].{column}"
        return f"{table}{'' if kind is None else f'[{values[kind]}]'}.{column}"

    for name in ours.keys() | theirs.keys():
        mine, other = ours.get(name, Counter()), theirs.get(name, Counter())
        gone = sorted((mine - other).elements(), key=repr)
        new = sorted((other - mine).elements(), key=repr)
        row = "|".join(map(str, name))
        for a, b in zip(gone, new, strict=False):
            for column, u, v in zip(columns, a, b, strict=True):
                for path, x, y in _parts(u, v) if u != v else ():
                    yield Difference(label(a, column) + path, row, x, y)
        yield from (Difference(label(a, "-row"), row, a, None) for a in gone[len(new) :])
        yield from (Difference(label(b, "+row"), row, None, b) for b in new[len(gone) :])


def _file_differences(name: str, left: _Store, right: _Store) -> Iterator[Difference]:
    ours, theirs = left.file(name), right.file(name)
    if ours is None or theirs is None:
        if ours is not theirs:
            yield Difference(name, "the file", ours is not None, theirs is not None)
        return
    mine, other = Counter(ours), Counter(theirs)
    for where, value in (mine - other).elements():
        yield Difference(f"{name}:{where}", where, value, None)
    for where, value in (other - mine).elements():
        yield Difference(f"{name}:{where}", where, None, value)
    if mine == other and ours != theirs:
        moved = next((a, b) for a, b in zip(ours, theirs, strict=True) if a != b)
        yield Difference(f"{name}: order", moved[0][0], *moved)


def compare(
    left_folder: Path, right_folder: Path, changed: frozenset[str] = frozenset()
) -> tuple[list[Difference], set[str]]:
    """The differences, and the tables and files that held something to compare. *changed*
    is the files the commit changed."""
    left, right = _Store(left_folder), _Store(right_folder)
    with closing(left.db), closing(right.db):
        assert left.columns.keys() == right.columns.keys()
        found = [
            d for table in left.columns for d in _table_differences(table, left, right, changed)
        ]
        found += [d for name in FILES for d in _file_differences(name, left, right)]
        filled = {
            table
            for table in right.columns
            if right.db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
        }
    return found, filled | {name for name in FILES if (right_folder / name).exists()}


def unknown_files(folder: Path) -> list[str]:
    """Files that are neither compared nor a known cache."""
    present = (p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    return sorted(f for f in present if f not in FILES and not CACHE_FILE.fullmatch(f))
