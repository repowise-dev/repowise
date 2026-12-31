"""The blame rows of a function go with the function, also when it was the file's last."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from tests.integration.test_update_moved_bars import _UPDATE, _Repo, _shown
from tests.integration.update_parity.store_compare import compare

_PRICE, _TAX = "shop/price.py", "shop/tax.py"
_TABLE = "git_function_blame"
_BASE = {
    "shop/__init__.py": "",
    _PRICE: "RATE = 2\n\n\ndef price(row):\n    return row * RATE\n",
    _TAX: "def tax(row):\n    return row / 5\n",
}


def _blamed(store: Path) -> set[str]:
    with closing(sqlite3.connect(store / "wiki.db")) as db:
        return {path for (path,) in db.execute("SELECT file_path FROM git_function_blame")}


def test_blame_rows_follow_their_functions_over_several_updates(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    assert _blamed(repo.init()) == {_PRICE, _TAX}

    # The last function goes, comes back, goes with all the text, and the file goes.
    for text, blamed in (
        ("RATE = 2\n", {_TAX}),
        (_BASE[_PRICE], {_PRICE, _TAX}),
        ("", {_TAX}),
        (_BASE[_PRICE], {_PRICE, _TAX}),
        (None, {_TAX}),
    ):
        repo.commit({_PRICE: text})
        store = repo.run(repo.path, _UPDATE)
        assert _blamed(store) == blamed
    different = [d for d in compare(store, repo.fresh())[0] if d.label.startswith(_TABLE)]
    assert not different, _shown(different)


def test_blame_rows_go_when_the_edit_was_indexed_before_the_commit(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    repo.init()
    repo.write({_PRICE: "RATE = 2\n"})
    repo.run(repo.path, ("update", "--working-tree", "--no-workspace", "--no-agents"))
    repo.commit({})
    store = repo.run(repo.path, _UPDATE)
    different = [d for d in compare(store, repo.fresh())[0] if d.label.startswith(_TABLE)]
    assert _blamed(store) == {_TAX}
    assert not different, _shown(different)
