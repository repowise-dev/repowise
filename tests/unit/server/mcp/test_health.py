"""Unit tests for repowise MCP server tools.

Tests all 9 MCP tools using an in-memory SQLite database with pre-populated
test data, mirroring the conftest pattern from the REST API tests.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from repowise.core.persistence.models import HealthFinding


def _git(repo, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True)


@pytest.mark.asyncio
async def test_get_health_dashboard(setup_mcp, health_data):
    from repowise.server.mcp_server import get_health

    result = await get_health()
    assert result["mode"] == "dashboard"
    assert result["kpis"]["file_count"] == 2
    assert result["kpis"]["worst_performer_path"] == "src/auth/service.py"
    # One lead, first: the Fix-first queue. No rival directive rides beside it.
    assert list(result)[:2] == ["fix_first", "mode"]
    assert not {"directive", "refactoring_directive", "performance_directive"} & set(result)
    assert "health_semantics" not in result["_meta"]
    assert "high_leverage_files" in result
    assert "worst_files" not in result
    assert result["secondary_rankings"]["worst_files"]["total"] == 2
    # Three, not four: the impact ranking carries defect and maintainability
    # work. The performance finding scores zero impact by construction, and a
    # row that cannot rank is not a rank. Its fix ranks in `fix_first`.
    assert result["secondary_rankings"]["top_findings"]["total"] == 3
    assert "omitted" not in result["_meta"]


@pytest.mark.asyncio
async def test_finding_ids_distinguish_same_coordinate_evidence(
    setup_mcp, health_data, session
):
    from repowise.server.mcp_server import get_health

    rows = [
        HealthFinding(
            id=f"storage-{partner}",
            repository_id=health_data,
            file_path="src/auth/service.py",
            biomarker_type="hidden_coupling",
            severity="medium",
            function_name=None,
            line_start=None,
            line_end=None,
            details_json=json.dumps({"partner": partner}),
            health_impact=0.4,
            reason=f"Changes with {partner}",
            status="open",
        )
        for partner in ("src/a.py", "src/b.py")
    ]
    session.add_all(rows)
    await session.commit()

    # A history marker is held from the default list; the opt-in lists it.
    emitted = await get_health(only=["top_findings"], include=["unverified"], limit=10)
    findings = [
        row
        for row in emitted["top_findings"]
        if row["biomarker_type"] == "hidden_coupling"
    ]
    assert len({row["id"] for row in findings}) == 2
    for finding in findings:
        resolved = await get_health(finding_id=finding["id"])
        assert resolved["finding"] == finding


@pytest.mark.asyncio
async def test_dashboard_zero_limit_has_exact_ranked_page_recovery(setup_mcp, health_data):
    from repowise.server.mcp_server import get_health

    result = await get_health(limit=0)
    recovery = result["recovery"]["high_leverage_files"]
    assert "only=['high_leverage_files']" in recovery["call"]
    assert "cursor=0" in recovery["call"]
    assert "limit=1" in recovery["call"]
    recovered = await get_health(only=["high_leverage_files"], limit=1, cursor=0)
    assert len(recovered["high_leverage_files"]) == 1
    assert recovered["high_leverage_files"][0]["file_path"] == "src/auth/service.py"


@pytest.mark.asyncio
async def test_cursor_beyond_end_offers_one_call_reset(setup_mcp, health_data):
    from repowise.server.mcp_server import get_health

    result = await get_health(
        targets=["module:auth"], only=["metrics"], limit=1, cursor=99
    )

    assert result["metrics"] == []
    assert result["metrics_total"] == 1
    recovery = result["recovery"]["metrics"]
    assert recovery["remaining"] == 1
    assert "only=['metrics']" in recovery["call"]
    assert "cursor=0" in recovery["call"]
    assert "limit=1" in recovery["call"]


@pytest.mark.asyncio
async def test_get_health_dashboard_surfaces_maintainability(setup_mcp, health_data):
    """The maintainability pillar is surfaced as a co-equal second signal."""
    from repowise.server.mcp_server import get_health

    result = await get_health(only=["kpis", "worst_files", "top_findings"])
    # Repo-level KPI headline for the maintainability pillar.
    # NLOC-weighted: (6.0*200 + 9.0*50) / 250 = 6.6.
    assert result["kpis"]["maintainability_average"] == 6.6
    # Per-file metrics carry all three dimension scores — the defect one under
    # its surfaced name ``score`` (there is no duplicate ``defect_score``).
    worst = result["worst_files"][0]
    assert worst["score"] == 4.5
    assert worst["maintainability_score"] == 6.0
    assert worst["performance_score"] == 9.0
    # Findings are tagged with their home pillar so they can be filtered.
    # Performance is not in the impact ranking: it has no impact to rank by.
    dims = {f["dimension"] for f in result["top_findings"]}
    assert dims == {"defect", "maintainability"}


@pytest.mark.asyncio
async def test_get_health_dashboard_surfaces_performance(setup_mcp, health_data):
    """The performance pillar is surfaced as a co-equal third signal."""
    from repowise.server.mcp_server import get_health

    result = await get_health(only=["kpis", "top_findings"])
    # Repo-level KPI headline for the performance pillar.
    # NLOC-weighted: (9.0*200 + 10.0*50) / 250 = 9.2.
    assert result["kpis"]["performance_average"] == 9.2
    # The perf finding carries its boundary kind + cross-function reachability
    # path. Asked for by name, because the impact ranking above excludes it.
    ranked = await get_health(include=["performance"], only=["top_findings"])
    perf = [f for f in ranked["top_findings"] if f["dimension"] == "performance"]
    assert len(perf) == 1
    details = perf[0]["details"]
    assert details["boundary_kind"] == "db"
    assert details["cross_function"] is True
    assert details["path"] == [
        "src/auth/service.py::load_users",
        "src/db/models.py::fetch_one",
    ]


@pytest.mark.asyncio
async def test_a_file_with_short_history_says_so_beside_its_score(
    setup_mcp, session, health_data
):
    """Most history markers need more commits than it has."""
    from sqlalchemy import update

    from repowise.core.persistence.models import GitMetadata
    from repowise.server.mcp_server import get_health

    await session.execute(
        update(GitMetadata)
        .where(GitMetadata.file_path == "src/db/models.py")
        .values(commit_count_total=2)
    )
    await session.commit()
    rows = {m["file_path"]: m for m in (await get_health(only=["worst_files"]))["worst_files"]}
    assert rows["src/db/models.py"]["history"] == "short"
    assert "history" not in rows["src/auth/service.py"]
    targeted = await get_health(targets=["src/db/models.py"], only=["metrics"])
    assert targeted["metrics"][0]["history"] == "short"


@pytest.mark.asyncio
async def test_get_health_dashboard_surfaces_leverage(setup_mcp, health_data):
    """Leverage view: which files move the NLOC-weighted headline, not just which score low."""
    from repowise.server.mcp_server import get_health

    result = await get_health(
        only=["kpis", "gap_analysis", "worst_files", "high_leverage_files"]
    )
    kpis = result["kpis"]
    # Weighted (4.5*200 + 8.5*50)/250 = 5.3 vs plain mean (4.5 + 8.5)/2 = 6.5:
    # the divergence is the "a big low file holds the headline down" signal.
    assert kpis["average_health"] == 5.3
    assert kpis["average_health_unweighted"] == 6.5
    assert kpis["average_health_weighting"] == "nloc"

    # Per-file leverage: (8 - score) * nloc, 0 once healthy.
    worst = next(m for m in result["worst_files"] if m["file_path"] == "src/auth/service.py")
    assert worst["weighted_deficit"] == 700  # (8.0 - 4.5) * 200
    healthy = next(m for m in result["worst_files"] if m["file_path"] == "src/db/models.py")
    assert healthy["weighted_deficit"] == 0  # score 8.5 >= Healthy floor

    # high_leverage_files excludes healthy files and leads with the biggest drag.
    hi = result["high_leverage_files"]
    assert [m["file_path"] for m in hi] == ["src/auth/service.py"]

    # gap_analysis: net points to move the *average* to 8.0 credits the healthy
    # file's surplus, so it's 8*250 - (4.5*200 + 8.5*50) = 2000 - 1325 = 675,
    # all sitting in one below-target file.
    gap = result["gap_analysis"]
    assert gap["target_score"] == 8.0
    assert gap["weighted_gap_points"] == 675
    assert gap["files_below_target"] == 1
    assert gap["files_to_reach_target"] == 1
    assert gap["files_for_half_gap"] == 1


def test_gap_analysis_needs_no_file_when_the_average_is_at_target():
    """Above target on average, one file below it: nothing to reach, so no file
    is needed, while the gross gap still names the below-target file."""
    from types import SimpleNamespace

    from repowise.server.mcp_server.tool_health.summary import _gap_analysis

    gap = _gap_analysis(
        [SimpleNamespace(score=7.0, nloc=10), SimpleNamespace(score=9.0, nloc=100)]
    )
    assert gap["target_met"] is True
    assert "files_to_reach_target" not in gap
    assert "weighted_gap_points" not in gap
    assert gap["files_below_target"] == 1
    assert gap["weighted_gross_gap_points"] == 10


@pytest.mark.asyncio
async def test_targeted_card_accounts_for_a_withheld_deduction(setup_mcp, health_data, session):
    """A hidden finding type never lists, but the score counted it, so the card
    reports its deduction and ``_meta.withheld`` names it."""
    from repowise.server.mcp_server import get_health

    session.add(
        HealthFinding(
            id="dry-models",
            repository_id=health_data,
            file_path="src/db/models.py",
            biomarker_type="dry_violation",
            severity="high",
            details_json="{}",
            health_impact=0.6,
            reason="36% duplicated with src/db/other.py",
            dimension="maintainability",
            status="open",
        )
    )
    await session.commit()

    result = await get_health(targets=["src/db/models.py"])
    card = result["metrics"][0]
    assert card["total_deduction"] == 0.6
    assert card["withheld_deduction"] == 0.6
    assert card["primary_biomarker"] is None
    assert all(f["biomarker_type"] != "dry_violation" for f in result["findings"])
    assert result["_meta"]["withheld"]["dry_violation"]["count"] == 1
    assert result["_meta"]["withheld"]["dry_violation"]["status"] == "hidden"

    # A file with no withheld deduction carries neither field.
    other = await get_health(targets=["src/auth/service.py"])
    assert "withheld_deduction" not in other["metrics"][0]
    assert "withheld" not in other["_meta"]


@pytest.mark.asyncio
async def test_get_health_refactoring_capped_and_leverage_ranked(setup_mcp, health_data):
    """refactoring_plans is bounded by limit and reports the honest total.

    Named explicitly: ``include=["refactoring"]`` leads with the composed
    opportunity queue, and the raw plan list is the opt-in projection.
    """
    from repowise.server.mcp_server import get_health

    result = await get_health(
        include=["refactoring"], only=["refactoring_plans"], limit=5
    )
    assert "refactoring_plans" in result
    assert len(result["refactoring_plans"]) <= 5
    # Honest truncation signal is always present when refactoring is requested.
    assert "refactoring_plans_total" in result


async def _seed_plans(session, rid, plans):
    """Store refactoring suggestions for the plan ranking tests."""
    from repowise.core.persistence import crud

    await crud.save_refactoring_suggestions(
        session,
        rid,
        [
            {
                "refactoring_type": p.get("refactoring_type", "extract_method"),
                "file_path": p["file_path"],
                "target_symbol": p.get("target_symbol", "authenticate"),
                "line_start": 10,
                "line_end": 80,
                "plan": p.get("plan", {"groups": []}),
                "evidence": {},
                "impact_delta": p["impact_delta"],
                "effort_bucket": "S",
                "blast_radius": {"dependents_count": 0},
                "confidence": "high",
                "source_biomarker": p["source_biomarker"],
            }
            for p in plans
        ],
    )
    # The plan list is a view of the opportunity queue the finalizer composes.
    await crud.finalize_refactoring_opportunities(session, rid)
    await session.commit()


@pytest.mark.asyncio
async def test_entity_recovery_retains_health_semantics_and_freshness(
    setup_mcp, health_data, session
):
    from repowise.server.mcp_server import get_health

    finding = (await get_health(only=["top_findings"], limit=1))["top_findings"][0]
    finding_detail = await get_health(finding_id=finding["id"])
    assert finding_detail["finding"] == finding
    assert "health_semantics" not in finding_detail["_meta"]
    asked = await get_health(finding_id=finding["id"], include=["semantics"])
    assert asked["_meta"]["health_semantics"]
    assert finding_detail["_meta"]["health_analysis"]["status"] == "provenance_unknown"

    await _seed_plans(
        session,
        health_data,
        [
            {
                "file_path": "src/auth/service.py",
                "impact_delta": 1.2,
                "source_biomarker": "complex_method",
            }
        ],
    )
    plan = (
        await get_health(
            targets=["src/auth/service.py"],
            include=["refactoring"],
            only=["refactoring_plans"],
            limit=1,
        )
    )["refactoring_plans"][0]
    plan_detail = await get_health(plan_id=plan["id"])
    assert plan_detail["plan"]["id"] == plan["id"]
    assert plan_detail["plan"]["file_path"] == plan["file_path"]
    assert plan_detail["_meta"]["health_analysis"]["status"] == "provenance_unknown"


@pytest.mark.asyncio
async def test_freshness_is_a_repository_fact_in_every_mode(setup_mcp, health_data, session):
    """Whether the analysis recorded its commit cannot depend on the mode asked.

    Each mode used to compute "latest analysed row" over whatever rows it was
    reporting on, so a call scoped to an older file reported that file's commit
    as the repository's, and a detail call could read ``available`` at the same
    instant the dashboard read ``degraded``. The block is repository-wide now.
    """
    from datetime import UTC, datetime

    from sqlalchemy import select

    from repowise.core.persistence.models import HealthFileMetric
    from repowise.server.mcp_server import get_health

    rows = list(
        (
            await session.execute(
                select(HealthFileMetric).where(HealthFileMetric.repository_id == health_data)
            )
        )
        .scalars()
        .all()
    )
    by_path = {row.file_path: row for row in rows}
    by_path["src/auth/service.py"].updated_at = datetime(2025, 1, 1, tzinfo=UTC)
    by_path["src/auth/service.py"].analyzed_commit = "a" * 40
    by_path["src/db/models.py"].updated_at = datetime(2026, 1, 1, tzinfo=UTC)
    by_path["src/db/models.py"].analyzed_commit = "b" * 40
    await session.flush()

    scoped = await get_health(targets=["src/auth/service.py"], only=["metrics"])
    dashboard = await get_health(only=["kpis"])
    for meta in (scoped["_meta"], dashboard["_meta"]):
        # The repository's newest analysed row, not the scoped file's.
        assert meta["health_analyzed_at"].startswith("2026-01-01")
        assert meta["health_analyzed_commit"] == "b" * 12
        assert meta["health_analyzed_commits_distinct"] == 2
    assert (
        scoped["_meta"]["health_analysis"]["status"]
        == dashboard["_meta"]["health_analysis"]["status"]
    )


@pytest.mark.asyncio
async def test_get_health_targeted(setup_mcp, health_data):
    from repowise.server.mcp_server import get_health

    result = await get_health(targets=["src/auth/service.py"])
    assert result["mode"] == "targets"
    assert len(result["metrics"]) == 1
    assert result["metrics"][0]["max_ccn"] == 15
    assert result["metrics"][0]["maintainability_score"] == 6.0
    assert result["metrics"][0]["performance_score"] == 9.0
    assert all(f["file_path"] == "src/auth/service.py" for f in result["findings"])


@pytest.mark.asyncio
async def test_get_health_names_unresolved_targets(setup_mcp, health_data):
    """A target that matched nothing is named with a reason, never dropped."""
    from repowise.server.mcp_server import get_health

    result = await get_health(targets=["src/auth/service.py", "does/not/exist.py", "module:nope"])
    assert [m["file_path"] for m in result["metrics"]] == ["src/auth/service.py"]
    by_target = {u["target"]: u["reason"] for u in result["unresolved"]}
    assert by_target == {
        "does/not/exist.py": "no_such_path",
        "module:nope": "no_such_module",
    }
    # A bad module name is correctable without a second dashboard round-trip.
    assert set(result["known_modules"]) == {"auth", "db"}


@pytest.mark.asyncio
async def test_get_health_unmatched_module_stays_scoped(setup_mcp, health_data):
    """A module target that resolves to nothing must not become a repo dashboard.

    Falling through to dashboard mode answered a module-scoped question with
    repo-wide numbers, which reads as scoped and is not.
    """
    from repowise.server.mcp_server import get_health

    result = await get_health(targets=["module:nope"])
    assert result["mode"] == "targets"
    assert result["metrics"] == []
    assert "findings" not in result
    assert result["unresolved"] == [{"target": "module:nope", "reason": "no_such_module"}]
    # None of the repo-wide blocks leak into a scoped answer.
    assert not {"kpis", "worst_files", "gap_analysis", "distribution"} & set(result)


@pytest.mark.asyncio
async def test_unmatched_module_does_not_serve_repo_wide_refactoring(
    session, setup_mcp, health_data
):
    """The opportunity queue has to respect a scope that resolved to nothing.

    ``file_paths`` reaches the queue as a tuple, and an empty tuple is falsy, so
    it was read as "no scope" and answered with the repository's worst files.
    The neighbouring queues do not have that hole: plans and coverage are gated
    on ``nothing_resolved``, the dashboard's fix_first on ``not scoped``, and the
    performance queue passes its tuple through to an ``IN ()`` that matches
    nothing.

    The rollup beside the queue cannot be filtered the same way — it is read by
    repository id — so it is withheld instead, along with the facets it carries.
    Both halves are asserted here: a call that resolved nothing must not be
    answered with the repository, by either route.
    """
    from repowise.core.analysis.health.refactoring.identity import (
        REFACTORING_MODEL_VERSION,
    )
    from repowise.core.persistence.models import RefactoringOpportunity
    from repowise.server.mcp_server import get_health

    session.add(
        RefactoringOpportunity(
            repository_id=setup_mcp,
            opportunity_id="refop-elsewhere",
            refactoring_model_version=REFACTORING_MODEL_VERSION,
            status="open",
            file_path="src/db/models.py",
            lead_refactoring_type="extract_method",
            details_json=json.dumps({}),
        )
    )
    await session.flush()

    leaked = await get_health(targets=["module:nope"], include=["refactoring"])

    assert leaked["unresolved"] == [{"target": "module:nope", "reason": "no_such_module"}]
    # Indexed, not ``.get``: a renamed key must fail here rather than pass by
    # defaulting to the value the assertion wants.
    assert leaked["refactoring_opportunities"] == []
    assert leaked["refactoring_opportunities_total"] == 0
    # The rollup carries the repository's worst file as its ``lead``, which is
    # the same answer the queue was giving, by another route.
    assert "refactoring_summary" not in leaked

    # The same seed is reachable when the scope does resolve to that file, so
    # the assertion above is about the scope and not about an empty table.
    scoped = await get_health(targets=["src/db/models.py"], include=["refactoring"])
    assert [o["file_path"] for o in scoped["refactoring_opportunities"]] == [
        "src/db/models.py"
    ]


@pytest.mark.asyncio
async def test_get_health_module_target_resolves_to_its_files(setup_mcp, health_data):
    from repowise.server.mcp_server import get_health

    result = await get_health(targets=["module:auth"])
    assert [m["file_path"] for m in result["metrics"]] == ["src/auth/service.py"]
    assert "unresolved" not in result


@pytest.mark.asyncio
async def test_get_health_nested_module_target_matches_only_files_under_it(setup_mcp, health_data):
    """A directory that is not a top-level module still names its own files.

    ``module:`` was compared by equality with ``metric.module``, which holds a
    single top-level segment, so no nested directory could ever resolve.
    """
    from repowise.server.mcp_server import get_health

    result = await get_health(targets=["module:src/auth"])
    assert [m["file_path"] for m in result["metrics"]] == ["src/auth/service.py"]
    assert "unresolved" not in result


@pytest.mark.asyncio
async def test_get_health_nested_module_target_ignores_wrapping_separators(
    setup_mcp, health_data
):
    """``./`` in front and a trailing slash are the same directory."""
    from repowise.server.mcp_server import get_health

    result = await get_health(targets=["module:./src/auth/"])
    assert [m["file_path"] for m in result["metrics"]] == ["src/auth/service.py"]
    assert "unresolved" not in result


@pytest.mark.asyncio
async def test_get_health_nested_module_target_needs_a_directory_boundary(setup_mcp, health_data):
    """``src/a`` is a shared name prefix, not the ``src/auth`` directory."""
    from repowise.server.mcp_server import get_health

    result = await get_health(targets=["module:src/a"])
    assert result["metrics"] == []
    assert result["unresolved"] == [{"target": "module:src/a", "reason": "no_such_module"}]
    # The hint keeps listing top-level modules, so a typo stays correctable.
    assert set(result["known_modules"]) == {"auth", "db"}


@pytest.mark.asyncio
async def test_get_health_module_target_rolls_up_its_files(setup_mcp, health_data):
    """A bare ``module:`` call leads with the rollup, so a top-level name keeps its row."""
    from repowise.server.mcp_server import get_health

    result = await get_health(targets=["module:auth"])

    assert [row["module"] for row in result["modules"]] == ["auth"]
    assert result["modules"][0]["file_count"] == 1
    assert result["modules"][0]["worst_performer_path"] == "src/auth/service.py"


@pytest.mark.asyncio
async def test_get_health_nested_module_target_rolls_up_under_its_own_name(setup_mcp, health_data):
    """The rollup uses the same predicate as the expansion, and the caller's name.

    A nested ``module:`` name matched files but no ``module`` value, so the row
    used to disappear: metrics were served beside an empty ``modules`` list.
    """
    from repowise.server.mcp_server import get_health

    result = await get_health(targets=["module:src/auth"])

    assert [row["module"] for row in result["modules"]] == ["src/auth"]
    assert result["modules"][0]["file_count"] == 1
    assert result["modules"][0]["worst_performer_path"] == "src/auth/service.py"


@pytest.mark.asyncio
async def test_get_health_findings_capped_with_honest_total(setup_mcp, health_data):
    """limit governs findings too, and the total says what was cut."""
    from repowise.server.mcp_server import get_health

    result = await get_health(targets=["src/auth/service.py"], limit=2)
    assert len(result["findings"]) == 2
    assert result["findings_total"] == 3

    dash = await get_health(only=["top_findings"], limit=2)
    assert len(dash["top_findings"]) == 2
    assert dash["top_findings_total"] == 3


@pytest.mark.asyncio
async def test_get_health_modules_capped_with_honest_total(setup_mcp, health_data):
    from repowise.server.mcp_server import get_health

    result = await get_health(only=["modules"], limit=1)
    assert len(result["modules"]) == 1
    assert result["modules_total"] == 2


@pytest.mark.asyncio
async def test_get_health_suggestion_text_emitted_once_as_legend(setup_mcp, health_data):
    """Suggestion prose is keyed by biomarker type, so it ships once, not per row."""
    from repowise.server.mcp_server import get_health

    result = await get_health(
        include=["refactoring"], only=["top_findings", "suggestion_legend"]
    )
    rows = result["top_findings"]
    assert rows, "fixture should produce findings"
    assert not any("suggestion" in r for r in rows)
    legend = result["suggestion_legend"]
    # Exactly the types present — every row can be joined, nothing spare.
    assert set(legend) == {r["biomarker_type"] for r in rows}
    assert all(isinstance(v, str) and v for v in legend.values())


@pytest.fixture
def fix_first_due(monkeypatch):
    """Every Fix-first item of ``health_data`` read as due (``next``).

    The fixture's one function sits under the break-up bars, so core tiers its
    item ``later``: the backlog, which the dashboard never lists as the queue.
    Tests of the queue block's paging and lead read the same items as due.
    """
    from dataclasses import replace

    from repowise.server.mcp_server.tool_health import loading

    real = loading.load_fix_first

    async def due(session, repository_id, **kwargs):
        queue = await real(session, repository_id, **kwargs)
        return replace(queue, items=tuple(replace(i, tier="next") for i in queue.items))

    monkeypatch.setattr(loading, "load_fix_first", due)


@pytest.mark.asyncio
async def test_get_health_dashboard_leads_with_fix_first(setup_mcp, health_data, fix_first_due):
    """The dashboard recommends, not just ranks: one queue, one lead."""
    from repowise.server.mcp_server import get_health

    block = (await get_health())["fix_first"]
    lead = block["lead"]
    # Only the lead carries its next call and its inline plan (it is due);
    # every item's is one fix_id away.
    inline = {"next_call", "first_step", "verify"}
    assert {k: v for k, v in lead.items() if k not in inline} == block["items"][0]
    # The file's strongest code-shape finding, said in plain words.
    assert lead["kind"] == "finding"
    assert lead["target"]["file_path"] == "src/auth/service.py"
    assert lead["title"] == "Reduce the branching in authenticate"
    assert set(lead) - {"first_step", "verify"} == {
        "id", "tier", "kind", "title", "target", "why", "gain", "effort", "confidence",
        "next_call",
    }
    assert block["detail_call"] == f"get_health(fix_id={lead['id']!r})"

    full = await get_health(fix_id=lead["id"])
    assert full["mode"] == "fix_item" and full["found"] is True
    assert full["item"]["id"] == lead["id"] and full["item"]["action"]["summary"]
    # No stored plan covers authenticate, so it names the function and shows no step.
    assert not full["item"]["action"]["steps"]
    missing = await get_health(fix_id="fix1_00000000000000000000")
    assert missing["found"] is False and missing["item"] is None
    assert "fix1_" in missing["next_action"] and "act_" in missing["next_action"]



@pytest.mark.asyncio
async def test_a_later_item_waits_in_the_backlog_not_the_queue(setup_mcp, health_data):
    """``later`` items are the backlog: never listed as the queue, never its lead,
    and one named call away. A repository with nothing due answers an empty queue."""
    from repowise.server.mcp_server import get_health

    block = (await get_health())["fix_first"]
    assert block["items"] == [] and block["lead"] is None
    assert block["items_total"] == block["counts"]["due"] == 0
    assert block["counts"]["eligible"] >= 1
    assert block["backlog_call"] == "get_health(only=['fix_first'], include=['backlog'])"
    assert "detail_call" not in block

    backlog = (await get_health(only=["fix_first"], include=["backlog"]))["fix_first"]
    assert backlog["list"] == "backlog" and "backlog_call" not in backlog
    assert backlog["items"] and all(i["tier"] == "later" for i in backlog["items"])
    assert backlog["items_total"] == backlog["counts"]["eligible"] - backlog["counts"]["due"]
    # The lead stays the queue's: a backlog item never leads.
    assert backlog["lead"] is None
    # A later item carries no inline first step: it is not due.
    assert all("first_step" not in i for i in backlog["items"])



@pytest.mark.asyncio
async def test_the_backlog_is_named_only_where_the_queue_leaves_room(
    setup_mcp, health_data, monkeypatch
):
    """A page the due items fill names no backlog, so the default dashboard is
    never larger than it was; the page the queue ends on names it."""
    from dataclasses import replace

    from repowise.server.mcp_server import get_health
    from repowise.server.mcp_server.tool_health import loading

    real = loading.load_fix_first

    async def mixed(session, repository_id, **kwargs):
        queue = await real(session, repository_id, **kwargs)
        items = tuple(
            replace(queue.items[0], id=f"fix1_{i:020d}", rank=i, tier="next" if i < 10 else "later")
            for i in range(30)
        )
        return replace(queue, items=items, totals=replace(queue.totals, eligible=30, shown=30))

    monkeypatch.setattr(loading, "load_fix_first", mixed)
    dashboard = (await get_health())["fix_first"]
    assert len(dashboard["items"]) == 5 and "backlog_call" not in dashboard
    assert all(i["tier"] == "next" for i in dashboard["items"])
    page = (await get_health(only=["fix_first"], limit=25))["fix_first"]
    assert len(page["items"]) == 10 and page["items_total"] == 10
    assert "include=['backlog']" in page["backlog_call"]
    backlog = (await get_health(only=["fix_first"], include=["backlog"], limit=25))["fix_first"]
    assert len(backlog["items"]) == 20 and {i["tier"] for i in backlog["items"]} == {"later"}


@pytest.mark.asyncio
async def test_fix_id_is_one_selector_among_the_others(setup_mcp, health_data):
    from repowise.server.mcp_server import get_health

    result = await get_health(fix_id="fix1_x", finding_id="finding_x")
    assert result["mode"] == "conflict"
    assert result["selectors"] == ["finding_id", "fix_id"]


@pytest.mark.asyncio
async def test_gap_share_bounded_when_gross_exceeds_net_gap(session, setup_mcp):
    """Regression guard for #1437: the share uses the gross deficit of all
    below-target files as its denominator, so it is bounded by 100% and sums to
    100% by construction — the net gap (which healthy files cushion) would let
    a single file read as closing more than the whole remaining gap."""
    from repowise.core.persistence.crud import save_health_metrics
    from repowise.server.mcp_server import get_health

    rid = setup_mcp
    await save_health_metrics(
        session,
        rid,
        [
            # One big low file: gross deficit (8.0 - 3.0) * 400 = 2000.
            {
                "file_path": "src/legacy/blob.py",
                "score": 3.0,
                "max_ccn": 20,
                "max_nesting": 6,
                "nloc": 400,
                "has_test_file": False,
                "module": "legacy",
                "defect_score": 3.0,
                "maintainability_score": 4.0,
                "performance_score": 8.0,
            },
            # Many small healthy files: surplus 8.5-8.0 = 0.5 * 100 each.
            *[
                {
                    "file_path": f"src/ok/module{i}.py",
                    "score": 8.5,
                    "max_ccn": 3,
                    "max_nesting": 1,
                    "nloc": 100,
                    "has_test_file": True,
                    "module": "ok",
                    "defect_score": 8.5,
                    "maintainability_score": 9.0,
                    "performance_score": 10.0,
                }
                for i in range(4)
            ],
        ],
    )

    result = await get_health()
    row = result["high_leverage_files"][0]
    # Net gap = 8.0*800 - (3.0*400 + 8.5*400) = 6400 - 4600 = 1800, and the
    # single below-target file owns the whole gross deficit: 2000/2000 = 100%.
    assert row["share_of_repo_gap_pct"] == pytest.approx(100.0)
    # The gross gap is the reported denominator.
    assert result["gap_analysis"]["weighted_gross_gap_points"] == 2000
    assert result["gap_analysis"]["weighted_gap_points"] == 1800


@pytest.mark.asyncio
async def test_high_leverage_rows_sum_to_100_with_negative_net_gap(session, setup_mcp):
    """The microdot scenario from #1437: several files below target against a
    negative net gap. The gross gap is the denominator, so rows are distinct,
    each bounded by 100%, and they sum to 100% by construction — whereas the
    net gap (0, since the average is above 8.0) would report nothing at all."""
    from repowise.core.persistence.crud import save_health_metrics
    from repowise.server.mcp_server import get_health

    rid = setup_mcp
    await save_health_metrics(
        session,
        rid,
        [
            # Three below-target files of different sizes.
            {
                "file_path": "src/a/big.py",
                "score": 6.0,
                "max_ccn": 10,
                "max_nesting": 4,
                "nloc": 400,
                "has_test_file": False,
                "module": "a",
                "defect_score": 6.0,
                "maintainability_score": 7.0,
                "performance_score": 9.0,
            },
            {
                "file_path": "src/b/mid.py",
                "score": 7.0,
                "max_ccn": 6,
                "max_nesting": 3,
                "nloc": 200,
                "has_test_file": False,
                "module": "b",
                "defect_score": 7.0,
                "maintainability_score": 8.0,
                "performance_score": 9.5,
            },
            {
                "file_path": "src/c/small.py",
                "score": 7.5,
                "max_ccn": 4,
                "max_nesting": 2,
                "nloc": 100,
                "has_test_file": True,
                "module": "c",
                "defect_score": 7.5,
                "maintainability_score": 8.5,
                "performance_score": 10.0,
            },
            # One healthy file, large enough that the weighted average is
            # already above 8.0 (negative net gap — the microdot shape).
            {
                "file_path": "src/d/ok.py",
                "score": 9.0,
                "max_ccn": 2,
                "max_nesting": 1,
                "nloc": 1200,
                "has_test_file": True,
                "module": "d",
                "defect_score": 9.0,
                "maintainability_score": 9.5,
                "performance_score": 10.0,
            },
        ],
    )

    result = await get_health()
    gap = result["gap_analysis"]
    rows = result["high_leverage_files"]
    assert len(rows) == 3

    # Gross deficits: (8-6)*400=800, (8-7)*200=200, (8-7.5)*100=50 → 1050.
    assert gap["weighted_gross_gap_points"] == 1050
    # Net gap is negative: 8*1900 - (6*400+7*200+7.5*100+9*1200) = 15200 - 15350.
    assert gap["target_met"] is True
    # Rows are distinct (ranking survives) and bounded, summing to 100%.
    shares = {r["file_path"]: r["share_of_repo_gap_pct"] for r in rows}
    assert shares == pytest.approx(
        {
            "src/a/big.py": round(100.0 * 800 / 1050, 1),
            "src/b/mid.py": round(100.0 * 200 / 1050, 1),
            "src/c/small.py": round(100.0 * 50 / 1050, 1),
        }
    )
    assert len({v for v in shares.values()}) == 3  # distinct, not collapsed
    assert sum(shares.values()) == pytest.approx(100.0, abs=0.1)


@pytest.mark.asyncio
async def test_get_health_only_projects_the_response(setup_mcp, health_data):
    """``only`` subtracts blocks; ``include`` could only ever add them."""
    from repowise.server.mcp_server import get_health

    full = await get_health()
    assert len(full) > 4

    slim = await get_health(only=["fix_first"])
    # mode and _meta always survive — a response you cannot orient in is not
    # a saving.
    assert set(slim) == {"fix_first", "mode", "_meta"}
    assert slim["fix_first"] == full["fix_first"]


@pytest.mark.asyncio
async def test_get_health_only_names_unknown_keys(setup_mcp, health_data):
    """A misspelled projection is named, not silently answered with nothing."""
    from repowise.server.mcp_server import get_health

    result = await get_health(only=["fix_first", "kpiz"])
    assert result["unknown_only_keys"] == ["kpiz"]
    assert result["unknown_only_keys_total"] == 1
    assert result["unknown_only_keys_emitted"] == 1
    assert "fix_first" in result


@pytest.mark.asyncio
async def test_get_health_include_names_unknown_keys(setup_mcp, health_data):
    from repowise.server.mcp_server import get_health

    result = await get_health(include=["trend", "typo"])
    assert result["unknown_include_keys"] == ["typo"]
    assert result["unknown_include_keys_total"] == 1
    assert result["unknown_include_keys_emitted"] == 1


@pytest.mark.asyncio
async def test_get_health_meta_stamps_when_health_last_ran(setup_mcp, health_data):
    """Health is a separate pass from indexing and can lag it."""
    from repowise.server.mcp_server import get_health

    meta = (await get_health())["_meta"]
    assert isinstance(meta["health_analyzed_at"], str)


@pytest.mark.asyncio
async def test_get_health_accepts_windows_separators(setup_mcp, health_data):
    """A backslash path is the same file, not a no_such_path."""
    from repowise.server.mcp_server import get_health

    result = await get_health(targets=["src\\auth\\service.py"])
    assert [m["file_path"] for m in result["metrics"]] == ["src/auth/service.py"]
    assert "unresolved" not in result


@pytest.mark.asyncio
async def test_get_health_metric_carries_dominant_cause_and_magnitude(setup_mcp, health_data):
    """Metric rows lead with the worst finding + the pre-floor deduction sum."""
    from repowise.server.mcp_server import get_health

    result = await get_health(targets=["src/auth/service.py"])
    metric = result["metrics"][0]
    # Worst of {complex_method 1.2, nested 0.7, low_cohesion 1.0, io_in_loop 1.0}.
    assert metric["primary_biomarker"] == "complex_method"
    assert metric["primary_reason"] == "authenticate has cyclomatic complexity 15"
    # Σ health_impact = 1.2 + 0.7 + 1.0 + 1.0 — the depth behind a floored score.
    assert metric["total_deduction"] == pytest.approx(3.9)
    # Same lead reaches dashboard worst_files.
    dash = await get_health(only=["worst_files"])
    worst = next(m for m in dash["worst_files"] if m["file_path"] == "src/auth/service.py")
    assert worst["primary_biomarker"] == "complex_method"
    assert worst["total_deduction"] == pytest.approx(3.9)


@pytest.mark.asyncio
async def test_get_health_biomarkers_block_is_capped(setup_mcp, health_data):
    """``include=["biomarkers"]`` respects ``limit`` and reports the true total.

    Regression: this was the one ranked list in the tool with no cap, so a
    dashboard-mode call returned every open finding in the repo — 10.3k rows /
    4.7MB on repowise itself, which overflows an agent's context and yields
    nothing usable. Every other list caps and carries a ``*_total`` sibling.
    """
    from repowise.server.mcp_server import get_health

    result = await get_health(include=["biomarkers"], limit=2)
    assert len(result["findings"]) == 2
    # The cap is visible rather than inferred from the length.
    assert result["findings_total"] == 3
    # Impact-ordered, so the cap keeps the findings worth reading.
    impacts = [f["health_impact"] for f in result["findings"]]
    assert impacts == sorted(impacts, reverse=True)


@pytest.mark.asyncio
async def test_get_health_totals_survive_the_cap(setup_mcp, health_data):
    """Totals count the whole open set even when only ``limit`` rows ship.

    Dashboard mode no longer hydrates every finding to emit a handful, so the
    totals come from a separate narrow read; this pins them to the full set
    rather than the truncated head.
    """
    from repowise.server.mcp_server import get_health

    capped = await get_health(only=["top_findings"], limit=1)
    assert len(capped["top_findings"]) == 1
    assert capped["top_findings_total"] == 3

    scoped = await get_health(targets=["src/auth/service.py"], limit=1)
    assert len(scoped["findings"]) == 1
    assert scoped["findings_total"] == 3


@pytest.mark.asyncio
async def test_get_health_only_projection_preserves_block_content(setup_mcp, health_data):
    """``only`` gates the work behind a block without changing what it holds.

    The projection now skips expensive optional work rather than computing and
    discarding it, so the surviving block must still be byte-identical to the
    one the full response carries.
    """
    from repowise.server.mcp_server import get_health

    full = await get_health()
    projected = await get_health(only=["kpis"])
    assert set(projected) == {"mode", "kpis", "_meta"}
    assert projected["kpis"] == full["kpis"]


@pytest.mark.asyncio
async def test_get_health_dimension_filter_is_not_defeated_by_the_cap(setup_mcp, health_data):
    """A dimension filter selects the rows, rather than trimming a capped head.

    Regression: the filter used to run over the finished response, so it
    narrowed a list already capped by ``health_impact``. Performance findings
    carry low impact by construction, so the head was defect-heavy and
    ``include=["biomarkers", "performance"]`` filtered down to nothing — while
    ``findings_total`` still reported the whole repo, which reads as "no
    performance risk here" rather than "none shown".
    """
    from repowise.server.mcp_server import get_health

    # limit=1 forces the cap to bite before the filter would have run.
    result = await get_health(include=["biomarkers", "performance"], limit=1)
    assert [f["dimension"] for f in result["findings"]] == ["performance"]
    # The total describes the filtered set, so an empty list is unambiguous.
    assert result["findings_total"] == 1

    maint = await get_health(include=["biomarkers", "maintainability"], limit=1)
    assert [f["dimension"] for f in maint["findings"]] == ["maintainability"]

    scoped = await get_health(
        targets=["src/auth/service.py"], include=["biomarkers", "performance"]
    )
    assert [f["dimension"] for f in scoped["findings"]] == ["performance"]


@pytest.mark.asyncio
async def test_get_health_dimension_filter_leaves_kpis_and_ranking_alone(setup_mcp, health_data):
    """Asking to *see* one dimension must not restate the repo's health.

    The leads and the performance KPI come from the unfiltered open set; only
    the emitted findings narrow.
    """
    from repowise.server.mcp_server import get_health

    full = await get_health(only=["kpis", "worst_files"])
    filtered = await get_health(
        include=["biomarkers", "maintainability"], only=["kpis", "worst_files"]
    )
    assert filtered["kpis"]["performance_causes"] == full["kpis"]["performance_causes"]
    assert filtered["worst_files"] == full["worst_files"]


@pytest.mark.asyncio
async def test_get_health_kpis_print_the_one_performance_headline(setup_mcp, health_data):
    """The kpis carry the core headline every surface prints, never a raw finding count."""
    from sqlalchemy import select

    from repowise.core.persistence.crud import performance_headline
    from repowise.core.persistence.models import Repository
    from repowise.server.mcp_server import _session_factory, get_health

    result = await get_health(only=["kpis"])
    kpis = result["kpis"]
    assert "performance_findings" not in kpis
    async with _session_factory() as session:
        repo = (await session.execute(select(Repository))).scalars().first()
        causes = await performance_headline(session, repo.id, covered_nloc=1)
    assert set(kpis["performance_causes"]) == {"now", "production", "all", "per_10k_loc"}
    assert (
        kpis["performance_causes"]["now"],
        kpis["performance_causes"]["production"],
        kpis["performance_causes"]["all"],
    ) == (causes.now, causes.production, causes.all)


@pytest.fixture
async def floored_health_data(session, populated_db: str) -> str:
    """Four files clamped at the 1.0 score floor, worst one last by path.

    Mirrors the shape of a real repo, where 30 files sit at exactly 1.0 and the
    deepest of them sorts last alphabetically.
    """
    from repowise.core.persistence.crud import save_health_findings, save_health_metrics

    rid = populated_db
    paths = ["src/a.py", "src/b.py", "src/c.py", "src/z.py"]
    await save_health_metrics(
        session,
        rid,
        [
            {
                "file_path": p,
                "score": 1.0,
                "max_ccn": 20,
                "max_nesting": 5,
                "nloc": 100,
                "has_test_file": False,
                "module": "src",
            }
            for p in paths
        ],
    )
    # z.py is the deepest by a wide margin and would be invisible under a
    # score-only sort at any limit below 4.
    impacts = {"src/a.py": 2.0, "src/b.py": 3.0, "src/c.py": 4.0, "src/z.py": 9.0}
    await save_health_findings(
        session,
        rid,
        [
            {
                "file_path": p,
                "biomarker_type": "complex_method",
                "severity": "high",
                "function_name": "run",
                "line_start": 1,
                "line_end": 20,
                "details": {},
                "health_impact": impact,
                "reason": f"{p} is complex",
            }
            for p, impact in impacts.items()
        ],
    )
    return rid


@pytest.mark.asyncio
async def test_worst_files_ranks_floored_ties_by_deduction(setup_mcp, floored_health_data):
    """The headline "worst files" list contains the actual worst file.

    Regression: the list sorted on ``score`` alone. The score clamps at 1.0, so
    ties broke by DB order — path order in practice — and on this repo the file
    carrying the largest deduction landed at position 27 of a list capped at 20.
    """
    from repowise.server.mcp_server import get_health

    result = await get_health(only=["worst_files"])
    assert [m["file_path"] for m in result["worst_files"]] == [
        "src/z.py",
        "src/c.py",
        "src/b.py",
        "src/a.py",
    ]

    # The cap is where the old order actually hurt: under a score-only sort the
    # worst file falls off the page entirely.
    capped = await get_health(only=["worst_files"], limit=1)
    assert [m["file_path"] for m in capped["worst_files"]] == ["src/z.py"]


@pytest.mark.asyncio
async def test_worst_files_order_survives_every_dimension_filter(setup_mcp, floored_health_data):
    """Ranking reads the unfiltered open set, whatever the caller asked to see.

    The combination is the point: a cap and a filter interacting is where this
    tool has broken twice. Narrowing the *findings* to one dimension must not
    silently re-rank which files the repo's worst are.
    """
    from repowise.server.mcp_server import get_health

    baseline = [
        m["file_path"]
        for m in (await get_health(only=["worst_files"], limit=2))["worst_files"]
    ]
    assert baseline == ["src/z.py", "src/c.py"]

    for include in (["defect"], ["maintainability"], ["performance"], ["biomarkers", "defect"]):
        result = await get_health(include=include, only=["worst_files"], limit=2)
        assert [m["file_path"] for m in result["worst_files"]] == baseline, include


@pytest.mark.asyncio
async def test_one_response_agrees_with_itself_about_the_worst_file(setup_mcp, floored_health_data):
    """``kpis`` and ``worst_files`` must name the same file.

    Regression: ``_compute_kpis`` reduces with ``min()``, which returns the
    *first* minimum, so it answered from whatever order it was handed. Ranking
    ``worst_files`` without also ranking the list behind the KPIs produced a
    payload whose headline named one file as the worst performer while the
    list printed directly beneath it led with another.
    """
    from repowise.server.mcp_server import get_health

    result = await get_health(only=["kpis", "worst_files", "modules"])
    assert result["kpis"]["worst_performer_path"] == result["worst_files"][0]["file_path"]
    assert result["kpis"]["worst_performer_path"] == "src/z.py"

    # Same reduction, same tie, one level down: the module rollup's worst
    # performer is picked with ``min()`` over the same rows.
    assert [m["worst_performer_path"] for m in result["modules"]] == ["src/z.py"]


# ---------------------------------------------------------------------------
# Projection integrity: ``only`` x ``include`` x mode.
#
# Three separate dogfooding passes have now found bugs in the *interaction* of
# these parameters and nowhere else, so these enumerate combinations rather
# than inspect one response.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "include"),
    [
        ("worst_files", None),
        ("high_leverage_files", None),
        ("top_findings", None),
        ("test_findings", None),
        ("modules", None),
        ("findings", ["biomarkers"]),
        ("refactoring_plans", ["refactoring"]),
    ],
)
async def test_only_retains_the_total_for_every_capped_list(setup_mcp, health_data, key, include):
    """``only=[list]`` keeps that list's ``*_total`` sibling.

    Regression: the projection kept exactly the named keys, so the tool's own
    "each carries a ``*_total`` sibling so truncation is never silent" promise
    broke precisely when a caller economized. ``only=["modules"]`` at
    ``limit=50`` returned 50 of 116 modules with nothing saying so.

    Asking the caller to name the total themselves is not a fix: a caller who
    knew to ask for it would not need the guarantee.
    """
    from repowise.server.mcp_server import get_health

    result = await get_health(include=include, only=[key], limit=1)
    assert key in result, result.get("unknown_only_keys")
    assert f"{key}_total" in result, f"{key} lost its total under a projection"
    # And it is the real count, not the length of the capped list.
    full = await get_health(include=include, only=[key], limit=1)
    assert result[f"{key}_total"] == full[f"{key}_total"]


@pytest.mark.asyncio
async def test_worst_files_and_high_leverage_files_report_totals(setup_mcp, health_data):
    """Both ranked file lists carry a total, like every other capped list.

    ``worst_files_total`` did not exist in any projection — asking for it came
    back in ``unknown_only_keys``, which reads as "you misspelled it" for a key
    that was simply never emitted.
    """
    from repowise.server.mcp_server import get_health

    result = await get_health(only=["worst_files", "high_leverage_files"], limit=1)
    assert len(result["worst_files"]) == 1
    assert result["worst_files_total"] == 2
    assert len(result["high_leverage_files"]) == 1
    # Leverage only ranks the below-Healthy files, so this is not file_count.
    assert result["high_leverage_files_total"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("alias", "resolved", "include"),
    [
        ("biomarkers", "findings", ["biomarkers"]),
        ("accuracy", "defect_accuracy", ["accuracy"]),
        ("refactoring", "refactoring_plans", ["refactoring"]),
    ],
)
async def test_include_names_work_as_only_aliases(setup_mcp, health_data, alias, resolved, include):
    """``include`` and ``only`` were two vocabularies for the same blocks.

    A caller switches a block on with ``include=["biomarkers"]`` and it lands
    under the key ``findings``, so the obvious ``only=["biomarkers"]`` projected
    away the very block just asked for — reported only via
    ``unknown_only_keys``, which is what kept it survivable rather than silent.
    """
    from repowise.server.mcp_server import get_health

    result = await get_health(include=include, only=[alias])
    assert resolved in result
    # An alias that resolves is not "unknown".
    assert "unknown_only_keys" not in result
    allowed = {
        resolved,
        f"{resolved}_total",
        f"{resolved}_emitted",
        f"{resolved}_reduced_reason",
    }
    if resolved == "refactoring_plans":
        allowed |= {
            "refactoring_plans_status",
            "refactoring_plans_scope",
            "refactoring_plans_hidden",
            "refactoring_plans_counts",
            "refactoring_plans_opportunities_total",
        }
    assert set(result) - {"mode", "targets", "_meta"} <= allowed


@pytest.mark.asyncio
async def test_only_signals_is_reported_rather_than_answered_empty(setup_mcp, health_data):
    """``signals`` has no top-level key, and saying so is the whole fix.

    It merges into ``metrics[].signals``, so ``only=["signals"]`` can only ever
    return an empty response. Deliberately *not* aliased — there is no key to
    alias it to — so it must keep landing in ``unknown_only_keys``.
    """
    from repowise.server.mcp_server import get_health

    result = await get_health(include=["signals"], only=["signals"])
    assert result["unknown_only_keys"] == ["signals"]


@pytest.mark.asyncio
async def test_suggestion_legend_survives_a_projection(setup_mcp, health_data_with_tests):
    """A projection subtracts keys; it must not change what a kept key holds.

    Regression: the legend was built from ``result["findings"]`` /
    ``["top_findings"]``, which the projection's work-gating can skip building.
    So ``only=["refactoring_plans", "suggestion_legend"]`` returned
    ``suggestion_legend: {}``, and adding ``top_findings`` back to ``only``
    refilled it — a performance optimization that had silently become a
    content change.

    Deliberately on the fixture that *has* test material. The legend derives
    from the production and test heads, so on a fixture with no test files
    every projection agrees for the wrong reason and this test cannot fail —
    which is exactly what happened when the ``is_test`` read was later gated
    for performance and silently dropped ``suggestion_legend`` from the gate.
    """
    from repowise.server.mcp_server import get_health

    full = await get_health(
        include=["refactoring"],
        only=["refactoring_plans", "suggestion_legend", "top_findings", "test_findings"],
    )
    assert full["suggestion_legend"], "fixture should produce legend entries"

    without_findings = await get_health(
        include=["refactoring"], only=["refactoring_plans", "suggestion_legend"]
    )
    with_findings = await get_health(
        include=["refactoring"], only=["refactoring_plans", "suggestion_legend", "top_findings"]
    )
    assert without_findings["suggestion_legend"] == full["suggestion_legend"]
    assert with_findings["suggestion_legend"] == full["suggestion_legend"]

    # And it explains every biomarker the response actually shows.
    shown = {f["biomarker_type"] for f in full["top_findings"] + full["test_findings"]}
    assert shown <= set(full["suggestion_legend"])


@pytest.mark.asyncio
async def test_limit_zero_means_no_rows_not_one_row(setup_mcp, health_data):
    """``0`` means none, matching the ``module_limit`` convention.

    It used to clamp up to 1, so the documented way to ask for "the totals,
    none of the rows" quietly returned a row, and a caller trimming a payload
    could not tell the clamp had happened.
    """
    from repowise.server.mcp_server import get_health

    result = await get_health(limit=0)
    assert result["high_leverage_files"] == []
    assert result["high_leverage_files_total"] == 1
    for key in ("worst_files", "top_findings", "test_findings", "modules"):
        projected = await get_health(only=[key], limit=0)
        assert projected[key] == [], key
        assert projected[f"{key}_emitted"] == 0
        assert projected[f"{key}_total"] >= 0


@pytest.mark.asyncio
async def test_the_fix_first_lead_is_identical_at_every_limit(setup_mcp, health_data, fix_first_due):
    """``limit`` caps how many items show, never which one leads."""
    from repowise.server.mcp_server import get_health

    baseline = (await get_health())["fix_first"]["lead"]
    assert baseline
    for limit in (1, 2, 50):
        assert (await get_health(limit=limit))["fix_first"]["lead"] == baseline
    assert (await get_health(only=["fix_first"], limit=1))["fix_first"]["lead"] == baseline
    # ``limit=0`` means no rows, as everywhere else; the totals still count.
    empty = (await get_health(limit=0))["fix_first"]
    assert empty["items"] == [] and empty["totals"]["eligible"] >= 1


# ---------------------------------------------------------------------------
# Test material in the defect dashboard
# ---------------------------------------------------------------------------


@pytest.fixture
async def health_data_with_tests(session, health_data: str) -> str:
    """Add a test file that would dominate the headline finding list.

    ``tests/test_service.py`` is already seeded in ``graph_nodes`` with
    ``is_test=True``; this gives it health rows. Its findings carry the two
    highest impacts in the fixture, so an unsplit list leads with the test
    suite — which is the shape measured on the real index, where 2 of the top
    5 open findings repo-wide sat on test files. Both are code-shape markers:
    a history marker is held from finding lists on any file.

    Rows are added through the ORM rather than ``save_health_metrics`` /
    ``save_health_findings``: both are delete-then-insert over the whole repo,
    so calling them here would wipe the base fixture instead of extending it.
    """
    import json
    import uuid

    from repowise.core.persistence.models import HealthFileMetric, HealthFinding

    rid = health_data
    session.add(
        HealthFileMetric(
            id=str(uuid.uuid4()),
            repository_id=rid,
            file_path="tests/test_service.py",
            score=3.0,
            max_ccn=12,
            max_nesting=4,
            nloc=120,
            has_test_file=False,
            module="tests",
        )
    )
    for biomarker, fn, impact, reason in (
        ("god_class", None, 3.02, "tests/test_service.py holds one class doing everything"),
        ("complex_method", "test_everything", 2.5, "test_everything has complexity 12"),
    ):
        session.add(
            HealthFinding(
                id=str(uuid.uuid4()),
                repository_id=rid,
                file_path="tests/test_service.py",
                biomarker_type=biomarker,
                severity="critical" if fn is None else "high",
                function_name=fn,
                line_start=None if fn is None else 1,
                line_end=None if fn is None else 90,
                details_json=json.dumps({}),
                health_impact=impact,
                reason=reason,
                dimension="defect",
                status="open",
            )
        )
    await session.flush()
    return rid


@pytest.mark.asyncio
async def test_test_findings_get_their_own_bucket(setup_mcp, health_data_with_tests):
    """Test material stops competing for the repo's headline finding list.

    Measured on this repo before the split: 5 of the top 20 open findings by
    impact sat on test files, 2 of the top 5. Defect risk in a test asks a
    different question from defect risk in the code it covers, and a
    high-churn test file usually means active development rather than
    fragility — so it is bucketed, not dropped.
    """
    from repowise.server.mcp_server import get_health

    result = await get_health(only=["top_findings", "test_findings"])

    # Unsplit, the two highest-impact findings in the fixture are both tests.
    assert [f["file_path"] for f in result["test_findings"]] == [
        "tests/test_service.py",
        "tests/test_service.py",
    ]
    assert all(f["file_path"] != "tests/test_service.py" for f in result["top_findings"])
    assert result["top_findings"][0]["file_path"] == "src/auth/service.py"

    # Nothing that ranks is lost: the two buckets partition the impact-ranked
    # set, which is defect and maintainability work. The fixture's performance
    # finding is in neither, because it carries no impact to rank by.
    assert result["test_findings_total"] == 2
    assert result["top_findings_total"] == 3
    assert result["top_findings_total"] + result["test_findings_total"] == 5


@pytest.mark.asyncio
async def test_each_bucket_is_capped_against_its_own_population(setup_mcp, health_data_with_tests):
    """The split happens before the cap, not after.

    Capping first and partitioning after would hand the smaller bucket
    whatever happened to land in the shared head — so with two test findings
    above every production one, ``top_findings`` would come back empty at
    ``limit=2`` while ``top_findings_total`` claimed four.
    """
    from repowise.server.mcp_server import get_health

    result = await get_health(only=["top_findings", "test_findings"], limit=2)
    assert len(result["top_findings"]) == 2
    assert len(result["test_findings"]) == 2
    assert result["top_findings_total"] == 3


@pytest.mark.asyncio
async def test_metric_rows_say_whether_a_file_is_test_material(setup_mcp, health_data_with_tests):
    """``is_test`` is a fact on the row, distinct from ``has_test_file``.

    The two answer opposite questions — "is this file a test" vs "is this file
    tested" — and nothing in the payload used to say which one you were
    looking at.
    """
    from repowise.server.mcp_server import get_health

    result = await get_health(only=["worst_files", "test_worst_files", "high_leverage_files"])
    by_path = {m["file_path"]: m for m in result["worst_files"] + result["test_worst_files"]}
    assert by_path["tests/test_service.py"]["is_test"] is True
    assert by_path["src/auth/service.py"]["is_test"] is False
    # Every ranked file list carries it.
    assert all("is_test" in m for m in result["high_leverage_files"])


@pytest.mark.asyncio
async def test_targeted_mode_is_never_split(setup_mcp, health_data_with_tests):
    """Naming a test file must return its findings, not bucket them away.

    The split answers "where is the defect risk in this codebase". A caller
    who named the file already answered that question themselves.
    """
    from repowise.server.mcp_server import get_health

    result = await get_health(targets=["tests/test_service.py"])
    assert result["mode"] == "targets"
    assert "test_findings" not in result
    assert len(result["findings"]) == 2
    assert result["findings_total"] == 2
    assert result["metrics"][0]["is_test"] is True


@pytest.mark.asyncio
async def test_targeted_mode_asks_only_about_the_files_it_was_given(
    setup_mcp, health_data_with_tests, monkeypatch
):
    """The test-path read is scoped to the targets in targeted mode.

    It answers one question per mode. Targeted mode only ever asks
    ``path in test_paths`` for paths the caller named, so it reads exactly
    those — a keyed seek instead of a read over every file node the repo has.
    Measured on the repowise index, 32.9ms -> 0.6ms on a single-file target,
    which was a quarter of the whole call spent deciding whether one file is a
    test. Dashboard mode partitions a ranked finding list whose paths are not
    known until that list is built, so it must stay repo-wide.
    """
    import repowise.server.mcp_server.tool_health.loading as th
    from repowise.server.mcp_server import get_health

    asked: list[object] = []
    real = th.get_test_file_paths

    async def spy(session, repository_id, paths=None):
        asked.append(paths)
        return await real(session, repository_id, paths)

    monkeypatch.setattr(th, "get_test_file_paths", spy)

    targeted = await get_health(targets=["tests/test_service.py"])
    assert asked == [["tests/test_service.py"]]
    # Scoping it must not change the answer.
    assert targeted["metrics"][0]["is_test"] is True

    asked.clear()
    dashboard = await get_health(only=["test_findings"])
    assert asked == [None], "the dashboard split needs the repo-wide answer"
    assert dashboard["test_findings"], "scoping the dashboard would empty this"


@pytest.mark.asyncio
async def test_kpis_still_include_test_files(setup_mcp, health_data_with_tests):
    """Excluding test material from the KPIs is a scoring change, not a display one.

    The ranked worst-file list is a worklist, so it is production only and the
    test files rank in ``test_worst_files``.

    Measured across this workspace, dropping tests moves NLOC-weighted
    ``average_health`` 7.52 -> 6.87 on this repo, 7.07 -> 6.27 on the backend
    and 7.59 -> 7.46 on the frontend: test files score *better* than
    production code, so excluding them would drop every repo's headline
    overnight with no defect having been found.
    """
    from repowise.server.mcp_server import get_health

    result = await get_health(only=["kpis", "worst_files", "test_worst_files"])
    assert result["kpis"]["file_count"] == 3
    assert all(m["file_path"] != "tests/test_service.py" for m in result["worst_files"])
    assert [m["file_path"] for m in result["test_worst_files"]] == ["tests/test_service.py"]


@pytest.mark.asyncio
async def test_the_split_survives_a_dimension_filter(setup_mcp, health_data_with_tests):
    """A cap, a filter and a partition over one list — the shape that keeps breaking.

    Both totals must describe the *filtered* set, and still sum to it.
    """
    from repowise.server.mcp_server import get_health

    unfiltered = await get_health(only=["top_findings", "test_findings"])
    filtered = await get_health(
        include=["biomarkers", "defect"],
        only=["findings", "test_findings"],
    )
    assert all(f["dimension"] == "defect" for f in filtered["findings"])
    assert all(f["dimension"] == "defect" for f in filtered["test_findings"])
    assert (
        filtered["findings_total"] + filtered["test_findings_total"]
        < unfiltered["top_findings_total"] + unfiltered["test_findings_total"]
    )


# ---------------------------------------------------------------------------
# Coverage: the read, not just the response
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dashboard_coverage_declines_the_covered_lines_column(setup_mcp, health_data):
    """The dashboard asks the data layer not to read the blob it never emits.

    This asserts the *read*, deliberately. The response was already correct —
    the dashboard built each row wide, ``json.loads``-ing every
    ``covered_lines_json``, and then stripped ``covered_lines`` back out with a
    dict comprehension. So a test that only checked the payload would pass on
    the unfixed code; the waste is invisible from the outside.
    """
    from repowise.server.mcp_server import get_health
    from repowise.server.mcp_server.tool_health import loading as tool_health

    seen: list[bool] = []
    real = tool_health.load_coverage_for_repo

    async def spy(*args, **kwargs):
        seen.append(kwargs.get("include_covered_lines", True))
        return await real(*args, **kwargs)

    tool_health.load_coverage_for_repo = spy
    try:
        await get_health(include=["coverage"])
        assert seen == [False], "dashboard mode still read the covered-line arrays"
        seen.clear()
        await get_health(include=["coverage"], targets=["src/auth/service.py"])
        assert seen == [True], "targeted mode serializes covered_lines and must read it"
    finally:
        tool_health.load_coverage_for_repo = real


@pytest.mark.asyncio
async def test_coverage_payload_shape_is_unchanged(setup_mcp, health_data):
    """Guards the restructure, not a past bug — it passes on the reverted code.

    Kept because the narrow rows are a different object: they carry no
    ``covered_lines_json`` at all, so the old build-wide-then-subtract would
    now raise rather than merely waste the parse.
    """
    from repowise.server.mcp_server import get_health

    dashboard = await get_health(include=["coverage"])
    for row in dashboard["coverage"]["files"]:
        assert "covered_lines" not in row
        assert {"file_path", "line_coverage_pct", "total_coverable_lines"} <= set(row)

    targeted = await get_health(include=["coverage"], targets=["src/auth/service.py"])
    for row in targeted["coverage"]["files"]:
        assert "covered_lines" in row


@pytest.mark.asyncio
async def test_coverage_carries_its_trend_capped_to_the_newest_points(
    setup_mcp, health_data, session
):
    """The REST route's history shape, newest ten, with the cap stated."""
    from datetime import UTC, datetime, timedelta

    from repowise.core.analysis.health.coverage import file_coverage
    from repowise.core.persistence.crud import save_coverage_files
    from repowise.server.mcp_server import get_health
    from repowise.server.mcp_server.tool_health.coverage import HISTORY_POINTS

    none = await get_health(include=["coverage"], only=["coverage"])
    assert "history" not in none["coverage"]

    start = datetime(2026, 9, 1, tzinfo=UTC)
    for i in range(HISTORY_POINTS + 2):
        # A different figure each time: an unchanged one restamps the newest ingest.
        fc = file_coverage("src/auth/service.py", range(1, i + 2), range(1, 30))
        await save_coverage_files(
            session, health_data, [fc], source_format="lcov", ingested_at=start + timedelta(i)
        )

    block = (await get_health(include=["coverage"], only=["coverage"]))["coverage"]
    history = block["history"]
    assert len(history) == block["history_emitted"] == HISTORY_POINTS
    assert block["history_total"] == HISTORY_POINTS + 2
    assert block["history_reduced_reason"] == "limit"
    assert set(history[0]) == {
        "ingested_at", "ingested_commit_sha", "line_coverage_pct", "branch_coverage_pct"
    }
    stamps = [point["ingested_at"] for point in history]
    assert stamps == sorted(stamps)  # oldest first
    assert stamps[-1].startswith("2026-09-12")  # the newest ingest is kept

    # Repo-wide, like REST: a targeted read does not draw the trend.
    targeted = await get_health(include=["coverage"], targets=["src/auth/service.py"])
    assert "history" not in targeted["coverage"]


