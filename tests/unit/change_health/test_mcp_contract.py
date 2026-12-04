"""The agent-facing contract: what leads, what is opt-in, what survives pressure."""

from __future__ import annotations

import dataclasses
import importlib
import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from repowise.core.analysis.change_health.service import ChangeHealthDeltaService, DeltaRequest

from .conftest import python_complex, python_io_in_loop

MODULE = "repowise.server.mcp_server.tool_change_risk"


@pytest.fixture
def tool(monkeypatch):
    """The MCP tool, bound to a throwaway repo and with no index behind it."""
    module = importlib.import_module(MODULE)
    module._DELTA_SERVICES.clear()

    def bind(repo):
        async def _context(_alias=None):
            return SimpleNamespace(path=str(repo.path), alias=None)

        monkeypatch.setattr(module, "_resolve_repo_context", _context)
        return module

    return bind


def seeded(make_repo, *, branches: int = 20):
    repo = make_repo()
    repo.commit("seed", {"app.py": "x = 1\n"})
    repo.commit("add", {"app.py": python_complex("tangle", branches)})
    return repo


# -- ordering and size ------------------------------------------------------


async def test_the_response_leads_with_the_directive_then_the_delta(tool, make_repo):
    module = tool(seeded(make_repo))

    result = await module.get_change_risk("HEAD", baseline=0)

    assert list(result)[:2] == ["directive", "health_delta"]
    assert result["directive"]["headline"]
    assert result["directive"]["next_actions"]


async def test_the_headline_its_first_action_and_the_first_finding_agree(tool, make_repo):
    module = tool(seeded(make_repo))

    result = await module.get_change_risk("HEAD", baseline=0)
    directive, delta = result["directive"], result["health_delta"]
    lead = delta["top_findings"][0]

    assert directive["status"] == "review_required"
    assert f"in {lead['path']}." in directive["headline"]
    assert directive["next_actions"][0].endswith(f"({lead['id']})")
    change = delta["score_change"]
    assert f"{change['base']:.2f} to {change['head']:.2f}" in directive["headline"]


async def test_the_default_response_stays_small_and_omits_score_mechanics(tool, make_repo):
    module = tool(seeded(make_repo))

    result = await module.get_change_risk("HEAD", baseline=0)

    assert len(json.dumps(result, default=str)) < 8000
    for field in ("drivers", "risk_authority", "features", "score_measures", "score_unit"):
        assert field not in result
    assert "get_change_risk(include=['diagnostics'])" in result["diff_shape"]


async def test_diagnostics_are_a_projection_not_a_removal(tool, make_repo):
    module = tool(seeded(make_repo))

    expanded = await module.get_change_risk("HEAD", baseline=0, include=["diagnostics"])

    for field in ("drivers", "risk_authority", "features", "score_measures", "score"):
        assert field in expanded


async def test_legacy_ranked_fields_stay_at_the_top_level(tool, make_repo):
    """The chat summary and artifact renderer read these by name."""
    module = tool(seeded(make_repo))

    result = await module.get_change_risk("HEAD", baseline=0)
    scaled = await module.get_change_risk("HEAD", baseline=0, include=["scales"])

    for field in ("ref", "risk_percentile"):
        assert field in result
    # The size tercile repeats the percentile, so it ships with the scales.
    for field in ("review_priority", "classification"):
        assert field not in result
        assert field in scaled


async def test_the_raw_score_is_not_on_the_wire_by_default(tool, make_repo):
    """It ranks 0.99 against lines added, so the percentile already says it."""
    module = tool(seeded(make_repo))

    result = await module.get_change_risk("HEAD", baseline=0)

    assert "score" not in result
    assert "fallback_band" not in result
    assert "change_shape" not in result


async def test_the_top_findings_cap_is_recoverable(tool, make_repo):
    repo = make_repo()
    repo.commit("seed", {"app.py": "x = 1\n"})
    repo.commit(
        "add",
        {"app.py": "".join(python_complex(f"tangle{i}", 18) for i in range(6))},
    )
    module = tool(repo)

    result = await module.get_change_risk("HEAD", baseline=0)
    delta = result["health_delta"]

    assert delta["findings_emitted"] <= 3
    if delta["findings_total"] > delta["findings_emitted"]:
        assert delta["findings_reduced_reason"] == "top_findings_cap"
        full = await module.get_change_risk("HEAD", baseline=0, include=["findings"])
        assert full["health_delta"]["findings_emitted"] == delta["findings_total"]


