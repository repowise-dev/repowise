"""Unit tests for repowise MCP server tools.

Tests all 9 MCP tools using an in-memory SQLite database with pre-populated
test data, mirroring the conftest pattern from the REST API tests.
"""

from __future__ import annotations

import importlib
import json

import pytest


@pytest.mark.asyncio
async def test_get_risk_single_target(setup_mcp):
    from repowise.server.mcp_server import get_risk

    result = await get_risk(["src/auth/service.py"], include=["graph", "churn"])
    targets = result["targets"]
    assert "src/auth/service.py" in targets
    t = targets["src/auth/service.py"]
    assert t["hotspot_score"] == 0.92
    assert t["dependents_count"] >= 1  # middleware imports it
    assert len(t["co_change_partners"]) == 2
    assert t["primary_owner"] == "Alice"
    assert "owner_pct" not in t  # detailed owner metrics require include=["owners"]
    assert "risk_summary" in t
    # churn_percentile=0.92 and is_hotspot → named as a rank, not a bare percentage
    assert "churn hotspot, top 8% (" in t["risk_summary"]
    assert "hotspot score" not in t["risk_summary"]

    # include=["owners"] opt-in adds owner_pct
    owners_result = await get_risk(["src/auth/service.py"], include=["owners"])
    assert owners_result["targets"]["src/auth/service.py"]["owner_pct"] == 0.65

    # Trend: 30d=3, 90d=8 → baseline_rate=0.083, recent=0.1 → stable
    assert t["trend"] in ("increasing", "stable", "decreasing")

    # Risk type: churn_percentile=0.92, no fix keywords → churn-heavy
    assert t["risk_type"] == "churn-heavy"

    # Impact surface: middleware.py depends on service.py
    assert len(t["impact_surface"]) >= 1
    impact_files = [s["file_path"] for s in t["impact_surface"]]
    assert "src/auth/middleware.py" in impact_files
    # Each entry has pagerank and is_entry_point
    for s in t["impact_surface"]:
        assert "pagerank" in s
        assert "is_entry_point" in s


@pytest.mark.asyncio
async def test_get_risk_multiple_targets(setup_mcp):
    from repowise.server.mcp_server import get_risk

    result = await get_risk(["src/auth/service.py", "src/db/models.py"], include=["churn"])
    targets = result["targets"]
    assert len(targets) == 2
    # Both targets should have trend and risk_type
    for t in targets.values():
        assert "trend" in t
        assert "risk_type" in t


@pytest.mark.asyncio
async def test_get_risk_global_hotspots_exclude_targets(setup_mcp):
    from repowise.server.mcp_server import get_risk

    result = await get_risk(["src/auth/service.py", "src/db/models.py"], include=["hotspots"])
    # service.py is a hotspot but should NOT appear in global_hotspots
    for h in result["global_hotspots"]:
        assert h["file_path"] != "src/auth/service.py"


@pytest.mark.asyncio
async def test_get_risk_normalizes_target_path(setup_mcp):
    """#1279: git_metadata row lookup must survive non-POSIX target forms.

    Callers hand paths over with backslashes, a leading ``./``, or a trailing
    separator. get_risk matches git_metadata.file_path by exact equality, so
    each of these previously missed the row and reported the "no git metadata
    available" card (hotspot_score=0 / primary_owner=None / empty partners)
    even though the row exists.
    """
    from repowise.server.mcp_server import get_risk

    for target in ("src\\auth\\service.py", "./src/auth/service.py", "src/auth/service.py/"):
        result = await get_risk([target])
        # Response stays keyed by the caller's exact string.
        t = result["targets"][target]
        assert t["hotspot_score"] == 0.92, target
        assert t["primary_owner"] == "Alice", target
        assert len(t["co_change_partners"]) == 2, target
        assert "no git metadata available" not in t["risk_summary"], target
        # Trend: 30d=3, 90d=8 → stable.
        assert t["trend"] == "stable", target


@pytest.mark.asyncio
async def test_get_risk_repo_absolute_target_path(setup_mcp, tmp_path):
    """A repo-absolute target is made repo-relative before the lookup (#1279)."""
    from repowise.server.mcp_server import get_risk

    abs_target = str(tmp_path / "src" / "auth" / "service.py")
    result = await get_risk([abs_target])
    t = result["targets"][abs_target]
    assert t["hotspot_score"] == 0.92
    assert t["primary_owner"] == "Alice"
    assert len(t["co_change_partners"]) == 2


@pytest.mark.asyncio
async def test_get_risk_no_git_metadata(setup_mcp):
    from repowise.server.mcp_server import get_risk

    result = await get_risk(["src/auth/middleware.py"], include=["graph", "churn"])
    t = result["targets"]["src/auth/middleware.py"]
    assert t["hotspot_score"] == 0.0  # No git metadata for this file
    assert t["trend"] == "unknown"
    assert "risk_summary" in t
    # Impact surface and risk_type still computed from graph data
    assert "risk_type" in t
    assert "impact_surface" in t


@pytest.mark.parametrize(
    ("raw", "repo_root", "expected"),
    [
        ("src/auth/service.py", None, "src/auth/service.py"),
        ("src\\auth\\service.py", None, "src/auth/service.py"),
        ("./src/auth/service.py", None, "src/auth/service.py"),
        ("src/auth/service.py/", None, "src/auth/service.py"),
        ("src//auth//service.py", None, "src/auth/service.py"),
        (".github/workflows/ci.yml", None, ".github/workflows/ci.yml"),
        ("./.github/workflows/ci.yml", None, ".github/workflows/ci.yml"),
        (".claude/TRIAGE.md", None, ".claude/TRIAGE.md"),
        ("/tmp/test-repo/src/auth/service.py", "/tmp/test-repo", "src/auth/service.py"),
    ],
)
def test_normalize_target_path(raw, repo_root, expected):
    from repowise.server.mcp_server.tool_risk.assessment import normalize_target_path

    assert normalize_target_path(raw, repo_root=repo_root) == expected


@pytest.mark.asyncio
async def test_get_risk_stable_file(setup_mcp):
    from repowise.server.mcp_server import get_risk

    result = await get_risk(["src/db/models.py"], include=["churn"])
    t = result["targets"]["src/db/models.py"]
    # 0 commits in 30d and 90d → stable
    assert t["trend"] == "stable"
    # churn_percentile=0.15, dep_count=1, no fix keywords → stable
    assert t["risk_type"] == "stable"
    # In the sentence the word would read as the trend, which can differ.
    assert "stable" not in t["risk_summary"]


@pytest.mark.asyncio
async def test_get_risk_pr_directive_splits_test_breakage(pr_checkout):
    """PR mode keeps test files out of may_break; they join tests_to_run (#672)."""
    from repowise.server.mcp_server import get_risk

    # Pass changed_files to trigger PR mode + blast-radius directive.
    result = await get_risk(["src/auth/service.py"], changed_files=["src/auth/service.py"])
    directive = result["directive"]

    # middleware.py imports service.py → production breakage.
    assert "src/auth/middleware.py" in directive["may_break"]
    assert "src/auth/middleware.py" not in directive["tests_to_run"]

    # test_service.py imports service.py but is is_test=True → segmented out.
    assert "tests/test_service.py" in directive["tests_to_run"]
    assert "tests/test_service.py" not in directive["may_break"]
    assert "may_break_tests" not in directive

    # The savings estimator reads these lists by name; a rename that misses it
    # undercounts silently rather than raising.
    from repowise.server.mcp_server._savings.counterfactual import RISK_RELATED_FILE_KEYS

    assert set(RISK_RELATED_FILE_KEYS) <= set(directive)