@pytest.mark.asyncio
async def test_refactoring_plans_follow_the_queue_in_queue_order(setup_mcp, health_data, session):
    """The plan list is a view of the opportunity queue: each opportunity's
    steps together, opportunities in the queue's order, paged by plan.

    The old list ranked every stored plan per request, capped it at six and
    then lost most of those to the response budget: on large repositories a
    request for 15 plans returned 2 or 3, all performance fixes.
    """
    from repowise.server.mcp_server import get_health

    await _seed_plans(
        session,
        health_data,
        [
            {
                "file_path": "src/auth/service.py",
                "target_symbol": f"worst_{i}",
                "source_biomarker": "complex_method",
                "impact_delta": 9.0 - i,
            }
            for i in range(6)
        ]
        + [
            {
                "file_path": "src/utils/helpers.py",
                "target_symbol": f"other_{i}",
                "source_biomarker": "complex_method",
                "impact_delta": 0.1,
            }
            for i in range(2)
        ],
    )
    queue = await get_health(
        include=["refactoring"], only=["refactoring_opportunities"], refactoring_scope="all"
    )
    order = [row["opportunity_id"] for row in queue["refactoring_opportunities"]]
    steps = {row["opportunity_id"]: row["steps_total"] for row in queue["refactoring_opportunities"]}

    first = await get_health(
        include=["refactoring"], only=["refactoring_plans"], limit=4, refactoring_scope="all"
    )
    plans = first["refactoring_plans"]
    assert len(plans) == 4
    assert first["refactoring_plans_total"] == sum(steps.values()) == 8
    assert first["refactoring_plans_opportunities_total"] == len(order)
    assert first["refactoring_plans_scope"] == "all"
    # The next page keeps the scope it was asked under.
    call = first["recovery"]["refactoring_plans"]["call"]
    assert "refactoring_scope='all'" in call and call.endswith("cursor=4)")

    rest = (
        await get_health(
            include=["refactoring"],
            only=["refactoring_plans"],
            limit=25,
            cursor=4,
            refactoring_scope="all",
        )
    )["refactoring_plans"]
    every = plans + rest
    assert len(every) == 8 and len({p["id"] for p in every}) == 8
    # Opportunities in queue order, each one's steps contiguous.
    seen = [p["opportunity_id"] for p in every]
    assert list(dict.fromkeys(seen)) == order
    assert seen == sorted(seen, key=order.index)
    # A row is compact; the full plan is one call away and agrees with it.
    detail = await get_health(plan_id=every[0]["id"])
    assert detail["plan"]["file_path"] == every[0]["file_path"]
    assert "plan" not in every[0] and "evidence" not in every[0]