async def test_changed_symbols_ride_the_findings_include_only(tool, make_repo):
    repo = make_repo()
    repo.commit("seed", {"app.py": "def calm():\n    return 0\n\n\ndef keep():\n    return 1\n"})
    repo.commit("edit", {"app.py": "def calm():\n    return 5\n\n\ndef keep():\n    return 1\n"})
    module = tool(repo)

    default = await module.get_change_risk("HEAD", baseline=0)
    full = await module.get_change_risk("HEAD", baseline=0, include=["findings"])

    assert "changed_symbols" not in default["health_delta"]
    delta = full["health_delta"]
    assert delta["changed_symbols"] == [
        {"path": "app.py", "symbol": "calm", "change": "edited", "lines": [1, 2]}
    ]
    assert delta["changed_symbols_total"] == 1


def test_changed_symbol_rows_cap_the_list_and_name_a_move():
    from repowise.core.analysis.change_health.models import ChangedSymbol, ChangeHealthDelta
    from repowise.server.mcp_server._change_health import (
        CHANGED_SYMBOLS_LIMIT,
        changed_symbol_rows,
    )

    moved = ChangedSymbol("pkg/b.py", "go", "function", "moved", 1, 4, ("a.py", "go"))
    rest = [
        ChangedSymbol("a.py", f"f{i}", "function", "added", i, i) for i in range(1, 60)
    ]
    delta = ChangeHealthDelta("available", "", None, None, "", None, changed_symbols=[moved, *rest])

    out = changed_symbol_rows(delta)

    assert len(out["changed_symbols"]) == CHANGED_SYMBOLS_LIMIT
    assert out["changed_symbols_total"] == 60
    assert out["changed_symbols"][0]["moved_from"] == {"path": "a.py", "symbol": "go"}
    assert "moved_from" not in out["changed_symbols"][1]


def test_changed_symbol_rows_add_nothing_when_no_symbol_changed():
    from repowise.core.analysis.change_health.models import ChangeHealthDelta
    from repowise.server.mcp_server._change_health import changed_symbol_rows

    delta = ChangeHealthDelta("available", "", None, None, "", None, changed_symbols=[])

    assert changed_symbol_rows(delta) == {}


# -- drill-down -------------------------------------------------------------


async def test_a_surfaced_finding_can_be_expanded_by_its_id(tool, make_repo):
    module = tool(seeded(make_repo))

    listing = await module.get_change_risk("HEAD", baseline=0)
    row = listing["health_delta"]["top_findings"][0]
    assert "inspect" not in row
    full = await module.get_change_risk("HEAD", baseline=0, include=["findings"])
    inspect = full["health_delta"]["top_findings"][0]["inspect"]
    assert inspect == f"get_change_risk(revspec='HEAD', finding_id={row['id']!r})"

    detail = await module.get_change_risk("HEAD", baseline=0, finding_id=row["id"])

    assert detail["finding"]["id"] == row["id"]
    assert "evidence" in detail["finding"]


async def test_a_drill_down_skips_the_blocks_it_never_returns(tool, make_repo, monkeypatch):
    module = tool(seeded(make_repo))
    listing = await module.get_change_risk("HEAD", baseline=0)
    row = listing["health_delta"]["top_findings"][0]

    async def _unexpected(*_a, **_k):
        raise AssertionError("a drill-down needs no tests, coverage or fix blocks")

    monkeypatch.setattr(module, "_attach_change_blocks", _unexpected)
    detail = await module.get_change_risk("HEAD", baseline=0, finding_id=row["id"])

    assert detail["finding"]["id"] == row["id"]


async def test_an_unknown_finding_id_says_so_and_lists_the_real_ones(tool, make_repo):
    module = tool(seeded(make_repo))

    result = await module.get_change_risk("HEAD", baseline=0, finding_id="chf_missing")

    assert "error" in result
    assert result["available"]


# -- honesty at the surface -------------------------------------------------