@pytest.mark.asyncio
async def test_get_risk_pr_summary_counts_totals_not_capped_lists(setup_mcp, monkeypatch):
    """The summary reports every affected file, not the length of the capped list."""
    from repowise.server.mcp_server import get_risk
    from repowise.server.mcp_server.tool_risk import directives

    monkeypatch.setattr(directives, "_MAY_BREAK_LIMIT", 0)
    result = await get_risk(["src/auth/service.py"], changed_files=["src/auth/service.py"])
    directive = result["directive"]

    assert directive["may_break"] == []
    assert directive["may_break_total"] == 1
    assert "~1 downstream file(s) may be affected" in directive["summary"]


@pytest.mark.asyncio
async def test_get_risk_pr_directive_names_its_next_calls(setup_mcp):
    """The diff first, then the callers of what may break; tests_to_run gets no call."""
    from repowise.server.mcp_server import get_risk

    result = await get_risk(["src/auth/service.py"], changed_files=["src/auth/service.py"])
    directive = result["directive"]
    diff, callers = directive["next_calls"]

    assert diff["mcp"] == "get_change_risk()"
    assert diff["cli"] == "repowise risk"
    assert callers["tool"] == "get_context"
    assert callers["arguments"] == {"targets": directive["may_break"][:5], "include": ["callers"]}
    assert callers["mcp"].startswith('get_context(targets=["')


@pytest.mark.asyncio
async def test_get_risk_changed_files_alone_is_pr_mode(setup_mcp):
    """The documented get_risk(changed_files=[...]) call assesses the changed set."""
    from repowise.server.mcp_server import get_risk

    alone = await get_risk(changed_files=["src/auth/service.py"])
    explicit = await get_risk(["src/auth/service.py"], changed_files=["src/auth/service.py"])

    assert next(iter(alone)) == "directive"
    assert alone["directive"] == explicit["directive"]
    assert list(alone["targets"]) == ["src/auth/service.py"]


@pytest.mark.asyncio
async def test_get_risk_without_targets_or_changed_files_is_an_error(setup_mcp):
    from repowise.server.mcp_server import get_risk

    result = await get_risk()

    assert result["error"] == "targets or changed_files is required"
    assert "targets" not in result


@pytest.mark.asyncio
async def test_get_risk_pr_directive_surfaces_coverage_backed_tests_to_run(pr_checkout, session, tmp_path):
    """PR directive carries coverage-backed tests_to_run from the per-test map."""
    from repowise.core.analysis.health.coverage import TestCoverage
    from repowise.core.persistence.crud import save_test_coverage
    from repowise.server.mcp_server import get_risk

    # Seed a per-test map: two tests execute service.py.
    await save_test_coverage(
        session,
        "repo1",
        [
            TestCoverage(
                test_id="tests/test_service.py::test_login",
                file_path="src/auth/service.py",
                covered_lines=[1, 2],
                source_format="coverage.py",
                test_file="tests/test_service.py",
            ),
            TestCoverage(
                test_id="tests/test_service.py::test_logout",
                file_path="src/auth/service.py",
                covered_lines=[3, 4],
                source_format="coverage.py",
                test_file="tests/test_service.py",
            ),
        ],
        source_format="coverage.py",
    )
    await session.flush()

    result = await get_risk(["src/auth/service.py"], changed_files=["src/auth/service.py"])
    directive = result["directive"]

    # The graph selects the whole file, which runs both covering tests.
    assert directive["tests_to_run"] == ["tests/test_service.py"]
    assert directive["tests_to_run_basis"] == "measured"
    assert directive["tests_to_run_kind"] == "test_file"
    assert directive["tests_to_run_why"] == {
        "tests/test_service.py": "src/auth/service.py changed (coverage)"
    }
    assert "1 test(s) to run, measured." in directive["summary"]
    directive = (
        await get_risk(
            ["src/auth/service.py"], changed_files=["src/auth/service.py"], include=["tests"]
        )
    )["directive"]
    assert "2 measured" in directive["summary"]
    assert {row["basis"] for row in directive["test_recommendations"]} == {
        "measured",
        "inferred",
    }
    assert all(
        "basis" in evidence
        for row in directive["test_recommendations"]
        for evidence in row["evidence"]
    )


@pytest.mark.asyncio
async def test_get_risk_tests_to_run_ranks_by_files_reached(pr_checkout, session, tmp_path):
    """The test covering both changed files leads, despite sorting last."""
    from repowise.core.analysis.health.coverage import TestCoverage
    from repowise.core.persistence.crud import save_test_coverage
    from repowise.server.mcp_server import get_risk

    def _cov(test_id: str, path: str) -> TestCoverage:
        return TestCoverage(
            test_id=test_id,
            file_path=path,
            covered_lines=[1, 2],
            source_format="coverage.py",
            test_file=test_id.split("::")[0],
        )

    for path in ("tests/test_zeta.py", "tests/test_alpha.py", "src/auth/token.py"):
        (tmp_path / path).write_text("x = 1\n", encoding="utf-8")
    await save_test_coverage(
        session,
        "repo1",
        [
            # Sorts last alphabetically, reaches both changed files.
            _cov("tests/test_zeta.py::test_both", "src/auth/service.py"),
            _cov("tests/test_zeta.py::test_both", "src/auth/token.py"),
            # Sorts first alphabetically, reaches one.
            _cov("tests/test_alpha.py::test_one", "src/auth/service.py"),
        ],
        source_format="coverage.py",
    )
    await session.flush()

    result = await get_risk(
        ["src/auth/service.py"],
        changed_files=["src/auth/service.py", "src/auth/token.py"],
        include=["tests"],
    )

    assert result["directive"]["tests_to_run"] == [
        "tests/test_zeta.py::test_both",
        "tests/test_alpha.py::test_one",
        "tests/test_service.py",
    ]
    assert "tests/test_service.py" in {
        row["test_id"] for row in result["directive"]["test_recommendations"]
    }


class TestRankTestsByReach:
    def test_more_files_reached_wins_over_alphabetical(self) -> None:
        from repowise.core.analysis.pr_blast import rank_tests_by_reach

        ranked = rank_tests_by_reach({"a.py": ["t_z", "t_both"], "b.py": ["t_a", "t_both"]})
        assert ranked == ["t_both", "t_a", "t_z"]

    def test_single_file_keeps_alphabetical_order(self) -> None:
        # Every test ties at one file reached, so the pre-existing ordering
        # of a single-file change is unchanged.
        from repowise.core.analysis.pr_blast import rank_tests_by_reach

        assert rank_tests_by_reach({"a.py": ["t_c", "t_a", "t_b"]}) == ["t_a", "t_b", "t_c"]

    def test_empty_mapping_is_empty(self) -> None:
        from repowise.core.analysis.pr_blast import rank_tests_by_reach

        assert rank_tests_by_reach({}) == []


