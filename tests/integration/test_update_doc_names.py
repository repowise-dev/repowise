"""A name in a document that git could not look up is looked up by the next update."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from repowise.core.analysis.doc_drift import symbols

from .test_update_moved_bars import _INIT, _UPDATE, _Repo

_CODE = "def load_items(path):\n    return path\n\n\ndef keep():\n    return 1\n"
_START = {"app/items.py": _CODE, "docs/guide.md": "# Guide\n\nCall `load_items()` first.\n"}
_GONE = {"app/items.py": "def keep():\n    return 1\n"}


def _found(store: Path) -> list[tuple]:
    with closing(sqlite3.connect(store / "wiki.db")) as db:
        return db.execute(
            "SELECT file_path, line_number, target, evidence_json FROM doc_drift_findings "
            "WHERE kind = 'symbol'"
        ).fetchall()


def _without_an_answer(repo: _Repo, monkeypatch: pytest.MonkeyPatch, args: tuple) -> list[tuple]:
    with monkeypatch.context() as failing:
        failing.setattr(symbols, "tree_mentions", lambda *_a, **_k: None)
        return _found(repo.run(repo.path, args))


def test_an_update_answers_what_the_last_one_could_not(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_START)
    repo.init()
    repo.commit(_GONE)
    assert _without_an_answer(repo, monkeypatch, _UPDATE) == []

    # Neither the document nor the name is in this change.
    repo.commit({"app/other.py": "def other():\n    return 2\n"})
    now = _found(repo.run(repo.path, _UPDATE))
    assert [row[2] for row in now] == ["load_items"]
    assert now == _found(repo.fresh())

    # A file that is no document names it again: only the search can tell.
    repo.commit({"app/names.txt": "load_items\n"})
    assert _without_an_answer(repo, monkeypatch, _UPDATE) == now
    repo.commit({"app/other.py": None})
    assert _found(repo.run(repo.path, _UPDATE)) == _found(repo.fresh()) == []


def test_an_update_answers_what_the_first_index_could_not(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_START)
    repo.commit(_GONE)
    assert _without_an_answer(repo, monkeypatch, _INIT) == []
    repo.commit({"app/other.py": "def other():\n    return 2\n"})
    now = _found(repo.run(repo.path, _UPDATE))
    assert [row[2] for row in now] == ["load_items"]
    assert now == _found(repo.fresh())