async def test_a_clean_change_says_analyzed_scope_not_safe(tool, make_repo):
    repo = make_repo()
    repo.commit("seed", {"app.py": "x = 1\n"})
    repo.commit("edit", {"app.py": "x = 2\n"})
    module = tool(repo)

    result = await module.get_change_risk("HEAD", baseline=0)

    assert result["directive"]["status"] == "clear_in_analyzed_scope"
    assert "analyzed scope" in result["health_delta"]["explanation"]
    assert "safe" not in result["directive"]["headline"].lower()


async def test_a_partial_comparison_never_reads_as_clear(tool, make_repo):
    repo = make_repo()
    repo.commit("seed", {"app.py": "x = 1\n"})
    repo.commit("mixed", {"app.py": python_complex("tangle", 18), "lib.lua": "local A = {}\nreturn A\n"})
    module = tool(repo)

    result = await module.get_change_risk("HEAD", baseline=0)

    assert result["health_delta"]["status"] == "partial"
    assert result["health_delta"]["skipped"]["total"] == 1
    assert any("not analysed" in reason for reason in result["directive"]["reasons"])


async def test_a_docs_only_change_says_there_is_no_code_to_analyse(tool, make_repo):
    repo = make_repo()
    repo.commit("seed", {"app.py": "x = 1\n", "CHANGES.rst": "a\n"})
    repo.commit("docs", {"CHANGES.rst": "b\n"})
    module = tool(repo)

    result = await module.get_change_risk("HEAD", baseline=0)

    assert result["directive"]["status"] == "clear_in_analyzed_scope"
    assert "No code changed" in result["directive"]["headline"]
    assert result["health_delta"]["skipped"]["by_reason"] == {"not_code": 1}


async def test_performance_findings_do_not_by_themselves_demand_review(tool, make_repo):
    repo = make_repo()
    repo.commit("seed", {"app.py": python_io_in_loop(in_loop=False)})
    repo.commit("loop", {"app.py": python_io_in_loop(in_loop=True)})
    module = tool(repo)

    result = await module.get_change_risk("HEAD", baseline=0)
    delta = result["health_delta"]

    assert delta["by_dimension"].get("performance")
    assert result["directive"]["status"] == "review_recommended"
    row = next(f for f in delta["top_findings"] if f["dimension"] == "performance")
    assert row["opportunity_id"]
    assert row["opportunity_rank"] is not None


async def test_every_surfaced_finding_carries_an_attribution(tool, make_repo):
    module = tool(seeded(make_repo))

    result = await module.get_change_risk("HEAD", baseline=0)

    for row in result["health_delta"]["top_findings"]:
        assert row["attribution"]["basis"]
        assert row["attribution"]["confidence"] in {"high", "medium", "low"}
        assert row["attribution"]["why"]


async def test_the_delta_names_the_analyzer_and_the_two_sides(tool, make_repo):
    module = tool(seeded(make_repo))

    default = (await module.get_change_risk("HEAD", baseline=0))["health_delta"]
    delta = (await module.get_change_risk("HEAD", baseline=0, include=["diagnostics"]))[
        "health_delta"
    ]

    # Comparison mechanics are a projection: absent by default, exact on request.
    assert not {"analyzer", "base", "head", "limits"} & set(default)
    assert delta["analyzer"]["analyzer_version"] > 0
    assert delta["base"]["sha"] and delta["head"]["sha"]
    assert delta["limits"]
    assert default["basis"] == delta["basis"] == "both_sides_analyzed"


# -- caching and concurrency ------------------------------------------------


