"""A workspace update that re-scores every file knows what the commit changed.

It leaves out the pass over the changed files alone, so the re-score itself carries their
functions' lineage, and the rows written before it hold their measured complexity.
"""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.core.cache_seal import load_sealed_pickle
from repowise.core.pipeline.incremental import rescore
from repowise.core.pipeline.incremental.graph_seed import _CACHE_NAME
from repowise.core.workspace.update import update_single_repo_index

from .test_update_store_parity import _INIT, _branchy, _commit, _git, _invoke, _seed, _write


def _one(repo: Path, sql: str) -> object:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        ((value,),) = conn.execute(sql).fetchall()
    return value


def _lineage(repo: Path, name: str) -> object:
    return _one(repo, f"SELECT lineage_id FROM function_facts WHERE symbol_id LIKE '%::{name}'")


def _complexity(repo: Path) -> object:
    return _one(repo, "SELECT complexity_estimate FROM wiki_symbols WHERE name = 'busy'")


@pytest.mark.parametrize("fails", [False, True], ids=["re-scored", "re-score fails"])
def test_functions_whose_file_was_renamed_or_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    repo = tmp_path / "repo"
    _seed(repo)
    _write(repo, {"src/app/busy.py": _branchy("busy"), "src/app/gone.py": _branchy("leaves")})
    _commit(repo, "feat: busy")
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")
    _invoke(CliRunner(), repo, *_INIT)
    lineage, complexity = [_lineage(repo, n) for n in ("busy", "leaves")], _complexity(repo)
    assert all(lineage)
    assert complexity > 5

    _git(repo, "mv", "src/app/busy.py", "src/app/hectic.py")
    edited = _branchy("busy").replace("total += a\n", "total += a + 1\n")
    # The other function moves into a file that already is there; its own is deleted.
    _git(repo, "rm", "-q", "src/app/gone.py")
    caller = (repo / "src/app/caller.py").read_text(encoding="utf-8")
    moved = f"{caller}\n\n{_branchy('leaves')}"
    _write(repo, {"src/app/hectic.py": edited, "src/app/caller.py": moved})
    _commit(repo, "refactor: rename busy")
    if fails:

        async def _fails(*_a, **_k):
            raise RuntimeError("no memory")

        monkeypatch.setattr(rescore, "rescore_health_from_store", _fails)
    result = asyncio.run(update_single_repo_index(repo, rescore_health=True))

    assert (result.error, result.health_rescored) == (None, not fails)
    assert _complexity(repo) == complexity
    if not fails:
        assert [_lineage(repo, n) for n in ("busy", "leaves")] == lineage
        # The next update can tell what this re-score judged the files by.
        kept = load_sealed_pickle(repo / ".repowise" / _CACHE_NAME, domain=_CACHE_NAME)
        assert kept["health_usage"]
