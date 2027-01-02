"""After an update a symbolic link's rows are those of a fresh index, as its target moves."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from .test_update_moved_bars import _UPDATE, _Repo

_CORE = "def used(value):\n    return value\n"
_LONGER = _CORE + "\n\ndef more(value):\n    if value:\n        return 1\n    return 2\n"
_LINK = "links/alias.py"


def _rows(store: Path) -> dict[str, list[tuple]]:
    """What the index holds of the link."""
    queries = {
        "symbols": "SELECT symbol_id, start_line, end_line FROM wiki_symbols WHERE file_path = ?",
        "graph": "SELECT node_id FROM graph_nodes WHERE node_id = ? OR file_path = ?1",
        "health": "SELECT nloc, max_ccn, score FROM health_file_metrics WHERE file_path = ?",
    }
    with closing(sqlite3.connect(store / "wiki.db")) as db:
        return {name: sorted(db.execute(sql, (_LINK,))) for name, sql in queries.items()}


def test_a_link_follows_the_file_it_points_at(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.write({"pkg/__init__.py": "", "pkg/core.py": _CORE, "main.py": "print(1)\n"})
    (repo.path / "links").mkdir()
    try:
        (repo.path / _LINK).symlink_to(Path("..", "pkg", "core.py"))
    except OSError:
        pytest.skip("this machine makes no symbolic links")
    repo.commit({})
    first = _rows(repo.init())
    assert all(first.values())

    seen = []
    for text in (_LONGER, None, _CORE):
        repo.commit({"pkg/core.py": text})
        seen.append(_rows(repo.run(repo.path, _UPDATE)))
        assert seen[-1] == _rows(repo.fresh())
    longer, gone, back = seen
    assert len(longer["symbols"]) == 2
    assert not any(gone.values())
    assert back == first
