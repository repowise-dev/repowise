"""The store comparison behind ``scripts/update_speed``."""

from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path
from uuid import uuid4

import pytest

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "update_speed" / "store_diff.py"
_spec = importlib.util.spec_from_file_location("store_diff", _SCRIPT)
store_diff = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(store_diff)


def _store(path: Path, rows: list[tuple], extra: str = "") -> Path:
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE files (id TEXT, path TEXT, score REAL, data TEXT, updated_at TEXT)"
        )
        db.executemany("INSERT INTO files VALUES (?, ?, ?, ?, ?)", rows)
        db.executescript(extra)
    db.close()
    return path


BEFORE = [
    ("1", "a.py", 0.1 + 0.2, '{"x": 1, "y": 2}', "2026-01-05 10:00:00.000001"),
    ("2", "b.py", 1.0, "", "2026-01-05 10:00:00.000001"),
]


@pytest.fixture
def before(tmp_path: Path) -> Path:
    return _store(tmp_path / "before.db", BEFORE)


def test_ids_clocks_key_order_and_row_order_do_not_count(before: Path, tmp_path: Path) -> None:
    after = [
        ("9", "b.py", 1.0, "", "2026-01-09 10:00:00.000002"),
        ("8", "a.py", 0.3, '{"y": 2, "x": 1}', "2026-01-09 10:00:00.000002"),
    ]
    assert store_diff.differences(before, _store(tmp_path / "after.db", after)) == []


@pytest.mark.parametrize(
    ("after", "expected"),
    [
        (BEFORE[:1], "files: 1 rows gone, 0 new, of 2"),
        ([*BEFORE, BEFORE[0]], "files: 0 rows gone, 1 new, of 2"),
        (
            [BEFORE[0], ("2", "b.py", 1.5, "", "2026-01-05 10:00:00.000001")],
            "files: 1 rows gone, 1 new, of 2",
        ),
    ],
    ids=["lost", "doubled", "changed"],
)
def test_a_moved_row_is_named(before: Path, tmp_path: Path, after: list, expected: str) -> None:
    assert store_diff.differences(before, _store(tmp_path / "after.db", after)) == [expected]


def test_a_table_of_ids_only_is_compared_by_its_number_of_rows(tmp_path: Path) -> None:
    def store(name: str, ids: str) -> Path:
        extra = f"CREATE TABLE seen (id TEXT); INSERT INTO seen VALUES {ids};"
        return _store(tmp_path / name, BEFORE, extra)

    before = store("before.db", "('a'), ('b')")
    assert store_diff.differences(before, store("same.db", "('c'), ('d')")) == []
    fewer = store_diff.differences(before, store("fewer.db", "('c')"))
    assert fewer == ["seen: 1 rows gone, 0 new, of 2"]


def test_ids_and_clocks_inside_json_do_not_count(tmp_path: Path) -> None:
    def store(name: str, run: str, clock: str) -> Path:
        data = f'{{"health": {{"run_id": "{run}", "at": "{clock}", "score": 4}}}}'
        return _store(tmp_path / name, [("1", "a.py", 1.0, data, None)])

    before = store("before.db", uuid4().hex, "2026-01-05T10:00:00.000001+00:00")
    after = store("after.db", uuid4().hex, "2026-01-09T10:00:00.000002+00:00")
    assert store_diff.differences(before, after) == []


def test_a_date_from_git_counts(tmp_path: Path) -> None:
    before = _store(tmp_path / "before.db", [("1", "a.py", 1.0, "", "2026-01-05 10:00:00.000000")])
    after = _store(tmp_path / "after.db", [("1", "a.py", 1.0, "", "2026-01-09 10:00:00.000000")])
    assert store_diff.differences(before, after) == ["files: 1 rows gone, 1 new, of 1"]


def test_a_table_only_one_store_has_is_named(before: Path, tmp_path: Path) -> None:
    after = _store(tmp_path / "after.db", BEFORE, "CREATE TABLE more (path TEXT)")
    assert store_diff.differences(before, after) == ["more: in one store only"]


def test_a_full_text_index_is_left_out(before: Path, tmp_path: Path) -> None:
    after = _store(tmp_path / "after.db", BEFORE, "CREATE VIRTUAL TABLE pages USING fts5(body)")
    assert store_diff.differences(before, after) == []
