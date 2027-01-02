"""Unit tests for repowise MCP server tools.

Tests all 9 MCP tools using an in-memory SQLite database with pre-populated
test data, mirroring the conftest pattern from the REST API tests.
"""

from __future__ import annotations

import pytest


@pytest.mark.asyncio
async def test_get_dead_code(setup_mcp):
    from repowise.server.mcp_server import get_dead_code

    result = await get_dead_code()
    assert result["summary"]["total_findings"] == 3
    # dc1 is stored safe but is a whole file, so it reads as review-only.
    assert result["summary"]["safe_to_delete_count"] == 1

    # Engine bands (0.7 / 0.5): dc1 (0.9) + dc2 (0.7) high, dc3 (0.5) medium
    tiers = result["tiers"]
    assert tiers["high"]["count"] == 2
    assert tiers["medium"]["count"] == 1
    assert tiers["low"]["count"] == 0

    # High tier findings sorted by confidence desc
    high_findings = tiers["high"]["findings"]
    assert high_findings[0]["confidence"] >= high_findings[1]["confidence"] >= 0.7
    assert high_findings[0]["kind"] == "unreachable_file"
    assert high_findings[0]["safe_to_delete"] is False

    # Impact estimate present
    assert result["impact"]["total_lines_reclaimable"] > 0


@pytest.mark.asyncio
async def test_get_dead_code_summary_says_what_it_counts(setup_mcp):
    from repowise.server.mcp_server import get_dead_code

    plain = (await get_dead_code())["summary"]
    assert "filtered_findings" in plain["scope"]
    assert "filters" not in plain  # defaults are not echoed

    # A filter that keeps nothing: the totals still count every open finding,
    # and the summary names the filters that emptied the tiers.
    result = await get_dead_code(directory="src/db", min_confidence="high")
    summary = result["summary"]
    assert summary["total_findings"] == 3
    assert summary["filtered_findings"] == 0
    assert summary["filters"] == {"directory": "src/db", "min_confidence": 0.7}
    assert summary["scope"] == plain["scope"]


@pytest.mark.asyncio
async def test_get_dead_code_safe_only(setup_mcp):
    from repowise.server.mcp_server import get_dead_code

    result = await get_dead_code(safe_only=True)
    for tier_data in result["tiers"].values():
        for f in tier_data["findings"]:
            assert f["safe_to_delete"] is True
    # A deletion-ready finding exists, so there is no empty view to explain.
    assert "safe_only_note" not in result["summary"]


@pytest.mark.asyncio
async def test_get_dead_code_by_kind(setup_mcp):
    from repowise.server.mcp_server import get_dead_code

    result = await get_dead_code(kind="unreachable_file", min_confidence=0.0)
    for tier_data in result["tiers"].values():
        for f in tier_data["findings"]:
            assert f["kind"] == "unreachable_file"


@pytest.mark.asyncio
async def test_get_dead_code_low_confidence(setup_mcp):
    from repowise.server.mcp_server import get_dead_code

    result = await get_dead_code(min_confidence=0.0)
    total = sum(t["count"] for t in result["tiers"].values())
    assert total == 3  # All 3 findings included


@pytest.mark.asyncio
async def test_get_dead_code_tier_filter(setup_mcp):
    from repowise.server.mcp_server import get_dead_code

    result = await get_dead_code(tier="high")
    assert "high" in result["tiers"]
    assert "medium" not in result["tiers"]
    assert "low" not in result["tiers"]
    assert result["tiers"]["high"]["count"] == 2


@pytest.mark.asyncio
async def test_get_dead_code_group_by_directory(setup_mcp):
    from repowise.server.mcp_server import get_dead_code

    result = await get_dead_code(group_by="directory", min_confidence=0.0)
    assert "by_directory" in result
    dirs = result["by_directory"]
    assert len(dirs) >= 1
    # Each dir entry has count, lines, safe_count
    for d in dirs:
        assert "directory" in d
        assert "count" in d
        assert "lines" in d


@pytest.mark.asyncio
async def test_get_dead_code_group_by_owner(setup_mcp):
    from repowise.server.mcp_server import get_dead_code

    result = await get_dead_code(group_by="owner", min_confidence=0.0)
    assert "by_owner" in result
    owners = result["by_owner"]
    assert len(owners) >= 1
    owner_names = [o["owner"] for o in owners]
    assert "Bob" in owner_names  # Bob owns dc2 + dc3


