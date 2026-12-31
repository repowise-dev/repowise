"""A health pass that scored nothing leaves the stored rows and marks alone."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from repowise.cli.commands.health_cmd.persist import _persist_health
from repowise.cli.commands.upgrade_flow import _recompute_full_tier_health
from repowise.core.persistence import create_engine, create_session_factory, get_session, init_db
from repowise.core.persistence.crud import (
    save_health_findings,
    save_health_metrics,
    upsert_repository,
)
from repowise.core.persistence.models import HealthFileMetric, HealthFinding

_METRIC = {
    "file_path": "a.py",
    "score": 6.0,
    "max_ccn": 1,
    "max_nesting": 1,
    "nloc": 10,
    "has_test_file": False,
    "module": "src",
}


def _finding(name: str) -> dict:
    return {
        "file_path": "a.py",
        "biomarker_type": "complex_method",
        "severity": "high",
        "function_name": name,
        "line_start": 1,
        "line_end": 2,
        "details": {},
        "health_impact": 2.0,
        "reason": "reason",
    }


@pytest.mark.parametrize("writer", ["health", "upgrade"])
async def test_only_a_pass_that_scored_replaces_the_stored_rows(
    tmp_path, monkeypatch, writer
) -> None:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'wiki.db').as_posix()}"
    engine = create_engine(url)
    await init_db(engine)
    sessions = create_session_factory(engine)
    async with get_session(sessions) as session:
        repo = await upsert_repository(session, name="repo", local_path=str(tmp_path))
        await save_health_metrics(session, repo.id, [_METRIC])
        await save_health_findings(session, repo.id, [_finding("marked"), _finding("open")])
        query = select(HealthFinding).where(HealthFinding.function_name == "marked")
        (await session.execute(query)).scalar_one().status = "acknowledged"

    async def write(metrics: list[dict]) -> None:
        report = SimpleNamespace(
            metrics=metrics,
            findings=[],
            kpis={},
            function_blame_rows=[],
            function_blame_files=set(),
        )
        if writer == "health":
            await asyncio.to_thread(_persist_health, tmp_path, report=report)
            return
        analysis = AsyncMock(return_value=report)
        monkeypatch.setattr("repowise.core.pipeline.orchestrator._run_health_analysis", analysis)
        await _recompute_full_tier_health(engine, sessions, repo.id, tmp_path, None, {}, [])

    async def stored() -> tuple[list, list]:
        async with get_session(sessions) as session:
            metrics = (await session.execute(select(HealthFileMetric))).scalars()
            findings = (await session.execute(select(HealthFinding))).scalars()
            return (
                [(m.file_path, m.score) for m in metrics],
                sorted((f.function_name, f.status, f.details_json) for f in findings),
            )

    monkeypatch.setattr("repowise.cli.helpers.get_db_url_for_repo", lambda _path: url)
    monkeypatch.setattr("repowise.cli.helpers.reconcile_schema_best_effort", AsyncMock())
    monkeypatch.setattr("repowise.core.workspace.update.get_head_commit", lambda _path: "head")

    before = await stored()
    await write([])
    assert await stored() == before

    # A pass that scored the file and found nothing clears the open finding.
    await write([_METRIC])
    metrics, findings = await stored()
    assert metrics == [("a.py", 6.0)]
    assert [(name, status) for name, status, _ in findings] == [("marked", "acknowledged")]
    assert "not_detected" in findings[0][2]
    await engine.dispose()
