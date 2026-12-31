"""What an update that failed halfway wrote is put right by the next one, also after a revert."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from repowise.core.ingestion import graph_fingerprint
from repowise.core.pipeline import persist

from .test_update_moved_bars import _UPDATE, _Repo

_LEDGER = "def post(row):\n    return row\n"
_IDLE = "def test_nothing():\n    assert True\n"
_CALLS = "from ledger import post\n\n\ndef test_it():\n    assert post(1)\n"


async def _fails(*args, **kwargs) -> None:
    raise OSError("disk full")


def _rows(store: Path) -> dict[str, list[tuple]]:
    with closing(sqlite3.connect(store / "wiki.db")) as db:
        return {
            "edges": sorted(
                db.execute("SELECT source_node_id, target_node_id, edge_type FROM graph_edges")
            ),
            "symbols": sorted(db.execute("SELECT symbol_id, start_line FROM wiki_symbols")),
        }


def test_a_commit_undone_after_a_failed_update_leaves_no_row(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit({"ledger.py": _LEDGER, "tests/test_books.py": _IDLE})
    repo.init()

    repo.commit({"tests/test_books.py": _CALLS, "extra.py": "def more():\n    return 2\n"})
    with monkeypatch.context() as patched:
        patched.setattr(persist, "persist_incremental_security_findings", _fails)
        half = _rows(repo.run(repo.path, _UPDATE))
    repo.commit({"tests/test_books.py": _IDLE, "extra.py": None})
    fresh = _rows(repo.fresh())
    assert half != fresh
    assert _rows(repo.run(repo.path, _UPDATE)) == fresh


def test_a_new_parser_is_not_stamped_while_its_symbols_are_owed(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit({"ledger.py": _LEDGER, "other.py": "OLD = 1\n"})
    fresh = _rows(repo.init())
    # The rows another parser wrote for a file no commit touches.
    with closing(sqlite3.connect(repo.path / ".repowise" / "wiki.db")) as db:
        db.execute("UPDATE wiki_symbols SET start_line = 40 WHERE file_path = 'ledger.py'")
        db.commit()
    monkeypatch.setattr(graph_fingerprint, "graph_fingerprint", lambda: "a-new-parser")

    repo.commit({"other.py": "OLD = 2\n"})
    with monkeypatch.context() as patched:
        patched.setattr(persist, "persist_incremental_symbols", _fails)
        assert _rows(repo.run(repo.path, _UPDATE)) != fresh
    assert _rows(repo.run(repo.path, _UPDATE)) == fresh