class _EveryFileConsumed:
    def has_cross_repo_consumers(self, repo_alias, file_path):
        return [{"repo": "web"}]

    def get_repos_depending_on(self, repo_alias):
        return ["web"]

    def get_package_consumers(self, repo_alias):
        return []

    def get_contract_links_as_provider(self, repo_alias, file_path):
        return []


@pytest.mark.asyncio
async def test_cross_repo_cut_reaches_summary_and_rollups(setup_mcp, monkeypatch):
    from repowise.server.mcp_server import get_dead_code, tool_dead_code

    monkeypatch.setattr(
        tool_dead_code, "_cross_repo_cut", lambda alias: {"lookup": _EveryFileConsumed(), "alias": alias}
    )

    result = await get_dead_code(group_by="directory", min_confidence=0.0)
    summary = result["summary"]
    # The safe counts agree with the tiers: a consumed finding is never safe.
    assert summary["total_findings"] == 3
    assert summary["safe_to_delete_count"] == 0
    assert summary["deletable_lines"] == 0
    assert all(d["safe_count"] == 0 for d in result["by_directory"])
    assert not any(f["safe_to_delete"] for t in result["tiers"].values() for f in t["findings"])

    # The cut empties a safe-only view, and the summary says why.
    safe = await get_dead_code(safe_only=True)
    assert safe["summary"]["filtered_findings"] == 0
    assert "safe_only_note" in safe["summary"]


class _EveryFileCalled(_EveryFileConsumed):
    def get_contract_links_as_provider(self, repo_alias, file_path):
        return [{"consumer_repo": "web"}]


@pytest.mark.asyncio
async def test_the_default_floor_reads_the_cut_confidence(setup_mcp, monkeypatch):
    from repowise.server.mcp_server import get_dead_code, tool_dead_code

    monkeypatch.setattr(
        tool_dead_code, "_cross_repo_cut", lambda alias: {"lookup": _EveryFileCalled(), "alias": alias}
    )

    # 0.9 / 0.7 / 0.5 cut to 0.27 / 0.21 / 0.15: none clears 0.5.
    result = await get_dead_code()
    assert not any(t["findings"] for t in result["tiers"].values())
    assert result["summary"]["filtered_findings"] == 0
    assert result["summary"]["total_findings"] == 0
    assert result["summary"]["need_a_look"] == 3
    low = await get_dead_code(min_confidence="low")
    assert [f["confidence"] for f in low["tiers"]["low"]["findings"]] == [0.27, 0.21, 0.15]


@pytest.mark.asyncio
async def test_get_dead_code_names_a_directory_it_does_not_know(setup_mcp):
    """A directory with no indexed file is an error, never an empty clean list."""
    from repowise.server.mcp_server import get_dead_code

    missing = await get_dead_code(directory="packages/does-not-exist")
    assert "summary" not in missing
    assert "packages/does-not-exist" in missing["error"]

    # An indexed directory with nothing dead, and an unreachable file's
    # directory that has no graph node, both still answer.
    assert (await get_dead_code(directory="tests"))["summary"]["filtered_findings"] == 0
    assert (await get_dead_code(directory="src/legacy"))["summary"]["filtered_findings"] == 1


@pytest.mark.asyncio
async def test_get_dead_code_headline_counts_shown_and_withheld(setup_mcp):
    """The first line says how many findings are shown and how many were held back."""
    from repowise.server.mcp_server import get_dead_code

    result = await get_dead_code()
    assert next(iter(result)) == "headline"
    assert result["headline"].startswith("3 shown")

    one = await get_dead_code(limit=1, tier="high")
    assert one["headline"].startswith("1 shown of 2 matching")


def test_dead_code_headline_names_withheld_kinds():
    from repowise.server.mcp_server.tool_dead_code import _headline

    summary = {
        "withheld_types": {"unused_internal": {"count": 2, "status": "hidden"}},
    }
    tiers = {name: {"count": 0, "findings": []} for name in ("high", "medium", "low")}
    assert _headline(summary, tiers) == (
        "0 shown, 2 withheld (unused_internal; see summary.withheld_types)."
    )


@pytest.mark.asyncio
async def test_get_dead_code_lists_no_private_symbols_by_default(setup_mcp):
    """``unused_internal`` measured almost all false: never listed unless asked."""
    from repowise.server.mcp_server import get_dead_code

    result = await get_dead_code()
    kinds = {f["kind"] for t in result["tiers"].values() for f in t["findings"]}
    assert "unused_internal" not in kinds


