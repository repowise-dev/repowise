"""Tests for APScheduler background jobs."""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import sys
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from repowise.core.persistence import crud
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import GenerationJob, Page
from repowise.server.scheduler import _inspect_repository, setup_scheduler


def _patch_git_head(stdout: str = "new-sha\n"):
    """Intercept only `git rev-parse HEAD` so non-git subprocesses (e.g. `ps`) run normally."""
    real_run = subprocess.run
    head_result = SimpleNamespace(returncode=0, stdout=stdout)

    def _run(cmd, *args, **kwargs):
        if isinstance(cmd, (list, tuple)) and tuple(cmd[:3]) == ("git", "rev-parse", "HEAD"):
            return head_result
        return real_run(cmd, *args, **kwargs)

    return patch("subprocess.run", side_effect=_run)


async def test_staleness_checker_counts_in_sql(
    session_factory, test_engine, tmp_path, caplog
) -> None:
    """Report only stale/expired pages per repo without selecting their content."""
    async with get_session(session_factory) as session:
        first = await crud.upsert_repository(
            session, name="first", local_path=str(tmp_path / "first")
        )
        second = await crud.upsert_repository(
            session, name="second", local_path=str(tmp_path / "second")
        )
        for repo, statuses in ((first, ("stale", "expired", "fresh")), (second, ("stale",))):
            for index, status in enumerate(statuses):
                session.add(
                    Page(
                        id=f"file_page:{repo.name}:{index}",
                        repository_id=repo.id,
                        page_type="file_page",
                        title=f"Page {index}",
                        content="long rendered markdown " * 100,
                        target_path=f"{repo.name}/{index}",
                        source_hash="hash",
                        model_name="test",
                        provider_name="test",
                        freshness_status=status,
                        created_at=datetime.now(UTC),
                        updated_at=datetime.now(UTC),
                    )
                )
        await session.commit()

    statements: list[str] = []

    def capture_sql(_connection, _cursor, statement, _parameters, _context, _executemany) -> None:
        if "wiki_pages" in statement:
            statements.append(statement)

    scheduler = setup_scheduler(session_factory)
    staleness_job = next(job for job in scheduler.get_jobs() if job.id == "staleness_check")
    event.listen(test_engine.sync_engine, "before_cursor_execute", capture_sql)
    try:
        with caplog.at_level(logging.INFO, logger="repowise.server.scheduler"):
            await staleness_job.func()
    finally:
        event.remove(test_engine.sync_engine, "before_cursor_execute", capture_sql)

    assert len(statements) == 2
    assert all(
        "count(" in statement.lower() and "wiki_pages.content" not in statement
        for statement in statements
    )
    records = [record for record in caplog.records if record.msg == "staleness_check"]
    assert {record.repo_name: record.stale_count for record in records} == {"first": 2, "second": 1}


async def test_polling_fallback_launches_persisted_job(session_factory, tmp_path) -> None:
    """A diverged repository should launch the sync job that was persisted."""
    repo_path = tmp_path / "repo"
    state_path = repo_path / ".repowise" / "state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(json.dumps({"last_sync_commit": "old-sha"}), encoding="utf-8")

    async with get_session(session_factory) as session:
        repo = await crud.upsert_repository(
            session,
            name="test-repo",
            local_path=str(repo_path),
        )
        repo_id = repo.id

    app_state = SimpleNamespace(background_tasks=set())
    scheduler = setup_scheduler(session_factory, app_state=app_state)
    polling_job = next(job for job in scheduler.get_jobs() if job.id == "polling_fallback")
    execute_job = AsyncMock()

    with (
        _patch_git_head(),
        patch("repowise.server.job_executor.execute_job", execute_job),
    ):
        await polling_job.func()
        if app_state.background_tasks:
            await asyncio.gather(*app_state.background_tasks)

    execute_job.assert_awaited_once()
    job_id, launched_state = execute_job.await_args.args
    assert launched_state is app_state

    async with get_session(session_factory) as session:
        result = await session.execute(
            select(GenerationJob).where(GenerationJob.repository_id == repo_id)
        )
        persisted_job = result.scalar_one()

    assert job_id == persisted_job.id
    assert persisted_job.status == "pending"
    assert json.loads(persisted_job.config_json) == {
        "mode": "sync",
        "trigger": "polling_fallback",
        "before": "old-sha",
        "after": "new-sha",
    }


