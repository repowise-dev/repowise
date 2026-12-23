"""Stored git rows written under older history rules are refreshed once.

Only a full git walk rewrites the per-file rows of files no commit touched, so
``git_history_version`` (missing counts as stale) forces exactly one on the next
update, and nothing else: no page is regenerated for it.
"""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.cli.commands.init_cmd.persistence import apply_git_history_coverage_state
from repowise.cli.helpers import load_state, save_state
from repowise.core.analysis.health import HEALTH_ANALYZER_VERSION
from repowise.core.ingestion.git_indexer import (
    GIT_HISTORY_BACKFILL_REWALK,
    GIT_HISTORY_VERSION,
    GIT_HISTORY_VERSION_KEY,
    GitIndexer,
    git_history_stale,
)

from .test_update_up_to_date_lock import _indexed_repo, _invoke_update

UP_TO_DATE = "Already up to date"


@pytest.fixture
def walks(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Count full git walks (``GitIndexer.index_repo``)."""
    calls: list[int] = []
    real = GitIndexer.index_repo

    async def _spy(self, *a, **k):
        calls.append(1)
        return await real(self, *a, **k)

    monkeypatch.setattr(GitIndexer, "index_repo", _spy)
    return calls


@pytest.fixture
def persist_kwargs(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """The index-only persist call's scope flags."""
    from repowise.cli.commands.update_cmd import command as upd_cmd

    seen: list[dict] = []
    real = upd_cmd._persist_index_only_update

    def _spy(*a, **k):
        seen.append(k)
        return real(*a, **k)

    monkeypatch.setattr(upd_cmd, "_persist_index_only_update", _spy)
    return seen


def _current(repo, **extra) -> None:
    save_state(
        repo,
        {**load_state(repo), "health_analyzer_version": HEALTH_ANALYZER_VERSION, **extra},
    )


def _indexed_functions(tmp_path: Path, *, fast: bool = False) -> tuple[Path, str]:
    from repowise.core.pipeline.full_index import index_repo_full

    repo = tmp_path / "functions"
    repo.mkdir()

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=repo, check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    git("config", "commit.gpgsign", "false")
    (repo / "a.py").write_text("def changed(value):\n    return value + 1\n")
    (repo / "b.py").write_text("def untouched(value):\n    return value * 2\n")
    # One commit is under the blame floor, so its rows are history-only.
    (repo / "c.py").write_text("def once(value):\n    return value\n")
    git("add", ".")
    git("commit", "-m", "initial functions")
    # FULL-tier blame is retained only after five commits touch a file.
    for revision in range(2, 7):
        (repo / "a.py").write_text(f"def changed(value):\n    return value + {revision}\n")
        (repo / "b.py").write_text(f"def untouched(value):\n    return value * {revision}\n")
        git("commit", "-am", f"change functions {revision}")
    head = git("rev-parse", "HEAD")
    if fast:
        from click.testing import CliRunner

        from repowise.cli.main import cli

        result = CliRunner().invoke(cli, ["init", str(repo), "--mode", "fast", "--yes"])
        assert result.exit_code == 0, result.output
        assert load_state(repo)["git_tier"] == "essential"
        return repo, head
    asyncio.run(index_repo_full(repo, require_git_success=True, require_health_success=True))
    save_state(
        repo,
        {
            "last_sync_commit": head,
            "last_docs_commit": head,
            "docs_enabled": False,
            "health_analyzer_version": HEALTH_ANALYZER_VERSION,
            GIT_HISTORY_VERSION_KEY: GIT_HISTORY_VERSION,
        },
    )
    return repo, head


def _git_table_rows(repo: Path, *, clear: bool = False) -> dict[str, list[tuple]]:
    from sqlalchemy import delete, select

    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.database import resolve_db_url
    from repowise.core.persistence.models import (
        GitCommit,
        GitCommitFile,
        GitFunctionBlame,
        GitMetadata,
    )

    async def read() -> dict[str, list[tuple]]:
        engine = create_engine(resolve_db_url(repo))
        try:
            async with get_session(create_session_factory(engine)) as session:
                tables = {}
                for model in (GitFunctionBlame, GitCommitFile, GitCommit, GitMetadata):
                    columns = [
                        column
                        for column in model.__table__.columns
                        if column.name not in {"id", "repository_id", "created_at", "updated_at"}
                    ]
                    rows = (await session.execute(select(*columns))).all()
                    tables[model.__tablename__] = sorted(map(tuple, rows), key=repr)
                    if clear:
                        await session.execute(delete(model))
                return tables
        finally:
            await engine.dispose()

    return asyncio.run(read())


@pytest.mark.parametrize("analyzer_current", [True, False])
@pytest.mark.parametrize("workspace", [False, True])
def test_history_rewalk_restores_all_git_rows_without_source_changes(
    tmp_path: Path, analyzer_current: bool, workspace: bool
) -> None:
    repo, head = _indexed_functions(tmp_path)
    expected = _git_table_rows(repo, clear=True)
    assert all(expected.values())
    assert len(expected["git_function_blame"]) == 3
    assert not any(_git_table_rows(repo).values())
    _current(
        repo,
        health_analyzer_version=HEALTH_ANALYZER_VERSION - int(not analyzer_current),
        **{GIT_HISTORY_VERSION_KEY: GIT_HISTORY_VERSION - 1},
    )

    if workspace:
        from repowise.core.workspace.update import update_single_repo_index

        result = asyncio.run(update_single_repo_index(repo))
        assert result.updated and result.git_history_refreshed
    else:
        assert "Git history rules changed" in _invoke_update(repo)

    assert load_state(repo)["last_sync_commit"] == head
    assert _git_table_rows(repo) == expected


@pytest.mark.parametrize("workspace", [False, True])
def test_a_failed_blame_rollup_leaves_the_history_to_be_walked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, workspace: bool
) -> None:
    """Stamped as refreshed, the unchanged files would keep their old rows for good."""
    from repowise.core.analysis.health import function_blame_rollup
    from repowise.core.update_lock import release_own_update_lock

    repo, _ = _indexed_functions(tmp_path)
    expected = _git_table_rows(repo, clear=True)
    _current(repo, **{GIT_HISTORY_VERSION_KEY: GIT_HISTORY_VERSION - 1})

    def update() -> bool:
        if not workspace:
            _invoke_update(repo)
            release_own_update_lock(repo)  # held until the process exits
            return load_state(repo)[GIT_HISTORY_VERSION_KEY] == GIT_HISTORY_VERSION
        from repowise.core.workspace.update import update_single_repo_index

        return asyncio.run(update_single_repo_index(repo)).git_history_refreshed

    def broken(*_args, **_kwargs):
        raise RuntimeError("rollup broke")

    with monkeypatch.context() as patched:
        patched.setattr(function_blame_rollup, "build_function_blame_rows", broken)
        assert not update()
    assert not _git_table_rows(repo)["git_function_blame"]

    assert update()
    assert _git_table_rows(repo)["git_function_blame"] == expected["git_function_blame"]


