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


async def _store_investigate(async_session, repo_id: str) -> None:
    """``src/queued.py`` as finalize now stores a measured hotspot with no
    next step: ``investigate``, left out of the default queue as ``no_strategy``."""
    from repowise.core.analysis.health.perf.actionability import MEASURED_HOTSPOT

    await async_session.execute(
        update(PerformanceOpportunity)
        .where(
            PerformanceOpportunity.repository_id == repo_id,
            PerformanceOpportunity.file_path == "src/queued.py",
        )
        .values(
            biomarker_type=MEASURED_HOTSPOT,
            actionability_state="investigate",
            queue_eligible=False,
            queue_reason="no_strategy",
        )
    )
    await async_session.flush()


async def test_a_stored_investigate_hotspot_leaves_now_and_every_count_agrees(
    async_session, tmp_path
) -> None:
    """F-L66-3: stored ``investigate``, the hotspot is out of the tab's
    ``now`` scope as the headline counts it, its facet and filter read
    "Needs investigation", and the agent surface reads as before."""
    from repowise.core.analysis.health.perf.actionability import MEASURED_HOTSPOT
    from repowise.core.analysis.health.perf.serving import parse_query
    from repowise.server.services.performance_health import PerformanceHealthService

    repo = await _seed(async_session, tmp_path)
    query, _ = parse_query(lift_defaults=True)
    agent_svc = PerformanceHealthService(
        async_session, repo.id, repo.id, include_measured_hotspots=False
    )
    # As stored before the state moved: ``plan_ready`` with no step, hidden all the same.
    await async_session.execute(
        update(PerformanceOpportunity)
        .where(PerformanceOpportunity.file_path == "src/queued.py")
        .values(biomarker_type=MEASURED_HOTSPOT)
    )
    before = await agent_svc.page(query, with_facets=True, scoped_facets=True)
    await _store_investigate(async_session, repo.id)

    causes = await performance_headline(async_session, repo.id, covered_nloc=30_000)
    assert (causes.now, causes.investigate, causes.production, causes.all) == (0, 1, 2, 3)
    svc = PerformanceHealthService(async_session, repo.id, repo.id)
    page = await svc.page(query, with_facets=True, scoped_facets=True)
    assert page.scopes == {"now": 0, "production": 2, "all": 3, "investigate": 1}
    assert page.items == []
    wide, _ = parse_query(lift_defaults=True, actionability="all", proof="all", role="all")
    production = await svc.page(wide, with_facets=True, scoped_facets=True)
    states = {f["value"]: f["total"] for f in production.facets["actionability"]}
    assert states.get("investigate") == 1 and "plan_ready" not in states
    assert [a["actionability"] for a in production.areas["items"]] == [
        {"advisory": 1, "investigate": 1}
    ]
    only, _ = parse_query(lift_defaults=True, actionability="investigate", proof="all", role="all")
    (row,) = (await svc.page(only)).items
    assert row["investigate"] is True and row["actionability_state"] == "investigate"

    after = await agent_svc.page(query, with_facets=True, scoped_facets=True)
    assert (after.scopes, after.facets, after.total) == (before.scopes, before.facets, before.total)
    assert (
        await performance_headline(
            async_session, repo.id, covered_nloc=30_000, include_measured_hotspots=False
        )
    ).as_dict() == {"now": 0, "production": 1, "all": 2, "per_10k_loc": 0.67}


def test_the_agent_summary_takes_a_stored_investigate_hotspot_out_of_no_strategy() -> None:
    from repowise.server.services.performance_health import (
        MeasuredHotspotCounts,
        _without_hidden,
    )

    queue = {"total": 3, "excluded": {"test": 1, "no_strategy": 2, "expected": 0}}
    assert _without_hidden(queue, MeasuredHotspotCounts(2, 0, 2)) == {
        "total": 3,
        "excluded": {"test": 1, "no_strategy": 0, "expected": 0},
    }
    # Stored before the state moved: queued, so it leaves the total instead.
    assert _without_hidden(queue, MeasuredHotspotCounts(1, 1, 0)) == {**queue, "total": 2}


async def test_a_hotspot_stored_before_the_state_moved_is_counted_once(
    async_session, tmp_path
) -> None:
    """Still ``plan_ready`` and queued until the next update: the tab's
    ``now`` leaves it out as the headline does, and counts it to investigate."""
    from repowise.core.analysis.health.perf.actionability import MEASURED_HOTSPOT
    from repowise.core.analysis.health.perf.serving import parse_query
    from repowise.server.services.performance_health import PerformanceHealthService

    repo = await _seed(async_session, tmp_path)
    await async_session.execute(
        update(PerformanceOpportunity)
        .where(PerformanceOpportunity.file_path == "src/queued.py")
        .values(biomarker_type=MEASURED_HOTSPOT)
    )
    await async_session.flush()
    query, _ = parse_query(lift_defaults=True)
    page = await PerformanceHealthService(async_session, repo.id, repo.id).page(
        query, with_facets=True, scoped_facets=True
    )
    assert page.scopes == {"now": 0, "production": 2, "all": 3, "investigate": 1}
