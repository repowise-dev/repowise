"""Symbols that share one id (an overload set, a function defined twice) after an update.

The store keeps one row, and one complexity, for the id. Rows and pages have to be a fresh index's, also for
files the update did not touch.
"""

from __future__ import annotations

import asyncio
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.core.workspace.update import update_single_repo_index

from .test_update_store_parity import _INIT, _commit, _invoke, _rows, _seed, _write

_OVERLOADED = '''from typing import overload


@overload
def clean(value: str) -> str: ...


@overload
def clean(value: int) -> int: ...


def clean(value):
    """Clean one value for storage."""
    if value is None:
        return ""
    for part in str(value):
        if part == "x" and value:
            return part
    return value
'''
_TWICE = '''import sys

if sys.version_info > (3, 0):

    def pick(value):
        """Pick on a new Python."""
        return value

else:

    def pick(value):
        """Pick on an old Python."""
        if value > 3:
            return 1
        if value > 9:
            return 2
        return value
'''
# The stored definition is the small one; the page is of the first.
_WRAPPED = """def answer(value):
    \"\"\"Answer one question from the store.\"\"\"
    if value is None:
        return ""
    for part in str(value):
        if part == "x" and value:
            return part
    return value


_answer = answer


def answer(value):
    return _answer(value)
"""
# Documented on its first signature, as TypeScript code is: that one is the page.
_TYPED = """/** Reject a change past draft. Callers run it before they write. */
export function guard(value: number): number;
export function guard(value: string): string;
export function guard(value: any): any {
  if (value === null) {
    return 0;
  }
  if (value === 1 && value) {
    return 1;
  }
  return value;
}
"""
_USE = (
    "from app.over import clean\nfrom app.twice import pick\nfrom app.wrapped import answer\n\n\n"
    "def use(v):\n    return answer(clean(pick(v)))\n"
)
_FILES = {
    "src/app/over.py": _OVERLOADED,
    "src/app/twice.py": _TWICE,
    "src/app/wrapped.py": _WRAPPED,
    "src/web/guard.ts": _TYPED,
    "src/web/save.ts": "import { guard } from './guard';\n\n"
    "export function save(v: any) {\n  return guard(v);\n}\n",
    "src/app/use.py": _USE,
    "src/app/again.py": _USE,
    "src/app/lone.py": "def lone(x):\n    return x\n",
}
_SYMBOLS = "SELECT symbol_id, start_line, signature, complexity_estimate FROM wiki_symbols"
_PAGES = (
    "SELECT id, freshness_status, content FROM wiki_pages WHERE id LIKE 'symbol_spotlight:%'"
)


def _read(repo: Path, sql: str) -> list[tuple]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        return _rows(conn, sql)


@pytest.mark.parametrize("due", [True, False], ids=["re-score due", "not due"])
@pytest.mark.parametrize("workspace", [False, True], ids=["cli", "workspace"])
def test_shared_ids_read_as_in_a_fresh_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, workspace: bool, due: bool
) -> None:
    def _use(repo: Path) -> None:
        url = f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}"
        monkeypatch.setenv("REPOWISE_DB_URL", url)

    # The git rows decay with the commit dates.
    stamp = f"{int(time.time()) - 60} +0000"
    monkeypatch.setenv("GIT_AUTHOR_DATE", stamp)
    monkeypatch.setenv("GIT_COMMITTER_DATE", stamp)
    monkeypatch.setenv("REPOWISE_FULL_RESCORE_INTERVAL_DAYS", "0" if due else "7")
    repo = tmp_path / "updated" / "repo"
    _seed(repo)
    _write(repo, _FILES)
    _commit(repo, "feat: shared ids")
    runner = CliRunner()
    _use(repo)
    _invoke(runner, repo, *_INIT)

    _write(repo, {"src/app/lone.py": "def lone(x):\n    return x\n\n\ndef more(y):\n    return y\n"})
    _commit(repo, "feat: more")
    if workspace:
        result = asyncio.run(update_single_repo_index(repo, rescore_health=due))
        assert result.error is None
    else:
        _invoke(runner, repo, "update", "--index-only", "--no-workspace", "--no-agents")

    fresh = tmp_path / "fresh" / "repo"
    shutil.copytree(repo, fresh, ignore=shutil.ignore_patterns(".repowise"))
    _use(fresh)
    _invoke(runner, fresh, *_INIT)
    assert _read(repo, _SYMBOLS) == _read(fresh, _SYMBOLS)
    pages = {row[0]: row for row in _read(repo, _PAGES)}
    expected = {row[0]: row for row in _read(fresh, _PAGES)}
    shared = {
        f"symbol_spotlight:src/{name}"
        for name in (
            "app/over.py::clean",
            "app/twice.py::pick",
            "app/wrapped.py::answer",
            "web/guard.ts::guard",
        )
    }
    assert shared <= expected.keys()
    assert {i: pages.get(i) for i in shared} == {i: expected[i] for i in shared}
    assert "Reject a change past draft" in expected["symbol_spotlight:src/web/guard.ts::guard"][2]
    if not workspace:
        assert pages == expected