@pytest.mark.asyncio
async def test_a_split_stands_for_the_plans_it_relocates(setup_mcp, health_data, session):
    """The plans after a split work on code it moves: the split's row lists
    them as ``relocates`` and they take no rows, so one file cannot fill the
    list. Offsets and the total still count every plan."""
    from repowise.server.mcp_server import get_health

    await _seed_plans(
        session,
        health_data,
        [
            {
                "refactoring_type": "split_file",
                "file_path": "src/auth/service.py",
                "target_symbol": "service.py",
                "plan": {
                    "groups": [
                        {"suggested_file": "src/auth/tokens.py", "symbols": ["moved_0"]},
                        {"suggested_file": "src/auth/login.py", "symbols": ["moved_1"]},
                    ]
                },
                "source_biomarker": "large_file",
                "impact_delta": 9.0,
            }
        ]
        + [
            {
                "file_path": "src/auth/service.py",
                "target_symbol": f"moved_{i}",
                "source_biomarker": "complex_method",
                "impact_delta": 5.0,
            }
            for i in range(3)
        ]
        + [
            {
                "file_path": "src/utils/helpers.py",
                "target_symbol": f"other_{i}",
                "source_biomarker": "complex_method",
                "impact_delta": 0.1,
            }
            for i in range(2)
        ],
    )
    asked = {"include": ["refactoring"], "only": ["refactoring_plans"], "refactoring_scope": "all"}
    first = await get_health(**asked, limit=2)
    rows = first["refactoring_plans"]
    assert [r["refactoring_type"] for r in rows] == ["split_file", "extract_method"]
    assert len(rows[0]["relocates"]) == 3
    assert rows[1]["file_path"] == "src/utils/helpers.py"
    assert first["refactoring_plans_total"] == 6
    # The page covered the split, the three it stands for and one more plan.
    assert first["recovery"]["refactoring_plans"]["call"].endswith("cursor=5)")
    rest = (await get_health(**asked, limit=10, cursor=5))["refactoring_plans"]
    assert [r["target_symbol"] for r in rest] == ["other_1"]
    detail = await get_health(plan_id=rows[0]["relocates"][0])
    assert detail["plan"]["target_symbol"].startswith("moved_")
    # The REST plan list ranks plans one by one and folds nothing.
    from repowise.server.services.refactoring_health import (
        PlanListQuery,
        RefactoringHealthService,
    )

    ranked = await RefactoringHealthService(session, health_data, "default").ranked_plans(
        PlanListQuery()
    )
    assert {p["target_symbol"] for p in ranked["plans"]} >= {f"moved_{i}" for i in range(3)}