@pytest.mark.asyncio
async def test_get_risk_pr_directive_falls_back_to_the_graph_without_a_map(pr_checkout):
    """No per-test map -> the import graph answers, labelled as inferred.

    The fixture records ``tests/test_service.py`` importing ``service.py``. That
    is not proof it executes it, so the ids are test *files* and the basis says
    ``inferred``; what it replaces is an empty list on every repo that has never
    ingested a coverage report.
    """
    from repowise.server.mcp_server import get_risk

    result = await get_risk(["src/auth/service.py"], changed_files=["src/auth/service.py"])
    directive = result["directive"]

    assert directive["tests_to_run"] == ["tests/test_service.py"]
    assert directive["tests_to_run_basis"] == "inferred"
    assert directive["tests_to_run_kind"] == "test_file"
    assert "1 test(s) to run, inferred." in directive["summary"]
    assert "coverage-backed test(s) guard the change" not in directive["summary"]


@pytest.mark.asyncio
async def test_get_risk_pr_directive_runs_tests_in_import_reach(pr_checkout):
    """No map and no call-graph test -> the tests in reverse-import reach, inferred.

    ``tests/test_service.py`` reaches ``models.py`` only through ``service.py``,
    so it runs but is counted apart from the headline. With no coverage the gap
    list is withheld, not sent empty.
    """
    from repowise.server.mcp_server import get_risk

    result = await get_risk(["src/db/models.py"], changed_files=["src/db/models.py"])
    directive = result["directive"]

    assert directive["tests_to_run"] == []
    assert directive["tests_import_closure_total"] == 1
    assert "1 more test(s) must still run because they import the change" in directive["summary"]
    assert directive["tests_to_run_basis"] == "inferred"
    assert "missing_tests" not in directive
    assert directive["coverage"]["status"] == "unavailable"
    assert "test gaps are withheld" in directive["summary"]


@pytest.mark.asyncio
async def test_get_risk_pr_directive_lists_tests_to_update(pr_checkout):
    """The test importing the change leads the edit-list, beside the run-list."""
    from repowise.server.mcp_server import get_risk

    directive = (await get_risk(["src/auth/service.py"], changed_files=["src/auth/service.py"]))[
        "directive"
    ]
    assert directive["tests_to_update"] == [{"path": "tests/test_service.py", "reason": "imports"}]
    assert "tests/test_service.py" in directive["tests_to_run"]

    untested = (await get_risk(["src/db/models.py"], changed_files=["src/db/models.py"]))[
        "directive"
    ]
    assert untested["tests_to_update"] == []


def _selected(tests, importers=(), changed="src/core.py"):
    """The selection for *changed*, with *tests* selected by it."""
    from repowise.core.analysis.test_selection import Selection
    from repowise.server.mcp_server.tool_risk.directives import ChangeTests

    tests = sorted(tests)
    selection = Selection(
        run_all=False,
        reasons=(),
        tests=tuple(tests),
        test_files=tuple(tests),
        basis={changed: "import-graph"},
        why={t: f"{changed} changed (import-graph)" for t in tests},
    )
    return ChangeTests(selection=selection, importers={changed: set(importers)})


def _update_list(changed, tests, blast, exclude_spec=None, importers=()):
    from repowise.server.mcp_server.tool_risk.directives import _tests_to_update

    rows = _tests_to_update(changed, _selected(tests, importers, changed[0]), blast, exclude_spec)
    return [(r["path"], r["reason"]) for r in rows]


def test_tests_to_update_name_pair():
    assert _update_list(
        ["src/Foo.java"], {"src/test/FooTest.java", "src/test/BarTest.java"}, {}
    ) == [("src/test/FooTest.java", "name_pair")]


def test_tests_to_update_imports_only_direct_importers():
    tests = {"tests/test_api.py", "tests/test_far.py"}
    importers = {"tests/test_api.py", "src/api.py"}
    assert _update_list(["src/core.py"], tests, {}, importers=importers) == [
        ("tests/test_api.py", "imports")
    ]


def test_tests_to_update_skips_tests_no_changed_file_selected():
    """A test that runs with every subset, or is not collected, is not one to edit."""
    from repowise.server.mcp_server.tool_risk.directives import _tests_to_update

    tests = _selected(
        {"tests/test_api.py", "tests/test_walks.py"},
        importers={"tests/test_walks.py", "tests/__init__.py"},
    )
    tests.selection.why["tests/test_walks.py"] = "runs with every subset: it lists files"
    rows = _tests_to_update(
        ["src/core.py"],
        tests,
        {"cochange_warnings": [{"missing_partner": "tests/__init__.py"}]},
        None,
    )
    assert rows == []


def test_tests_to_update_co_change_skips_production_partners():
    blast = {
        "cochange_warnings": [
            {"changed": "src/core.py", "missing_partner": "src/other.py"},
            {"changed": "src/core.py", "missing_partner": "tests/test_misc.py"},
        ]
    }
    assert _update_list(["src/core.py"], {"tests/test_misc.py"}, blast) == [
        ("tests/test_misc.py", "co_change")
    ]


def test_tests_to_update_co_change_drops_weak_support():
    blast = {
        "cochange_warnings": [
            {"missing_partner": "tests/test_once.py", "support": 1},
            {"missing_partner": "tests/test_twice.py", "support": 2},
        ]
    }
    tests = {"tests/test_once.py", "tests/test_twice.py"}
    assert _update_list(["src/core.py"], tests, blast) == [("tests/test_twice.py", "co_change")]


def test_tests_to_update_honours_exclude_spec():
    import pathspec

    spec = pathspec.PathSpec.from_lines("gitwildmatch", ["tests/legacy/"])
    tests = {"tests/legacy/test_core.py", "tests/legacy/test_api.py", "tests/test_misc.py"}
    blast = {"cochange_warnings": [{"missing_partner": "tests/test_misc.py"}]}
    importers = {"tests/legacy/test_api.py"}
    assert _update_list(["src/core.py"], tests, blast, spec, importers) == [
        ("tests/test_misc.py", "co_change")
    ]


def test_tests_to_update_orders_by_rule_and_keeps_the_first_reason():
    tests = {"tests/test_core.py", "tests/test_api.py", "tests/test_misc.py"}
    blast = {
        "cochange_warnings": [
            {"missing_partner": "tests/test_misc.py"},
            {"missing_partner": "tests/test_api.py"},
        ],
    }
    importers = {"tests/test_api.py", "tests/test_core.py"}
    assert _update_list(["src/core.py"], tests, blast, importers=importers) == [
        ("tests/test_api.py", "imports"),
        ("tests/test_core.py", "imports"),
        ("tests/test_misc.py", "co_change"),
    ]


def test_tests_to_update_names_a_pair_only_for_a_file_no_test_imports():
    """A name is the fallback for an unresolved graph, never beside an import:
    ``tests/ui/test_core.py`` is not a test of ``src/core.py`` that
    ``tests/test_api.py`` imports."""
    tests = {"tests/ui/test_core.py", "tests/test_api.py", "tests/test_other.py"}
    assert _update_list(["src/core.py"], tests, {}, importers={"tests/test_api.py"}) == [
        ("tests/test_api.py", "imports")
    ]
    assert _update_list(["src/other.py"], tests, {}, importers=()) == [
        ("tests/test_other.py", "name_pair")
    ]


def test_tests_to_update_an_importing_test_in_the_change_still_answers_for_its_file():
    """The test that imports the file is being edited already; a namesake elsewhere
    is not the fallback for it."""
    assert (
        _update_list(
            ["src/core.py", "tests/test_core.py"],
            {"tests/test_core.py", "tests/ui/test_core.py"},
            {},
            importers={"tests/test_core.py"},
        )
        == []
    )


