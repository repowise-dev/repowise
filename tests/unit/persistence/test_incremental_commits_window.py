"""An update keeps the commits a full index of the same HEAD stores, and no others."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import select

from repowise.core.ingestion import git_commit_index
from repowise.core.ingestion.git_indexer import GitIndexer
from repowise.core.persistence.crud import upsert_repository
from repowise.core.persistence.models import GitCommit, GitCommitFile
from repowise.core.pipeline.incremental.commits import persist_incremental_commits

_ID = "window"
_COLUMNS = (
    "subject",
    "author_name",
    "author_email",
    "lines_added",
    "lines_deleted",
    "files_changed",
    "entropy",
    "is_fix",
    "author_experience",
    "change_risk_score",
    "change_risk_level",
)


def _git(root: Path, *args: str, day: int = 1) -> str:
    when = f"2024-01-{day:02d}T00:00:00+0000"
    env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    who = ("-c", "user.name=Ann", "-c", "user.email=ann@example.com")
    done = subprocess.run(
        ["git", *who, *args], cwd=root, env=env, check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def _commit(root: Path, name: str, day: int) -> str:
    (root / name).write_text(f"x = {day}\n", encoding="utf-8")
    _git(root, "add", name)
    _git(root, "commit", "-q", "-m", f"feat: day {day}", day=day)
    return _git(root, "rev-parse", "HEAD")


def _limit(root: Path, commits: int) -> None:
    (root / ".repowise").mkdir(exist_ok=True)
    (root / ".repowise" / "config.yaml").write_text(f"commit_limit: {commits}\n", encoding="utf-8")


@pytest.fixture
async def repo(tmp_path: Path, async_session) -> Path:
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / ".git" / "info" / "exclude").write_text(".repowise/\n", encoding="utf-8")
    await upsert_repository(async_session, repo_id=_ID, name=_ID, local_path=str(tmp_path))
    return tmp_path


def _table(commits: list[dict], files: list[dict]) -> dict[str, tuple]:
    """What the two tables say of each commit, less the time a row was written."""
    of = {row["sha"]: [] for row in commits}
    for row in files:
        of[row["sha"]].append((row["file_path"], row["lines_added"], row["lines_deleted"]))
    return {row["sha"]: ([row[name] for name in _COLUMNS], sorted(of[row["sha"]])) for row in commits}


async def _update(session, root: Path) -> dict[str, tuple]:
    await persist_incremental_commits(session, _ID, root)
    session.expire_all()
    commits = (await session.execute(select(GitCommit))).scalars()
    files = (await session.execute(select(GitCommitFile))).scalars()
    return _table([vars(row) for row in commits], [vars(row) for row in files])


async def _fresh(root: Path, limit: int) -> dict[str, tuple]:
    summary, _ = await GitIndexer(root, commit_limit=limit).index_repo(_ID)
    return _table(summary.commit_rows, summary.commit_file_rows)


async def test_a_new_commit_pushes_the_oldest_one_out(async_session, repo) -> None:
    _limit(repo, 3)
    first, *_ = [_commit(repo, "a.py", day) for day in (1, 2, 3)]
    assert first in await _update(async_session, repo)

    _commit(repo, "b.py", 4)

    stored = await _update(async_session, repo)
    assert first not in stored
    assert stored == await _fresh(repo, 3)


@pytest.mark.parametrize("limit", [4, 100], ids=["past_the_limit", "whole_history"])
async def test_a_merge_brings_in_older_commits(async_session, repo, limit) -> None:
    """The side branch's commits are dated before the newest stored one."""
    _limit(repo, limit)
    _commit(repo, "a.py", 1)
    _git(repo, "checkout", "-q", "-b", "side")
    side = [_commit(repo, "side.py", day) for day in (4, 6)]
    _git(repo, "checkout", "-q", "main")
    for day in (2, 3, 5, 7):
        _commit(repo, "a.py", day)
    await _update(async_session, repo)

    _git(repo, "merge", "-q", "--no-ff", "-m", "merge side", "side", day=8)

    stored = await _update(async_session, repo)
    assert set(side) <= set(stored)
    assert stored == await _fresh(repo, limit)
    # Nothing is left to capture.
    assert await persist_incremental_commits(async_session, _ID, repo) == []


