"""A signal goes to zero in an update when the commits behind it leave the walked window.

Co-change and change entropy are read from the newest commits only. A file nobody edits
loses them once enough other commits came after, and every other file is ranked against it.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from repowise.core.ingestion.git_indexer import _incremental, indexer

from .test_update_moved_bars import _INIT, _UPDATE, _Repo
from .update_parity.store_compare import compare

_WINDOW = 5
_SIGNALS = ("change_entropy", "co_change_partner_count", "co_change_mass")


def _signals(store: Path) -> dict[str, tuple]:
    with closing(sqlite3.connect(store / "wiki.db")) as db:
        rows = db.execute(f"SELECT file_path, {', '.join(_SIGNALS)} FROM git_metadata")
        return {path: tuple(values) for path, *values in rows}


def _pair(names: tuple[str, str], value: int) -> dict[str, str]:
    return {f"app/{name}.py": f"def {name}():\n    return {value}\n" for name in names}


def test_a_signal_ends_when_its_commits_leave_the_window(tmp_path, monkeypatch):
    for module in (indexer, _incremental):
        monkeypatch.setattr(module, "_DEFAULT_CO_CHANGE_COMMIT_LIMIT", _WINDOW)
    init = (*_INIT, "--commit-limit", str(_WINDOW))
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit({"app/__init__.py": ""})
    # Together twice, then never again.
    for value in range(2):
        repo.commit(_pair(("old", "gone"), value))
    store = repo.run(repo.path, init)
    before = _signals(store)
    assert all(before["app/old.py"]) and all(before["app/gone.py"])

    for value in range(_WINDOW + 1):
        repo.commit(_pair(("new", "next"), value))
        store = repo.run(repo.path, _UPDATE)
        fresh = repo.fresh(init)
        found = compare(store, fresh)[0]
        history = [d for d in found if d.label.startswith("git_metadata")]
        assert not history, (value, history)
    assert _signals(store)["app/old.py"] == (0, 0, 0)
    assert all(_signals(store)["app/new.py"])
