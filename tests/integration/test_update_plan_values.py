"""The users and the gain a stored plan states are the ones a fresh index states.

Both move without an edit of the plan's file: a file elsewhere imports it or stops, and
the findings the gain is priced from follow history and tests.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from tests.integration.test_update_moved_bars import _UPDATE, _Repo, _shown
from tests.integration.update_parity.store_compare import Difference, compare

_WORKING_TREE = ("update", "--working-tree", "--no-workspace", "--no-agents")


def _cloned(name: str) -> str:
    """The same long body in every file that has it."""
    body = "".join(
        f"    if row['field{i}'] > {i}:\n"
        f"        total += row['field{i}'] * {i + 3} - row['other{i}']\n"
        f"        seen.append('field{i}')\n"
        for i in range(14)
    )
    return f"def {name}(row, seen):\n    total = 0\n{body}    return total\n"


def _user(module: str, i: int) -> dict[str, str]:
    return {
        f"uses/{module}_{i}.py": (
            f"from shop.{module} import {module}\n\n\n"
            f"def use_{module}_{i}(row):\n    return {module}(row, [])\n"
        )
    }


_BASE = {
    "shop/__init__.py": "",
    "uses/__init__.py": "",
    "shop/orders.py": _cloned("orders"),
    "shop/refunds.py": _cloned("refunds"),
    "shop/other.py": "def other(row):\n    return row\n",
    **_user("orders", 0),
    **_user("refunds", 0),
}


def _callers(store: Path) -> list[int]:
    """The users of refunds.py, the other file of the plan kept in orders.py."""
    with closing(sqlite3.connect(store / "wiki.db")) as db:
        return [
            json.loads(blast)["callers"]
            for (blast,) in db.execute(
                "SELECT blast_radius_json FROM refactoring_suggestions"
                " WHERE refactoring_type = 'extract_helper' AND status = 'open'"
            )
        ]


def _lifecycle(store: Path) -> dict[str, tuple]:
    """Each plan's status, and when that last changed."""
    with closing(sqlite3.connect(store / "wiki.db")) as db:
        return {
            plan: (status, changed)
            for plan, status, changed in db.execute(
                "SELECT public_id, status, status_changed_at FROM refactoring_suggestions"
            )
        }


def _updated(repo: _Repo, args: tuple[str, ...]) -> Path:
    """The store after an update. A plan keeps the date of its status until that changes."""
    was = _lifecycle(repo.path / ".repowise")
    store = repo.run(repo.path, args)
    for plan, (status, changed) in _lifecycle(store).items():
        before = was.get(plan, (status, None))
        assert before[0] != status or before[1] == changed, plan
    return store


def _of_plans(store: Path, fresh: Path) -> list[Difference]:
    """The plans that differ, but for the history a fresh index has none of: a plan that is
    gone, and when one came back (``_updated`` holds every other date)."""
    return [
        d
        for d in compare(store, fresh)[0]
        if d.label.startswith("refactoring_")
        and not d.label.endswith("status_changed_at")
        and not (d.label == "refactoring_opportunities.-row" and "resolved" in d.left)
    ]


def test_a_plan_follows_the_users_of_its_files_over_several_updates(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    assert _callers(repo.init()) == [1]

    for files, callers in (
        (_user("refunds", 1), 2),
        ({**_user("orders", 1), **_user("refunds", 2)}, 3),
        # Nothing is scored in these two: one only deletes, one is no code.
        ({"uses/refunds_1.py": None}, 2),
        ({"README.md": "# Shop\n"}, 2),
        # The findings of refunds.py and orders.py move with their history, not this plan's text.
        ({"shop/refunds.py": _cloned("refunds") + "\n\nLIMIT = 1\n"}, 2),
        ({"shop/refunds.py": _cloned("refunds") + "\n\nLIMIT = 2\n"}, 2),
    ):
        repo.commit(files)
        store = _updated(repo, _UPDATE)
        assert _callers(store) == [callers], files
        different = _of_plans(store, repo.fresh())
        assert not different, _shown(different)


def test_a_user_indexed_before_its_commit_is_counted(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    repo.init()
    for i in (1, 2):
        repo.write(_user("refunds", i))
        _updated(repo, _WORKING_TREE)
        repo.commit({})
        store = _updated(repo, _UPDATE)
        assert _callers(store) == [1 + i]
    different = _of_plans(store, repo.fresh())
    assert not different, _shown(different)