async def test_polling_fallback_offloads_repository_inspection(session_factory, tmp_path) -> None:
    """The scheduler must not inspect state or run Git on the event loop."""
    async with get_session(session_factory) as session:
        await crud.upsert_repository(
            session,
            name="test-repo",
            local_path=str(tmp_path),
        )

    scheduler = setup_scheduler(session_factory)
    polling_job = next(job for job in scheduler.get_jobs() if job.id == "polling_fallback")
    to_thread = AsyncMock(return_value=None)

    with patch("repowise.server.scheduler.asyncio.to_thread", to_thread):
        await polling_job.func()

    to_thread.assert_awaited_once_with(_inspect_repository, str(tmp_path))


async def test_polling_fallback_skips_a_repo_while_an_update_holds_its_lock(
    session_factory, tmp_path
) -> None:
    """A running `repowise update` advances the baseline; no sync job races it."""
    from repowise.core.update_lock import release_update_lock, try_acquire_update_lock

    state_path = tmp_path / ".repowise" / "state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(json.dumps({"last_sync_commit": "old-sha"}), encoding="utf-8")
    async with get_session(session_factory) as session:
        repo = await crud.upsert_repository(session, name="test-repo", local_path=str(tmp_path))
        repo_id = repo.id

    scheduler = setup_scheduler(session_factory, app_state=SimpleNamespace(background_tasks=set()))
    polling_job = next(job for job in scheduler.get_jobs() if job.id == "polling_fallback")
    assert try_acquire_update_lock(tmp_path, "new-sha") is None
    try:
        with _patch_git_head():
            await polling_job.func()
    finally:
        release_update_lock(tmp_path)

    async with get_session(session_factory) as session:
        result = await session.execute(
            select(GenerationJob).where(GenerationJob.repository_id == repo_id)
        )
        assert result.scalars().all() == []


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX ps lstart check")
async def test_polling_fallback_lock_check_survives_git_patch_under_ps_token(
    session_factory, tmp_path, monkeypatch
) -> None:
    """Git mocking must not hijack macOS `ps -o lstart=` lock-owner verification."""
    monkeypatch.setattr(sys, "platform", "darwin")
    await test_polling_fallback_skips_a_repo_while_an_update_holds_its_lock(
        session_factory, tmp_path
    )


async def test_polling_fallback_scans_each_repositorys_own_database(
    session_factory, per_repo_session_factory, tmp_path
) -> None:
    """A repo in its own wiki.db is polled, and its job runs on that database.

    The primary database has no row for a secondary repo, and a job launched
    without the override is never found there either (#7462).
    """
    repo_path = tmp_path / "secondary"
    state_path = repo_path / ".repowise" / "state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(json.dumps({"last_sync_commit": "old-sha"}), encoding="utf-8")
    async with get_session(per_repo_session_factory) as session:
        repo = await crud.upsert_repository(session, name="secondary", local_path=str(repo_path))
        repo_id = repo.id
    app_state = SimpleNamespace(
        background_tasks=set(), workspace_sessions={repo_id: per_repo_session_factory}
    )
    scheduler = setup_scheduler(session_factory, app_state=app_state)
    polling_job = next(job for job in scheduler.get_jobs() if job.id == "polling_fallback")
    execute_job = AsyncMock()
    with _patch_git_head(), patch("repowise.server.job_executor.execute_job", execute_job):
        await polling_job.func()
        if app_state.background_tasks:
            await asyncio.gather(*app_state.background_tasks)

    execute_job.assert_awaited_once()
    assert execute_job.await_args.kwargs["session_factory_override"] is per_repo_session_factory
    async with get_session(per_repo_session_factory) as session:
        job = (await session.execute(select(GenerationJob))).scalar_one()
    assert (job.repository_id, job.status) == (repo_id, "pending")
    async with get_session(session_factory) as session:
        assert (await session.execute(select(GenerationJob))).scalars().all() == []