def test_tests_to_update_name_pairs_see_every_changed_file():
    """``a/index.test.ts`` belongs to the changed ``a/index.ts``, so it is never the
    name pair of the changed ``b/index.ts``."""
    from repowise.core.analysis.test_reachability import tests_to_update

    rows = tests_to_update(
        ["a/index.ts", "b/index.ts"],
        ["a/index.test.ts", "a/other.test.ts"],
        {"a/index.ts": {"a/other.test.ts"}},
        [],
        lambda _p: False,
    )
    assert rows == [{"path": "a/other.test.ts", "reason": "imports"}]


def test_tests_to_update_counts_an_importing_test_the_selection_never_held():
    """A runner config can name tests no filename rule knows (jest's
    ``testMatch: ["**/*.jest.ts"]``); the import is the evidence. Test support
    production importers and a Python helper (pytest's naming is read, not
    guessed) still are not tests to update."""
    importers = {
        "src/test/unit/Config.jest.ts",
        "src/test/utils/fixtures.ts",
        "src/Main.ts",
        "tests/replay/process_replay.py",
    }
    assert _update_list(
        ["src/Config.ts"], {"src/test/suite/extension.test.ts"}, {}, importers=importers
    ) == [("src/test/unit/Config.jest.ts", "imports")]


def test_tests_to_update_leaves_out_tests_already_in_the_change():
    assert _update_list(["src/core.py", "tests/test_core.py"], {"tests/test_core.py"}, {}) == []


def test_build_pr_directive_caps_tests_to_update_at_three():
    from repowise.server.mcp_server._budget import OmissionCollector
    from repowise.server.mcp_server.tool_risk import directives

    tests = {f"tests/test_m{i}.py" for i in range(5)}
    blast = {"cochange_warnings": [{"missing_partner": t} for t in sorted(tests)]}
    response: dict = {"targets": {}}
    directives._build_pr_directive(
        response,
        blast,
        ["src/core.py"],
        None,
        OmissionCollector("get_risk"),
        [],
        tests,
        "repo",
        tests=_selected(tests),
    )
    directive = response["directive"]
    assert [r["path"] for r in directive["tests_to_update"]] == sorted(tests)[:3]
    assert directive["tests_to_update_total"] == 5
    assert directive["tests_to_update_omitted"] == 2


def _directive(blast, test_paths=(), **kwargs):
    from repowise.server.mcp_server._budget import OmissionCollector
    from repowise.server.mcp_server.tool_risk import directives

    response: dict = {"targets": {}}
    directives._build_pr_directive(
        response, blast, ["src/core.py"], None, OmissionCollector("get_risk"), [],
        set(test_paths), "repo", **kwargs,
    )
    return response["directive"]


def test_a_partner_of_two_changed_files_is_one_missing_cochange():
    blast = {
        "cochange_warnings": [
            {"changed": "src/a.py", "missing_partner": "docs/api.md", "score": 0.9},
            {"changed": "src/b.py", "missing_partner": "docs/api.md", "score": 0.5},
            {"changed": "src/a.py", "missing_partner": "src/c.py", "score": 0.4},
        ]
    }
    directive = _directive(blast, tests=_selected(set()))
    assert directive["missing_cochanges"] == ["docs/api.md", "src/c.py"]
    assert "2 historical co-changer(s) missing" in directive["summary"]


def test_pr_directive_runs_what_the_selection_selects():
    blast = {"transitive_affected": [{"path": "tests/test_api.py"}, {"path": "src/api.py"}]}
    selected = _selected({"tests/test_core.py"})
    directive = _directive(blast, {"tests/test_api.py", "tests/test_core.py"}, tests=selected)
    # A test in reverse-import reach the selection did not pick is not added.
    assert directive["tests_to_run"] == ["tests/test_core.py"]
    assert directive["tests_to_run_basis"] == "inferred"
    assert directive["tests_run_all"] is False
    assert directive["tests_to_run_why"] == {
        "tests/test_core.py": "src/core.py changed (import-graph)"
    }
    assert directive["may_break"] == ["src/api.py"]


def test_pr_directive_says_when_every_test_must_run():
    import dataclasses

    selected = _selected({"tests/test_core.py"})
    reasons = ("pyproject.toml changed: build or test configuration can change any test.",)
    selected = dataclasses.replace(
        selected,
        selection=dataclasses.replace(selected.selection, run_all=True, reasons=reasons),
    )
    directive = _directive({}, tests=selected)
    assert directive["tests_run_all"] is True
    assert directive["tests_run_all_reasons"] == list(reasons)
    assert directive["tests_to_run"] == ["tests/test_core.py"]
    assert "Every test must run" in directive["summary"]


def test_pr_directive_runs_all_when_the_selection_holds_most_of_the_suite():
    """A subset holding most of the suite is not targeted; the ranked head stays."""
    import dataclasses

    tests = [f"tests/test_m{i:02}.py" for i in range(12)]
    selected = _selected(set(tests))
    most = dataclasses.replace(
        selected,
        selection=dataclasses.replace(selected.selection, known_tests=(*tests, "tests/test_x.py")),
    )
    directive = _directive({}, tests=most)
    assert directive["tests_run_all"] is True
    assert directive["tests_run_all_reasons"] == [
        "selection_covers_most_of_suite: 12 of 13 test files."
    ]
    assert directive["tests_to_run"] == tests[:10]
    assert "Every test must run" in directive["summary"]

    others = tuple(f"tests/test_o{i:02}.py" for i in range(12))
    few = dataclasses.replace(
        selected,
        selection=dataclasses.replace(selected.selection, known_tests=(*tests, *others)),
    )
    directive = _directive({}, tests=few)
    assert directive["tests_run_all"] is False
    assert "tests_run_all_reasons" not in directive


def test_pr_directive_summary_leads_test_gaps_with_measured_coverage():
    blast = {
        "test_impact": {
            "coverage": {
                "status": "available",
                "changed_files_total": 1,
                "changed_files_with_measured_tests": 0,
            },
            "files_without_measured_tests": ["src/core.py"],
        }
    }
    directive = _directive(blast, tests=_selected({"tests/test_core.py"}))
    assert "Measured coverage: 0 of 1 changed file(s), 0 test gap(s)." in directive["summary"]
    assert "Showing 0 of 0" not in directive["summary"]


def test_pr_directive_without_a_selection_names_nothing_and_says_why():
    from repowise.server.mcp_server.tool_risk.directives import ChangeTests

    directive = _directive({}, tests=ChangeTests(status="config_invalid", message="bad tests"))
    assert directive["tests_to_run"] == []
    assert directive["tests_to_run_basis"] == "none"
    assert directive["tests_status"] == "config_invalid"
    assert directive["tests_status_reason"] == "bad tests"


def test_pr_directive_measured_rows_do_not_repeat_a_reached_test():
    row = {"test_id": "tests/test_api.py::test_a", "basis": "measured", "evidence": []}
    blast = {
        "transitive_affected": [{"path": "tests/test_api.py"}],
        "test_impact": {"recommendations": [row]},
    }
    typed = _directive(blast, {"tests/test_api.py"}, include_tests=True)
    assert [r["test_id"] for r in typed["test_recommendations"]] == ["tests/test_api.py::test_a"]


def test_pr_directive_serves_test_recommendations_on_request():
    row = {"test_id": "tests/test_core.py", "basis": "inferred", "evidence": []}
    blast = {"test_impact": {"recommendations": [row]}}
    assert not any(k.startswith("test_recommendations") for k in _directive(blast))
    directive = _directive(blast, include_tests=True)
    assert directive["test_recommendations"][0]["test_id"] == "tests/test_core.py"
    assert directive["test_recommendations_total"] == 1