async def test_a_deep_capture_reads_the_cached_records(repo, monkeypatch) -> None:
    """Only the missing commit is diffed, and the full window's cache stays as it was."""
    shas = [_commit(repo, "a.py", day) for day in range(1, 6)]
    (repo / ".repowise").mkdir()
    indexer = GitIndexer(repo)
    summary, _ = await indexer.index_repo(_ID)
    cache = repo / ".repowise" / "commit_window_cache.json"
    before = cache.read_bytes()
    monkeypatch.setattr(git_commit_index, "_MIN_CACHED_DEPTH", 0)
    monkeypatch.setattr(git_commit_index, "_log_records", Mock(side_effect=AssertionError))

    (row,) = indexer.capture_new_commit_rows(known_shas=set(shas[1:]))

    assert row == next(r for r in summary.commit_rows if r["sha"] == shas[0])
    assert cache.read_bytes() == before


async def test_a_lower_limit_drops_the_older_commits(async_session, repo) -> None:
    for day in range(1, 6):
        _commit(repo, "a.py", day)
    assert len(await _update(async_session, repo)) == 5

    _limit(repo, 2)

    assert await _update(async_session, repo) == await _fresh(repo, 2)


async def test_a_higher_limit_brings_in_the_older_commits(async_session, repo) -> None:
    _limit(repo, 2)
    for day in range(1, 6):
        _commit(repo, "a.py", day)
    await _update(async_session, repo)

    _limit(repo, 100)

    assert await _update(async_session, repo) == await _fresh(repo, 100)


async def test_a_visit_to_another_branch_costs_no_commit(async_session, repo) -> None:
    """The branch's commits push main's out of the window, and main brings them back."""
    _limit(repo, 3)
    for day in (1, 2, 3, 4):
        _commit(repo, "a.py", day)
    on_main = await _update(async_session, repo)
    _git(repo, "checkout", "-q", "-b", "side")
    for day in (5, 6):
        _commit(repo, "side.py", day)
    assert await _update(async_session, repo) == await _fresh(repo, 3)

    _git(repo, "checkout", "-q", "main")

    assert await _update(async_session, repo) == on_main == await _fresh(repo, 3)


async def test_a_commit_dated_before_all_others_is_stored(async_session, repo) -> None:
    _limit(repo, 3)
    for day in (3, 4, 5):
        _commit(repo, "a.py", day)
    await _update(async_session, repo)

    _commit(repo, "a.py", 1)

    assert await _update(async_session, repo) == await _fresh(repo, 3)


async def test_same_second_commits_keep_their_order(async_session, repo) -> None:
    for name in ("a.py", "b.py"):
        _commit(repo, name, 1)
    await _update(async_session, repo)
    for name in ("c.py", "d.py"):
        _commit(repo, name, 1)

    assert await _update(async_session, repo) == await _fresh(repo, 5000)


async def test_a_capture_that_fails_costs_no_stored_commit(
    async_session, repo, monkeypatch
) -> None:
    _limit(repo, 2)
    for day in (1, 2):
        _commit(repo, "a.py", day)
    stored = await _update(async_session, repo)
    _commit(repo, "a.py", 3)
    with monkeypatch.context() as patched:
        patched.setattr(git_commit_index, "_log_records", Mock(side_effect=OSError("no git")))
        assert await _update(async_session, repo) == stored

    assert await _update(async_session, repo) == await _fresh(repo, 2)


@pytest.mark.parametrize("answer", ["", RuntimeError("no git")], ids=["nothing", "failure"])
def test_no_answer_from_git_is_no_window(tmp_path, monkeypatch, answer) -> None:
    """``None`` drops no row, see ``test_reconcile_never_prunes_when_reachability_is_unknown``."""
    git = Mock(rev_parse=Mock(return_value="false"), rev_list=Mock(side_effect=[answer]))
    monkeypatch.setattr(GitIndexer, "_get_repo", lambda _self: Mock(git=git))

    assert GitIndexer(tmp_path).list_reachable_shas() is None


async def test_a_shallow_clone_drops_nothing(async_session, repo, tmp_path_factory) -> None:
    for day in range(1, 4):
        _commit(repo, "a.py", day)
    stored = await _update(async_session, repo)
    clone = tmp_path_factory.mktemp("clone") / "repo"
    _git(repo, "clone", "-q", "--depth", "1", repo.as_uri(), str(clone))

    assert set(await _update(async_session, clone)) == set(stored)