def test_basis_lists_only_languages_with_material_guesses():
    """The shared note lives in the tool description; the table warns where it matters."""
    from repowise.server.mcp_server._basis import NO_EDGES_NOTE, RESOLVED_NOTE
    from repowise.server.mcp_server.tool_dead_code import _attach_resolution_basis

    def entry(language, share, note=RESOLVED_NOTE, edges=10):
        return {
            "language": language,
            "resolved_call_edges": edges,
            "guessed_share": share,
            "unresolved_call_sites": None,
            "note": note,
        }

    summary: dict = {}
    _attach_resolution_basis(
        summary,
        [
            entry("cpp", 0.46),
            entry("java", 0.1),
            entry("python", 0.09),
            entry("go", 0.0),
            entry("ruby", None, NO_EDGES_NOTE, 0),
        ],
    )
    assert "call_resolution_note" not in summary
    assert summary["call_resolution_basis"] == [
        {"language": "cpp", "resolved_call_edges": 10, "guessed_share": 0.46},
        {"language": "java", "resolved_call_edges": 10, "guessed_share": 0.1},
        {
            "language": "ruby",
            "resolved_call_edges": 0,
            "guessed_share": None,
            "note": NO_EDGES_NOTE,
        },
    ]

    clean: dict = {}
    _attach_resolution_basis(clean, [entry("python", 0.02), entry("typescript", 0.01)])
    assert clean == {}


@pytest.mark.asyncio
async def test_list_rows_leave_detail_to_the_lookup_by_id(setup_mcp):
    from repowise.core.analysis.dead_code.serving import DETAIL_FIELDS
    from repowise.server.mcp_server import get_dead_code

    listed = await get_dead_code()
    rows = [f for t in listed["tiers"].values() for f in t["findings"]]
    assert rows
    for row in rows:
        assert not set(DETAIL_FIELDS) & set(row), row
        assert {"id", "kind", "file_path", "confidence", "lines", "safe_to_delete"} <= set(row)

    export = next(r for r in rows if r["symbol_name"] == "deprecated_login")
    found = await get_dead_code(finding_id=export["id"])
    assert found["resolved"] is True
    detail = found["finding"]
    assert detail["status"] == "open"
    assert detail["symbol_kind"] == "function"
    assert detail["age_days"] == 120
    assert detail["repository"]


@pytest.mark.asyncio
async def test_default_page_is_ten_per_tier(setup_mcp, session):
    from sqlalchemy import select

    from repowise.core.persistence.models import DeadCodeFinding, Repository
    from repowise.server.mcp_server import get_dead_code
    from tests.unit.server.mcp.conftest import _NOW

    rid = (await session.execute(select(Repository.id))).scalars().first()
    for n in range(12):
        session.add(
            DeadCodeFinding(
                id=f"many{n}",
                repository_id=rid,
                kind="unused_export",
                file_path="src/db/models.py",
                symbol_name=f"Unused{n}",
                symbol_kind="class",
                confidence=0.5,
                reason="Exported but no external callers found",
                lines=5,
                safe_to_delete=False,
                status="open",
                analyzed_at=_NOW,
            )
        )
    await session.commit()

    medium = (await get_dead_code())["tiers"]["medium"]
    assert medium["count"] == 13
    assert len(medium["findings"]) == 10
    assert len((await get_dead_code(limit=20))["tiers"]["medium"]["findings"]) == 13


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["resolved", "false_positive", "acknowledged"])
async def test_a_triaged_finding_still_resolves_by_id(setup_mcp, session, status):
    from repowise.core.persistence.crud.analysis.dead_code import update_dead_code_status
    from repowise.server.mcp_server import get_dead_code

    listed = await get_dead_code()
    row = next(
        f for t in listed["tiers"].values() for f in t["findings"] if f["symbol_name"] == "OldModel"
    )
    await update_dead_code_status(session, "dc3", status, note="kept for the migration")
    await session.commit()

    assert "OldModel" not in {
        f.get("symbol_name")
        for t in (await get_dead_code())["tiers"].values()
        for f in t["findings"]
    }
    for asked in (row["id"], "dc3"):
        found = await get_dead_code(finding_id=asked)
        assert found["resolved"] is True, asked
        assert found["finding"]["status"] == status
        assert found["finding"]["note"] == "kept for the migration"