async def test_polling_fallback_polls_a_mirrored_repo_once(
    session_factory, per_repo_session_factory, tmp_path
) -> None:
    """A repo registered through the API has a mirror row in the primary db.

    Both rows name one checkout, so only one sync job is enqueued, on the
    repo's own database.
    """
    repo_path = tmp_path / "secondary"
    state_path = repo_path / ".repowise" / "state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(json.dumps({"last_sync_commit": "old-sha"}), encoding="utf-8")
    async with get_session(per_repo_session_factory) as session:
        repo = await crud.upsert_repository(session, name="secondary", local_path=str(repo_path))
        repo_id = repo.id
    async with get_session(session_factory) as session:
        await crud.upsert_repository(session, name="secondary", local_path=str(repo_path))
    app_state = SimpleNamespace(
        background_tasks=set(), workspace_sessions={repo_id: per_repo_session_factory}
    )
    scheduler = setup_scheduler(session_factory, app_state=app_state)
    polling_job = next(job for job in scheduler.get_jobs() if job.id == "polling_fallback")
    execute_job = AsyncMock()
    with _patch_git_head(), patch("repowise.server.job_executor.execute_job", execute_job):
        await polling_job.func()
        if app_state.background_tasks:
            await asyncio.gather(*app_state.background_tasks)

    execute_job.assert_awaited_once()
    assert execute_job.await_args.kwargs["session_factory_override"] is per_repo_session_factory
    async with get_session(session_factory) as session:
        assert (await session.execute(select(GenerationJob))).scalars().all() == []


async def test_an_unreadable_workspace_database_does_not_stop_polling(
    session_factory, per_repo_session_factory, tmp_path, caplog
) -> None:
    """One unreadable member database must not stop polling the rest (#7759).

    The workspace routing table lists a corrupt SQLite file first. Both a
    healthy workspace member and the primary repository have a commit ahead
    of ``last_sync_commit``; both must still get a sync job.
    """
    primary_path = tmp_path / "primary"
    (primary_path / ".repowise").mkdir(parents=True)
    (primary_path / ".repowise" / "state.json").write_text(
        json.dumps({"last_sync_commit": "old-sha"}), encoding="utf-8"
    )
    secondary_path = tmp_path / "secondary"
    (secondary_path / ".repowise").mkdir(parents=True)
    (secondary_path / ".repowise" / "state.json").write_text(
        json.dumps({"last_sync_commit": "old-sha"}), encoding="utf-8"
    )

    async with get_session(session_factory) as session:
        primary = await crud.upsert_repository(
            session, name="primary", local_path=str(primary_path)
        )
        primary_id = primary.id
    async with get_session(per_repo_session_factory) as session:
        secondary = await crud.upsert_repository(
            session, name="secondary", local_path=str(secondary_path)
        )
        secondary_id = secondary.id

    broken_db = tmp_path / "broken" / ".repowise" / "wiki.db"
    broken_db.parent.mkdir(parents=True)
    broken_db.write_bytes(b"not a database at all")
    broken_engine = create_async_engine(f"sqlite+aiosqlite:///{broken_db.as_posix()}")
    broken_factory = async_sessionmaker(broken_engine, expire_on_commit=False, class_=AsyncSession)
    app_state = SimpleNamespace(
        background_tasks=set(),
        workspace_sessions={
            "broken": broken_factory,
            secondary_id: per_repo_session_factory,
        },
    )
    scheduler = setup_scheduler(session_factory, app_state=app_state)
    polling_job = next(job for job in scheduler.get_jobs() if job.id == "polling_fallback")
    execute_job = AsyncMock()
    try:
        with (
            caplog.at_level(logging.ERROR, logger="repowise.server.scheduler"),
            _patch_git_head(),
            patch("repowise.server.job_executor.execute_job", execute_job),
        ):
            await polling_job.func()
            if app_state.background_tasks:
                await asyncio.gather(*app_state.background_tasks)
    finally:
        await broken_engine.dispose()

    failed = [record for record in caplog.records if record.msg == "polling_fallback_failed"]
    assert failed
    assert (
        any(broken_db.as_posix() in str(getattr(record, "db", "")) for record in failed)
        or "not a database" in caplog.text
    )

    async with get_session(per_repo_session_factory) as session:
        secondary_job = (await session.execute(select(GenerationJob))).scalar_one()
    assert (secondary_job.repository_id, secondary_job.status) == (secondary_id, "pending")
    async with get_session(session_factory) as session:
        primary_job = (
            await session.execute(
                select(GenerationJob).where(GenerationJob.repository_id == primary_id)
            )
        ).scalar_one()
    assert primary_job.status == "pending"
    overrides = [
        call.kwargs.get("session_factory_override") for call in execute_job.await_args_list
    ]
    assert per_repo_session_factory in overrides
    assert session_factory in overrides