@pytest.mark.asyncio
async def test_refactoring_plans_honour_scope(setup_mcp, health_data, session):
    """``refactoring_scope="all"`` lists the inventory; the default lists what
    Fix first takes and counts the rest by reason, as the queue does."""
    from repowise.server.mcp_server import get_health

    await _seed_plans(
        session,
        health_data,
        [
            {
                "file_path": "src/utils/helpers.py",
                "target_symbol": "tiny",
                "source_biomarker": "complex_method",
                "impact_delta": 0.01,
            }
        ],
    )
    asked = {"include": ["refactoring"], "only": ["refactoring_plans"], "limit": 15}
    default = await get_health(**asked)
    everything = await get_health(**asked, refactoring_scope="all")
    queue = await get_health(
        include=["refactoring"], only=["refactoring_opportunities"], refactoring_scope="all"
    )

    assert default["refactoring_plans_scope"] == "fix_first"
    assert everything["refactoring_plans_scope"] == "all"
    assert everything["refactoring_plans_opportunities_total"] == (
        queue["refactoring_opportunities_total"]
    )
    hidden = default["refactoring_plans_hidden"]["total"]
    assert default["refactoring_plans_opportunities_total"] + hidden == (
        everything["refactoring_plans_opportunities_total"]
    )
    assert hidden >= 1
    assert default["refactoring_plans_total"] < everything["refactoring_plans_total"]


