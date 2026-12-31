"""Commands that write pages from a fresh parse pick the symbols a fresh index picks.

Only health analysis measures complexity, and it ranks symbols for a page of their own.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.core.workspace.config import RepoEntry, WorkspaceConfig

from .test_update_store_parity import _INIT, _commit, _invoke, _seed, _write

_PLAIN = "".join(f"    value += {i}\n" for i in range(8))
_BRANCHES = "".join(f"    if value > {i}:\n        value += {i}\n" for i in range(4))
#: Same callers and length, so only complexity ranks the branching ones first.
_NAMES = [f"plain{i:02}" for i in range(60)] + [f"tangled{i:02}" for i in range(4)]
_FILES = {
    **{
        f"src/lib/{name}.py": f"def {name}(value):\n{_BRANCHES if 'tangled' in name else _PLAIN}"
        "    return value\n"
        for name in _NAMES
    },
    "src/lib/use.py": "".join(f"from lib.{n} import {n}\n" for n in _NAMES)
    + "\n\ndef run(v):\n"
    + "".join(f"    {n}(v)\n" for n in _NAMES)
    + "    return v\n",
}


def _spotlights(repo: Path) -> dict[str, str]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        return dict(
            conn.execute("SELECT id, content FROM wiki_pages WHERE id LIKE 'symbol_spotlight:%'")
        )


def _pages(repo: Path) -> dict[str, tuple[str, str]]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        rows = conn.execute("SELECT id, title, content FROM wiki_pages").fetchall()
    return {page_id: (title, content) for page_id, title, content in rows}


def _repo(path: Path) -> Path:
    _seed(path)
    _write(path, _FILES)
    _commit(path, "feat: library")
    for i in range(4):  # two files that change together
        _write(path, {p: f"{_FILES[p]}# {i}\n" for p in ("src/lib/use.py", "src/lib/plain00.py")})
        _commit(path, f"fix: round {i}")
    return path


def _assert_picks_by_complexity(pages: dict[str, str]) -> None:
    tangled = {f"symbol_spotlight:src/lib/{n}.py::{n}" for n in _NAMES if "tangled" in n}
    assert tangled <= pages.keys()
    assert all("**Estimated complexity:** 5" in pages[i] for i in tangled)


@pytest.fixture(autouse=True)
def _own_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)


def test_a_restyle_keeps_the_picked_symbols(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo")
    runner = CliRunner()
    _invoke(runner, repo, *_INIT)
    before = _spotlights(repo)
    _assert_picks_by_complexity(before)

    _invoke(runner, repo, "restyle", "reference", "--provider", "mock", "--yes")
    assert _spotlights(repo) == before


def test_an_added_workspace_repo_gets_the_pages_init_writes(tmp_path: Path) -> None:
    from repowise.cli.commands.workspace_cmd import _run_index_for_repo

    fresh = _repo(tmp_path / "fresh" / "added")
    _invoke(CliRunner(), fresh, *_INIT)

    ws_root = tmp_path / "ws"
    added = _repo(ws_root / "added")
    config = WorkspaceConfig(repos=[RepoEntry(path="added", alias="added")])
    _run_index_for_repo(added, "added", ws_root, config, docs_mode="deterministic")

    expected = _spotlights(fresh)
    _assert_picks_by_complexity(expected)
    assert _spotlights(added) == expected
    written, added_pages = _pages(fresh), _pages(added)
    assert added_pages.keys() == written.keys()
    assert (added / ".repowise" / "knowledge-graph.json").is_file()
    assert [i for i in written if added_pages[i] != written[i]] == []