@pytest.mark.asyncio
async def test_a_complete_list_says_what_was_not_judged(setup_mcp):
    """A list holding every match can read as exhaustive, so it names the code
    no pass judged; a list cut by the limit does not need to."""
    from repowise.server.mcp_server import get_dead_code

    result = await get_dead_code()
    assert list(result)[:2] == ["headline", "coverage"]
    assert result["coverage"].startswith("Judged for Python:")
    assert "constants and exports of entry-point files" in result["coverage"]
    # The registry withholds unused_internal even when asked for, so no
    # switch is offered for private symbols.
    assert result["coverage"].endswith("; other private symbols are withheld.")
    assert (await get_dead_code(include_internals=True))["coverage"] == result["coverage"]
    assert "coverage" not in await get_dead_code(limit=1)


@pytest.mark.asyncio
async def test_production_code_no_pass_judges_is_named_beside_the_count(setup_mcp, session):
    """A COBOL file adds no finding and no zero: the headline, the summary and
    the coverage line name it as not judged, with its file count."""
    from sqlalchemy import select

    from repowise.core.persistence.models import GraphNode, Repository
    from repowise.server.mcp_server import get_dead_code

    before = await get_dead_code()
    assert "not_judged" not in before["summary"]
    rid = (await session.execute(select(Repository.id))).scalars().first()
    session.add(GraphNode(repository_id=rid, node_id="batch/PAY.cbl", node_type="file", language="cobol"))
    await session.commit()

    result = await get_dead_code()
    assert result["summary"]["not_judged"] == {"cobol": 1}
    assert result["headline"].endswith("; not judged for COBOL (1 file).")
    assert "Not judged for COBOL (1 file" in result["coverage"]
    assert result["summary"]["total_findings"] == before["summary"]["total_findings"]


@pytest.mark.asyncio
async def test_a_failed_pass_is_not_served_as_a_clean_result(setup_mcp, session):
    from sqlalchemy import select

    from repowise.core.persistence.crud.repository import (
        stamp_analysis_failed,
        stamp_analysis_ran,
    )
    from repowise.core.persistence.models import Repository
    from repowise.server.mcp_server import get_dead_code

    clean = await get_dead_code()
    rid = (await session.execute(select(Repository.id))).scalars().first()
    await stamp_analysis_failed(session, rid, "dead_code")
    await session.commit()

    # The earlier run's rows still answer, under a headline that says they are not this run's.
    failed = await get_dead_code()
    assert failed["headline"].startswith(clean["headline"] + " Dead-code analysis did not finish")
    assert "`repowise init`" in failed["headline"]
    assert {k: v for k, v in failed.items() if k != "headline"} == {
        k: v for k, v in clean.items() if k != "headline"
    }

    # The next finished pass clears it.
    await stamp_analysis_ran(session, rid, "dead_code")
    await session.commit()
    assert (await get_dead_code())["headline"] == clean["headline"]


def test_unfinished_headline_names_the_workspace_repos():
    from repowise.server.mcp_server.tool_dead_code import _headline

    tiers = {"high": {"findings": [], "count": 0}}
    assert _headline({}, tiers) == "0 shown."
    assert "last index run for api, web, so" in _headline({}, tiers, unfinished=["api", "web"])


@pytest.mark.asyncio
async def test_what_needs_a_look_is_counted_and_listed_on_request(setup_mcp, session):
    from sqlalchemy import update

    from repowise.core.persistence.models import DeadCodeFinding
    from repowise.server.mcp_server import get_dead_code

    assert "need_a_look" not in (await get_dead_code())["summary"]

    await session.execute(update(DeadCodeFinding).values(confidence=0.4))
    await session.commit()

    result = await get_dead_code()
    assert result["summary"]["total_findings"] == 0
    assert result["summary"]["need_a_look"] == 3
    assert all(t["count"] == 0 for t in result["tiers"].values())
    # An empty list is no all-clear.
    assert "3 less certain, for review: min_confidence=0.4" in result["headline"]
    assert "3 less certain, for review" in result["impact"]["recommendation"]

    for asked in ({"min_confidence": 0.4}, {"tier": "low"}, {"min_confidence": "low"}):
        shown = await get_dead_code(**asked)
        assert shown["tiers"]["low"]["count"] == 3, asked
        assert "less certain" not in shown["headline"]


async def test_a_call_for_everything_is_not_told_to_ask_for_it(setup_mcp, session):
    from sqlalchemy import update

    from repowise.core.persistence.models import DeadCodeFinding
    from repowise.server.mcp_server import get_dead_code

    await session.execute(update(DeadCodeFinding).values(confidence=0.4))
    await session.commit()
    for asked in ({"min_confidence": 0.4}, {"tier": "low"}):
        result = await get_dead_code(directory="tests", **asked)
        assert "less certain" not in result["impact"]["recommendation"], asked