@pytest.mark.asyncio
async def test_fix_first_named_page_honours_limit_and_cursor(setup_mcp, health_data, fix_first_due):
    """``only=["fix_first"]`` pages the queue by ``limit`` (up to 25) and
    ``cursor``; the bare dashboard keeps its five-item head. Both carry the
    count vocabulary and the same lead."""
    from repowise.server.mcp_server import get_health
    from repowise.server.mcp_server.tool_health.request import (
        FIX_FIRST_CAP,
        FIX_FIRST_PAGE_CAP,
    )

    dashboard = (await get_health(limit=50))["fix_first"]
    whole = await get_health(only=["fix_first"], limit=50)
    block = whole["fix_first"]
    eligible = block["counts"]["eligible"]
    assert eligible >= 1
    assert len(dashboard["items"]) == min(eligible, FIX_FIRST_CAP)
    assert len(block["items"]) == min(eligible, FIX_FIRST_PAGE_CAP)
    assert block["items_total"] == eligible
    counts = block["counts"]
    assert set(counts) == {"inventory", "in_scope", "eligible", "due", "shown", "excluded", "gated"}
    assert counts["inventory"] >= counts["in_scope"] >= counts["eligible"] >= counts["due"]
    assert counts["shown"] == len(block["items"])
    assert all(n > 0 for n in counts["excluded"].values())

    first = await get_health(only=["fix_first"], limit=1)
    assert len(first["fix_first"]["items"]) == 1
    if eligible > 1:
        assert first["recovery"]["fix_first"]["call"].endswith("cursor=1)")
    else:
        assert "fix_first" not in (first.get("recovery") or {})
    second = (await get_health(only=["fix_first"], limit=1, cursor=1))["fix_first"]
    assert second["cursor"] == 1
    assert second["items"] == block["items"][1:2]
    # The lead is the queue's, whatever page is shown.
    assert second["lead"] == block["lead"] == dashboard["lead"]
    # Both say why ``gain`` need not fall down the list.
    assert block["order"] == dashboard["order"]
    assert block["order"].startswith("value band")


@pytest.mark.asyncio
async def test_due_items_carry_their_first_step_once_and_only_in_the_head(
    setup_mcp, health_data, monkeypatch
):
    """The dashboard inlines a due lead's first step and verify on ``lead``
    only; a named page inlines them on its first five other due items and
    leaves the rest to ``fix_id``."""
    from dataclasses import replace

    from repowise.core.analysis.health.fix_first.model import FixStep
    from repowise.server.mcp_server import get_health
    from repowise.server.mcp_server.tool_health import loading

    real = loading.load_fix_first

    async def due(session, repository_id, **kwargs):
        queue = await real(session, repository_id, **kwargs)
        head = queue.items[0]
        step = FixStep(1, "Extract lines 5-9 of run into _load(path)", "src/other.py", 5)
        items = tuple(
            replace(
                head,
                id=f"fix1_{index:020d}",
                rank=index,
                tier="next",
                action=replace(head.action, steps=(step,)),
                verify=replace(head.verify, command="pytest tests/test_run.py"),
            )
            for index in range(8)
        )
        return replace(queue, items=items, totals=replace(queue.totals, eligible=8, shown=8))

    monkeypatch.setattr(loading, "load_fix_first", due)

    block = (await get_health())["fix_first"]
    assert block["lead"]["first_step"] == {
        "action": "Extract lines 5-9 of run into _load(path)",
        "line": 5,
        "file": "src/other.py",
    }
    assert block["lead"]["verify"] == {"command": "pytest tests/test_run.py"}
    assert not any({"first_step", "verify"} & set(item) for item in block["items"])
    default = (await get_health(only=["fix_first"]))["fix_first"]["items"]
    assert [("verify" in item) for item in default] == [False, *[True] * 4]
    page = (await get_health(only=["fix_first"], limit=25))["fix_first"]["items"]
    assert [("first_step" in item) for item in page] == [False, *[True] * 4, *[False] * 3]


@pytest.mark.asyncio
async def test_fix_first_page_grows_only_when_limit_is_passed(
    setup_mcp, health_data, monkeypatch, fix_first_due
):
    """``only=["fix_first"]`` with no ``limit`` costs what the dashboard block
    does (five items, with the next page named); a passed ``limit`` pages up to 25."""
    from dataclasses import replace

    from repowise.server.mcp_server import get_health
    from repowise.server.mcp_server.tool_health import loading

    real = loading.load_fix_first

    async def thirty(session, repository_id, **kwargs):
        queue = await real(session, repository_id, **kwargs)
        items = tuple(
            replace(queue.items[0], id=f"fix1_{index:020d}", rank=index) for index in range(30)
        )
        return replace(queue, items=items, totals=replace(queue.totals, eligible=30, shown=30))

    monkeypatch.setattr(loading, "load_fix_first", thirty)

    default = await get_health(only=["fix_first"])
    assert len(default["fix_first"]["items"]) == 5
    assert default["recovery"]["fix_first"]["remaining"] == 25
    call = default["recovery"]["fix_first"]["call"]
    assert "limit=5," in call and call.endswith("cursor=5)")
    asked = await get_health(only=["fix_first"], limit=25)
    assert len(asked["fix_first"]["items"]) == 25
    assert asked["recovery"]["fix_first"]["call"].endswith("cursor=25)")
    assert len((await get_health(only=["fix_first"], limit=50))["fix_first"]["items"]) == 25
    assert len((await get_health())["fix_first"]["items"]) == 5


def test_limit_defaults_are_resolved_per_section():
    from repowise.server.mcp_server.tool_health.request import DEFAULT_LIMIT, HealthRequest

    def request(**kwargs):
        args = {
            name: None
            for name in (
                "targets", "include", "only", "repo", "limit", "refactoring_type",
                "refactoring_confidence", "refactoring_effort", "refactoring_scope",
                "performance_view", "performance_context", "performance_boundary",
                "performance_confidence", "performance_actionability", "performance_sort",
            )
        }
        args.update(cursor=0, refactoring_view="diversified", scope="all", counts="everything")
        args.update(kwargs)
        return HealthRequest(**args)

    unasked = request(only=["fix_first"])
    assert unasked.limit == DEFAULT_LIMIT and not unasked.limit_explicit
    assert unasked.fix_first_cap == 5
    assert request(only=["fix_first"], limit=25).fix_first_cap == 25
    assert request(only=["fix_first"], limit=3).fix_first_cap == 3
    assert request(limit=50).fix_first_cap == 5


def test_fix_first_counts_split_scope_from_worth():
    from repowise.core.analysis.health.fix_first.model import FixFirstQueue, FixTotals

    excluded = dict.fromkeys(("test", "tooling", "below_min_worth", "vendored"), 0)
    excluded.update(test=4, tooling=1, below_min_worth=3)
    queue = FixFirstQueue(totals=FixTotals(candidates=10, eligible=2, shown=2, excluded=excluded))
    assert queue.counts(shown=1).as_dict() == {
        "inventory": 10,
        "in_scope": 5,
        "eligible": 2,
        "due": 0,
        "shown": 1,
        "excluded": {"test": 4, "tooling": 1, "below_min_worth": 3},
        "gated": 0,
    }


@pytest.mark.asyncio
async def test_unknown_only_keys_are_rejected_with_a_hint(setup_mcp, health_data):
    from repowise.server.mcp_server import get_health

    result = await get_health(only=["performance"])
    assert result["unknown_only_keys"] == ["performance"]
    assert "performance_opportunities" in result["unknown_only_keys_hint"]


@pytest.mark.asyncio
async def test_unknown_only_key_names_the_include_it_needs(setup_mcp, health_data):
    from repowise.server.mcp_server import get_health

    result = await get_health(only=["performance_opportunities", "refactoring", "trnd"])
    hint = result["unknown_only_keys_hint"]
    assert hint.startswith(
        'only=["performance_opportunities"] needs include=["performance"]. '
        'only=["refactoring"] needs include=["refactoring"]. '
    )
    assert "trnd" not in hint


def test_unknown_only_hint_skips_an_include_already_passed():
    from repowise.server.mcp_server.tool_health.projection import (
        _UNKNOWN_ONLY_HINT,
        _unknown_only_hint,
    )
    from repowise.server.mcp_server.tool_health.request import HealthRequest

    req = HealthRequest(
        targets=None, include=["performance"], only=["performance_opportunities"], repo=None,
        limit=None, cursor=0, refactoring_view="diversified", refactoring_type=None,
        refactoring_confidence=None, refactoring_effort=None, refactoring_scope=None,
        performance_view=None, performance_context=None, performance_boundary=None,
        performance_confidence=None, performance_actionability=None, performance_sort=None,
        scope="all", counts="everything",
    )
    assert (
        _unknown_only_hint(req, ["performance_opportunities"], {"mode": "dashboard"})
        == _UNKNOWN_ONLY_HINT
    )


@pytest.mark.asyncio
async def test_only_projection_keeps_unresolved(setup_mcp, health_data):
    """A typo'd target stays named however the response is projected.

    Regression: ``only`` kept ``mode`` and its named keys and dropped everything
    else, including ``unresolved`` — so ``targets=["does/not/exist.py"],
    only=["metrics"]`` came back as an empty ``metrics`` list and nothing else,
    which is exactly the "an empty result reads as healthy" failure A1 exists to
    close. A caller who has to ask for the error report in order to see it does
    not have an error report.
    """
    from repowise.server.mcp_server import get_health

    result = await get_health(targets=["does/not/exist.py"], only=["metrics"])
    assert result["metrics"] == []
    assert result["unresolved"] == [{"target": "does/not/exist.py", "reason": "no_such_path"}]


