"""A plan names the tests and the benchmark it has now, when the commit did not touch its file.

The plans read calls, symbols and build units from the store, so an update has to write
those of the new commit before the plans, as a full index does.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import sqlalchemy

from repowise.core.persistence.crud import build_units
from repowise.core.pipeline import persist

from .test_update_moved_bars import _BASE, _UPDATE, _long, _Repo

_IDLE = "def test_nothing():\n    assert True\n"
_CALLS = "from rules.ledger import post\n\n\ndef test_it():\n    assert post(*range(12))\n"
_GO = {
    "go.mod": "module example.com/shop\n\ngo 1.22\n",
    "orders.go": (
        'package shop\n\nimport "database/sql"\n\n'
        "func Load(db *sql.DB, ids []int) []int {\n\tfound := []int{}\n"
        "\tfor _, id := range ids {\n\t\tvar total int\n"
        '\t\tdb.QueryRow("SELECT total FROM orders WHERE id = ?", id).Scan(&total)\n'
        "\t\tfound = append(found, total)\n\t}\n\treturn found\n}\n"
    ),
}
_GO_TEST = 'package shop\n\nimport "testing"\n\nfunc {}(b *testing.{}) {{\n\tLoad(nil, nil)\n}}\n'


def _plans(store: Path, path: str) -> list[dict]:
    """How each open plan of *path* says to check it. The callers its blast radius counts
    are left out: an update does not count them again for a file it did not touch."""
    with closing(sqlite3.connect(store / "wiki.db")) as db:
        ranks = db.execute(
            "SELECT rank_json FROM refactoring_suggestions "
            "WHERE file_path = ? AND status = 'open'",
            (path,),
        ).fetchall()
        details = db.execute(
            "SELECT details_json FROM refactoring_opportunities "
            "WHERE file_path = ? AND status = 'open'",
            (path,),
        ).fetchall()
    return [json.loads(row) for (row,) in sorted((*ranks, *details))]


def _owned_files(store: Path) -> list[tuple]:
    with closing(sqlite3.connect(store / "wiki.db")) as db:
        return sorted(db.execute("SELECT path, unit_id FROM build_unit_files"))


def _update(repo: _Repo) -> Path:
    return repo.run(repo.path, _UPDATE)


def test_a_plan_follows_a_test_that_starts_and_stops_calling_it(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit({**_BASE, "rules/ledger.py": _long("post"), "tests/test_books.py": _IDLE})
    repo.init()

    for text in (_CALLS, _IDLE):
        repo.commit({"tests/test_books.py": text})
        stored, fresh = (_plans(s, "rules/ledger.py") for s in (_update(repo), repo.fresh()))
        assert ("tests/test_books.py" in json.dumps(fresh)) == (text == _CALLS)
        assert stored == fresh


def test_a_plan_follows_the_benchmark_that_times_it(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    plain, bench = _GO_TEST.format("TestLoad", "T"), _GO_TEST.format("BenchmarkLoad", "B")
    repo.commit({**_GO, "orders_test.go": plain})
    repo.init()

    for text in (bench, plain):
        repo.commit({"orders_test.go": text})
        stored, fresh = (_plans(s, "orders.go") for s in (_update(repo), repo.fresh()))
        assert fresh and ("-bench" in json.dumps(fresh)) == (text == bench)
        assert stored == fresh


def test_a_failed_edge_write_is_made_up_for_by_the_next_update(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit({**_BASE, "rules/ledger.py": _long("post"), "tests/test_books.py": _IDLE})
    repo.init()

    async def fails(*args, **kwargs) -> None:
        raise OSError("disk full")

    repo.commit({"tests/test_books.py": _CALLS})
    with monkeypatch.context() as patched:
        patched.setattr(persist, "persist_incremental_edges", fails)
        old = _plans(_update(repo), "rules/ledger.py")
    fresh = _plans(repo.fresh(), "rules/ledger.py")
    assert old != fresh, "the plans were ranked on the edges of the commit before"
    assert _plans(_update(repo), "rules/ledger.py") == fresh


def test_build_units_that_failed_halfway_are_made_up_for_by_the_next_update(
    tmp_path, monkeypatch
) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit({**_GO, "orders_test.go": _GO_TEST.format("TestLoad", "T")})
    owned = _owned_files(repo.init())

    def insert(table):
        if table.name == "build_unit_files":
            raise OSError("disk full")
        return sqlalchemy.insert(table)

    repo.commit({"orders_test.go": _GO_TEST.format("BenchmarkLoad", "B"), "more.go": "package shop\n"})
    with monkeypatch.context() as patched:
        patched.setattr(build_units, "insert", insert)
        assert _owned_files(_update(repo)) == owned, "the rows of before stay whole"
    fresh = repo.fresh()
    store = _update(repo)
    assert _owned_files(store) == _owned_files(fresh) != owned
    assert _plans(store, "orders.go") == _plans(fresh, "orders.go")
