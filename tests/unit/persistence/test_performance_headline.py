"""One performance headline, read the same way by every surface.

The default queue leads, every production cause and every cause give it
context, and the summary, the editor files and the CLI all print that one
count rather than each summing raw findings over every context.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import update

from repowise.core.analysis.health.models import HealthFindingData, Severity
from repowise.core.analysis.health.perf.opportunities import link_performance_findings
from repowise.core.generation.editor_files.fetcher import EditorFileDataFetcher
from repowise.core.persistence.crud import (
    finalize_performance_opportunities,
    get_health_summary,
    performance_headline,
    save_health_findings,
    save_health_metrics,
    upsert_repository,
)
from repowise.core.persistence.models import PerformanceOpportunity


def _metric(path: str) -> dict:
    return {
        "file_path": path,
        "score": 8.0,
        "max_ccn": 1,
        "max_nesting": 1,
        "nloc": 100,
        "has_test_file": False,
        "module": "src",
        "performance_score": 9.5,
    }


def _perf_finding(path: str) -> HealthFindingData:
    return HealthFindingData(
        biomarker_type="io_in_loop",
        severity=Severity.MEDIUM,
        file_path=path,
        function_name="run",
        line_start=1,
        line_end=1,
        details={
            "boundary_kind": "db",
            "cross_function": True,
            "path": [f"{path}::run", "src/db.py::fetch"],
            "resolution_basis": "reliable-edge",
        },
        health_impact=0.0,
        reason="Database work repeats for every loop iteration.",
        dimension="performance",
    )


# (file, execution context, in the default queue)
_CAUSES = (
    ("src/queued.py", "production", True),
    ("src/waiting.py", "production", False),
    ("tests/test_loop.py", "test", False),
)


async def _seed(async_session, tmp_path):
    repo = await upsert_repository(async_session, name="repo", local_path=str(tmp_path))
    await save_health_metrics(async_session, repo.id, [_metric(p) for p, _, _ in _CAUSES])
    findings = [_perf_finding(p) for p, _, _ in _CAUSES]
    link_performance_findings(findings)
    await save_health_findings(async_session, repo.id, findings)
    await finalize_performance_opportunities(async_session, repo.id, analyzed_commit="a" * 40)
    # The verdicts the finalizer stores, set directly so each scope holds a known row.
    for path, context, queued in _CAUSES:
        await async_session.execute(
            update(PerformanceOpportunity)
            .where(
                PerformanceOpportunity.repository_id == repo.id,
                PerformanceOpportunity.file_path == path,
            )
            .values(execution_context=context, queue_eligible=queued)
        )
    await async_session.flush()
    return repo


async def test_the_headline_leads_with_the_queue_and_keeps_the_rest_as_context(
    async_session, tmp_path
) -> None:
    repo = await _seed(async_session, tmp_path)
    causes = await performance_headline(async_session, repo.id, covered_nloc=30_000)
    assert (causes.now, causes.production, causes.all) == (1, 2, 3)
    # Density is every cause over the covered lines, computed once here.
    assert causes.per_10k_loc == 1.0
    assert (await performance_headline(async_session, repo.id, covered_nloc=0)).per_10k_loc is None


async def test_the_summary_and_the_editor_files_print_the_same_headline(
    async_session, tmp_path
) -> None:
    repo = await _seed(async_session, tmp_path)
    summary = await get_health_summary(async_session, repo.id)
    block = await EditorFileDataFetcher(async_session, repo.id, Path(tmp_path))._get_code_health()
    assert block is not None
    assert summary["performance_causes"] == block.performance_causes.as_dict()
    assert (block.performance_causes.now, block.performance_causes.all) == (1, 3)
    # Raw finding counts are gone from the summary, so no surface can lead with them.
    assert "performance_findings" not in summary


async def test_a_measured_hotspot_with_no_step_is_counted_to_investigate_not_now(
    async_session, tmp_path
) -> None:
    """Fix first labels it ``investigate`` (``crud.agent_hidden``), so the
    headline does too; an agent surface leaves it out and reads as before."""
    from repowise.core.analysis.health.perf.actionability import MEASURED_HOTSPOT

    repo = await _seed(async_session, tmp_path)
    await async_session.execute(
        update(PerformanceOpportunity)
        .where(
            PerformanceOpportunity.repository_id == repo.id,
            PerformanceOpportunity.file_path == "src/queued.py",
        )
        .values(biomarker_type=MEASURED_HOTSPOT)
    )
    await async_session.flush()
    causes = await performance_headline(async_session, repo.id, covered_nloc=30_000)
    assert (causes.now, causes.investigate, causes.production, causes.all) == (0, 1, 2, 3)
    assert causes.as_dict()["investigate"] == 1
    agent = await performance_headline(
        async_session, repo.id, covered_nloc=30_000, include_measured_hotspots=False
    )
    assert (agent.now, agent.investigate, agent.production, agent.all) == (0, 0, 1, 2)
    assert "investigate" not in agent.as_dict()


async def test_the_performance_tab_marks_and_counts_that_hotspot_to_investigate(
    async_session, tmp_path
) -> None:
    """F-L53-1: the tab's ``now`` scope still lists it, now marked
    ``investigate`` and counted apart (``scopes.investigate``), in its area as
    ``investigate`` too; the agent surface's page reads as before."""
    from repowise.core.analysis.health.perf.actionability import MEASURED_HOTSPOT
    from repowise.core.analysis.health.perf.serving import parse_query
    from repowise.server.services.performance_health import PerformanceHealthService

    repo = await _seed(async_session, tmp_path)
    query, _ = parse_query(lift_defaults=True)
    before = await PerformanceHealthService(
        async_session, repo.id, repo.id, include_measured_hotspots=False
    ).page(query, with_facets=True, scoped_facets=True)
    await async_session.execute(
        update(PerformanceOpportunity)
        .where(
            PerformanceOpportunity.repository_id == repo.id,
            PerformanceOpportunity.file_path == "src/queued.py",
        )
        .values(biomarker_type=MEASURED_HOTSPOT)
    )
    await async_session.flush()
    page = await PerformanceHealthService(async_session, repo.id, repo.id).page(
        query, with_facets=True, scoped_facets=True
    )
    assert page.scopes == {"now": 1, "production": 2, "all": 3, "investigate": 1}
    (row,) = page.items
    assert row["investigate"] is True
    assert [a["actionability"] for a in page.areas["items"]] == [{"investigate": 1}]
    agent = await PerformanceHealthService(
        async_session, repo.id, repo.id, include_measured_hotspots=False
    ).page(query, with_facets=True, scoped_facets=True)
    assert "investigate" not in agent.scopes
    assert all("investigate" not in item for item in agent.items + before.items)