def test_pr_directive_without_coverage_drops_the_empty_families():
    directive = _directive({"test_impact": {"coverage": {"status": "unavailable"}}})
    assert directive["coverage"] == {
        "status": "unavailable",
        "reason": "no_per_test_coverage_map",
    }
    assert directive["tests_to_run"] == []
    assert directive["tests_to_run_basis"] == "none"
    assert directive["tests_to_run_kind"] is None
    gone = (
        "missing_tests",
        "coverage_analysis",
        "test_analysis",
        "test_inference_analysis",
        "will_break_consumers",
        "missing_cross_repo_cochanges",
        "cross_repo_relationship_analysis",
        "breaking_changes",
        "conformance_violations",
        "dependency_cycles",
    )
    assert not [k for k in directive if k.startswith(gone)]


def test_pr_directive_with_coverage_keeps_the_full_blocks():
    coverage = {"status": "available", "map_present": True, "freshness": {"status": "fresh"}}
    blast = {"test_impact": {"coverage": coverage}, "test_gaps": ["src/core.py"]}
    directive = _directive(blast)
    assert "coverage" not in directive
    assert directive["coverage_analysis"] == coverage
    assert directive["missing_tests"] == ["src/core.py"]
    assert {"test_analysis", "test_inference_analysis"} <= directive.keys()


@pytest.mark.asyncio
async def test_get_risk_include_tests_returns_the_typed_rows(setup_mcp):
    from repowise.server.mcp_server import get_risk

    files = ["src/auth/service.py"]
    plain = (await get_risk(files, changed_files=files))["directive"]
    typed = (await get_risk(files, changed_files=files, include=["tests"]))["directive"]
    assert "test_recommendations" not in plain
    assert typed["test_recommendations"]


@pytest.mark.asyncio
async def test_get_risk_pr_payload_serializes_directive_first(setup_mcp):
    """The exact external JSON order is actionable before any dossier."""
    import json

    from repowise.server.mcp_server import get_risk

    payload = await get_risk(["src/auth/service.py"], changed_files=["src/auth/service.py"])
    external = json.loads(json.dumps(payload))

    assert next(iter(payload)) == "directive"
    assert next(iter(external)) == "directive"
    assert list(external).index("directive") < list(external).index("targets")


@pytest.mark.asyncio
async def test_get_risk_test_compatibility_projection_cannot_contradict_typed_rows(pr_checkout):
    from repowise.server.mcp_server import get_risk

    directive = (
        await get_risk(
            ["src/auth/service.py"], changed_files=["src/auth/service.py"], include=["tests"]
        )
    )["directive"]
    recommendations = directive["test_recommendations"]

    # The run list is the selection; the typed rows name the same test file.
    assert {row["test_id"].split("::")[0] for row in recommendations} == set(
        directive["tests_to_run"]
    )
    assert directive["test_recommendations_emitted"] == len(recommendations)
    assert all(row["basis"] in {"measured", "inferred"} for row in recommendations)
    # ``bases`` rides only when it says something ``basis`` does not; absent
    # means ``[basis]``. The repository is named once for the whole list rather
    # than on every row.
    assert all(row["basis"] in row.get("bases", [row["basis"]]) for row in recommendations)
    assert all("repository_id" not in row for row in recommendations)
    assert directive["test_recommendations_repository_id"] == "repo1"


# ---- _classify_risk_type small-team calibration (issue #361) ---------------


def _bus_factor_meta():
    from types import SimpleNamespace

    return SimpleNamespace(
        significant_commits_json="[]",
        churn_percentile=0.3,
        bus_factor=1,
        commit_count_total=40,
        is_hotspot=False,
    )


def test_classify_bus_factor_risk_on_normal_team():
    from repowise.server.mcp_server.tool_risk import _classify_risk_type

    assert _classify_risk_type(_bus_factor_meta(), dep_count=1, team_size=8) == "bus-factor-risk"


def test_classify_bus_factor_suppressed_on_small_team():
    """A single-author file is the expected shape of a 1-3 person repo —
    not a bus-factor warning unless the file is hotspot-active."""
    from repowise.server.mcp_server.tool_risk import _classify_risk_type

    assert _classify_risk_type(_bus_factor_meta(), dep_count=1, team_size=2) == "stable"


def test_classify_bus_factor_kept_on_small_team_hotspot():
    from repowise.server.mcp_server.tool_risk import _classify_risk_type

    meta = _bus_factor_meta()
    meta.is_hotspot = True
    assert _classify_risk_type(meta, dep_count=1, team_size=2) == "bus-factor-risk"


def test_classify_bus_factor_unknown_team_size_keeps_behaviour():
    from repowise.server.mcp_server.tool_risk import _classify_risk_type

    assert _classify_risk_type(_bus_factor_meta(), dep_count=1, team_size=None) == "bus-factor-risk"


@pytest.mark.parametrize(
    ("source", "test"),
    [
        ("lib/user.dart", "test/user_test.dart"),
        ("lib/user.ex", "test/user_test.exs"),
        ("src/user.rs", "tests/user_test.rs"),
        ("lib/user.rb", "spec/user_spec.rb"),
        ("src/user.cr", "spec/user_spec.cr"),
        ("lib/user.rb", "test/test_user.rb"),
    ],
)
def test_health_filename_heuristic_supports_suffix_test_conventions(source, test):
    from repowise.core.analysis.health.engine import _has_paired_test_file

    assert _has_paired_test_file(source, {test.rsplit("/", 1)[-1]})


@pytest.mark.asyncio
async def test_test_gap_uses_health_filename_heuristic(session, repo_id):
    """Health and risk agree that suffixed test names are not exact pairs."""
    from repowise.core.analysis.health.engine import _has_paired_test_file
    from repowise.core.analysis.test_reachability import clear_test_map_cache
    from repowise.core.persistence.models import GraphNode
    from repowise.server.mcp_server.tool_risk.assessment import _check_test_gap

    session.add(
        GraphNode(
            id="gn-decoy",
            repository_id=repo_id,
            node_id="tests/test_my_module_strategies.py",
            node_type="file",
            language="python",
            is_test=True,
        )
    )
    # Indexed: a file the index has not seen is new, never a gap.
    session.add(
        GraphNode(
            id="gn-source",
            repository_id=repo_id,
            node_id="src/my_module.py",
            node_type="file",
            language="python",
        )
    )
    await session.flush()

    assert not _has_paired_test_file("src/my_module.py", {"test_my_module_strategies.py"})
    assert await _check_test_gap(session, repo_id, "src/my_module.py") is True

    session.add(
        GraphNode(
            id="gn-real",
            repository_id=repo_id,
            node_id="tests/test_my_module.py",
            node_type="file",
            language="python",
            is_test=True,
        )
    )
    await session.flush()
    # The test-file set is kept per index state; a node added outside an index run is not one.
    clear_test_map_cache()
    assert await _check_test_gap(session, repo_id, "src/my_module.py") is False


@pytest.mark.asyncio
async def test_get_risk_lists_global_hotspots_only_when_asked(setup_mcp):
    """Files nobody named cost every caller tokens, so they are opt-in."""
    from repowise.server.mcp_server import get_risk

    many = ["src/auth/service.py", "src/db/models.py"]
    assert "global_hotspots" not in await get_risk(["src/auth/service.py"])
    assert "global_hotspots" not in await get_risk(many)
    assert "global_hotspots" in await get_risk(many, include=["hotspots"])
    assert "global_hotspots" in await get_risk(["src/auth/service.py"], include=["hotspots"])


