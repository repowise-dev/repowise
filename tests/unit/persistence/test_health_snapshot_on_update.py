"""Every health write appends a snapshot built from the stored rows.

The full index used to snapshot from its in-memory report and the incremental
update never snapshotted, so ``health --trend`` only moved on a full re-index.
Both paths now call one writer that reads the repository's rows back, which is
the only view that describes the whole repository after a partial write.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from repowise.core.persistence.crud import upsert_repository
from repowise.core.persistence.models import (
    GitFunctionBlame,
    HealthFileMetric,
    HealthFinding,
    HealthSnapshot,
)
from repowise.core.pipeline.incremental import persist_partial_health
from repowise.core.pipeline.incremental.persist_index import INDEX_STEPS, snapshot_health
from repowise.core.pipeline.persist import snapshot_health_from_store
from repowise.core.pipeline.phase_timing import PhaseTimings


async def _seed(session) -> str:
    repo = await upsert_repository(session, name="r", local_path="/tmp/r")
    session.add_all(
        [
            HealthFileMetric(repository_id=repo.id, file_path="a.py", score=6.0, nloc=100),
            HealthFileMetric(repository_id=repo.id, file_path="b.py", score=9.0, nloc=50),
            HealthFinding(
                repository_id=repo.id,
                file_path="a.py",
                biomarker_type="long_method",
                severity="medium",
                health_impact=1.5,
                status="open",
            ),
        ]
    )
    await session.flush()
    return repo.id


async def _snapshots(session, repo_id: str) -> list[HealthSnapshot]:
    rows = await session.execute(
        select(HealthSnapshot)
        .where(HealthSnapshot.repository_id == repo_id)
        .order_by(HealthSnapshot.taken_at.asc())
    )
    return list(rows.scalars().all())


async def test_snapshot_describes_every_stored_file(async_session) -> None:
    repo_id = await _seed(async_session)

    await snapshot_health_from_store(async_session, repo_id)

    (snap,) = await _snapshots(async_session, repo_id)
    assert json.loads(snap.per_file_scores_json) == {"a.py": 6.0, "b.py": 9.0}
    assert snap.worst_performer_path == "a.py"
    assert snap.worst_performer_score == 6.0


async def test_a_run_that_scores_twice_leaves_one_point(async_session) -> None:
    """The second pass rewrites its own run's snapshot, never an earlier run's."""
    repo_id = await _seed(async_session)
    await snapshot_health_from_store(async_session, repo_id)
    began = datetime.now(UTC)
    a_py = (
        await async_session.execute(
            select(HealthFileMetric).where(HealthFileMetric.file_path == "a.py")
        )
    ).scalar_one()

    # Nothing taken since: appended, the earlier run's stays.
    a_py.score = 3.0
    await snapshot_health_from_store(async_session, repo_id, rewrite_since=began)
    _, own = await _snapshots(async_session, repo_id)
    own_id, taken_at = own.id, own.taken_at
    # Taken since: rewritten in place, so what names it by id reads the new scores.
    a_py.score = 7.0
    await snapshot_health_from_store(async_session, repo_id, rewrite_since=began)

    async_session.expire_all()
    earlier, newest = await _snapshots(async_session, repo_id)
    assert earlier.worst_performer_score == 6.0
    assert json.loads(newest.per_file_scores_json) == {"a.py": 7.0, "b.py": 9.0}
    assert (newest.id, newest.taken_at) == (own_id, taken_at)


async def test_no_stored_metrics_writes_no_snapshot(async_session) -> None:
    repo = await upsert_repository(async_session, name="empty", local_path="/tmp/empty")
    await snapshot_health_from_store(async_session, repo.id)
    assert await _snapshots(async_session, repo.id) == []


async def test_partial_health_persist_appends_a_snapshot(async_session) -> None:
    """A changed-files write still snapshots the whole repository."""
    repo_id = await _seed(async_session)
    report = SimpleNamespace(
        metrics=[],
        findings=[],
        refactoring_suggestions=[],
        function_blame_rows=[{"symbol_id": "b.py::run", "file_path": "b.py"}],
        authoritative_paths={"b.py"},
        performance_authoritative_paths=set(),
        performance_plan_policy=None,
    )

    await persist_partial_health(async_session, repo_id, report)
    timings = PhaseTimings()
    await snapshot_health(SimpleNamespace(session=async_session, repo_id=repo_id, timings=timings))

    assert "persist.health.snapshot" in timings.totals

    (snap,) = await _snapshots(async_session, repo_id)
    # Both files, not only the one this run re-scored.
    assert set(json.loads(snap.per_file_scores_json)) == {"a.py", "b.py"}
    blamed = await async_session.execute(select(GitFunctionBlame.symbol_id))
    assert list(blamed.scalars()) == ["b.py::run"]


@pytest.mark.parametrize(
    ("written", "report", "pruned", "taken"),
    [
        (True, object(), set(), True),
        # Only deletions: no report, and their scores are gone from the store.
        (False, None, {"gone.py"}, True),
        (False, None, set(), False),
        # The report was there and could not be written.
        (False, object(), {"gone.py"}, False),
    ],
)
def test_a_snapshot_follows_every_change_of_the_scores(written, report, pruned, taken) -> None:
    (step,) = [s for s in INDEX_STEPS if s.run is snapshot_health]
    ctx = SimpleNamespace(health_written=written, partial_health_report=report, pruned_paths=pruned)
    assert step.when(ctx) is taken