@pytest.mark.asyncio
async def test_no_such_path_redirects_to_a_renamed_file(setup_mcp, health_data, tmp_path):
    """A stale doc's old path should not be a dead end when git knows where it went (#2633)."""
    from repowise.server.mcp_server import get_health

    _git(tmp_path, "init", "-b", "main")
    (tmp_path / "old_name.py").write_text("def f():\n    return 1\n" * 5, encoding="utf-8")
    _git(tmp_path, "add", "old_name.py")
    _git(tmp_path, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-m", "add old_name")
    _git(tmp_path, "mv", "old_name.py", "new_name.py")
    _git(tmp_path, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-m", "rename")

    result = await get_health(targets=["old_name.py"])
    unresolved = result["unresolved"][0]

    assert unresolved["reason"] == "no_such_path"
    assert unresolved["moved_to"] == ["new_name.py"]
    assert unresolved["removed_by_commit"]


@pytest.mark.asyncio
async def test_no_such_path_names_the_branch_that_has_it(setup_mcp, health_data, tmp_path):
    """A file only a worktree's branch has is absent from the served checkout, not a typo."""
    from repowise.server.mcp_server import get_health

    ident = ("-c", "user.email=t@t", "-c", "user.name=t")
    _git(tmp_path, "init", "-b", "main")
    _git(tmp_path, *ident, "commit", "--allow-empty", "-m", "seed")
    _git(tmp_path, "worktree", "add", "-b", "feature", str(tmp_path / "wt"), "main")
    (tmp_path / "wt" / "only_there.py").write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path / "wt", "add", "only_there.py")
    _git(tmp_path / "wt", *ident, "commit", "-m", "add on the branch")

    unresolved = (await get_health(targets=["only_there.py"]))["unresolved"][0]

    assert unresolved["reason"] == "no_such_path"
    assert unresolved["on_branch"] == "feature"
    assert "branch feature has it" in unresolved["note"]


@pytest.mark.asyncio
async def test_only_projection_keeps_known_modules(setup_mcp, health_data):
    """``known_modules`` is the recovery path for a bad ``module:`` and rides along."""
    from repowise.server.mcp_server import get_health

    result = await get_health(targets=["module:nope"], only=["metrics"])
    assert result["unresolved"] == [{"target": "module:nope", "reason": "no_such_module"}]
    assert "auth" in result["known_modules"]


@pytest.mark.asyncio
async def test_metric_rows_drop_the_duplicated_defect_score(setup_mcp, health_data):
    """``score`` *is* the defect dimension; two names for it earned nothing.

    ``engine.py`` sets ``score`` and ``defect_score`` from the same
    ``scores["defect"]`` value — measured on the live index, 3,314 of 3,314 rows
    had them equal and none was NULL. The cost was never bytes, it was an agent
    reading the source to decide which of the two to rank on (the answer is
    neither: it is ``weighted_deficit``).
    """
    from repowise.server.mcp_server import get_health

    row = (await get_health(targets=["src/auth/service.py"]))["metrics"][0]
    assert "defect_score" not in row
    assert row["score"] == 4.5
    # The other two pillars are genuinely distinct numbers and stay.
    assert row["maintainability_score"] == 6.0
    assert row["performance_score"] == 9.0
    for block in ("worst_files", "high_leverage_files"):
        projected = await get_health(only=[block])
        assert all("defect_score" not in m for m in projected[block])


@pytest.mark.asyncio
async def test_high_leverage_rows_carry_share_of_repo_gap(setup_mcp, health_data):
    """``weighted_deficit`` is score-points x NLOC — unusable without a denominator."""
    from repowise.server.mcp_server import get_health

    result = await get_health()
    gap = result["gap_analysis"]["weighted_gross_gap_points"]
    rows = result["high_leverage_files"]
    assert rows, "fixture must have at least one file below the healthy band"
    for row in rows:
        expected = round(100.0 * row["weighted_deficit"] / gap, 1)
        # Shares are bounded by 100% and sum to 100% by construction: the gross
        # deficit of all below-target files is the denominator (issue #1437).
        assert row["share_of_repo_gap_pct"] == pytest.approx(expected, abs=0.11)


@pytest.fixture
async def gradient_health_data(session, populated_db: str) -> str:
    """One file whose largest finding is the continuous coverage gradient.

    Mirrors the live shape: the gradient out-weighs every discrete finding on
    the file, so a plain max-impact pick names it.
    """
    from repowise.core.persistence.crud import save_health_findings, save_health_metrics

    rid = populated_db
    await save_health_metrics(
        session,
        rid,
        [
            {
                "file_path": "src/wide.py",
                "score": 3.0,
                "max_ccn": 20,
                "max_nesting": 4,
                "nloc": 400,
                "has_test_file": True,
                "module": "src",
                "line_coverage_pct": 30.0,
            }
        ],
    )
    await save_health_findings(
        session,
        rid,
        [
            {
                "file_path": "src/wide.py",
                "biomarker_type": "coverage_gradient",
                "severity": "high",
                "function_name": None,
                "line_start": None,
                "line_end": None,
                "details": {},
                "health_impact": 2.8,
                "reason": "70% of lines uncovered (30% line coverage)",
            },
            {
                "file_path": "src/wide.py",
                "biomarker_type": "nested_complexity",
                "severity": "medium",
                "function_name": "run",
                "line_start": 10,
                "line_end": 90,
                "details": {},
                "health_impact": 1.1,
                "reason": "run nests 4 levels deep",
            },
        ],
    )
    return rid


@pytest.mark.asyncio
async def test_primary_biomarker_prefers_a_discrete_cause(setup_mcp, gradient_health_data):
    """The headline must say why *this* file, not what is true of every file.

    ``coverage_gradient`` is a continuous deduction — it fires on every file
    that has coverage data at all — so on a repo with coverage it wins the
    max-impact tiebreak nearly everywhere. Measured on the live index before
    this change it led 22 of the top 50 ``worst_files`` and 14 of the top 50
    ``high_leverage_files``; after, it leads none of either. Its magnitude is
    real and still counted in ``total_deduction``; it just stops being the
    answer to "why this file".
    """
    from repowise.server.mcp_server import get_health

    row = (await get_health(targets=["src/wide.py"]))["metrics"][0]
    assert row["primary_biomarker"] == "nested_complexity"
    assert row["primary_reason"] == "run nests 4 levels deep"
    # The gradient is still the larger deduction and is still summed in.
    assert row["total_deduction"] == pytest.approx(3.9)
    dash = await get_health(only=["worst_files"])
    worst = next(m for m in dash["worst_files"] if m["file_path"] == "src/wide.py")
    assert worst["primary_biomarker"] == "nested_complexity"


@pytest.mark.asyncio
async def test_a_gradient_only_file_still_leads_with_the_gradient(setup_mcp, session, populated_db):
    """Preferring discrete must not blank the headline when there is nothing else."""
    from repowise.core.persistence.crud import save_health_findings, save_health_metrics
    from repowise.server.mcp_server import get_health

    await save_health_metrics(
        session,
        populated_db,
        [{"file_path": "src/only.py", "score": 6.0, "max_ccn": 2, "max_nesting": 1, "nloc": 80}],
    )
    await save_health_findings(
        session,
        populated_db,
        [
            {
                "file_path": "src/only.py",
                "biomarker_type": "coverage_gradient",
                "severity": "medium",
                "function_name": None,
                "line_start": None,
                "line_end": None,
                "details": {},
                "health_impact": 2.0,
                "reason": "50% of lines uncovered",
            }
        ],
    )
    row = (await get_health(targets=["src/only.py"]))["metrics"][0]
    assert row["primary_biomarker"] == "coverage_gradient"


@pytest.mark.asyncio
async def test_the_headline_averages_code_and_nothing_else(setup_mcp, session, populated_db):
    """Prose and configuration carry no score, so they cannot lift the average.

    They used to: no marker walks a Markdown file, so its mechanical 10.0 meant
    "nothing looked at this" and a repo could raise its score by writing
    documentation. Measured on this repo, 293 of 4,064 rows were non-code and
    they lifted the headline 6.92 -> 6.96. The analyzer now writes no row for
    them at all, so there is no split to report and no ``non_code_files`` count
    to explain away.
    """
    from repowise.core.persistence.crud import save_health_metrics
    from repowise.server.mcp_server import get_health

    await save_health_metrics(
        session,
        populated_db,
        [{"file_path": "src/auth/service.py", "score": 4.0, "nloc": 100, "max_ccn": 9}],
    )
    kpis = (await get_health())["kpis"]
    assert kpis["file_count"] == 1
    assert kpis["average_health"] == 4.0
    assert "non_code_files" not in kpis
    assert "average_health_code_only" not in kpis


@pytest.mark.asyncio
async def test_scope_narrows_every_figure_to_production(setup_mcp, session, populated_db):
    """``scope`` is one filter over the whole response, not a per-block option."""
    from repowise.core.persistence.crud import save_health_metrics
    from repowise.server.mcp_server import get_health

    await save_health_metrics(
        session,
        populated_db,
        [
            {"file_path": "src/auth/service.py", "score": 4.0, "nloc": 100, "is_test": False},
            {"file_path": "tests/test_auth.py", "score": 10.0, "nloc": 100, "is_test": True},
        ],
    )
    everything = await get_health()
    assert everything["scope"] == "all"
    assert everything["kpis"]["average_health"] == 7.0
    assert everything["kpis"]["file_count"] == 2

    production = await get_health(scope="production")
    assert production["scope"] == "production"
    assert production["kpis"]["average_health"] == 4.0
    assert production["kpis"]["file_count"] == 1
    assert all(
        row["file_path"] != "tests/test_auth.py" for row in production.get("worst_files", [])
    )


@pytest.mark.asyncio
async def test_production_scope_is_the_file_set_production_average_reads(
    setup_mcp, session, populated_db
):
    """Tooling, vendored and generated files leave ``scope="production"`` as
    they leave ``production_average``, so the narrowed headline equals it."""
    from repowise.core.persistence.crud import save_health_metrics
    from repowise.server.mcp_server import get_health

    def row(path: str, score: float, origin: str) -> dict:
        return {"file_path": path, "score": score, "nloc": 100, "code_origin": origin}

    await save_health_metrics(
        session,
        populated_db,
        [
            row("src/auth/service.py", 4.0, "production"),
            row("scripts/release.py", 10.0, "tooling"),
            row("vendor/lib.js", 10.0, "vendored"),
            row("src/gen/api_pb2.py", 10.0, "generated"),
        ],
    )
    everything = (await get_health())["kpis"]
    assert (everything["average_health"], everything["production_average"]) == (8.5, 4.0)
    production = (await get_health(scope="production"))["kpis"]
    assert (production["average_health"], production["file_count"]) == (4.0, 1)


@pytest.mark.asyncio
async def test_counts_reads_the_code_shape_half_across_the_response(
    setup_mcp, session, populated_db
):
    """``counts`` is the same shape of control as ``scope``: one projection
    over the whole response, off the stored split rather than a rescore."""
    from repowise.core.persistence.crud import save_health_metrics
    from repowise.server.mcp_server import get_health

    await save_health_metrics(
        session,
        populated_db,
        [
            {
                "file_path": "src/auth/service.py",
                "score": 3.0,
                "nloc": 100,
                "is_test": False,
                "structure_deduction": 1.0,
                "history_deduction": 6.0,
            },
        ],
    )
    everything = await get_health()
    assert everything["counts"] == "everything"
    assert everything["kpis"]["average_health"] == 3.0
    assert everything["unscored_files"] == 0

    shaped = await get_health(counts="code_shape")
    assert shaped["counts"] == "code_shape"
    # 10 - structure, with the history half left out. The score is re-read,
    # never recomputed.
    assert shaped["kpis"]["average_health"] == 9.0
    assert shaped["unscored_files"] == 0


@pytest.mark.asyncio
async def test_a_row_the_projection_cannot_read_is_not_reported_as_unindexed(
    setup_mcp, session, populated_db, tmp_path
):
    """``not_indexed`` sends the caller to run an update. An update writes no
    split for a row that predates it, so that would be a wasted trip."""
    from repowise.core.persistence.crud import save_health_metrics
    from repowise.server.mcp_server import get_health

    await save_health_metrics(
        session,
        populated_db,
        [{"file_path": "src/auth/service.py", "score": 3.0, "nloc": 100, "is_test": False}],
    )
    result = await get_health(targets=["src/auth/service.py"], counts="code_shape")
    reasons = {row["target"]: row["reason"] for row in result.get("unresolved", [])}
    assert reasons.get("src/auth/service.py") == "not_measured"


@pytest.mark.asyncio
async def test_a_target_the_scope_leaves_out_says_so(setup_mcp, session, populated_db):
    """An indexed test file named under ``scope="production"`` is out of scope;
    ``not_indexed`` would send the caller to an update that changes nothing."""
    from repowise.core.persistence.crud import save_health_metrics
    from repowise.server.mcp_server import get_health

    await save_health_metrics(
        session,
        populated_db,
        [{"file_path": "tests/test_auth.py", "score": 5.0, "nloc": 100, "is_test": True}],
    )
    result = await get_health(targets=["tests/test_auth.py"], scope="production")
    reasons = {row["target"]: row["reason"] for row in result.get("unresolved", [])}
    assert reasons.get("tests/test_auth.py") == "out_of_scope"

    everything = await get_health(targets=["tests/test_auth.py"])
    assert "unresolved" not in everything


@pytest.mark.asyncio
async def test_counts_and_scope_compose(setup_mcp, session, populated_db):
    """Both controls narrow the one population, rather than fighting over it."""
    from repowise.core.persistence.crud import save_health_metrics
    from repowise.server.mcp_server import get_health

    await save_health_metrics(
        session,
        populated_db,
        [
            {
                "file_path": "src/auth/service.py",
                "score": 3.0,
                "nloc": 100,
                "is_test": False,
                "structure_deduction": 1.0,
                "history_deduction": 6.0,
            },
            {
                "file_path": "tests/test_auth.py",
                "score": 5.0,
                "nloc": 100,
                "is_test": True,
                "structure_deduction": 3.0,
                "history_deduction": 2.0,
            },
        ],
    )
    result = await get_health(scope="production", counts="code_shape")
    assert result["scope"] == "production"
    assert result["counts"] == "code_shape"
    assert result["kpis"]["file_count"] == 1
    assert result["kpis"]["average_health"] == 9.0


@pytest.mark.asyncio
async def test_the_reading_survives_an_only_projection(setup_mcp, session, populated_db):
    """A projected score with nothing saying so is the failure the echo prevents.

    ``only`` used to drop ``scope`` and ``counts``, so the narrowest useful
    call — ask for the KPIs and nothing else — returned the code-shape number
    indistinguishable from the calibrated one.
    """
    from repowise.core.persistence.crud import save_health_metrics
    from repowise.server.mcp_server import get_health

    await save_health_metrics(
        session,
        populated_db,
        [
            {
                "file_path": "src/auth/service.py",
                "score": 3.0,
                "nloc": 100,
                "is_test": False,
                "structure_deduction": 1.0,
                "history_deduction": 6.0,
            }
        ],
    )
    result = await get_health(counts="code_shape", scope="production", only=["kpis"])
    assert result["counts"] == "code_shape"
    assert result["scope"] == "production"
    assert result["kpis"]["average_health"] == 9.0


@pytest.mark.asyncio
async def test_a_detail_lookup_says_the_controls_do_not_apply(setup_mcp, session, populated_db):
    """A lookup by id answers about one stored row, always calibrated.

    Accepting the control silently returned that row to a caller who believed
    they had asked for the other reading.
    """
    from repowise.server.mcp_server import get_health

    result = await get_health(plan_id="does-not-exist", counts="code_shape")
    assert result["ignored_arguments"] == {"counts": "code_shape"}


@pytest.mark.asyncio
async def test_a_misspelled_control_is_named_rather_than_silently_defaulted(
    setup_mcp, session, populated_db
):
    """The routes reject an unknown value and the CLI refuses to run.

    MCP falls back to the default, so the only honest equivalent is to say
    which value was dropped: without it a caller who asked for code shape gets
    the churn-contaminated number under the name they asked for.
    """
    from repowise.server.mcp_server import get_health

    result = await get_health(counts="code-shape", scope="prod")
    assert result["counts"] == "everything"
    assert result["scope"] == "all"
    assert result["ignored_arguments"] == {"counts": "code-shape", "scope": "prod"}


@pytest.mark.asyncio
async def test_a_value_passed_to_the_other_control_names_the_right_one(
    setup_mcp, session, populated_db
):
    from repowise.server.mcp_server import get_health

    result = await get_health(
        targets=["src/auth/service.py"], scope="code_shape", only=["metrics"]
    )
    assert result["ignored_arguments"] == {"scope": "code_shape"}
    assert 'counts="code_shape"' in result["ignored_arguments_hint"]
    reverse = await get_health(counts="production")
    assert 'scope="production"' in reverse["ignored_arguments_hint"]
    plain = await get_health(counts="code-shape")
    assert "ignored_arguments_hint" not in plain


@pytest.mark.asyncio
async def test_metric_rows_carry_the_structure_and_history_split(
    setup_mcp, session, populated_db
):
    """The two halves the score is ``10 - structure - history`` of, per file."""
    from repowise.core.persistence.crud import save_health_metrics
    from repowise.server.mcp_server import get_health

    await save_health_metrics(
        session,
        populated_db,
        [
            {
                "file_path": "src/auth/service.py",
                "score": 3.0,
                "nloc": 100,
                "is_test": False,
                "structure_deduction": 1.0,
                "history_deduction": 6.0,
            }
        ],
    )
    row = (await get_health(targets=["src/auth/service.py"]))["metrics"][0]
    assert (row["structure_deduction"], row["history_deduction"]) == (1.0, 6.0)
    worst = (await get_health(only=["worst_files"]))["worst_files"][0]
    assert (worst["structure_deduction"], worst["history_deduction"]) == (1.0, 6.0)
    shaped = (await get_health(targets=["src/auth/service.py"], counts="code_shape"))["metrics"]
    assert (shaped[0]["structure_deduction"], shaped[0]["history_deduction"]) == (1.0, 0.0)


@pytest.mark.asyncio
async def test_a_valid_control_is_not_reported_as_ignored(setup_mcp, session, populated_db):
    from repowise.server.mcp_server import get_health

    result = await get_health(counts="code_shape", scope="production")
    assert "ignored_arguments" not in result


@pytest.mark.asyncio
async def test_a_narrowed_target_is_not_reported_as_config_excluded(
    setup_mcp, session, populated_db
):
    """``excluded`` means the repo's exclude config dropped the file.

    Narrowing to production drops files for an unrelated reason, and telling a
    caller their config did it sends them to edit something irrelevant.
    """
    from repowise.core.persistence.crud import save_health_metrics
    from repowise.server.mcp_server import get_health

    await save_health_metrics(
        session,
        populated_db,
        [
            {"file_path": "src/auth/service.py", "score": 4.0, "nloc": 100, "is_test": False},
            {"file_path": "tests/test_auth.py", "score": 10.0, "nloc": 100, "is_test": True},
        ],
    )
    result = await get_health(targets=["tests/test_auth.py"], scope="production")
    reasons = {row["reason"] for row in result.get("unresolved", [])}
    assert "excluded" not in reasons


@pytest.mark.asyncio
async def test_the_fix_first_lead_names_a_cause_an_edit_can_remove(setup_mcp, health_data, fix_first_due):
    """An instruction must be actionable: history markers are context, never the lead."""
    from repowise.server.mcp_server import get_health

    lead_id = (await get_health())["fix_first"]["lead"]["id"]
    item = (await get_health(fix_id=lead_id))["item"]
    assert item["kind"] in {"refactor", "perf_fix", "finding"}
    assert all(f["value"] != "change_entropy" for f in item["facts"])


@pytest.mark.asyncio
async def test_default_dashboard_is_compact_before_final_delivery(
    setup_mcp, health_data, monkeypatch, fix_first_due
):
    """Five ranked lists at the default limit compose past the host's cap.

    Past ``MAX_MCP_OUTPUT_TOKENS`` the host *rejects* the whole result with an
    isError — the agent loses the answer entirely — so per-list caps that are
    each reasonable are not enough; something has to bound the sum. Measured on
    the live index at ``limit=50, include=['refactoring']``: 60,299 chars before
    the guard, trimmed to fit after, with every cut named.
    """
    from repowise.server.mcp_server import get_health

    result = await get_health()
    assert len(json.dumps(result, separators=(",", ":"), default=str)) <= 24_000
    assert "truncated_to_fit" not in result["_meta"]
    assert result["fix_first"]["lead"]


@pytest.mark.asyncio
async def test_a_response_that_fits_is_not_trimmed(setup_mcp, health_data):
    """No trim, no marker — the guard must be invisible on every normal call."""
    from repowise.server.mcp_server import get_health

    meta = (await get_health(include=["refactoring"]))["_meta"]
    assert "truncated_to_fit" not in meta
    assert "truncated_recovery" not in meta


@pytest.mark.asyncio
async def test_tool_local_budget_does_not_preempt_final_delivery(
    setup_mcp, health_data, monkeypatch, fix_first_due
):
    """The blocks that let a caller recover must survive the cut that caused it."""
    from repowise.server.mcp_server import get_health

    monkeypatch.setenv("MAX_MCP_OUTPUT_TOKENS", "400")
    result = await get_health()
    assert result["fix_first"]["lead"]
    assert "truncated_to_fit" not in result["_meta"]


@pytest.mark.asyncio
async def test_meta_reports_the_commit_health_was_scored_at(setup_mcp, session, populated_db):
    """``indexed_commit`` describes the index; health is a separate pass.

    A response could show a current index beside scores computed several commits
    earlier and look entirely fresh. ``health_analyzed_at`` said *when*; nothing
    said *which commit*.
    """
    from repowise.core.persistence.crud import save_health_metrics
    from repowise.server.mcp_server import get_health

    await save_health_metrics(
        session,
        populated_db,
        [{"file_path": "src/auth/service.py", "score": 4.0, "nloc": 100, "max_ccn": 9}],
        analyzed_commit="c" * 40,
    )
    meta = (await get_health())["_meta"]
    assert meta["health_analyzed_commit"] == "c" * 12
    # One pass, one commit — no need to warn about a mixed table.
    assert "health_analyzed_commits_distinct" not in meta


@pytest.mark.asyncio
async def test_meta_admits_when_the_table_holds_two_scoring_passes(
    setup_mcp, session, populated_db
):
    """The incremental path rewrites only changed files, so the table can be mixed.

    Reporting one SHA for all of it would be a claim the read cannot support —
    which is why the column is per row rather than per repo.
    """
    from repowise.core.persistence.crud import save_health_metrics, upsert_health_metrics
    from repowise.server.mcp_server import get_health

    await save_health_metrics(
        session,
        populated_db,
        [
            {"file_path": "src/auth/service.py", "score": 4.0, "nloc": 100, "max_ccn": 9},
            {"file_path": "src/db/models.py", "score": 9.0, "nloc": 50, "max_ccn": 2},
        ],
        analyzed_commit="a" * 40,
    )
    await upsert_health_metrics(
        session,
        populated_db,
        [{"file_path": "src/auth/service.py", "score": 3.0, "nloc": 100, "max_ccn": 9}],
        analyzed_commit="b" * 40,
    )
    meta = (await get_health())["_meta"]
    assert meta["health_analyzed_commit"] == "b" * 12  # the newest pass
    assert meta["health_analyzed_commits_distinct"] == 2


@pytest.mark.asyncio
async def test_an_unstamped_upsert_does_not_erase_an_existing_commit(
    setup_mcp, session, populated_db
):
    """A caller that does not track the sha must not wipe one that does."""
    from repowise.core.persistence.crud import save_health_metrics, upsert_health_metrics
    from repowise.server.mcp_server import get_health

    await save_health_metrics(
        session,
        populated_db,
        [{"file_path": "src/auth/service.py", "score": 4.0, "nloc": 100, "max_ccn": 9}],
        analyzed_commit="a" * 40,
    )
    await upsert_health_metrics(
        session,
        populated_db,
        [{"file_path": "src/auth/service.py", "score": 3.0, "nloc": 100, "max_ccn": 9}],
    )
    assert (await get_health())["_meta"]["health_analyzed_commit"] == "a" * 12


@pytest.mark.asyncio
async def test_meta_omits_the_commit_when_no_row_records_one(setup_mcp, health_data):
    """NULL reads as "not recorded", never as "current"."""
    from repowise.server.mcp_server import get_health

    meta = (await get_health())["_meta"]
    assert "health_analyzed_commit" not in meta
    assert isinstance(meta["health_analyzed_at"], str)
    analysis = meta["health_analysis"]
    # Usable metrics with no recorded commit: a provenance gap, not a failed
    # capability, which is what ``degraded`` means everywhere else on the wire.
    assert analysis["status"] == "provenance_unknown"
    assert analysis["reason"] == "analysis_commit_not_recorded"
    assert analysis["refresh"] == "repowise update"


@pytest.mark.asyncio
async def test_health_semantics_survive_narrow_projection(setup_mcp, health_data):
    from repowise.server.mcp_server import get_health

    # The legend is the same on every call, so it rides only when asked for.
    assert "health_semantics" not in (await get_health())["_meta"]
    broad = await get_health(include=["semantics"])
    narrow = await get_health(only=["fix_first"], include=["semantics"])
    assert narrow["fix_first"] == broad["fix_first"]
    assert narrow["_meta"]["health_semantics"] == broad["_meta"]["health_semantics"]
    contract = narrow["_meta"]["health_semantics"]["weighted_deficit_points"]
    assert contract["unit"] == "health_score_points_x_nloc"
    assert contract["denominator"] == "gap_analysis.weighted_gross_gap_points"
    assert contract["scale"] == {"minimum": 0, "maximum": None, "normalized": False}
    assert "not a probability" in contract["interpretation"]


@pytest.mark.asyncio
async def test_requested_empty_plans_explain_real_pipeline_state(setup_mcp, health_data):
    from repowise.server.mcp_server import get_health

    healthy = await get_health(
        targets=["src/db/models.py"],
        include=["refactoring"],
        only=["metrics", "findings", "refactoring_plans"],
    )
    assert healthy["findings_total"] == 0
    assert healthy["refactoring_plans"] == []
    assert healthy["refactoring_plans_status"]["reason"] == "no_applicable_findings"

    unsupported = await get_health(
        targets=["src/auth/service.py"],
        include=["refactoring"],
        only=["findings", "refactoring_plans"],
    )
    assert unsupported["findings_total"] > 0
    assert unsupported["refactoring_plans"] == []
    status = unsupported["refactoring_plans_status"]
    assert status["state"] == "indeterminate"
    assert status["reason"] == "plan_analysis_indeterminate"
    assert status["possible_causes"] == [
        "no_supported_structured_transformation",
        "refactoring_detector_disabled_or_failed",
    ]
    assert status["next_action"] == {
        "tool": "get_symbol",
        "arguments": {"symbol_id": "src/auth/service.py:10-80"},
    }


@pytest.mark.asyncio
async def test_plan_status_is_omitted_when_projection_did_not_request_plans(
    setup_mcp, health_data
):
    from repowise.server.mcp_server import get_health

    result = await get_health(include=["refactoring"], only=["suggestion_legend"])
    assert "refactoring_plans" not in result
    assert "refactoring_plans_status" not in result


@pytest.mark.asyncio
async def test_unresolved_and_missing_analysis_never_read_as_healthy(
    setup_mcp, populated_db
):
    from repowise.server.mcp_server import get_health

    unresolved = await get_health(
        targets=["does/not/exist.py"],
        include=["refactoring"],
        only=["metrics", "refactoring_plans"],
    )
    assert unresolved["unresolved"] == [
        {"target": "does/not/exist.py", "reason": "no_such_path"}
    ]
    assert unresolved["refactoring_plans_status"]["reason"] == "no_eligible_targets"

    missing = await get_health(
        include=["refactoring"],
        only=["fix_first", "kpis", "refactoring_plans"],
    )
    assert missing["fix_first"]["lead"] is None
    assert missing["kpis"]["average_health"] is None
    assert missing["kpis"]["analysis_status"] == "unavailable"
    assert missing["refactoring_plans_status"]["reason"] == "analysis_unavailable"
    assert missing["_meta"]["health_analysis"]["status"] == "unavailable"


def test_only_docstring_does_not_overclaim_the_aliases():
    """The docstring listed the ``include`` names as ``only`` aliases. Three are.

    ``performance`` / ``defect`` / ``maintainability`` are dimension filters with
    no top-level key, so they land in ``unknown_only_keys`` — a caller typing one
    out of the docstring gets an empty projection and no explanation.
    """
    from repowise.server.mcp_server.tool_health import _ONLY_ALIASES, get_health

    doc = get_health.__doc__ or ""
    only_section = doc.split("only:", 1)[1].split("limit:", 1)[0]
    assert set(_ONLY_ALIASES) == {"biomarkers", "accuracy", "refactoring"}
    for name in _ONLY_ALIASES:
        assert name in only_section
    # And it says plainly that the dimension names are not aliases.
    for name in ("performance", "defect", "maintainability"):
        assert name in only_section
    assert "do not" in only_section


@pytest.mark.asyncio
async def test_module_metrics_obey_limit_and_lead_with_rollup(
    setup_mcp, health_data, monkeypatch
):
    from repowise.server.mcp_server import get_health

    result = await get_health(targets=["module:auth", "module:db"], limit=1)
    assert list(result)[:3] == ["mode", "targets", "modules"]
    assert result["modules_total"] == 2
    assert result["modules_emitted"] == 2
    assert result["metrics_total"] == 2
    assert result["metrics_emitted"] == 1
    assert result["metrics_reduced_reason"] == "limit"


@pytest.mark.asyncio
async def test_module_metrics_limit_zero_returns_rollup_and_totals(
    setup_mcp, health_data, monkeypatch
):
    from repowise.server.mcp_server import get_health

    result = await get_health(targets=["module:auth", "module:db"], limit=0)
    assert result["metrics"] == []
    assert result["metrics_total"] == 2
    assert result["metrics_emitted"] == 0
    assert len(result["modules"]) == 2
    assert result["modules_total"] == 2
    assert result["modules_emitted"] == 2
    assert "modules_reduced_reason" not in result


@pytest.mark.asyncio
async def test_shared_budget_contract_owns_get_health_final_delivery(
    setup_mcp, health_data, monkeypatch
):
    """``coverage.files`` is not a top-level key; a flat scan never finds it."""
    from repowise.server.mcp_server import get_health
    from repowise.server.mcp_server._budget import budgeted_tool_names

    assert "get_health" in budgeted_tool_names()
    result = await get_health(include=["coverage"], targets=["src/auth/service.py"], limit=0)
    assert result["coverage"]["files"] == []
    assert result["coverage"]["files_total"] == 0
    assert result["coverage"]["files_emitted"] == 0
    assert "files_reduced_reason" not in result["coverage"]


@pytest.mark.asyncio
async def test_large_module_metrics_obey_every_limit(
    setup_mcp, health_data, session
):
    import uuid

    from repowise.core.persistence.models import HealthFileMetric
    from repowise.server.mcp_server import get_health

    for index in range(60):
        session.add(
            HealthFileMetric(
                id=str(uuid.uuid4()),
                repository_id=health_data,
                file_path=f"src/large/file_{index:02d}.py",
                module="large",
                score=1.0 + index / 100,
                max_ccn=10 + index,
                max_nesting=2,
                nloc=100 + index,
                has_test_file=False,
            )
        )
    await session.flush()

    for limit in (0, 1, 20, 50):
        result = await get_health(targets=["module:large"], only=["metrics"], limit=limit)
        assert result["metrics_total"] == 60
        assert result["metrics_emitted"] == limit
        assert len(result["metrics"]) == limit
        assert result["metrics_reduced_reason"] == "limit"
        recovery = result["recovery"]["metrics"]
        assert f"cursor={limit}" in recovery["call"]
        first_page_limit = min(60 - limit, 50)
        assert f"limit={first_page_limit}" in recovery["call"]
        dropped_paths = {f"src/large/file_{index:02d}.py" for index in range(limit, 60)}
        emitted_paths = {row["file_path"] for row in result["metrics"]}
        recovered_paths = set()
        next_cursor = limit
        while next_cursor < 60:
            page_limit = min(60 - next_cursor, 50)
            recovered = await get_health(
                targets=["module:large"],
                only=["metrics"],
                cursor=next_cursor,
                limit=page_limit,
            )
            page_paths = {row["file_path"] for row in recovered["metrics"]}
            assert len(page_paths) == page_limit
            recovered_paths |= page_paths
            next_cursor += page_limit
        assert recovered_paths == dropped_paths
        assert recovered_paths.isdisjoint(emitted_paths)


@pytest.mark.asyncio
async def test_every_growing_collection_has_total_and_emitted_counts(
    setup_mcp, health_data
):
    from repowise.server.mcp_server import get_health

    result = await get_health(include=["performance", "refactoring"], limit=2)

    def assert_counted(value):
        if isinstance(value, list):
            for item in value:
                assert_counted(item)
            return
        if not isinstance(value, dict):
            return
        for key, child in value.items():
            if key == "arguments":
                # A next call's keyword arguments: a count there would be an argument.
                assert not any(k.endswith(("_total", "_emitted")) for k in child), child
                continue
            if isinstance(child, list):
                assert f"{key}_total" in value, key
                assert f"{key}_emitted" in value, key
                assert value[f"{key}_total"] >= value[f"{key}_emitted"] == len(child)
            assert_counted(child)

    assert_counted(result)


@pytest.mark.asyncio
async def test_the_ranked_findings_leave_performance_out_but_asking_returns_it(
    setup_mcp, health_data
):
    """A ranking by impact is not a place to put rows that carry none.

    Every performance finding scores zero impact by construction, so in a mixed
    list it sorts below every defect row and reads as a tail rather than as a
    different unit. The dimension answers through its own blocks, and naming it
    in ``include`` still returns the rows.
    """
    from repowise.server.mcp_server import get_health

    default = await get_health(only=["top_findings"])
    assert all(f["dimension"] != "performance" for f in default["top_findings"])

    asked = await get_health(include=["performance"], only=["top_findings"])
    assert any(f["dimension"] == "performance" for f in asked["top_findings"])


@pytest.mark.asyncio
@pytest.mark.parametrize("targets", [["does/not/exist.py"], ["src/db/models.py"]])
async def test_a_targeted_read_returns_its_connection(setup_mcp, health_data, factory, targets):
    """The analysis meta used to query a closed session, checking out a connection
    nothing returned. A garbage collection then dropped it, and on the one-connection
    test pool that dropped the whole in-memory database mid-test."""
    import gc

    from sqlalchemy import text

    from repowise.server.mcp_server import get_health

    await get_health(targets=targets, only=["metrics"])
    gc.collect()
    async with factory() as s:
        assert (await s.execute(text("SELECT count(*) FROM repositories"))).scalar() == 1


@pytest.mark.asyncio
async def test_dashboard_unanalysed_file_count_name(setup_mcp, health_data, session):
    """The dashboard names the unscored-file count as the HTTP API does."""
    from sqlalchemy import select

    from repowise.core.persistence.models import HealthFileMetric
    from repowise.server.mcp_server import get_health

    absent = await get_health()
    assert "unanalysed_file_count" not in absent
    assert "unanalysed_files" not in absent

    row = (
        (
            await session.execute(
                select(HealthFileMetric).where(HealthFileMetric.repository_id == health_data)
            )
        )
        .scalars()
        .first()
    )
    row.score = None
    await session.flush()

    dashboard = await get_health()
    assert dashboard["unanalysed_file_count"] == 1
    only = await get_health(only=["unanalysed_file_count"])
    assert only["unanalysed_file_count"] == 1
    assert "unknown_only_keys" not in only


@pytest.mark.asyncio
async def test_overview_states_both_counts_and_withholds_the_band(setup_mcp, health_data, session):
    """A few scored files beside many unanalysed ones: no band, both counts said."""
    import uuid
    from types import SimpleNamespace

    from repowise.core.persistence.models import HealthFileMetric
    from repowise.server.mcp_server.tool_overview.health import _build_code_health

    repo = SimpleNamespace(id=health_data)
    full = await _build_code_health(session, repo)
    assert full["band"] is not None
    assert full["code_files"] == 2
    assert "files_scored" not in full

    for i in range(3):
        session.add(
            HealthFileMetric(
                id=uuid.uuid4().hex,
                repository_id=health_data,
                file_path=f"Sources/View{i}.swift",
                score=None,
                nloc=10,
            )
        )
    await session.flush()

    partial = await _build_code_health(session, repo)
    assert partial["code_files"] == 5
    assert partial["files_scored"] == 2
    assert "band" not in partial


@pytest.mark.asyncio
async def test_what_if_names_the_points_a_fix_recovers(setup_mcp, session, populated_db):
    """Per finding, per file and per headline, with the ceiling history leaves."""
    from repowise.core.persistence.crud import save_health_findings, save_health_metrics
    from repowise.server.mcp_server import get_health

    await save_health_metrics(
        session,
        populated_db,
        [
            {
                "file_path": "src/auth/service.py",
                "score": 4.5,
                "nloc": 200,
                "is_test": False,
                "structure_deduction": 3.0,
                "history_deduction": 2.5,
            },
            {"file_path": "src/db/models.py", "score": 9.0, "nloc": 50, "is_test": False},
            # Off the worst-files list, but inside the headline average.
            {"file_path": "tests/test_auth.py", "score": 9.0, "nloc": 250, "is_test": True},
        ],
    )
    finding = {
        "file_path": "src/auth/service.py",
        "severity": "high",
        "line_start": 10,
        "line_end": 80,
        "details": {},
        "reason": "r",
    }
    await save_health_findings(
        session,
        populated_db,
        [
            {**finding, "biomarker_type": "complex_method", "function_name": "a", "health_impact": 2.0},
            {**finding, "biomarker_type": "nested_complexity", "function_name": "b", "health_impact": 1.0},
        ],
    )
    await session.commit()

    plain = await get_health()
    assert "what_if" not in plain
    assert plain["kpis"]["file_count"] == 3
    block = (await get_health(include=["what_if"], only=["what_if"]))["what_if"]
    row = block["files"][0]
    assert row["file_path"] == "src/auth/service.py"
    assert row["is_hotspot"] is True
    # With no structure left, history may deduct at most 1.0: a 9.0 ceiling.
    assert row["ceiling"] == 9.0
    assert "target_out_of_reach" not in row
    top = block["top_fixes"][0]
    # Points are the file rescored without the finding, not its stored impact:
    # a high nested_complexity frees 1.45 (its 1.0 impact reads less).
    assert (top["biomarker_type"], top["points"]) == ("nested_complexity", 1.45)
    # History's cap stays above 2.5 at 1.55 structure: 4.5 -> 5.95, on 200 of
    # the headline's 500 nloc; the only hotspot carries all of it.
    assert top["gain"] == {"file": 1.45, "average": 0.581, "hotspot": 1.452}
    assert row["fix_all_structure"]["file"] == 4.5


def test_kpis_name_production_code_beside_the_all_files_average() -> None:
    """``production_average`` rides beside ``average_health`` while tests are in
    it, and is left out once the reading holds no tests."""
    from repowise.core.persistence.models import HealthFileMetric
    from repowise.server.mcp_server.tool_health.summary import _compute_kpis

    def row(path: str, score: float, *, test: bool) -> HealthFileMetric:
        return HealthFileMetric(file_path=path, score=score, nloc=100, is_test=test)

    prod, test = row("src/a.py", 6.0, test=False), row("tests/test_a.py", 10.0, test=True)
    mixed = _compute_kpis([prod, test], deductions={})
    assert (mixed["average_health"], mixed["production_average"]) == (8.0, 6.0)
    assert "production_average" not in _compute_kpis([prod], deductions={})


def test_production_average_agrees_on_every_surface() -> None:
    """Tooling, vendored and generated files stay out of ``production_average``
    on get_health, get_overview and ``compute_kpis`` alike."""
    from repowise.core.analysis.health.scoring import compute_kpis
    from repowise.core.persistence.models import HealthFileMetric
    from repowise.server.mcp_server.tool_health.summary import _compute_kpis
    from repowise.server.mcp_server.tool_overview.health import _production_average

    def row(path: str, score: float, origin: str) -> HealthFileMetric:
        return HealthFileMetric(
            file_path=path, score=score, nloc=100, is_test=False, code_origin=origin
        )

    rows = [
        row("src/a.py", 6.0, "production"),
        row("scripts/release.py", 10.0, "tooling"),
        row("vendor/lib.js", 10.0, "vendored"),
        row("src/gen/api_pb2.py", 10.0, "generated"),
    ]
    mcp = _compute_kpis(rows, deductions={})
    assert (mcp["average_health"], mcp["production_average"]) == (9.0, 6.0)
    assert compute_kpis(rows, set())["production_average"] == 6.0
    assert _production_average(rows, len(rows)) == 6.0


def test_kpis_scope_a_score_most_code_files_did_not_feed() -> None:
    from repowise.core.persistence.models import HealthFileMetric
    from repowise.server.mcp_server.tool_health.summary import _compute_kpis

    rows = [HealthFileMetric(file_path=f"s{i}.sh", score=10.0, nloc=10) for i in range(9)]
    minority = _compute_kpis(rows, unanalysed=106, deductions={})
    assert minority["average_health_scope"] == "across 9 of 115 code files"
    assert minority["band"] is None
    assert "average_health_scope" not in _compute_kpis(rows, unanalysed=1, deductions={})


@pytest.mark.asyncio
async def test_workspace_rows_count_the_files_the_overview_counts(setup_mcp, health_data, session):
    """repo="all" and the single-repo overview state one file count."""
    from types import SimpleNamespace

    from repowise.server.mcp_server.tool_overview.health import _build_code_health
    from repowise.server.mcp_server.tool_overview.workspace import _code_files

    overview = await _build_code_health(session, SimpleNamespace(id=health_data))
    assert await _code_files(session, health_data) == overview["code_files"]


@pytest.mark.asyncio
async def test_meta_names_the_analyzer_the_stored_scores_came_from(
    setup_mcp, session, health_data
):
    """Both modes report the newest snapshot's stamp, and omit it when none recorded it."""
    from repowise.core.persistence.crud import save_health_snapshot
    from repowise.server.mcp_server import get_health

    assert "analyzer_version" not in (await get_health(only=["kpis"]))["_meta"]["health_analysis"]
    await save_health_snapshot(
        session,
        health_data,
        hotspot_health=5.0,
        average_health=6.0,
        worst_performer_path=None,
        worst_performer_score=None,
    )
    await session.flush()

    from repowise.core.analysis.health import HEALTH_ANALYZER_VERSION

    scoped = await get_health(targets=["src/auth/service.py"], only=["metrics"])
    dashboard = await get_health(only=["kpis"])
    for result in (scoped, dashboard):
        assert result["_meta"]["health_analysis"]["analyzer_version"] == HEALTH_ANALYZER_VERSION


@pytest.fixture
async def many_findings_data(session, health_data: str) -> str:
    """Seven more findings on one file, past the targeted default cap."""
    from repowise.core.persistence.crud import save_health_findings

    await save_health_findings(
        session,
        health_data,
        [
            {
                "file_path": "src/auth/service.py",
                "biomarker_type": "complex_method",
                "severity": "medium",
                "function_name": f"helper_{i}",
                "line_start": 100 + 10 * i,
                "line_end": 105 + 10 * i,
                "details": {"ccn": 9},
                "health_impact": 0.5 - i / 100,
                "reason": f"helper_{i} has 9 independent paths",
            }
            for i in range(7)
        ],
    )
    await session.flush()
    return health_data


@pytest.mark.asyncio
async def test_targeted_findings_list_the_top_few_unless_a_limit_is_passed(
    setup_mcp, many_findings_data
):
    """A file call lists the highest-impact five, states the total, and names
    the call for the rest; ``limit`` lists more."""
    from repowise.server.mcp_server import get_health
    from repowise.server.mcp_server.tool_health.request import TARGETED_FINDINGS_CAP

    bare = await get_health(targets=["src/auth/service.py"])
    total = bare["findings_total"]
    assert total > TARGETED_FINDINGS_CAP
    assert len(bare["findings"]) == TARGETED_FINDINGS_CAP
    impacts = [f["health_impact"] for f in bare["findings"]]
    assert impacts[0] == max(impacts)
    assert bare["findings_reduced_reason"] == "collection_cap"
    rest = bare["recovery"]["findings"]
    assert rest["remaining"] == total - TARGETED_FINDINGS_CAP
    assert "repo=None" not in rest["call"] and "cursor=5" in rest["call"]

    asked = await get_health(targets=["src/auth/service.py"], limit=20)
    assert len(asked["findings"]) == total


@pytest.mark.asyncio
async def test_no_internal_leaks_in_default_health_responses(setup_mcp, many_findings_data):
    """No unset argument written as ``None`` in a suggested call, no unclamped
    score series, and no constant provenance block in ``_meta``."""
    import json

    from repowise.server.mcp_server import get_health

    for result in (
        await get_health(),
        await get_health(targets=["src/auth/service.py"]),
        await get_health(targets=["module:auth"]),
    ):
        text = json.dumps(result)
        assert "=None" not in text
        assert "unclamped" not in text
        analysis = result["_meta"]["health_analysis"]
        assert set(analysis) <= {"status", "reason", "refresh", "analyzer_version"}


def test_trends_carry_the_reported_score_only(monkeypatch):
    """A floored file's trend is the score it reports, never a below-floor series."""
    from types import SimpleNamespace

    from repowise.server.mcp_server.tool_health import targeted

    point = SimpleNamespace
    trend = SimpleNamespace(
        file_path="a.py",
        points=[point(score=1.0, unclamped_score=-0.2), point(score=1.0, unclamped_score=0.4)],
        current=1.0,
        delta=0.0,
        declining=False,
        unclamped_delta=0.6,
    )
    monkeypatch.setattr(targeted, "file_trend", lambda snapshots, path: trend)
    data = SimpleNamespace(metric_rows=[SimpleNamespace(file_path="a.py")], snapshots=[])
    (row,) = targeted._file_trends(data)
    assert row == {
        "file_path": "a.py",
        "series": [1.0, 1.0],
        "current": 1.0,
        "delta": 0.0,
        "declining": False,
    }


@pytest.mark.asyncio
async def test_targeted_only_hint_names_the_keys_this_call_has(setup_mcp, health_data):
    """#4089: a targeted call's hint names its own keys, not dashboard ones."""
    from repowise.server.mcp_server import get_health

    result = await get_health(targets=["src/auth/service.py"], only=["files"])
    assert result["unknown_only_keys"] == ["files"]
    hint = result["unknown_only_keys_hint"]
    assert "metrics, findings" in hint and "trends" in hint
    assert "fix_first" not in hint

    kept = await get_health(targets=["src/auth/service.py"], only=["metrics"])
    assert len(kept["metrics"]) == 1 and "unknown_only_keys" not in kept


@pytest.mark.asyncio
async def test_dashboard_counts_import_cycles_and_the_static_only_ones(
    setup_mcp, health_data, session
):
    """Stored cycles are counted, a cycle of ``import x`` edges as static only."""
    from sqlalchemy import update

    from repowise.core.persistence.models import GraphEdge, GraphNodeMembership
    from repowise.server.mcp_server import get_health

    assert "import_cycles" not in await get_health()

    a, b = "src/auth/service.py", "src/db/models.py"
    session.add(
        GraphEdge(
            id="ge_back", repository_id=health_data, source_node_id=b, target_node_id=a,
            module_form=True,
        )
    )
    await session.execute(update(GraphEdge).where(GraphEdge.id == "ge1").values(module_form=True))
    session.add_all(
        GraphNodeMembership(
            repository_id=health_data, node_id=n, node_type="file", scc_id=1, scc_size=2
        )
        for n in (a, b)
    )
    await session.flush()

    assert (await get_health())["import_cycles"] == {"total": 1, "static_only": 1}
    only = await get_health(only=["import_cycles"])
    assert only["import_cycles"] == {"total": 1, "static_only": 1}
    assert "unknown_only_keys" not in only

    # One edge that runs a ``from`` import at load: still a cycle, no longer static only.
    await session.execute(update(GraphEdge).where(GraphEdge.id == "ge1").values(module_form=False))
    await session.flush()
    assert (await get_health())["import_cycles"] == {"total": 1, "static_only": 0}


@pytest.mark.asyncio
async def test_meta_says_duplication_is_off_only_while_it_is(setup_mcp, health_data, tmp_path):
    """Off, both modes say why no DRY finding shows; on (the default), nothing is added."""
    import json

    from repowise.server.mcp_server import get_health

    default = await get_health(only=["kpis"])
    assert "duplication" not in default["_meta"]["health_analysis"]

    config = tmp_path / ".repowise" / "config.yaml"
    config.parent.mkdir(exist_ok=True)
    config.write_text("health:\n  duplication:\n    enabled: false\n", encoding="utf-8")
    scoped = await get_health(targets=["src/auth/service.py"], only=["metrics"])
    dashboard = await get_health(only=["kpis"])
    for result in (scoped, dashboard):
        assert result["_meta"]["health_analysis"]["duplication"] == (
            "off: health.duplication.enabled is false"
        )

    config.write_text("health:\n  duplication:\n    enabled: true\n", encoding="utf-8")
    back_on = await get_health(only=["kpis"])
    assert "duplication" not in back_on["_meta"]["health_analysis"]
    drop = ("timing_ms",)
    sized = [
        len(json.dumps({k: v for k, v in r["_meta"].items() if k not in drop}, default=str))
        for r in (default, back_on)
    ]
    assert sized[0] == sized[1]
