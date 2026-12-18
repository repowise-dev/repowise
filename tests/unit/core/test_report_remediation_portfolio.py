"""The remediation portfolio: rows read from a seeded index, the disposition
quadrant, the heat map over the fixture, and the index-coverage section."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from repowise.core.report.model import ReportContext
from repowise.core.report.remediation.portfolio import (
    ACTIVE_FLOOR,
    activity_reference,
    assign_dispositions,
    component_axes,
    component_dispositions,
    coverage_for,
    heat_map,
    portfolio_row,
    unit_risk_level,
)

_NOW = datetime(2026, 10, 1, tzinfo=UTC)
_FIXTURE = Path(__file__).parents[2] / "fixtures" / "remediation" / "document_v1.json"


async def _seed(root: Path) -> None:
    """``api`` (Python: an at-risk fixed hotspot, a live key, a parse error) and
    ``web`` (Java), plus a Haskell file no symbol parser reads."""
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.models import (
        GitCommit,
        GitCommitFile,
        GitMetadata,
        GraphNode,
        HealthFileMetric,
        SecurityFinding,
    )

    (root / ".repowise").mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite+aiosqlite:///{(root / '.repowise' / 'wiki.db').as_posix()}")
    try:
        await init_db(engine)
        async with get_session(create_session_factory(engine)) as session:
            repo = await upsert_repository(session, name="shop", local_path=str(root))
            rid = repo.id
            nodes = [
                ("api/a.py", "python", False, 3, False),
                ("api/b.py", "python", True, 1, False),
                ("api/test_a.py", "python", False, 2, True),
                ("web/W.java", "java", False, 0, False),
                ("lib/x.hs", "haskell", False, 0, False),
            ]
            session.add_all(
                GraphNode(
                    repository_id=rid,
                    node_id=p,
                    node_type="file",
                    language=lang,
                    has_error=err,
                    symbol_count=n,
                    is_test=t,
                )
                for p, lang, err, n, t in nodes
            )
            session.add_all(
                [
                    GitMetadata(
                        repository_id=rid,
                        file_path="api/a.py",
                        is_hotspot=True,
                        prior_defect_count=2,
                        primary_owner_name="Alice",
                        primary_owner_email="alice@example.com",
                    ),
                    GitMetadata(
                        repository_id=rid,
                        file_path="api/b.py",
                        primary_owner_name="Bob",
                        primary_owner_email="bob@example.com",
                    ),
                    GitMetadata(
                        repository_id=rid,
                        file_path="web/W.java",
                        primary_owner_name="Alice",
                        primary_owner_email="alice@example.com",
                    ),
                ]
            )
            session.add_all(
                [
                    HealthFileMetric(repository_id=rid, file_path="api/a.py", score=3.0, nloc=100),
                    HealthFileMetric(repository_id=rid, file_path="api/b.py", score=9.0, nloc=100),
                    HealthFileMetric(repository_id=rid, file_path="web/W.java", score=8.0, nloc=50),
                    HealthFileMetric(
                        repository_id=rid,
                        file_path="api/test_a.py",
                        score=2.0,
                        nloc=40,
                        is_test=True,
                    ),
                ]
            )
            # A keyword match is worth a look, not a critical risk: never counted.
            session.add(
                SecurityFinding(
                    repository_id=rid,
                    file_path="web/W.java",
                    kind="hardcoded_secret",
                    severity="high",
                    line_number=2,
                    commit_sha="",
                    snippet='String password = "s3cr3t-Value-99";',
                )
            )
            session.add(
                SecurityFinding(
                    repository_id=rid,
                    file_path="api/b.py",
                    kind="aws_access_key",
                    severity="high",
                    line_number=3,
                    commit_sha="",
                    snippet='key = "AKIAQ2W3E4R5T6Y7U8I9"',
                )
            )
            commits = [("Alice", "api/a.py"), ("Bob", "api/a.py"), ("Alice", "web/W.java")]
            for i, (who, path) in enumerate(commits):
                sha = f"{i:040d}"
                session.add(
                    GitCommit(
                        repository_id=rid,
                        sha=sha,
                        author_name=who,
                        author_email=f"{who.lower()}@example.com",
                        committed_at=_NOW - timedelta(days=i),
                    )
                )
                session.add(GitCommitFile(repository_id=rid, sha=sha, file_path=path))
    finally:
        await engine.dispose()


@pytest.fixture
async def ctx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.models import Repository

    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    root = (tmp_path / "shop").resolve()
    await _seed(root)
    engine = create_engine(f"sqlite+aiosqlite:///{(root / '.repowise' / 'wiki.db').as_posix()}")
    async with get_session(create_session_factory(engine)) as session:
        repo = (await session.execute(Repository.__table__.select())).first()
        yield ReportContext(session, repo.id, root, alias="shop")
    await engine.dispose()


# ---------------------------------------------------------------------------
# Portfolio row and component axes (seeded index)
# ---------------------------------------------------------------------------


async def test_portfolio_row_reads_production_health_risks_and_activity(ctx):
    row = await portfolio_row(ctx)
    assert row["repo"] == "shop"
    # Production only: the test file (score 2.0) is in no figure.
    assert row["nloc"] == 250
    assert row["health"] == {"avg": 6.4, "hotspot": 3.0, "worst": 3.0}
    assert row["at_risk_share"] == 0.4 and row["scored_nloc"] == 250
    assert row["critical_risks"] == {
        "live_secrets": 1,
        "reached_advisories": None,  # no advisory file imported
        "at_risk_hotspots_fixed": 1,
    }
    assert row["activity_90d"] == {"commits": 3, "authors": 2}
    assert row["test_reach"]["basis"] in ("inferred", "unresolved")
    assert row["bus_factor_1_critical"] == 0
    assert row["files"] == 5 and row["languages"][0] == "python"
    assert row["disposition"] is None and row["criticality"] is None
    assert row["coverage_caveat"] == "1 of 5 files did not parse cleanly"


async def test_an_answered_key_is_no_open_risk(ctx):
    from repowise.core.report.first_look.marks import mark_item
    from repowise.core.report.remediation.model import unit_id
    from repowise.core.report.remediation.units import open_secrets

    found = await open_secrets(ctx)
    path, kind = key = ("api/b.py", "aws_access_key")
    assert found[key] == 1  # distinct credentials, not finding rows
    uid = unit_id("shop", "security", kind, f"{path}:{kind}")
    await mark_item(ctx.session, ctx.repository_id, uid, "ack", reason="x", repo_root=ctx.repo_root)
    assert key not in await open_secrets(ctx)
    assert (await portfolio_row(ctx))["critical_risks"]["live_secrets"] == 0


async def test_component_axes_attribute_risks_and_commits_to_their_component(ctx):
    axes = {a["component"]: a for a in await component_axes(ctx)}
    assert axes["api"]["activity_90d"] == {"commits": 2, "authors": 2}
    assert axes["api"]["health"] == {"avg": 6.0, "hotspot": 3.0}
    assert axes["api"]["live_risks"] == 2
    assert axes["web"]["live_risks"] == 0
    out = component_dispositions("shop", list(axes.values()))
    # lib has history but no score: it counts toward the median (2, 1, 0 -> 1) and gets
    # none. A median of 1 is under the weekly floor, so no component is active.
    assert out["api"]["disposition"] == "contain"
    assert out["web"]["disposition"] == "leave"
    assert "above the estate median of 1" in out["api"]["basis"]
    assert out["lib"]["disposition"] is None


async def test_coverage_for_reports_blind_spots_and_unrecorded_ones(ctx):
    cov = await coverage_for(ctx)
    assert cov["files"] == 5
    assert cov["parse_errors"] == 1 and cov["parse_error_files"] == ["api/b.py"]
    assert cov["zero_symbol_files"] == 1  # web/W.java; lib/x.hs has no parser at all
    assert cov["not_parsed"] == {"languages": ["haskell"], "files": 1}
    assert cov["languages_without_health"] == ["haskell"]
    assert "java" in cov["dead_code_preview"]
    assert cov["coverage_report"]["ingested"] is False
    assert cov["advisories"]["imported"] is False
    assert cov["excluded"]["by_type"]["basis"] == "unresolved"
    assert cov["mainframe_links"] is None


async def test_index_coverage_section_registers_for_assessment_and_estate(ctx):
    from repowise.core.report.build import available_sections

    assessment = dict(available_sections("assessment"))
    estate = dict(available_sections("estate"))
    assert "index-coverage" in assessment and "estate-index-coverage" in estate
    checks = {c["name"]: c for c in await assessment["index-coverage"].collect(ctx)}
    assert checks["index-coverage"]["basis"] == "measured"
    assert checks["index-coverage:coverage-report"]["score"] == -1  # unresolved, never low
    assert checks["index-coverage:advisories"]["basis"] == "unresolved"
    assert "haskell" in " ".join(checks["index-coverage:claims"]["details"])


async def test_estate_index_coverage_has_one_line_per_member(tmp_path, monkeypatch):
    from repowise.core.report.build import collect_workspace
    from repowise.core.report.model import WorkspaceReportContext
    from repowise.core.report.sections.index_coverage import collect_estate

    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    ws = tmp_path.resolve() / "ws"
    await _seed(ws / "shop")
    (ws / ".repowise-workspace.yaml").write_text(
        "version: 1\nrepos:\n  - path: shop\n    alias: shop\n  - path: docs\n    alias: docs\n",
        encoding="utf-8",
    )
    ctx = WorkspaceReportContext(ws, repos=[{"alias": "shop"}, {"alias": "docs", "indexed": False}])
    (item,) = await collect_estate(ctx)
    assert item["basis"] == "measured" and item["reason"] == "1 of 1 repo(s) read have a blind spot"
    assert item["details"][0].startswith(
        "shop: 1 file(s) with parse errors; no symbol parser: haskell"
    )
    assert "not indexed: docs" in item["details"]
    (entry,) = await collect_workspace(ctx, [("estate-index-coverage", _estate_section())])
    assert str(ws) not in json.dumps(entry)


def _estate_section():
    from repowise.core.report.build import available_sections

    return dict(available_sections("estate"))["estate-index-coverage"]


async def test_assessment_renders_with_the_index_coverage_section(ctx):
    from repowise.core.report.build import assemble, available_sections, collect_repo
    from repowise.core.report.render import render_markdown

    picked = [s for s in available_sections("assessment") if s[0] == "index-coverage"]
    doc = assemble({"kind": "repo", "name": "shop"}, [await collect_repo(ctx, picked)])
    text = render_markdown(doc)
    assert "What the analysis could not see" in text
    assert str(ctx.repo_root) not in json.dumps(doc)


# ---------------------------------------------------------------------------
# Dispositions (pure)
# ---------------------------------------------------------------------------


def _row(repo, commits, hotspot=None, avg=7.5, **extra):
    return {
        "repo": repo,
        "activity_90d": None if commits is None else {"commits": commits, "authors": 1},
        "health": {"avg": avg, "hotspot": hotspot, "worst": 1.0},
        "critical_risks": extra.pop("risks", {}),
        **extra,
    }


def test_quadrant_against_the_estate_median():
    rows = [
        _row("a", 120, hotspot=4.7),
        _row("b", 8, avg=8.8),
        _row("c", 50, avg=8.1),
        _row("d", 2, avg=5.9),
    ]
    assign_dispositions(rows)
    assert [r["disposition"] for r in rows] == ["invest", "leave", "maintain", "contain"]
    assert "the estate median of 29" in rows[0]["disposition_basis"]
    assert "hotspot health 4.7 below 7" in rows[0]["disposition_basis"]
    assert "average health (no scored hotspot) 8.8" in rows[1]["disposition_basis"]


def test_single_repo_uses_the_weekly_floor():
    assert activity_reference([40]) == (float(ACTIVE_FLOOR), "the floor of 13 (one a week)")
    busy, quiet = [_row("solo", 40, hotspot=5.0)], [_row("solo", 5, hotspot=5.0)]
    assign_dispositions(busy)
    assign_dispositions(quiet)
    assert busy[0]["disposition"] == "invest"
    assert quiet[0]["disposition"] == "contain"


def test_a_zero_median_falls_back_to_the_floor_and_zero_commits_is_quiet():
    rows = [_row("a", 0), _row("b", 0), _row("c", 20, hotspot=8.0)]
    assign_dispositions(rows)
    assert [r["disposition"] for r in rows] == ["leave", "leave", "maintain"]


def test_declared_critical_with_live_risks_moves_quiet_to_invest():
    risky = _row("core", 1, avg=9.0, criticality="critical", risks={"live_secrets": 1})
    calm = _row("core2", 1, avg=9.0, criticality="critical", risks={"live_secrets": 0})
    rows = [risky, calm, _row("busy", 90), _row("busier", 95)]
    assign_dispositions(rows)
    assert risky["disposition"] == "invest"
    assert (
        "declared criticality critical with 1 critical risk(s) open" in risky["disposition_basis"]
    )
    assert calm["disposition"] == "leave"


def test_the_quadrant_is_the_measured_cell_whatever_the_disposition():
    risks = {"live_secrets": 1, "reached_advisories": None}
    core = _row("core", 1, avg=9.0, criticality="critical", risks=risks)
    rows = [core, _row("busy", 90), _row("busier", 95), _row("new", None)]
    assign_dispositions(rows, {"busy": "leave"})
    assert [r["quadrant"] for r in rows] == ["leave", "maintain", "maintain", None]
    assert [r["disposition"] for r in rows] == ["invest", "leave", "maintain", None]


def test_profile_override_wins_and_is_recorded():
    rows = [_row("a", 120, hotspot=4.7), _row("b", 8)]
    assign_dispositions(rows, {"a": "contain"})
    assert rows[0]["disposition"] == "contain"
    assert rows[0]["disposition_basis"].endswith(
        "set to contain by the sizing profile (measured: invest)"
    )
    with pytest.raises(ValueError):
        assign_dispositions(rows, {"a": "retire"})


def test_missing_history_or_health_leaves_no_disposition():
    rows = [_row("a", None), _row("b", 10, hotspot=None, avg=None)]
    assign_dispositions(rows)
    assert rows[0]["disposition"] is None and "no git history" in rows[0]["disposition_basis"]
    assert rows[1]["disposition"] is None and "health score" in rows[1]["disposition_basis"]


def test_component_overrides_are_keyed_repo_slash_component():
    axes = [
        {
            "component": "loans",
            "activity_90d": {"commits": 30},
            "health": {"avg": 6.0, "hotspot": None},
        },
        {
            "component": "fees",
            "activity_90d": {"commits": 2},
            "health": {"avg": 9.0, "hotspot": None},
        },
    ]
    out = component_dispositions("lending", axes, {"lending/fees": "invest"})
    assert out["loans"]["disposition"] == "invest"
    assert out["fees"]["disposition"] == "invest" and "(measured: leave)" in out["fees"]["basis"]


# ---------------------------------------------------------------------------
# Heat map (pure, over the fixture)
# ---------------------------------------------------------------------------


def _fixture() -> dict:
    return json.loads(_FIXTURE.read_text(encoding="utf-8"))


def test_heat_map_over_the_fixture_in_size_points():
    hm = heat_map(_fixture())
    assert hm["by"] == "repo" and hm["measure"] == "size_points"
    assert hm["rows"] == ["lending", "portal"]
    assert hm["columns"] == ["security", "dependencies", "complexity", "dead-code", "tests"]
    assert hm["cells"]["lending"]["complexity"] == {"value": 4, "level": "high", "packages": 1}
    assert hm["cells"]["lending"]["security"]["level"] == "critical"
    assert hm["cells"]["portal"]["dependencies"]["value"] == 1


def test_heat_map_uses_hours_when_sized_and_components_for_one_repo():
    doc = _fixture()
    doc["packages"] = [p for p in doc["packages"] if p["repo"] == "lending"]
    for i, pkg in enumerate(doc["packages"]):
        pkg["effort"]["hours"] = [i + 1.0, i + 2.0, i + 4.0]
    held = {u for p in doc["packages"] for u in p["units"]}
    for unit in doc["units"]:
        if unit["id"] in held:
            unit["effort"] = {"hours": [1.0, 1.0, 1.0]}
    hm = heat_map(doc)
    assert hm["by"] == "component" and hm["measure"] == "hours"
    assert hm["rows"] == ["loans", "payments"]
    cell = hm["cells"]["loans"]["complexity"]
    assert cell["value"] == 5.0 and cell["range"] == [4.0, 7.0]


def test_unit_risk_levels():
    assert unit_risk_level({"theme": "dependencies"}) == "critical"
    assert (
        unit_risk_level({"theme": "complexity", "facts": {"hotspot": True, "fix_count_6m": 2}})
        == "high"
    )
    assert unit_risk_level({"theme": "complexity", "facts": {"fix_count_6m": 1}}) == "medium"
    assert unit_risk_level({"theme": "dead-code", "facts": {}}) == "low"


def test_fixture_portfolio_still_validates_after_dispositions():
    from repowise.core.report.remediation.model import validate

    doc = _fixture()
    rows = copy.deepcopy(doc["portfolio"])
    assign_dispositions(rows)
    assert [r["disposition"] for r in rows] == ["invest", "leave"]
    doc["portfolio"] = rows
    assert validate(doc) == []


def test_a_median_below_the_floor_never_makes_a_quiet_estate_active():
    rows = [_row("a", 4, hotspot=5.0), _row("b", 4, hotspot=8.0), _row("c", 2, avg=8.0)]
    assign_dispositions(rows)
    assert [r["disposition"] for r in rows] == ["contain", "leave", "leave"]
    assert (
        "the floor of 13 (one a week), above the estate median of 4"
        in (rows[0]["disposition_basis"])
    )


def test_invest_needs_open_work_and_a_risky_leave_asks_for_a_review():
    busy = _row("busy", 40, hotspot=5.0)
    risky = _row("risky", 0, avg=7.6, at_risk_share=0.31)
    calm = _row("calm", 0, avg=9.0, at_risk_share=0.05)
    assign_dispositions([busy, risky, calm], open_units={"busy": 0, "risky": 2})
    assert busy["disposition"] == "maintain" and busy["quadrant"] == "invest"
    assert "nothing in the backlog to invest in" in busy["disposition_basis"]
    assert risky["disposition"] == "leave"
    assert (
        "31% of scored code is at risk, so review its business criticality"
        in (risky["disposition_basis"])
    )
    assert "review" not in calm["disposition_basis"]


async def test_languages_no_analysis_covers_read_as_not_analysed_never_zero(ctx, monkeypatch):
    from repowise.core.persistence.crud.analysis import dead_code as crud
    from repowise.core.report.index_coverage import not_analysed
    from repowise.core.report.sections import reach

    async def cobol_only(_session, _repo_id):
        return ["cobol", "jcl"]

    monkeypatch.setattr(crud, "production_file_languages", cobol_only)
    assert await not_analysed(ctx, "dead_code") == "not analysed for COBOL"
    row = await portfolio_row(ctx)
    assert row["test_reach"] == {
        "pct": None,
        "basis": "unresolved",
        "reason": "not analysed for COBOL",
    }
    (check,) = await reach.collect(ctx)
    assert check["basis"] == "unresolved"
    assert check["reason"].startswith("not analysed for COBOL")


async def test_a_language_with_a_test_convention_keeps_its_figures(ctx):
    from repowise.core.report.index_coverage import not_analysed

    assert await not_analysed(ctx, "dead_code") is None
    assert (await portfolio_row(ctx))["test_reach"]["basis"] != "unresolved"


def test_heat_map_counts_size_points_when_any_unit_has_no_hours():
    doc = _fixture()
    doc["packages"] = [p for p in doc["packages"] if p["repo"] == "lending"]
    for pkg in doc["packages"]:
        pkg["effort"]["hours"] = [1.0, 2.0, 3.0]  # package hours over units with none
    assert heat_map(doc)["measure"] == "size_points"


def test_the_summary_names_the_heat_maps_largest_row_and_the_largest_component():
    from repowise.core.report.remediation.render import render_markdown

    doc = _fixture()
    doc["packages"] = [p for p in doc["packages"] if p["repo"] == "lending"]
    by_id = {p["id"]: p for p in doc["packages"]}
    outside = ("wp-lending-loans-tests", "wp-lending-loans-complexity")
    for pid in outside:
        by_id[pid]["component"] = None
    for unit in doc["units"]:
        if any(unit["id"] in by_id[pid]["units"] for pid in outside):
            unit["component"] = None
    by_id["wp-lending-loans-dead-code"]["effort"]["size_points"] = 2
    hm = heat_map(doc)
    assert (
        sum(hm["cells"]["code outside any component"][t]["value"] for t in ("tests", "complexity"))
        == 6
    )
    text = render_markdown(doc)
    assert "67% of the effort in size points sits in code outside any component." in text
    assert "The largest named component is loans, at 22%." in text


def test_a_disposition_missing_evidence_says_it_is_provisional() -> None:
    from repowise.core.report.remediation.portfolio import assign_dispositions

    rows = [
        {
            "repo": "legacy",
            "activity_90d": {"commits": 1, "authors": 1},
            "health": {"avg": 8.0, "hotspot": None, "worst": 2.0},
            "at_risk_share": 0.1,
            "critical_risks": {"at_risk_hotspots_fixed": 2},
            "test_reach": {"basis": "unresolved", "reason": "not analysed for COBOL"},
        }
    ]
    assign_dispositions(rows, open_units={"legacy": 0})
    basis = rows[0]["disposition_basis"]
    assert "provisional: test reach not analysed for COBOL" in basis
    assert "2 at-risk hotspot(s) with no unit sized" in basis