def test_history_rewalk_drops_the_rows_of_a_file_that_has_none_now(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.core.analysis.health import function_blame_rollup

    repo, _ = _indexed_functions(tmp_path)
    build = function_blame_rollup.build_function_blame_rows
    monkeypatch.setattr(
        function_blame_rollup,
        "build_function_blame_rows",
        lambda *a, **k: [row for row in build(*a, **k) if row["file_path"] != "b.py"],
    )
    _current(repo, **{GIT_HISTORY_VERSION_KEY: GIT_HISTORY_VERSION - 1})

    _invoke_update(repo)

    assert {row[1] for row in _git_table_rows(repo)["git_function_blame"]} == {"a.py", "c.py"}


def test_incremental_update_preserves_unchanged_function_blame(tmp_path: Path) -> None:
    from sqlalchemy import select

    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.database import resolve_db_url
    from repowise.core.persistence.models import GitFunctionBlame

    repo, _ = _indexed_functions(tmp_path)

    async def retain_owner() -> None:
        engine = create_engine(resolve_db_url(repo))
        try:
            async with get_session(create_session_factory(engine)) as session:
                row = (
                    await session.execute(
                        select(GitFunctionBlame).where(GitFunctionBlame.file_path == "b.py")
                    )
                ).scalar_one()
                row.owner_name = "Preserved owner"
        finally:
            await engine.dispose()

    asyncio.run(retain_owner())
    before = [row for row in _git_table_rows(repo)["git_function_blame"] if row[1] == "b.py"]
    (repo / "a.py").write_text("def changed(value):\n    return value + 99\n")
    subprocess.run(
        ["git", "commit", "-am", "change only a"], cwd=repo, check=True, capture_output=True
    )

    _invoke_update(repo)

    after = [row for row in _git_table_rows(repo)["git_function_blame"] if row[1] == "b.py"]
    assert after == before


def test_fast_history_rewalk_does_not_add_function_blame(tmp_path: Path) -> None:
    repo, _ = _indexed_functions(tmp_path, fast=True)
    assert not _git_table_rows(repo)["git_function_blame"]
    _current(repo, **{GIT_HISTORY_VERSION_KEY: GIT_HISTORY_VERSION - 1})

    assert "Git history rules changed" in _invoke_update(repo)

    assert load_state(repo)["git_tier"] == "essential"
    assert not _git_table_rows(repo)["git_function_blame"]


@pytest.mark.parametrize("stored", [None, GIT_HISTORY_VERSION - 1])
def test_stale_stamp_walks_once_then_updates_incrementally(
    tmp_path, walks, persist_kwargs, stored
) -> None:
    repo, c2 = _indexed_repo(tmp_path)
    walks.clear()  # the fixture's own index walked once
    state = {**load_state(repo), "health_analyzer_version": HEALTH_ANALYZER_VERSION}
    state.pop(GIT_HISTORY_VERSION_KEY, None)  # an index written before the stamp
    if stored is not None:
        state[GIT_HISTORY_VERSION_KEY] = stored
    save_state(repo, state)

    out = _invoke_update(repo)

    assert UP_TO_DATE not in out
    assert "Git history rules changed" in out
    assert len(walks) == 1
    state = load_state(repo)
    assert state[GIT_HISTORY_VERSION_KEY] == GIT_HISTORY_VERSION
    assert state["last_sync_commit"] == c2
    # The forced walk regenerates nothing: no full-scope reconcile, no page
    # set, no config-driven re-score.
    (kwargs,) = persist_kwargs
    assert kwargs["full_git_summary"] is not None
    assert kwargs["full_generation_page_ids"] is None
    assert kwargs["reconcile_full_scope"] is False
    assert kwargs["force_full_rescore"] is False
    assert kwargs["require_config_rebuild_success"] is False
    # Mined git-archaeology decisions survive: nothing re-mines them here.
    assert kwargs["history_window_changed"] is False

    # Stamped, so the next run is quiet and walks nothing.
    assert UP_TO_DATE in _invoke_update(repo)
    assert len(walks) == 1


def test_backfill_marker_walks_once_and_names_the_backfill(tmp_path, walks) -> None:
    repo, _ = _indexed_repo(tmp_path)
    walks.clear()
    _current(repo, **{GIT_HISTORY_VERSION_KEY: GIT_HISTORY_BACKFILL_REWALK})

    out = _invoke_update(repo)

    assert "attribution backfill" in out
    assert "Git history rules changed" not in out
    assert len(walks) == 1
    assert load_state(repo)[GIT_HISTORY_VERSION_KEY] == GIT_HISTORY_VERSION


def test_backfill_leaves_a_stale_stamp_alone(tmp_path) -> None:
    from repowise.cli.commands.attribution_cmd import _request_history_rewalk

    repo, _ = _indexed_repo(tmp_path)
    _current(repo, **{GIT_HISTORY_VERSION_KEY: GIT_HISTORY_VERSION - 1})

    assert _request_history_rewalk(repo)
    # The rules really did change, so the update still says that.
    assert load_state(repo)[GIT_HISTORY_VERSION_KEY] == GIT_HISTORY_VERSION - 1


def test_current_stamp_forces_no_walk(tmp_path, walks) -> None:
    repo, _ = _indexed_repo(tmp_path)
    walks.clear()
    _current(repo, **{GIT_HISTORY_VERSION_KEY: GIT_HISTORY_VERSION})

    assert UP_TO_DATE in _invoke_update(repo)
    assert not walks


def test_missing_stamp_is_stale() -> None:
    assert git_history_stale({})
    assert git_history_stale({GIT_HISTORY_VERSION_KEY: GIT_HISTORY_VERSION - 1})
    # v1 co-change records have no focused_frequency, so v1 must rewalk.
    assert git_history_stale({GIT_HISTORY_VERSION_KEY: 1})
    assert not git_history_stale({GIT_HISTORY_VERSION_KEY: GIT_HISTORY_VERSION})


def test_init_stamps_only_when_git_ran() -> None:
    walked: dict = {}
    apply_git_history_coverage_state(walked, SimpleNamespace(git_summary=SimpleNamespace()))
    assert walked[GIT_HISTORY_VERSION_KEY] == GIT_HISTORY_VERSION

    skipped: dict = {}
    apply_git_history_coverage_state(skipped, SimpleNamespace(git_summary=None))
    assert GIT_HISTORY_VERSION_KEY not in skipped


def test_workspace_update_walks_a_stale_repo_once(tmp_path, walks) -> None:
    from repowise.core.workspace.update import update_single_repo_index

    repo, _ = _indexed_repo(tmp_path)
    walks.clear()
    state = load_state(repo)
    state.pop(GIT_HISTORY_VERSION_KEY)
    save_state(repo, state)

    result = asyncio.run(update_single_repo_index(repo))
    assert result.updated and result.git_history_refreshed
    assert len(walks) == 1

    _current(repo, **{GIT_HISTORY_VERSION_KEY: GIT_HISTORY_VERSION})
    result = asyncio.run(update_single_repo_index(repo))
    assert result.updated and not result.git_history_refreshed
    assert len(walks) == 1


def _health_shas(repo) -> dict[str, int]:
    from sqlalchemy import select

    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.database import resolve_db_url
    from repowise.core.persistence.models import GitCommitHealthDelta

    async def _read() -> dict[str, int]:
        engine = create_engine(resolve_db_url(repo))
        try:
            async with get_session(create_session_factory(engine)) as session:
                rows = (await session.execute(select(GitCommitHealthDelta))).scalars()
                return {r.sha: r.introduced_count for r in rows}
        finally:
            await engine.dispose()

    return asyncio.run(_read())


def test_stamp_forced_walk_keeps_commit_health(tmp_path) -> None:
    """The stamp re-reads the same window under new rules, so per-commit health
    (capped when rebuilt) survives; only a history-window change wipes it."""
    from sqlalchemy import select

    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.database import resolve_db_url
    from repowise.core.persistence.models import GitCommitHealthDelta, Repository

    repo, _ = _indexed_repo(tmp_path)
    old_sha = "a" * 40  # a commit past what a rebuild would rescan

    async def _seed() -> None:
        engine = create_engine(resolve_db_url(repo))
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo_id = (await session.execute(select(Repository.id))).scalar_one()
                session.add(
                    GitCommitHealthDelta(repository_id=repo_id, sha=old_sha, introduced_count=7)
                )
        finally:
            await engine.dispose()

    asyncio.run(_seed())
    state = {**load_state(repo), "health_analyzer_version": HEALTH_ANALYZER_VERSION}
    state.pop(GIT_HISTORY_VERSION_KEY)
    save_state(repo, state)

    assert "Git history rules changed" in _invoke_update(repo)
    assert _health_shas(repo).get(old_sha) == 7
