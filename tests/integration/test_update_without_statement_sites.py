"""An index or update that leaves the statement sites out differs in that table alone."""

from __future__ import annotations

import json
import shutil
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from repowise.core.workspace import statement_sites
from repowise.core.workspace.statement_sites import without_statement_sites

from .test_origin_change_update import _APP, _git, _index_under_the_old_rule, _run
from .update_parity.store_compare import compare

_TABLES = ("statement_sites", "statement_sites_stamp")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "shop"
    (root / "web/samples/hello").mkdir(parents=True)
    # An example under today's rule, production code under the older one.
    (root / "web/samples/hello/app.py").write_text(_APP.format(name="hello"), encoding="utf-8")
    (root / "web/app.py").write_text(_APP.format(name="shop"), encoding="utf-8")
    (root / "web/notes.py").write_text("def note():\n    return 1\n", encoding="utf-8")
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
    _git(root, "init", "-q")
    _git(root, "add", "web")
    _git(root, "commit", "-qm", "init")
    return root


def _kept(repo: Path, name: str) -> Path:
    """A copy of the store as it is now."""
    return Path(shutil.copytree(repo / ".repowise", repo.parent / name))


def _restore(repo: Path, store: Path) -> None:
    shutil.rmtree(repo / ".repowise")
    shutil.copytree(store, repo / ".repowise")


def _commit(repo: Path, rel: str, text: str) -> None:
    with (repo / rel).open("a", encoding="utf-8") as fh:
        fh.write(text)
    _git(repo, "commit", "-qam", "edit")


def _rows(store: Path) -> list[int]:
    with closing(sqlite3.connect(store / "wiki.db")) as db:
        return [db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in _TABLES]


def _other_tables(left: Path, right: Path) -> list:
    return [d for d in compare(left, right)[0] if d.label.partition(".")[0] not in _TABLES]


def _index(repo: Path) -> None:
    _run("init", repo)


def _index_with_older_scores(repo: Path) -> None:
    """The next update scores every file again."""
    _run("init", repo)
    path = repo / ".repowise" / "state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    state["health_analyzer_version"] -= 1
    path.write_text(json.dumps(state), encoding="utf-8")


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Each read of the repository's statement sites."""
    seen: list[Path] = []
    read = statement_sites.read_statement_sites

    async def counted(session: Any, repo_id: str, repo_path: Path, *args: Any) -> Any:
        seen.append(repo_path)
        return await read(session, repo_id, repo_path, *args)

    monkeypatch.setattr(statement_sites, "read_statement_sites", counted)
    return seen


def test_an_index_without_the_table_equals_one_with_it(repo: Path, reads: list[Path]) -> None:
    _run("init", repo)
    whole = _kept(repo, "whole")
    assert _rows(whole) == [1, 1]
    # The key owners are hashed under is made once per store: keep it.
    key = (repo / ".repowise" / "events.key").read_bytes()
    shutil.rmtree(repo / ".repowise")
    (repo / ".repowise").mkdir()
    (repo / ".repowise" / "events.key").write_bytes(key)
    reads.clear()
    with without_statement_sites():
        _run("init", repo)
    assert reads == []
    assert _rows(repo / ".repowise") == [0, 0]
    assert _other_tables(whole, repo / ".repowise") == []


@pytest.mark.parametrize("index", [_index, _index_with_older_scores, _index_under_the_old_rule])
def test_an_update_without_the_table_equals_one_with_it_and_the_next_fills_it(
    repo: Path, reads: list[Path], index: Callable[[Path], None]
) -> None:
    index(repo)
    before = _kept(repo, "before")
    _commit(repo, "web/app.py", '\n\ndef drop():\n    db.execute("DELETE FROM items")\n')
    _run("update", repo)
    whole = _kept(repo, "whole")
    assert _rows(whole) == [2, 1]

    _restore(repo, before)
    reads.clear()
    with without_statement_sites():
        _run("update", repo)
    assert reads == []
    without = _kept(repo, "without")
    assert _rows(without) == [0, 0]
    assert _other_tables(whole, without) == []

    # A commit that touches no site fills the table as if it had never been left out.
    _commit(repo, "web/notes.py", "\n\ndef other():\n    return 2\n")
    _run("update", repo)
    filled = _kept(repo, "filled")
    _restore(repo, whole)
    _run("update", repo)
    assert _rows(filled) == [2, 1]
    assert compare(repo / ".repowise", filled)[0] == []
