"""A workspace update that re-scores every file knows what the commit changed.

It leaves out the pass over the changed files alone, so the re-score itself carries their
functions' lineage, and the rows written before it hold their measured complexity.
"""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from repowise.core.analysis.health import HealthAnalyzer
from repowise.core.cache_seal import load_sealed_pickle
from repowise.core.persistence.crud.analysis import function_facts
from repowise.core.pipeline.incremental import load_departed_functions, rescore
from repowise.core.pipeline.incremental.graph_seed import _CACHE_NAME
from repowise.core.workspace.update import update_single_repo_index

from .test_update_store_parity import _INIT, _branchy, _commit, _git, _invoke, _seed, _write


def _one(repo: Path, sql: str) -> object:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        ((value,),) = conn.execute(sql).fetchall()
    return value


def _lineage(repo: Path, name: str) -> object:
    return _one(repo, f"SELECT lineage_id FROM function_facts WHERE symbol_id LIKE '%::{name}'")


def _complexity(repo: Path, name: str) -> object:
    return _one(repo, f"SELECT complexity_estimate FROM wiki_symbols WHERE name = '{name}'")


def _snapshots(repo: Path) -> object:
    return _one(repo, "SELECT count(*) FROM health_snapshots")


@pytest.mark.parametrize(
    "fails",
    [(), ("re-score",), ("measuring",), ("re-score", "measuring")],
    ids=lambda fails: f"fails: {' and '.join(fails) or 'nothing'}",
)
def test_functions_whose_file_was_renamed_or_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails: tuple[str, ...]
) -> None:
    repo = tmp_path / "repo"
    _seed(repo)
    _write(repo, {"src/app/busy.py": _branchy("busy"), "src/app/gone.py": _branchy("leaves")})
    _commit(repo, "feat: busy")
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")
    _invoke(CliRunner(), repo, *_INIT)
    taken = _snapshots(repo)
    lineage, complexity = [_lineage(repo, n) for n in ("busy", "leaves")], _complexity(repo, "busy")
    assert all(lineage)
    assert complexity > 5

    _git(repo, "mv", "src/app/busy.py", "src/app/hectic.py")
    edited = _branchy("busy").replace("total += a\n", "total += a + 1\n")
    # The other function moves into a file that already is there; its own is deleted.
    _git(repo, "rm", "-q", "src/app/gone.py")
    caller = (repo / "src/app/caller.py").read_text(encoding="utf-8")
    # `run` stays where it is and gets as many branches as `busy` has.
    moved = f"{caller.split('def run')[0]}{_branchy('run')}\n\n{_branchy('leaves')}"
    _write(repo, {"src/app/hectic.py": edited, "src/app/caller.py": moved})
    _commit(repo, "refactor: rename busy")

    def _fails(*_a, **_k):
        raise RuntimeError("no memory")

    if "re-score" in fails:
        monkeypatch.setattr(rescore, "rescore_health_from_store", _fails)
    if "measuring" in fails:
        # The symbol rows are then written without it, and the pass that scores puts it right.
        monkeypatch.setattr(HealthAnalyzer, "measure_complexity", _fails)
    result = asyncio.run(update_single_repo_index(repo, rescore_health=True))

    assert (result.error, result.health_rescored) == (None, "re-score" not in fails)
    assert [_complexity(repo, n) for n in ("busy", "run")] == [complexity, complexity]
    # One point in the trend, though the prune of the deleted file takes one of its own.
    assert _snapshots(repo) == taken + 1
    # A failed re-score gives the changed files their own pass, so both hold either way.
    assert [_lineage(repo, n) for n in ("busy", "leaves")] == lineage
    # The next update can tell what this one judged the files by.
    kept = load_sealed_pickle(repo / ".repowise" / _CACHE_NAME, domain=_CACHE_NAME)
    assert kept["health_usage"]


def test_a_change_no_pass_could_score_owes_its_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _seed(repo)
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")
    _invoke(CliRunner(), repo, *_INIT)
    _write(repo, {"src/app/caller.py": _branchy("run")})
    _commit(repo, "feat: run")

    async def _fails(*_a, **_k):
        raise RuntimeError("no memory")

    monkeypatch.setattr(rescore, "rescore_health_from_store", _fails)
    monkeypatch.setattr(rescore, "_store_left_out", _fails)
    result = asyncio.run(update_single_repo_index(repo, rescore_health=True))

    assert (result.error, result.health_owed) == (None, True)
    assert result.pending_repair["steps"] == ["Health analysis"]


def test_functions_of_removed_files_that_cannot_be_read_do_not_stop_the_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _seed(repo)
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")
    _invoke(CliRunner(), repo, *_INIT)
    gone = [SimpleNamespace(path="src/app/util.py", old_path=None, status="deleted")]
    assert asyncio.run(load_departed_functions(repo, gone))

    async def _locked(*_a, **_k):
        raise OSError("database is locked")

    monkeypatch.setattr(function_facts, "stored_bodies", _locked)
    said: list[str] = []
    assert asyncio.run(load_departed_functions(repo, gone, log=said.append)) == []
    assert "database is locked" in said[0]


def test_run_evidence_is_checked_when_no_file_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked: list[Path] = []

    async def _check(repo_path: Path, _log: object) -> None:
        checked.append(repo_path)

    monkeypatch.setattr(rescore, "_check_run_evidence", _check)
    unused = {"base_ref": None, "blame": {}, "measured": set(), "departed": []}
    left_out = rescore.LeftOutPass(file_diffs=[], analyze=lambda: None, **unused)
    asyncio.run(rescore.score_left_out(tmp_path, left_out, []))
    assert checked == [tmp_path]
