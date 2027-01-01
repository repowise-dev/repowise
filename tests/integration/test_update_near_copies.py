"""Of a group of near-copies in one folder one file has a page, after an update too.

An update renders the changed files alone. A changed copy got a page of its own there, and
when the file with the page went, no other took it over.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .test_update_moved_bars import _UPDATE, _Repo


def _file_pages(store: Path) -> set[str]:
    with closing(sqlite3.connect(store / "wiki.db")) as db:
        return {
            path
            for (path,) in db.execute(
                "SELECT target_path FROM wiki_pages"
                " WHERE page_type = 'file_page' AND freshness_status != 'tombstone'"
            )
        }


def _step(table: str) -> str:
    return f'def upgrade(db):\n    db.run("{table}")\n\n\ndef downgrade(db):\n    db.drop("{table}")\n'


def test_an_update_leaves_one_page_for_a_group_of_near_copies(tmp_path, monkeypatch):
    repo = _Repo(tmp_path, monkeypatch)
    copies = [f"steps/s{i}.py" for i in range(5)]
    repo.commit(
        {
            **{path: _step(path[6:8]) for path in copies},
            "app/runner.py": "def run_all(steps):\n    return [step.name for step in steps]\n",
        }
    )
    assert _file_pages(repo.init()) == {"steps/s0.py", "app/runner.py"}

    state = repo.path / ".repowise" / "state.json"

    def follow(files: dict[str, str | None]) -> set[str]:
        repo.commit(files)
        pages = _file_pages(repo.run(repo.path, _UPDATE))
        assert pages == _file_pages(repo.fresh())
        assert "file_page_fill_commit" not in json.loads(state.read_text(encoding="utf-8"))
        return pages & {*copies, "steps/moved.py", "steps/s9.py"}

    assert follow({"steps/s3.py": _step("other")}) == {"steps/s0.py"}
    assert follow({"steps/s4.py": None, "steps/moved.py": _step("s4")}) == {"steps/moved.py"}
    assert follow({"steps/s9.py": _step("s9")}) == {"steps/moved.py"}
    # The file with the page goes: the next in line takes over.
    assert follow({"steps/moved.py": None}) == {"steps/s0.py"}
    assert follow({"steps/s1.py": None}) == {"steps/s0.py"}
    # Two of a kind are no group: each has its page.
    assert follow({"steps/s9.py": None, "steps/s0.py": None}) == {"steps/s2.py", "steps/s3.py"}
