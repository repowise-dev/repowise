"""An update that re-scores every file leaves out the pass over the changed files alone.

What that pass also did stays done: the stored rows are a fresh index's, a function keeps
its lineage through a rename, the pages show the changed functions' complexity, and a
re-score that fails leaves what an update without one stores, and owes itself.
"""

from __future__ import annotations

import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.commands.update_cmd import persistence
from repowise.cli.helpers import load_state, release_update_lock
from repowise.cli.main import cli
from repowise.core.cache_seal import load_sealed_pickle
from repowise.core.pipeline.incremental import rescore
from repowise.core.pipeline.incremental.graph_seed import _CACHE_NAME

from .test_update_store_parity import (
    _INIT,
    _branchy,
    _commit,
    _git,
    _health_rows,
    _invoke,
    _rows,
    _seed,
    _store,
    _write,
)

_UPDATE = ("update", "--index-only", "--no-workspace", "--no-agents")


def _use(monkeypatch: pytest.MonkeyPatch, repo: Path) -> None:
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")


def _one_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same commits in every repository: the git rows decay with their dates."""
    stamp = f"{int(time.time()) - 60} +0000"
    monkeypatch.setenv("GIT_AUTHOR_DATE", stamp)
    monkeypatch.setenv("GIT_COMMITTER_DATE", stamp)


def _due(monkeypatch: pytest.MonkeyPatch, due: bool) -> None:
    monkeypatch.setenv("REPOWISE_FULL_RESCORE_INTERVAL_DAYS", "0" if due else "7")


def _read(repo: Path, sql: str) -> list[tuple]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        return _rows(conn, sql)


def _stored(repo: Path) -> dict[str, object]:
    return {
        **_store(repo),
        "health": _health_rows(repo),
        "facts": _read(
            repo, "SELECT symbol_id, body_digest, execution_role, tests_json FROM function_facts"
        ),
        "symbols": _read(
            repo, "SELECT file_path, name, start_line, complexity_estimate FROM wiki_symbols"
        ),
        # The changed files only: the page of a file that lost an importer still names it,
        # with a re-score or without (seen here on util.py after caller.py's edit).
        "file pages": _read(
            repo,
            "SELECT id, freshness_status, content FROM wiki_pages WHERE id IN "
            "('file_page:src/app/hectic.py', 'file_page:src/app/caller.py')",
        ),
    }


def _differences(actual: dict[str, object], expected: dict[str, object]) -> dict[str, tuple]:
    """Per table, what only *actual* and only *expected* hold."""
    return {
        table: ([r for r in actual[table] if r not in rows], [r for r in rows if r not in actual[table]])
        for table, rows in expected.items()
        if actual[table] != rows
    }


def _shown(moved: dict[str, tuple]) -> str:
    return "\n".join(f"{table}: {rows!r:.3000}" for table, rows in moved.items())


def _new(repo: Path) -> Path:
    _seed(repo)
    _write(repo, {"src/app/busy.py": _branchy("busy")})
    _commit(repo, "feat: busy")
    return repo


def _rename_with_an_edit(repo: Path) -> None:
    # `run` gets more branches where it is, so its stored complexity is out of date.
    _write(repo, {"src/app/caller.py": _branchy("run")})
    _git(repo, "mv", "src/app/busy.py", "src/app/hectic.py")
    _write(repo, {"src/app/hectic.py": _branchy("busy") + "\n\ndef more(x):\n    return x\n"})


def _lineage(repo: Path) -> str:
    ((lineage,),) = _read(repo, "SELECT lineage_id FROM function_facts WHERE symbol_id LIKE '%::busy'")
    return lineage


@pytest.mark.parametrize("due", [True, False], ids=["re-score due", "not due"])
def test_working_tree_then_commit_twice_stores_a_fresh_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, due: bool
) -> None:
    repo = _new(tmp_path / "updated" / "repo")
    runner = CliRunner()
    _use(monkeypatch, repo)
    _due(monkeypatch, due)
    _invoke(runner, repo, *_INIT)
    lineage = _lineage(repo)

    def grow() -> None:
        # Not another copy of `run`: a third copy moves a clone plan of files left alone.
        scale = "def scale(rows):\n" + "".join(
            f"    while rows and rows[-1] > {n}:\n        rows.pop()\n" for n in range(9)
        )
        _write(repo, {"src/app/util.py": f"{scale}    return rows\n\n\ndef helper(x):\n    return x\n"})

    for turn, edit in enumerate((_rename_with_an_edit, lambda _: grow())):
        edit(repo)
        _invoke(runner, repo, *_UPDATE, "--working-tree")
        _commit(repo, f"feat: turn {turn}")
        _invoke(runner, repo, *_UPDATE)

        phases = load_state(repo)["phase_timings"]
        assert ("rescore" in phases, "analysis.health" in phases) == (due, not due)
        fresh = tmp_path / f"fresh{turn}" / "repo"
        shutil.copytree(repo, fresh, ignore=shutil.ignore_patterns(".repowise"))
        _use(monkeypatch, fresh)
        _invoke(runner, fresh, *_INIT)
        _use(monkeypatch, repo)
        assert not (moved := _differences(_stored(repo), _stored(fresh))), _shown(moved)
        assert _lineage(repo) == lineage
        # The next update can tell what this one judged the files by.
        kept = load_sealed_pickle(repo / ".repowise" / _CACHE_NAME, domain=_CACHE_NAME)
        assert kept["health_usage"]


def test_a_plain_move_after_an_uncommitted_edit_keeps_the_lineage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _new(tmp_path / "repo")
    runner = CliRunner()
    _use(monkeypatch, repo)
    _due(monkeypatch, False)
    _invoke(runner, repo, *_INIT)
    lineage = _lineage(repo)

    busy = repo / "src/app/busy.py"
    busy.write_text(busy.read_text() + "\n\ndef more(x):\n    return x\n")
    _invoke(runner, repo, *_UPDATE, "--working-tree")
    busy.rename(busy.with_name("hectic.py"))
    _invoke(runner, repo, *_UPDATE, "--working-tree")
    _commit(repo, "feat: move busy")
    _invoke(runner, repo, *_UPDATE)

    assert _lineage(repo) == lineage


@pytest.mark.parametrize("due", [True, False], ids=["re-score due", "not due"])
def test_a_file_deleted_before_its_commit_leaves_no_function_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, due: bool
) -> None:
    repo = _new(tmp_path / "repo")
    runner = CliRunner()
    _use(monkeypatch, repo)
    _due(monkeypatch, due)
    _invoke(runner, repo, *_INIT)
    waiting = "SELECT symbol_id FROM function_facts WHERE symbol_id LIKE '%/busy.py::%'"

    (repo / "src/app/busy.py").unlink()
    _invoke(runner, repo, *_UPDATE, "--working-tree")
    assert _read(repo, waiting) == [("src/app/busy.py::busy",)]
    _commit(repo, "feat: drop busy")
    _invoke(runner, repo, *_UPDATE)

    assert _read(repo, waiting) == []


@pytest.mark.parametrize(
    "mode", [["--index-only"], ["--docs", "--provider", "mock"]], ids=["index-only", "docs"]
)
def test_a_failed_rescore_leaves_the_changed_files_scored_and_is_owed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: list[str]
) -> None:
    async def _fails(*_a, **_k):
        raise RuntimeError("no memory")

    update = ("update", *mode, "--no-workspace", "--no-agents")
    _one_clock(monkeypatch)
    runner = CliRunner()
    stored = {}
    first = _new(tmp_path / "source" / "repo")
    for name in ("no re-score", "failed"):
        repo = tmp_path / name / "repo"
        shutil.copytree(first, repo)
        _use(monkeypatch, repo)
        _invoke(runner, repo, *_INIT)
        _rename_with_an_edit(repo)
        _commit(repo, "feat: rename")
        _due(monkeypatch, name == "failed")
        with monkeypatch.context() as failing:
            if name == "failed":
                failing.setattr(persistence, "rescore_health_from_store", _fails)
            _invoke(runner, repo, *update)
        stored[name] = {**_stored(repo), "lineage": [(_lineage(repo),)]}

    assert not (moved := _differences(stored["failed"], stored["no re-score"])), _shown(moved)
    state = load_state(repo)
    assert state["health_analyzer_version"] == 0
    assert "pending_repair" not in state

    # Owed whatever the week says, and paid once.
    _due(monkeypatch, False)
    _invoke(runner, repo, *update)
    assert "rescore" in load_state(repo)["phase_timings"]
    assert load_state(repo)["health_analyzer_version"] != 0


def test_a_change_no_pass_could_score_is_owed_with_its_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _fails(*_a, **_k):
        raise RuntimeError("no memory")

    repo = _new(tmp_path / "repo")
    runner = CliRunner()
    _use(monkeypatch, repo)
    _invoke(runner, repo, *_INIT)
    _rename_with_an_edit(repo)
    _commit(repo, "feat: rename")
    _due(monkeypatch, True)
    with monkeypatch.context() as failing:
        failing.setattr(persistence, "rescore_health_from_store", _fails)
        failing.setattr(rescore, "_store_left_out", _fails)
        done = runner.invoke(cli, [*_UPDATE, str(repo)])
        release_update_lock(repo)
    assert "the changed files were not all scored" in done.output
    state = load_state(repo)
    assert state["health_analyzer_version"] == 0
    assert state["pending_repair"]["steps"] == ["Health analysis"]