@pytest.mark.asyncio
async def test_a_card_shows_three_co_change_partners_and_counts_the_rest(setup_mcp, session):
    import json

    from sqlalchemy import update

    from repowise.core.persistence.models import GitMetadata
    from repowise.server.mcp_server import get_risk

    partners = [{"file_path": f"src/p{i}.py", "count": 9 - i} for i in range(6)]
    await session.execute(
        update(GitMetadata)
        .where(GitMetadata.file_path == "src/auth/service.py")
        .values(co_change_partners_json=json.dumps(partners))
    )
    await session.flush()

    card = (await get_risk(["src/auth/service.py"]))["targets"]["src/auth/service.py"]

    assert [p["file_path"] for p in card["co_change_partners"]] == [
        "src/p0.py",
        "src/p1.py",
        "src/p2.py",
    ]
    assert card["co_change_partners_total"] == 6
    assert card["co_change_partners_truncated"] is True


@pytest.mark.asyncio
async def test_get_risk_gates_the_fields_an_agent_cannot_act_on(setup_mcp):
    """graph and churn blocks ship only when include asks for them."""
    from repowise.server.mcp_server import get_risk

    default = await get_risk(
        ["src/auth/service.py"], changed_files=["src/auth/service.py"], include=["blast"]
    )
    card = default["targets"]["src/auth/service.py"]
    for key in ("impact_surface", "change_magnitude", "risk_type", "change_pattern"):
        assert key not in card
    assert "direct_risks" not in default["pr_blast_radius"]
    # The blocks that answer a question stay unconditional.
    for key in ("co_change_partners", "risk_summary"):
        assert key in card

    graph = await get_risk(
        ["src/auth/service.py"],
        changed_files=["src/auth/service.py"],
        include=["graph", "blast"],
    )
    assert "impact_surface" in graph["targets"]["src/auth/service.py"]
    assert "direct_risks" in graph["pr_blast_radius"]
    assert "change_magnitude" not in graph["targets"]["src/auth/service.py"]

    churn = await get_risk(["src/auth/service.py"], include=["churn"])
    churn_card = churn["targets"]["src/auth/service.py"]
    assert {"change_magnitude", "risk_type", "change_pattern"} <= set(churn_card)
    assert "impact_surface" not in churn_card


@pytest.mark.asyncio
async def test_get_risk_names_an_unknown_include_rather_than_applying_it(setup_mcp):
    from repowise.server.mcp_server import get_risk

    result = await get_risk(["src/auth/service.py"], include=["graph", "nonsense"])
    assert "impact_surface" in result["targets"]["src/auth/service.py"]
    assert result["ignored_arguments"] == [
        {
            "argument": "include",
            "values": ["nonsense"],
            "valid": ["blast", "changes", "churn", "graph", "hotspots", "owners", "scales", "tests"],
        }
    ]


@pytest.mark.asyncio
async def test_get_risk_reports_reach_not_the_uncalibrated_score(setup_mcp):
    """PR mode carries the structural band as ``reach``; the raw score is opt-in."""
    from repowise.core.analysis.risk_semantics import structural_impact_band
    from repowise.server.mcp_server import get_risk

    result = await get_risk(
        ["src/auth/service.py"], changed_files=["src/auth/service.py"], include=["blast"]
    )

    blast = result["pr_blast_radius"]
    for key in (
        "structural_impact_score",
        "structural_impact_band",
        "structural_impact_scale",
        "overall_risk_score",
        "overall_risk_score_compatibility",
    ):
        assert key not in blast
        assert key not in result["directive"]
    assert result["directive"]["reach"] in {"localized", "moderate", "broad"}
    assert "risk_scales" not in result

    expanded = await get_risk(
        ["src/auth/service.py"], changed_files=["src/auth/service.py"], include=["scales", "blast"]
    )
    blast = expanded["pr_blast_radius"]
    assert expanded["risk_scales"][0]["field"] == "targets.*.hotspot_score"
    assert (
        structural_impact_band(blast["structural_impact_score"]) == (expanded["directive"]["reach"])
    )
    scale = blast["structural_impact_scale"]
    assert scale["calibration"]["status"] == "uncalibrated"
    assert scale["runtime_breakage_probability"] is False
    assert scale["component_fields"]
    assert "overall_risk_score" not in blast
    assert "overall_risk_score_compatibility" not in blast


@pytest.mark.asyncio
async def test_get_risk_reach_is_null_when_the_analyzer_gave_no_score(setup_mcp, monkeypatch):
    from repowise.server.mcp_server import get_risk

    get_risk_module = importlib.import_module("repowise.server.mcp_server.tool_risk.get_risk")

    real = get_risk_module._pr_blast_radius

    async def _unscored(*args, **kwargs):
        blast = await real(*args, **kwargs)
        blast.pop("structural_impact_score", None)
        return blast

    monkeypatch.setattr(get_risk_module, "_pr_blast_radius", _unscored)
    result = await get_risk(
        ["src/auth/service.py"],
        changed_files=["src/auth/service.py"],
        include=["blast", "scales"],
    )

    assert result["directive"]["reach"] is None
    assert "structural_impact_score" not in result["pr_blast_radius"]


@pytest.mark.asyncio
async def test_get_risk_directive_points_at_the_full_run_list_when_capped(pr_checkout, session, tmp_path):
    """A capped tests_to_run says where the uncapped copy is."""
    from repowise.core.analysis.health.coverage import TestCoverage
    from repowise.core.persistence.crud import save_test_coverage
    from repowise.server.mcp_server import get_risk
    from repowise.server.mcp_server.tool_risk.directives import _TESTS_TO_RUN_LIMIT

    over_cap = _TESTS_TO_RUN_LIMIT + 3
    for i in range(over_cap):
        (tmp_path / f"tests/test_{i}.py").write_text("x = 1\n", encoding="utf-8")
    await save_test_coverage(
        session,
        "repo1",
        [
            TestCoverage(
                test_id=f"tests/test_{i}.py::test_it",
                file_path="src/auth/service.py",
                covered_lines=[1],
                source_format="coverage.py",
                test_file=f"tests/test_{i}.py",
            )
            for i in range(over_cap)
        ],
        source_format="coverage.py",
    )
    await session.flush()

    result = await get_risk(
        ["src/auth/service.py"], changed_files=["src/auth/service.py"], include=["tests", "blast"]
    )
    directive = result["directive"]

    assert len(directive["tests_to_run"]) == _TESTS_TO_RUN_LIMIT
    assert f"Showing {_TESTS_TO_RUN_LIMIT} of {over_cap + 1}" in directive["summary"]
    # The covering tests and the test file the graph reaches.
    assert directive["tests_to_run_total"] == over_cap + 1
    assert directive["tests_to_run_emitted"] == _TESTS_TO_RUN_LIMIT
    assert directive["tests_to_run_reduced_reason"] == "construction_cap"
    assert directive["tests_to_run_truncated"] is True
    assert directive["test_recommendations_total"] == over_cap + 1
    assert directive["test_recommendations_reduced_reason"] == "construction_cap"
    assert "response omission marker" in directive["summary"]


