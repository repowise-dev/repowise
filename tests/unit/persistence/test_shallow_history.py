"""History limits describe the capture, even when HEAD never moves (#7757)."""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import git
import pytest
from alembic import command

from repowise.core import git_refs
from repowise.core.ingestion.git_indexer import GitIndexer, GitIndexTier
from repowise.core.persistence.crud import update_repo_git_totals
from repowise.core.pipeline.incremental.commits import persist_incremental_commits
from repowise.core.pipeline.persist import persist_git
from tests.unit.persistence.helpers import insert_repo
from tests.unit.persistence.test_wiki_pages_content_hash_migration import _alembic_config


def test_migration_preserves_unknown_history_for_existing_rows(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    path = tmp_path / "wiki.db"
    config = _alembic_config(path)
    command.upgrade(config, "0167")
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO repositories (id, name, local_path) VALUES ('r', 'repo', '/repo')")
    command.upgrade(config, "0168")
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT shallow FROM repositories").fetchall() == [(None,)]
    command.downgrade(config, "0167")
    with sqlite3.connect(path) as db:
        assert "shallow" not in {row[1] for row in db.execute("PRAGMA table_info(repositories)")}
        assert db.execute("SELECT id FROM repositories").fetchall() == [("r",)]


@pytest.mark.asyncio
async def test_depth_one_index_then_unshallow_on_update(tmp_path, async_session) -> None:
    origin = tmp_path / "origin"
    source = git.Repo.init(origin)
    author = git.Actor("Ada", "ada@example.com")
    for n in range(3):
        (origin / "app.py").write_text(f"x = {n}\n", encoding="utf-8")
        source.index.add(["app.py"])
        source.index.commit(f"set x to {n}", author=author, committer=author)

    checkout = tmp_path / "checkout"
    # Git ignores --depth for local paths, so use the file transport.
    clone = git.Repo.clone_from(origin.as_uri(), checkout, depth=1)
    repo = await insert_repo(async_session, local_path=str(checkout))
    summary, files = await GitIndexer(checkout, tier=GitIndexTier.FULL).index_repo(repo.id)
    assert summary.repo_totals.shallow is True
    await persist_git(
        SimpleNamespace(git_summary=summary, git_metadata_list=files), async_session, repo.id
    )
    await async_session.refresh(repo)
    assert repo.shallow is True
    assert repo.total_commit_count == 1
    assert repo.first_commit_at is None

    clone.git.fetch("--unshallow")
    await persist_incremental_commits(async_session, repo.id, checkout)
    await async_session.refresh(repo)
    assert repo.shallow is False
    assert repo.total_commit_count == 3
    assert repo.first_commit_at is not None


@pytest.mark.asyncio
async def test_failed_check_clears_a_previous_warning_but_partial_writes_do_not(
    async_session, tmp_path, monkeypatch
) -> None:
    repo = await insert_repo(async_session)
    assert repo.shallow is None
    await update_repo_git_totals(async_session, repo.id, shallow=True)
    await update_repo_git_totals(async_session, repo.id, total_commit_count=1)
    await async_session.refresh(repo)
    assert repo.shallow is True

    def unavailable(*args, **kwargs):
        raise OSError("Git unavailable")

    monkeypatch.setattr(git_refs, "_git", unavailable)
    assert git_refs.is_shallow(str(tmp_path)) is False
    status = git_refs.shallow_status(str(tmp_path))
    assert status is None
    await update_repo_git_totals(async_session, repo.id, shallow=status)
    await async_session.refresh(repo)
    assert repo.shallow is None
    assert repo.total_commit_count == 1