async def test_polling_fallback_hides_database_password_in_failure_log(
    session_factory, caplog
) -> None:
    """A PostgreSQL URL's password must not appear in polling_fallback_failed (#7766)."""
    from sqlalchemy.engine.url import make_url

    password = "hunter2"
    url = make_url(f"postgresql+asyncpg://ci:{password}@example.invalid/repowise")
    assert password in url.render_as_string(hide_password=False)

    class FailingFactory:
        def __init__(self) -> None:
            self.kw = {"bind": SimpleNamespace(url=url)}

        def __call__(self):
            raise RuntimeError("database is locked")

    app_state = SimpleNamespace(background_tasks=set(), workspace_sessions={"pg": FailingFactory()})
    scheduler = setup_scheduler(session_factory, app_state=app_state)
    polling_job = next(job for job in scheduler.get_jobs() if job.id == "polling_fallback")
    with caplog.at_level(logging.ERROR, logger="repowise.server.scheduler"):
        await polling_job.func()

    failed = [record for record in caplog.records if record.msg == "polling_fallback_failed"]
    assert failed
    assert password not in caplog.text
    db = getattr(failed[0], "db", None)
    assert db is not None
    assert password not in str(db)
    assert "***" in str(db)


async def test_unreadable_workspace_db_does_not_enqueue_into_primary(
    session_factory, tmp_path, caplog
) -> None:
    """A failed per-repo wiki.db must not fall through to its primary mirror (#7766).

    The workspace routing table points at a corrupt ``wiki.db`` for a checkout
    that also has a registry row in the primary database. The primary-only
    repository still gets a sync job; the mirrored checkout does not.
    """
    owned_path = tmp_path / "owned"
    (owned_path / ".repowise").mkdir(parents=True)
    (owned_path / ".repowise" / "state.json").write_text(
        json.dumps({"last_sync_commit": "old-sha"}), encoding="utf-8"
    )
    primary_path = tmp_path / "primary"
    (primary_path / ".repowise").mkdir(parents=True)
    (primary_path / ".repowise" / "state.json").write_text(
        json.dumps({"last_sync_commit": "old-sha"}), encoding="utf-8"
    )

    async with get_session(session_factory) as session:
        mirrored = await crud.upsert_repository(session, name="owned", local_path=str(owned_path))
        mirrored_id = mirrored.id
        primary = await crud.upsert_repository(
            session, name="primary", local_path=str(primary_path)
        )
        primary_id = primary.id

    broken_db = owned_path / ".repowise" / "wiki.db"
    broken_db.write_bytes(b"not a database at all")
    broken_engine = create_async_engine(f"sqlite+aiosqlite:///{broken_db.as_posix()}")
    broken_factory = async_sessionmaker(broken_engine, expire_on_commit=False, class_=AsyncSession)
    app_state = SimpleNamespace(
        background_tasks=set(),
        workspace_sessions={mirrored_id: broken_factory},
    )
    scheduler = setup_scheduler(session_factory, app_state=app_state)
    polling_job = next(job for job in scheduler.get_jobs() if job.id == "polling_fallback")
    execute_job = AsyncMock()
    try:
        with (
            caplog.at_level(logging.ERROR, logger="repowise.server.scheduler"),
            _patch_git_head(),
            patch("repowise.server.job_executor.execute_job", execute_job),
        ):
            await polling_job.func()
            if app_state.background_tasks:
                await asyncio.gather(*app_state.background_tasks)
    finally:
        await broken_engine.dispose()

    failed = [record for record in caplog.records if record.msg == "polling_fallback_failed"]
    assert failed

    async with get_session(session_factory) as session:
        jobs = (await session.execute(select(GenerationJob))).scalars().all()
    assert [job.repository_id for job in jobs] == [primary_id]
    assert jobs[0].status == "pending"
    execute_job.assert_awaited_once()
    assert execute_job.await_args.kwargs["session_factory_override"] is session_factory