@pytest.mark.asyncio
async def test_missing_tests_totals_use_full_precap_changed_file_population(setup_mcp, session):
    from repowise.core.analysis.health.coverage import TestCoverage
    from repowise.core.persistence.crud import save_test_coverage
    from repowise.core.persistence.models import GraphNode
    from repowise.server.mcp_server import get_risk

    changed = [f"src/sealed_gap_{index}.py" for index in range(5)]
    for index, path in enumerate(changed):
        session.add(
            GraphNode(
                id=f"sealed-gap-{index}",
                repository_id=setup_mcp,
                node_id=path,
                node_type="file",
                is_test=False,
            )
        )
    await save_test_coverage(
        session,
        setup_mcp,
        [
            TestCoverage(
                test_id="tests/test_seed.py::test_seed",
                file_path="src/coverage_seed.py",
                covered_lines=[1],
                source_format="coverage.py",
                test_file="tests/test_seed.py",
            )
        ],
        source_format="coverage.py",
    )
    await session.flush()

    result = await get_risk(["src/auth/service.py"], changed_files=changed)
    directive = result["directive"]

    assert directive["missing_tests"] == changed[:3]
    assert directive["missing_tests_total"] == 5
    assert directive["missing_tests_emitted"] == 3
    assert directive["missing_tests_reduced_reason"] == "construction_cap"
    assert directive["missing_tests_truncated"] is True
    assert directive["missing_tests_omitted"] == 2


def _co_change_row(**partner):
    """The single row ``_build_co_changes`` makes from one stored partner record."""
    from types import SimpleNamespace

    from repowise.server.mcp_server.tool_risk.assessment import _build_co_changes

    meta = SimpleNamespace(
        co_change_partners_json=json.dumps([{"file_path": "b.py", **partner}])
    )
    rows, total = _build_co_changes(meta, {}, None)
    assert total == 1
    return rows[0]


def test_co_change_confidence_calculated():
    """``conf_ab`` is the share of the target's commits that also touched partner."""
    row = _co_change_row(count=2.0, frequency=8, self_commits=10, partner_commits=20)

    assert row["conf_ab"] == 0.8
    assert row["support"] == 8
    assert row["has_import_link"] is False


def test_co_change_confidence_without_commit_totals():
    """An index written before commit totals existed omits conf_ab."""
    row = _co_change_row(count=2.0, frequency=8)

    assert "conf_ab" not in row
    assert row["support"] == 8
    assert row["has_import_link"] is False


@pytest.mark.asyncio
async def test_get_risk_co_change_rows_are_lean(setup_mcp):
    """The rows carry file_path, support, and has_import_link; conf_ab when known."""
    from repowise.server.mcp_server import get_risk

    result = await get_risk(["src/auth/service.py"])
    partners = result["targets"]["src/auth/service.py"]["co_change_partners"]

    assert partners
    for p in partners:
        assert "file_path" in p
        assert "has_import_link" in p
        assert "direction" not in p
        assert "weight" not in p
        assert "relationship_type" not in p


@pytest.mark.asyncio
async def test_get_risk_card_reads_line_coverage_from_the_stored_report(setup_mcp, session):
    from repowise.core.persistence.crud import save_coverage_files
    from repowise.server.mcp_server import get_risk

    await save_coverage_files(
        session,
        "repo1",
        [
            {
                "file_path": "src/auth/service.py",
                "line_coverage_pct": 61.5,
                "branch_coverage_pct": 40.0,
                "total_coverable_lines": 200,
            }
        ],
        source_format="lcov",
    )
    await session.commit()

    card = (await get_risk(["src/auth/service.py"]))["targets"]["src/auth/service.py"]

    assert card["line_coverage_pct"] == 61.5
    assert card["branch_coverage_pct"] == 40.0
    assert "coverage_pct" not in card


@pytest.mark.asyncio
async def test_security_signals_are_ranked_high_first(setup_mcp, session):
    """Severity is ranked, not sorted as text (which would put `high` last)."""
    from datetime import UTC, datetime

    from repowise.core.persistence.models import SecurityFinding
    from repowise.server.mcp_server.tool_risk.assessment import _get_security_signals

    for line, (kind, severity) in enumerate(
        [
            ("weak_hash", "low"),
            ("tls_verify_false", "med"),
            ("pickle_loads", "high"),
            ("security_sensitive_symbol", "low"),
        ],
        start=1,
    ):
        session.add(
            SecurityFinding(
                repository_id="repo1",
                file_path="src/auth/service.py",
                kind=kind,
                severity=severity,
                snippet="",
                line_number=line,
                commit_sha="",
                detected_at=datetime(2026, 9, 1, tzinfo=UTC),
            )
        )
    await session.flush()

    signals = await _get_security_signals(session, "repo1", "src/auth/service.py")
    # A symbol-name row is stored for the dashboard but never served to an agent.
    assert [(s["kind"], s["severity"]) for s in signals] == [
        ("pickle_loads", "high"),
        ("tls_verify_false", "med"),
        ("weak_hash", "low"),
    ]


@pytest.mark.asyncio
async def test_a_secret_signal_carries_its_kind_only(setup_mcp, session):
    import json
    from datetime import UTC, datetime

    from repowise.core.analysis.security_scan import masked_snippet
    from repowise.core.persistence.models import SecurityFinding
    from repowise.server.mcp_server.tool_risk.assessment import _get_security_signals

    value = "Zq9XjW7vK3pLm2NbQ8tR"  # made up for this test
    rows = [
        ("hardcoded_secret", masked_snippet(f'API_KEY = "{value}"')),
        ("pickle_loads", "pickle.loads(blob)"),
    ]
    for line, (kind, snippet) in enumerate(rows, start=1):
        session.add(
            SecurityFinding(
                repository_id="repo1",
                file_path="src/auth/service.py",
                kind=kind,
                severity="high",
                snippet=snippet,
                line_number=line,
                commit_sha="",
                detected_at=datetime(2026, 9, 1, tzinfo=UTC),
            )
        )
    await session.flush()

    signals = await _get_security_signals(session, "repo1", "src/auth/service.py")
    text = json.dumps(signals)
    assert "API_KEY" not in text and "****" not in text
    for at in range(len(value) - 2):
        assert value[at : at + 3] not in text
    assert signals == [
        {"kind": "hardcoded_secret", "severity": "high"},
        {"kind": "pickle_loads", "severity": "high", "snippet": "pickle.loads(blob)"},
    ]


@pytest.mark.asyncio
async def test_get_risk_serves_the_blast_radius_on_request(setup_mcp):
    from repowise.server.mcp_server import get_risk

    files = ["src/auth/service.py"]
    plain = await get_risk(files, changed_files=files)
    assert "pr_blast_radius" not in plain
    assert isinstance(plain["directive"]["recommended_reviewers"], list)

    blast = await get_risk(files, changed_files=files, include=["blast"])
    # The raw structural score also needs "scales"; the directive carries its band.
    assert "structural_impact_score" not in blast["pr_blast_radius"]
    scaled = await get_risk(files, changed_files=files, include=["blast", "scales"])
    assert "structural_impact_score" in scaled["pr_blast_radius"]
    # Named once, in the directive.
    reviewers = plain["directive"]["recommended_reviewers"]
    assert blast["directive"]["recommended_reviewers"] == reviewers
    assert not [k for k in blast["pr_blast_radius"] if k.startswith("recommended_reviewers")]


@pytest.mark.asyncio
async def test_get_risk_pr_mode_puts_docs_and_config_cards_last(setup_mcp):
    """The budget sheds cards from the tail, so a code card must not sit there."""
    from repowise.server.mcp_server import get_risk

    files = ["CHANGES.rst", "setup.cfg", "src/auth/service.py"]
    result = await get_risk(files, changed_files=files)
    assert next(iter(result["targets"])) == "src/auth/service.py"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["queries/java.scm", "docs/guide.md"])
