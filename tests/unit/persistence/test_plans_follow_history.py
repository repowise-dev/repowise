"""An update composes plans and the health snapshot from the rows it leaves behind.

The git-derived findings of every file are judged again late in an update, and once more
when a prune moves the ranks. A plan composed before that is ranked by findings that are gone.
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime

from sqlalchemy import select

from repowise.core.analysis.health.models import HealthFileMetricData, HealthReport
from repowise.core.persistence import crud
from repowise.core.persistence.models import (
    GitMetadata,
    HealthFinding,
    HealthSnapshot,
    RefactoringOpportunity,
)
from repowise.core.pipeline.incremental import persist_partial_health, prune_deleted_files
from tests.unit.persistence.helpers import insert_repo
from tests.unit.persistence.test_prune_deleted_files import _Graph
from tests.unit.server.test_refactoring_opportunities import _plan

_IDLE = "src/idle.py"


def _metric(path: str) -> HealthFileMetricData:
    return HealthFileMetricData(
        file_path=path, score=8.0, max_ccn=3, max_nesting=2, nloc=120, has_test_file=False,
        defect_score=8.0, maintainability_score=8.0,
    )  # fmt: skip


async def _seed(session, tmp_path, defects: dict[str, int]):
    """An idle file with a plan, and *defects* past fixes per file on disk."""
    repo = await insert_repo(session)
    for path in (p for p in defects if not p.startswith("gone")):
        (tmp_path / path).parent.mkdir(exist_ok=True)
        (tmp_path / path).write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    session.add_all(
        GitMetadata(
            repository_id=repo.id, file_path=path, prior_defect_count=n, commit_count_90d=n,
            commit_count_total=n,
        )
        for path, n in defects.items()
    )  # fmt: skip
    await crud.save_health_metrics(session, repo.id, [_metric(p) for p in defects])
    await crud.save_refactoring_suggestions(session, repo.id, [_plan(_IDLE, "run", source_biomarker="prior_defect")])
    await crud.recompute_git_percentiles(session, repo.id)
    return repo


async def _plans_are_current(session, repo_id: str) -> bool:
    """Whether composing the plans from the rows as they stand changes nothing."""
    assert "prior_defect" in (await session.execute(select(HealthFinding.biomarker_type))).scalars()

    async def composed() -> list[tuple]:
        kept = [
            c for c in RefactoringOpportunity.__table__.c if c.name not in ("updated_at", "created_at")
        ]
        return [tuple(row) for row in await session.execute(select(*kept))]

    was = await composed()
    assert was
    commit = await session.scalar(select(RefactoringOpportunity.analyzed_commit))
    await crud.finalize_refactoring_opportunities(session, repo_id, analyzed_commit=commit)
    return await composed() == was


async def test_plans_are_composed_from_the_findings_the_update_leaves(async_session, tmp_path) -> None:
    repo = await _seed(async_session, tmp_path, {_IDLE: 9, "src/a.py": 0, "src/b.py": 0})
    report = HealthReport(
        repo_id=repo.id,
        analyzed_at=datetime.now(UTC),
        metrics=[_metric("src/a.py")],
        authoritative_paths={"src/a.py"},
    )

    await persist_partial_health(async_session, repo.id, report, tmp_path)

    assert await _plans_are_current(async_session, repo.id)


async def test_a_prune_that_moves_the_ranks_is_followed(async_session, tmp_path) -> None:
    busier = {f"gone{i}.py": 20 for i in range(6)}
    repo = await _seed(async_session, tmp_path, {_IDLE: 9, "src/a.py": 0, **busier})
    started = datetime.now(UTC)
    await crud.save_health_snapshot(
        async_session, repo.id, hotspot_health=None, average_health=1.0,
        worst_performer_path="gone0.py", worst_performer_score=1.0,
    )  # fmt: skip

    def skip(step: str, exc: Exception) -> None:
        raise AssertionError(step) from exc

    await prune_deleted_files(
        async_session,
        repo.id,
        tmp_path,
        _Graph(),
        {_IDLE, "src/a.py"},
        health_report=None,
        skip=skip,
        log=lambda _message: None,
        degraded=None,
        timings=None,
        left_index=set(busier),
        run_started=started,
    )

    assert await _plans_are_current(async_session, repo.id)
    (snapshot,) = (await async_session.execute(select(HealthSnapshot))).scalars()
    assert json.loads(snapshot.per_file_scores_json).keys() == {_IDLE, "src/a.py"}
