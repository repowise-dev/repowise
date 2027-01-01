"""A clone plan follows every file that has the block, not only the one it is kept in."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from tests.integration import test_update_moved_bars as repos
from tests.integration.test_update_moved_bars import _UPDATE, _Repo, _shown
from tests.integration.test_update_plan_values import _WORKING_TREE, _cloned, _of_plans, _updated

_A, _B, _C = "shop/orders.py", "shop/refunds.py", "shop/returns.py"
_COPIES = {_A: _cloned("orders"), _B: _cloned("refunds"), _C: _cloned("returns")}
_ALONE = "def alone(row):\n    return row\n"
_LOWER = "LIMIT = 1\nOTHER = 2\n\n\n"


def _plans(store: Path) -> list[tuple[str, list[str]]]:
    """Where each open clone plan is kept, and the files it names."""
    with closing(sqlite3.connect(store / "wiki.db")) as db:
        rows = db.execute(
            "SELECT file_path, plan_json FROM refactoring_suggestions"
            " WHERE refactoring_type = 'extract_helper' AND status = 'open'"
        )
        return [(path, [o["file"] for o in json.loads(plan)["occurrences"]]) for path, plan in rows]


_STEPS = (
    # Lower in a file that is not the plan's own.
    ({_B: _LOWER + _COPIES[_B]}, [(_A, [_A, _B, _C])]),
    # A copy goes, and comes back.
    ({_C: _ALONE}, [(_A, [_A, _B])]),
    (_COPIES, [(_A, [_A, _B, _C])]),
    # The file the plan is kept in goes: another one keeps it now.
    ({_A: None}, [(_B, [_B, _C])]),
    ({_C: _LOWER + _COPIES[_C]}, [(_B, [_B, _C])]),
    # The last copy but one goes.
    ({_C: None}, []),
)


@pytest.mark.parametrize("before_commit", [False, True], ids=["commit", "working-tree-first"])
def test_a_clone_plan_follows_its_copies_over_several_updates(
    tmp_path, monkeypatch, before_commit
) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit({"shop/__init__.py": "", "shop/other.py": _ALONE, **_COPIES})
    assert _plans(repo.init()) == [(_A, [_A, _B, _C])]

    for files, plans in _STEPS:
        if before_commit:
            repo.write(files)
            _updated(repo, _WORKING_TREE)
            repo.commit({})
        else:
            repo.commit(files)
        store = _updated(repo, _UPDATE)
        assert _plans(store) == plans, files
        different = _of_plans(store, repo.fresh())
        assert not different, _shown(different)


def test_a_fast_index_keeps_no_plan_on_a_file_that_is_gone(tmp_path, monkeypatch) -> None:
    """It holds no history of files that change together, and neither does a fresh one."""
    monkeypatch.setattr(repos, "_INIT", (*repos._INIT, "--mode", "fast"))
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit({"shop/__init__.py": "", "shop/other.py": _ALONE, **_COPIES})
    assert _plans(repo.init()) == [(_A, [_A, _B, _C])]
    for gone, plans in ((_C, [(_A, [_A, _B])]), (_B, [])):
        repo.commit({gone: None})
        store = _updated(repo, _UPDATE)
        assert _plans(store) == plans
        different = _of_plans(store, repo.fresh())
        assert not different, _shown(different)


def test_a_folder_without_git_names_the_files_that_are_left(tmp_path, monkeypatch) -> None:
    """It has no history to know, on an update as on a fresh index."""
    # A parent checkout would make the folder part of its git repository.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    repo = _Repo(tmp_path, monkeypatch)
    (repo.path / ".git").rename(tmp_path / "git")
    repo.write({"shop/__init__.py": "", "shop/other.py": _ALONE, **_COPIES})
    assert _plans(repo.init()) == [(_A, [_A, _B, _C])]
    repo.write({_C: _ALONE})
    store = _updated(repo, _UPDATE)
    assert _plans(store) == [(_A, [_A, _B])]
    different = _of_plans(store, repo.fresh())
    assert not different, _shown(different)