def test_identical_concurrent_comparisons_run_once(make_repo, monkeypatch):
    repo = seeded(make_repo)
    service = ChangeHealthDeltaService(repo_path=str(repo.path))
    calls = {"n": 0}
    original = service.analyzer.analyze

    def counted(*args, **kwargs):
        calls["n"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(service.analyzer, "analyze", counted)
    request = DeltaRequest(str(repo.path), "HEAD")

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = [f.result() for f in [pool.submit(service.compare, request) for _ in range(4)]]

    # Two analyses (base and head) for one comparison, however many callers ask.
    assert calls["n"] == 2
    assert all(r.introduced_total == results[0].introduced_total for r in results)


def test_a_working_tree_comparison_is_keyed_by_content_not_by_head(make_repo):
    repo = make_repo()
    repo.commit("seed", {"app.py": "x = 1\n"})
    service = ChangeHealthDeltaService(repo_path=str(repo.path))
    request = DeltaRequest(str(repo.path), None)

    repo.write("app.py", python_complex("tangle", 18))
    first = service.compare(request)
    repo.write("app.py", "x = 1\n")
    second = service.compare(request)

    assert first.introduced_total >= 1
    assert second.introduced_total == 0


def test_every_request_filter_is_part_of_the_cache_key(make_repo):
    repo = seeded(make_repo)
    service = ChangeHealthDeltaService(repo_path=str(repo.path))
    pair = service.source.resolve("HEAD")
    plain = DeltaRequest(str(repo.path), "HEAD")
    # repo_path and revspec reach the key through the service and the resolved pair.
    for field in dataclasses.fields(DeltaRequest):
        if field.name in ("repo_path", "revspec", "dependents"):
            continue
        narrowed = dataclasses.replace(plain, **{field.name: ("vendor/",)})
        assert service._cache_key(narrowed, pair) != service._cache_key(plain, pair), field.name
        # A comma is legal inside a pattern, so one "a,b" pattern is not "a" and "b".
        joined = dataclasses.replace(plain, **{field.name: ("a,b",)})
        split = dataclasses.replace(plain, **{field.name: ("a", "b")})
        assert service._cache_key(joined, pair) != service._cache_key(split, pair), field.name
    counted = dataclasses.replace(plain, dependents={"app.py": 3})
    recounted = dataclasses.replace(plain, dependents={"app.py": 4})
    assert len({service._cache_key(r, pair) for r in (plain, counted, recounted)}) == 3


async def test_include_paths_as_a_string_filters_like_the_list(tool, make_repo):
    repo = make_repo()
    repo.commit("seed", {"app.py": "x = 1\n"})
    repo.commit(
        "add",
        {"app.py": python_complex("a", 16), "vendor/lib.py": python_complex("b", 16)},
    )
    module = tool(repo)

    async def changed(**kwargs):
        result = await module.get_change_risk("HEAD", baseline=0, **kwargs)
        return result["health_delta"]["scope"]["changed"]

    assert await changed(include_paths="vendor/") == 1
    assert await changed(include_paths=["vendor/"]) == 1
    assert await changed(include_paths="docs/, vendor/") == 1
    # A filtered result is never served to the unfiltered call.
    assert await changed() == 2


async def test_include_paths_scope_the_score_and_every_block_that_reads_the_files(
    tool, make_repo, monkeypatch
):
    repo = make_repo()
    repo.commit("seed", {"app.py": "x = 1\n"})
    repo.commit(
        "add",
        {"app.py": python_complex("a", 16), "vendor/lib.py": python_complex("b", 16)},
    )
    module = tool(repo)
    # The changed-lines read every enrichment block shares, seen at the cross-repo join.
    seen: list[list[str]] = []

    async def cross_repo_tests(_alias, files):
        seen.append(files)

    monkeypatch.setattr(module, "cross_repo_tests", cross_repo_tests)

    result = await module.get_change_risk(
        "HEAD", baseline=0, include_paths="vendor/", include=["diagnostics"]
    )

    assert result["features"]["nf"] == 1
    assert result["health_delta"]["scope"]["changed"] == 1
    assert seen == [["vendor/lib.py"]]
    nothing = await module.get_change_risk("HEAD", baseline=0, include_paths="docs/")
    assert nothing["status"] == "nothing_to_score"


async def test_block_timings_ride_only_the_debug_meta(tool, make_repo, monkeypatch):
    from repowise.server.mcp_server._meta import DEBUG_META_ENV
    from repowise.server.mcp_server.tool_change_risk import cache

    module = tool(seeded(make_repo))
    monkeypatch.delenv(DEBUG_META_ENV, raising=False)
    plain = await module.get_change_risk("HEAD", baseline=0)
    assert "block_timing_ms" not in plain.get("_meta", {})

    monkeypatch.setattr(cache, "_SCORED", type(cache._SCORED)())
    monkeypatch.setenv(DEBUG_META_ENV, "1")
    timed = (await module.get_change_risk("HEAD", baseline=0))["_meta"]["block_timing_ms"]
    assert {"score", "health_delta", "impacted_tests", "patch_coverage"} <= set(timed)
    assert all(isinstance(ms, int) and ms >= 0 for ms in timed.values())