async def test_get_risk_history_tier_file_omits_unmeasured_signals(setup_mcp, session, path):
    """A history-only row carries commits and owner, never zeros posing as measurements."""
    from datetime import UTC, datetime

    from repowise.core.persistence.models import GitMetadata
    from repowise.server.mcp_server import get_risk

    session.add(
        GitMetadata(
            id=f"gm-history-{path}",
            repository_id=setup_mcp,
            file_path=path,
            history_only=True,
            commit_count_total=11,
            commit_count_90d=4,
            commit_count_30d=1,
            last_commit_at=datetime(2026, 3, 1, tzinfo=UTC),
            primary_owner_name="Carol",
            primary_owner_commit_pct=0.5,
            top_authors_json=json.dumps([{"name": "Carol", "count": 6}]),
        )
    )
    await session.flush()

    for result in (
        await get_risk([path], include=["graph", "churn"]),
        await get_risk([path], changed_files=[path]),
    ):
        card = result["targets"][path]
        assert card["signal_tier"] == "history"
        assert card["commit_count_total"] == 11
        assert card["last_commit_at"].startswith("2026-03-01")
        assert card["primary_owner"] == "Carol"
        for key in ("hotspot_score", "is_hotspot", "co_change_partners", "risk_type"):
            assert key not in card
        assert "co_change_partners_emitted" not in card
        assert "hotspot" not in card["risk_summary"]
        # Detailed owner metrics stay behind include=["owners"], as on a scored card.
        assert "owner_pct" not in card and "contributor_count" not in card
    owners = (await get_risk([path], include=["owners"]))["targets"][path]
    assert owners["owner_pct"] == 0.5


def _co_change_paths(partners, target_origin="production", origins=None):
    """File order ``_build_co_changes`` gives stored *partners* (heaviest first in the list)."""
    from types import SimpleNamespace

    from repowise.server.mcp_server.tool_risk.assessment import _build_co_changes

    records = [{"file_path": p, "count": float(len(partners) - i)} for i, p in enumerate(partners)]
    meta = SimpleNamespace(co_change_partners_json=json.dumps(records))
    rows, _ = _build_co_changes(meta, {}, None, origins, target_origin)
    return [r["file_path"] for r in rows]


def test_co_change_rows_lead_with_shipped_code_then_tests():
    """A heavier test partner ranks below every shipped partner."""
    order = _co_change_paths(["tests/test_a.py", "docs_src/tutorial/a.py", "src/b.py", "src/c.py"])

    assert order == ["src/b.py", "src/c.py", "docs_src/tutorial/a.py", "tests/test_a.py"]


def test_a_test_files_partners_keep_tests_beside_shipped_code():
    order = _co_change_paths(
        ["tests/test_b.py", "docs_src/tutorial/a.py", "src/a.py"], target_origin="test"
    )

    assert order == ["tests/test_b.py", "src/a.py", "docs_src/tutorial/a.py"]


def test_a_docs_files_partners_still_lead_with_shipped_code():
    order = _co_change_paths(
        ["docs_src/tutorial/b.py", "src/a.py"], target_origin="docs_example"
    )

    assert order == ["src/a.py", "docs_src/tutorial/b.py"]


def test_co_change_rank_reads_the_stored_origin_first():
    order = _co_change_paths(["src/gen.py", "src/b.py"], origins={"src/gen.py": "generated"})

    assert order == ["src/b.py", "src/gen.py"]


@pytest.mark.asyncio
@pytest.mark.parametrize("since", ["last week", "2024-13-01", "90", ""])
async def test_get_risk_refuses_a_since_it_cannot_read(setup_mcp, since):
    from repowise.server.mcp_server import get_risk

    result = await get_risk(["src/auth/service.py"], since=since)

    assert "since must be" in result["error"]


@pytest.mark.asyncio
async def test_get_risk_since_without_a_checkout_says_the_window_was_not_applied(setup_mcp):
    """Stored partners stay, labelled as all history rather than passed off as recent."""
    from repowise.server.mcp_server import get_risk

    card = (await get_risk(["src/auth/service.py"], since="2024-01-01"))["targets"][
        "src/auth/service.py"
    ]

    assert card["co_change_window"]["applied"] is False
    assert "could not walk" in card["co_change_window"]["reason"]
    assert card["co_change_window"]["since"] == "2024-01-01"
    assert card["co_change_partners"]
    assert " since " not in card["risk_summary"]


@pytest.mark.asyncio
async def test_get_risk_since_counts_partners_over_the_window(setup_mcp, tmp_path):
    import os
    import subprocess

    from repowise.server.mcp_server import get_risk

    def git(*args: str, date: str | None = None) -> None:
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "A",
            "GIT_AUTHOR_EMAIL": "a@example.com",
            "GIT_COMMITTER_NAME": "A",
            "GIT_COMMITTER_EMAIL": "a@example.com",
            "GIT_CONFIG_GLOBAL": os.devnull,
        }
        if date:
            env |= {"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
        subprocess.run(["git", *args], cwd=tmp_path, env=env, check=True, capture_output=True)

    git("init", "-q")
    for n, (files, day) in enumerate(
        [
            (["src/auth/service.py", "src/auth/middleware.py"], "2020-01-01"),
            (["src/auth/service.py", "src/auth/middleware.py"], "2020-01-02"),
            (["src/auth/service.py", "src/db/models.py"], "2025-01-01"),
            (["src/auth/service.py", "src/db/models.py"], "2025-01-02"),
        ]
    ):
        for path in files:
            (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
            with (tmp_path / path).open("a", encoding="utf-8") as fh:
                fh.write(f"v{n}\n")
        git("add", "-A")
        git("commit", "-q", "-m", f"c{n}", date=f"{day}T12:00:00")

    result = await get_risk(["src/auth/service.py"], since="2024-06-01")
    card = result["targets"]["src/auth/service.py"]

    assert card["co_change_window"] == {"since": "2024-06-01", "target_commits": 2}
    assert [(p["file_path"], p["support"], p["conf_ab"]) for p in card["co_change_partners"]] == [
        ("src/db/models.py", 2, 1.0)
    ]
    assert card["co_change_partners_total"] == 1
    assert "1 co-change partners since 2024-06-01" in card["risk_summary"]

    # The older pair is with src/auth/middleware.py, which has no git row in the
    # fixture: a path the index does not hold is never a partner.
    wide = (await get_risk(["src/auth/service.py"], since="2019-01-01"))["targets"][
        "src/auth/service.py"
    ]
    assert wide["co_change_window"]["target_commits"] == 4
    assert [(p["file_path"], p["support"]) for p in wide["co_change_partners"]] == [
        ("src/db/models.py", 2)
    ]


def test_the_expanded_scale_band_agrees_with_reach():
    """``include=["blast", "scales"]`` rebuilds the band; it reads the same floor."""
    from repowise.server.mcp_server.tool_risk.directives import _trim_blast_lists
    from repowise.server.mcp_server.tool_risk.directives_pr import reach_band

    blast = {"structural_impact_score": 0.5, "transitive_affected": []}
    scaled = _trim_blast_lists(blast, None, None, full_scale=True, dependents=201)
    assert scaled["structural_impact_band"] == reach_band(0.5, 201) == "broad"
