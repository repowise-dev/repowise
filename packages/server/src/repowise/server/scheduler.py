"""APScheduler background jobs for repowise server.

Two recurring jobs:
1. Staleness checker — reports stale wiki pages without regenerating them.
2. Polling fallback — catches missed webhooks by comparing HEAD commits.
   Off when ``REPOWISE_EXTERNAL_INDEXER`` is set.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

from repowise.core.settings.model import parse_flag
from repowise.core.update_lock import read_update_lock

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from repowise.core.persistence.models import GenerationJob

logger = logging.getLogger(__name__)

EXTERNAL_INDEXER_ENV = "REPOWISE_EXTERNAL_INDEXER"


def external_indexer() -> bool:
    """Whether another process keeps the index current, so this server starts no index job.

    The routes read it on every request. The poll reads it once, when the
    scheduler is set up at server start.
    """
    raw = os.environ.get(EXTERNAL_INDEXER_ENV)
    if raw is None or not raw.strip():
        return False
    try:
        return parse_flag(raw)
    except ValueError:
        # Fail closed: a mistyped switch must not bring back a second writer.
        logger.warning(
            "%s=%r is not true or false; starting no index jobs", EXTERNAL_INDEXER_ENV, raw
        )
        return True


def _inspect_repository(repo_path: str) -> tuple[str | None, str] | None:
    """Read the persisted baseline and current HEAD for one repository.

    For a managed checkout the current HEAD is the tracked branch's head on
    its remote, read without fetching; the sync job fetches. ``None`` when it
    cannot be read, so nothing is enqueued.

    This helper is intentionally synchronous so the scheduler can offload the
    complete filesystem + Git inspection as one unit with ``asyncio.to_thread``.
    """
    import subprocess

    from repowise.server.managed_checkout import (
        ManagedCheckoutError,
        is_managed_checkout,
        remote_head,
    )

    state_path = Path(repo_path) / ".repowise" / "state.json"
    stored_commit = None
    if state_path.is_file():
        try:
            state_data = json.loads(state_path.read_text(encoding="utf-8"))
            stored_commit = state_data.get("last_sync_commit")
        except Exception:
            pass

    if is_managed_checkout(repo_path):
        try:
            return stored_commit, remote_head(repo_path)
        except ManagedCheckoutError as exc:
            logger.warning(
                "managed_checkout_remote_unreadable",
                extra={"repo_path": repo_path, "reason": str(exc)},
            )
            return None

    try:
        head_result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_path,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception:
        return None
    if head_result.returncode != 0:
        return None
    return stored_commit, head_result.stdout.strip()


async def _repo_sessions(app_state: Any, primary):
    """Yield ``(factory, session)`` for every database that can hold repositories.

    A repository in workspace or multi-repo mode has no row in the primary
    database, so both are scanned; each session closes before the next opens.
    """
    from repowise.core.persistence.database import get_session
    from repowise.server.repo_db import repo_session_factories

    for factory in repo_session_factories(app_state, primary):
        async with get_session(factory) as session:
            yield factory, session


def _poll_job_query(repo_id: str, stored_commit: str | None):
    from sqlalchemy import select

    from repowise.core.persistence.models import GenerationJob

    active = GenerationJob.status.in_(["pending", "running"])
    query = select(GenerationJob).where(GenerationJob.repository_id == repo_id)
    if stored_commit:
        return query.where(active).limit(1)
    return query.order_by(active.desc(), GenerationJob.created_at.desc()).limit(1)


def _poll_config(
    last: GenerationJob | None, stored_commit: str | None, current_head: str
) -> dict[str, Any]:
    config: dict[str, Any] = {
        "mode": "sync",
        "trigger": "polling_fallback",
        "before": stored_commit or "",
        "after": current_head,
    }
    if stored_commit or last is None or last.status != "failed":
        return config
    try:
        previous = json.loads(last.config_json)
    except json.JSONDecodeError:
        logger.warning("Invalid configuration for failed job %s", last.id)
        return config
    if isinstance(previous, dict) and previous.get("mode") == "initial_index":
        config.update(mode="initial_index", generate_docs=previous.get("generate_docs", True))
    return config


def setup_scheduler(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    app_state: Any = None,
    staleness_interval_minutes: int = 15,
    polling_interval_minutes: int = 15,
) -> AsyncIOScheduler:
    """Create and configure the APScheduler instance.

    Does NOT start the scheduler — caller must call ``scheduler.start()``.

    Args:
        app_state: The FastAPI ``app.state`` object, needed to launch
            background pipeline jobs from the polling fallback.
    """
    scheduler = AsyncIOScheduler()

    async def check_staleness() -> None:
        """Find stale pages and log them for regeneration."""
        from sqlalchemy import func, select

        from repowise.core.generation.page_selection import STALE_STATUSES
        from repowise.core.persistence.models import Page, Repository

        try:
            async for _factory, session in _repo_sessions(app_state, session_factory):
                result = await session.execute(select(Repository))
                repos = result.scalars().all()

                for repo in repos:
                    stale_result = await session.execute(
                        select(func.count())
                        .select_from(Page)
                        .where(
                            Page.repository_id == repo.id,
                            Page.freshness_status.in_(sorted(STALE_STATUSES)),
                        )
                    )
                    stale_count = stale_result.scalar()
                    if stale_count:
                        logger.info(
                            "staleness_check",
                            extra={
                                "repo_id": repo.id,
                                "repo_name": repo.name,
                                "stale_count": stale_count,
                            },
                        )
        except Exception:
            logger.exception("staleness_check_failed")

    async def polling_fallback() -> None:
        """Check if repos have diverged from their last_sync_commit.

        Enqueues a sync job for any repo whose git HEAD differs from the
        stored ``last_sync_commit`` in state.json, unless a job is already
        pending or running.
        """
        from sqlalchemy import select

        from repowise.core.persistence import crud
        from repowise.core.persistence.models import Repository

        # A repo registered through the API also has a mirror row in the
        # primary database, read last: poll each checkout once, on its own db.
        polled: set[str] = set()
        try:
            async for factory, session in _repo_sessions(app_state, session_factory):
                result = await session.execute(select(Repository))
                repos = result.scalars().all()

                for repo in repos:
                    if not repo.local_path or repo.local_path in polled:
                        continue
                    polled.add(repo.local_path)

                    # Keep each repo sequential, but move its complete
                    # filesystem + Git inspection off the server event loop.
                    inspection = await asyncio.to_thread(_inspect_repository, repo.local_path)
                    if inspection is None:
                        continue
                    stored_commit, current_head = inspection

                    if stored_commit and current_head == stored_commit:
                        continue

                    # A running `repowise update` will advance the baseline itself.
                    if await asyncio.to_thread(read_update_lock, Path(repo.local_path)):
                        continue

                    last = await session.scalar(_poll_job_query(repo.id, stored_commit))
                    if last is not None and last.status in ("pending", "running"):
                        continue

                    # Enqueue a sync job
                    job = await crud.upsert_generation_job(
                        session,
                        repository_id=repo.id,
                        status="pending",
                        config=_poll_config(last, stored_commit, current_head),
                    )
                    await session.commit()

                    logger.info(
                        "polling_sync_enqueued",
                        extra={
                            "repo_id": repo.id,
                            "repo_name": repo.name,
                            "stored": stored_commit,
                            "head": current_head,
                        },
                    )

                    # Launch the job in the background if app_state is available
                    if app_state is not None:
                        from repowise.server.job_executor import execute_job

                        task = asyncio.create_task(
                            execute_job(job.id, app_state, session_factory_override=factory),
                            name=f"poll-job-{job.id}",
                        )
                        bg_tasks: set = getattr(app_state, "background_tasks", set())
                        bg_tasks.add(task)
                        task.add_done_callback(bg_tasks.discard)
        except Exception:
            logger.exception("polling_fallback_failed")

    scheduler.add_job(
        check_staleness,
        trigger=IntervalTrigger(minutes=staleness_interval_minutes),
        id="staleness_check",
        replace_existing=True,
    )

    if external_indexer():
        logger.info("polling_fallback_off", extra={"reason": EXTERNAL_INDEXER_ENV})
        return scheduler

    scheduler.add_job(
        polling_fallback,
        trigger=IntervalTrigger(minutes=polling_interval_minutes),
        id="polling_fallback",
        replace_existing=True,
    )

    return scheduler
