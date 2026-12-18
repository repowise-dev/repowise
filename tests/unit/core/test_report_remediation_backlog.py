"""The remediation backlog: grouping, dependency rules, quick wins and phases."""

from __future__ import annotations

import copy
import dataclasses
import json
import random
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from repowise.core.report.remediation.backlog import (
    DEFAULT_GROUPING_POINTS,
    BacklogContext,
    link_tests_first,
    plan_backlog,
    unit_weight,
)
from repowise.core.report.remediation.model import unit_id, validate

FIXTURE = Path(__file__).parents[2] / "fixtures" / "remediation" / "document_v1.json"
POINTS = DEFAULT_GROUPING_POINTS


def _doc() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _fixture_units() -> list[dict[str, Any]]:
    """The fixture's units without the test unit ``dep.tests_first`` adds."""
    return [u for u in _doc()["units"] if u["theme"] != "tests"]


def _unit(
    name: str,
    *,
    repo: str = "app",
    component: str | None = "core",
    theme: str = "complexity",
    kind: str = "finding",
    path: str | None = None,
    bucket: str = "S",
    tested: bool = True,
    **over: Any,
) -> dict[str, Any]:
    path = path or f"src/{component or 'root'}/{name}.py"
    unit = {
        "id": unit_id(repo, theme, kind, f"{path}::{name}"),
        "repo": repo,
        "component": component,
        "theme": theme,
        "kind": kind,
        "rule": kind,
        "layer": "fix_first",
        "identity": f"{path}::{name}",
        "title": f"{kind} {name}",
        "locations": [{"path": path, "symbol": name, "line_start": 1, "line_end": 10}],
        "facts": {"ccn": 12, "callers": 1, "lines_touched": 10},
        "basis": "measured",
        "confidence": "high",
        "size": {"driver": "lines_touched", "value": 10, "bucket": bucket},
        "effort": None,
        "risk_if_not_done": [f"risk of {name}"],
        "tests": {
            "reaching": ["tests/test_x.py"] if tested else [],
            "basis": "measured" if tested else "none",
            "missing": not tested,
            "nearest_test_file": None,
        },
        "plan": None,
        "first_step": None,
        "safe_to_delete": False,
        "status": "open",
    }
    unit.update(over)
    return unit


def _secret(name: str = "key", repo: str = "app", component: str | None = "config") -> dict:
    return _unit(
        name,
        repo=repo,
        component=component,
        theme="security",
        kind="aws_access_key",
        size={"driver": "secrets", "value": 1, "bucket": "S"},
    )


def _plan(units: list[dict], ctx: BacklogContext | None = None, grouping: dict | None = None):
    return plan_backlog(
        units, context=ctx or BacklogContext(), grouping=grouping or POINTS, weight=unit_weight
    )


def _by_id(backlog) -> dict[str, dict]:
    return {p["id"]: p for p in backlog.packages}


# ---------------------------------------------------------------------------
# Fixture
# ---------------------------------------------------------------------------


def test_fixture_units_give_the_fixture_backlog() -> None:
    doc = _doc()
    ctx = BacklogContext(dispositions={("lending", None): "invest", ("portal", None): "leave"})
    backlog = _plan(_fixture_units(), ctx)

    expected = {p["id"]: p for p in doc["packages"]}
    got = _by_id(backlog)
    assert set(got) == set(expected)
    for pid, pkg in got.items():
        assert pkg["phase"] == expected[pid]["phase"], pid
        assert pkg["depends_on"] == expected[pid]["depends_on"], pid
        assert pkg["units"] == sorted(expected[pid]["units"]), pid
        assert pkg["effort"] == expected[pid]["effort"], pid
        assert pkg["agent_plans"] == expected[pid]["agent_plans"], pid
    assert backlog.quick_wins == doc["quick_wins"]
    assert {u["id"] for u in backlog.units} == {u["id"] for u in doc["units"]}
    assert [(r["phase"], sorted(r["packages"]), r["size_points"]) for r in backlog.roadmap] == [
        (r["phase"], sorted(r["packages"]), r["size_points"]) for r in doc["roadmap"]
    ]

    rebuilt = dict(
        doc,
        units=backlog.units,
        packages=backlog.packages,
        quick_wins=backlog.quick_wins,
        roadmap=backlog.roadmap,
    )
    assert validate(rebuilt) == []


def test_input_units_are_not_changed() -> None:
    units = _fixture_units()
    before = copy.deepcopy(units)
    _plan(units)
    assert units == before


def test_same_backlog_whatever_the_input_order() -> None:
    units = _fixture_units() + [_unit(f"f{i}", path=f"src/d{i % 3}/f{i}.py") for i in range(12)]
    first = dataclasses.asdict(_plan(units))
    shuffled = units[:]
    random.Random(7).shuffle(shuffled)
    again = dataclasses.asdict(_plan(shuffled))
    assert again["packages"] == first["packages"]
    assert again["quick_wins"] == first["quick_wins"]
    assert again["roadmap"] == first["roadmap"]
    assert sorted(u["id"] for u in again["units"]) == sorted(u["id"] for u in first["units"])


# ---------------------------------------------------------------------------
# Grouping
# ---------------------------------------------------------------------------


def test_a_package_over_the_max_splits_by_directory_keeping_co_change_partners() -> None:
    units = [_unit(f"a{i}", path=f"src/a/a{i}.py", bucket="L") for i in range(3)]
    units += [_unit(f"b{i}", path=f"src/b/b{i}.py", bucket="L") for i in range(3)]
    ctx = BacklogContext(co_change={"app": [("src/a/a0.py", "src/b/b0.py")]})
    backlog = _plan(units, ctx, {"max_package": 9, "min_package": 1})

    parts = {p["id"]: p for p in backlog.packages}
    assert set(parts) == {"wp-app-core-complexity-1", "wp-app-core-complexity-2"}
    paths = {pid: {f["path"] for f in p["files"]} for pid, p in parts.items()}
    together = [pid for pid, ps in paths.items() if {"src/a/a0.py", "src/b/b0.py"} <= ps]
    assert len(together) == 1
    assert all(p["effort"]["size_points"] <= 9 for p in parts.values())
    assert parts["wp-app-core-complexity-1"]["title"].endswith("(app), part 1")


def test_small_packages_of_one_theme_fold_into_small_fixes() -> None:
    units = [
        _unit("x", component="alpha", theme="dead-code", kind="unused_export"),
        _unit("y", component="beta", theme="dead-code", kind="unused_export"),
        _unit("z", component="gamma", theme="performance", kind="perf_fix"),
    ]
    got = _by_id(_plan(units))
    assert set(got) == {"wp-app-small-fixes-dead-code", "wp-app-gamma-performance"}
    small = got["wp-app-small-fixes-dead-code"]
    assert small["component"] is None
    assert small["units"] == sorted(u["id"] for u in units[:2])
    assert "small fixes" in small["title"] and "Folded from 2 components" in small["scope"]


def test_package_ids_are_stable_across_runs() -> None:
    units = [_unit(f"f{i}", component=f"c{i % 2}", bucket="M") for i in range(6)]
    assert [p["id"] for p in _plan(units).packages] == [p["id"] for p in _plan(units).packages]


# ---------------------------------------------------------------------------
# Dependency rules
# ---------------------------------------------------------------------------


def test_tests_first_adds_one_characterization_unit_per_untested_function() -> None:
    a = _unit("calc", tested=False, facts={"ccn": 30})
    b = _unit("calc", tested=False, kind="extract_method", facts={"ccn": 30})
    linked = link_tests_first([a, b])
    tests = [u for u in linked if u["theme"] == "tests"]
    assert len(tests) == 1
    test_unit = tests[0]
    assert test_unit["id"] == unit_id("app", "tests", "characterization", "src/core/calc.py::calc")
    assert test_unit["size"] == {"driver": "basis_paths", "value": 20, "bucket": "M"}
    sources = [u for u in linked if u["id"] in (a["id"], b["id"])]
    assert all(u["facts"]["extra"]["tests_unit"] == test_unit["id"] for u in sources)
    assert link_tests_first(linked) == linked

    backlog = _plan([a, b])
    deps = _by_id(backlog)["wp-app-core-complexity"]["depends_on"]
    assert deps == [{"package": "wp-app-core-tests", "rule": "dep.tests_first"}]


def test_tests_first_reuses_a_tests_unit_the_source_layer_wrote() -> None:
    src = _unit("calc", tested=False)
    existing = _unit("calc", theme="tests", kind="untested_complexity", tested=False)
    linked = link_tests_first([src, existing])
    assert len(linked) == 2
    linked_src = next(u for u in linked if u["id"] == src["id"])
    assert linked_src["facts"]["extra"]["tests_unit"] == existing["id"]


def test_tested_units_get_no_test_unit() -> None:
    assert len(link_tests_first([_unit("calc", tested=True)])) == 1


def test_dead_first_and_secrets_first() -> None:
    units = [
        _unit("calc"),
        _unit("old", theme="dead-code", kind="unused_export", safe_to_delete=True),
        _secret(),
        _secret("other", component="infra"),
    ]
    got = _by_id(_plan(units))
    rules = {(d["package"], d["rule"]) for d in got["wp-app-core-complexity"]["depends_on"]}
    assert rules == {
        ("wp-app-core-dead-code", "dep.dead_first"),
        ("wp-app-small-fixes-security", "dep.secrets_first"),
    }
    assert got["wp-app-small-fixes-security"]["depends_on"] == []
    assert got["wp-app-small-fixes-security"]["title"] == "Remove live secrets: small fixes (app)"


def test_secret_packages_in_two_components_do_not_depend_on_each_other() -> None:
    units = [_secret(), _secret("other", component="infra")]
    got = _by_id(_plan(units, grouping={"max_package": 40, "min_package": 1}))
    assert all(p["depends_on"] == [] for p in got.values())


def test_cycle_before_split() -> None:
    breaker = _unit(
        "cyc", theme="structure", kind="break_cycle", component="graph", path="src/graph/a.py"
    )
    other_breaker = _unit(
        "cyc2", theme="structure", kind="break_cycle", component="mesh", path="src/mesh/m.py"
    )
    split = _unit(
        "big", theme="structure", kind="split_file", component="core", path="src/graph/a.py"
    )
    lone = _unit(
        "lone", theme="structure", kind="split_file", component="core", path="src/core/z.py"
    )
    ctx = BacklogContext(cycle_files={"app": frozenset({"src/graph/a.py", "src/core/z.py"})})
    grouping = {"max_package": 40, "min_package": 1}

    got = _by_id(_plan([breaker, other_breaker, split], ctx, grouping))
    assert got["wp-app-core-structure"]["depends_on"] == [
        {"package": "wp-app-graph-structure", "rule": "dep.cycle_before_split"}
    ]
    # No Break Cycle unit touches the file: no edge to an unrelated cycle.
    got = _by_id(_plan([breaker, other_breaker, lone], ctx, grouping))
    assert got["wp-app-core-structure"]["depends_on"] == []
    # Outside a cycle, no edge.
    got = _by_id(_plan([breaker, lone], BacklogContext(), grouping))
    assert got["wp-app-core-structure"]["depends_on"] == []


# ---------------------------------------------------------------------------
# Quick wins
# ---------------------------------------------------------------------------


def test_quick_win_eligibility() -> None:
    ok = _unit("ok")
    cases = {
        "medium": _unit("m", bucket="M"),
        "low_confidence": _unit("lc", confidence="medium"),
        "untested": _unit("ut", tested=False),
        "wide": _unit("wd", facts={"dependents": 4}),
        "judgment": _unit(
            "jd",
            plan={
                "plan_id": "rp_1",
                "type": "extract_class",
                "applicability": "judgment",
                "steps": 2,
                "command": "",
            },
        ),
        "cycle": _unit("cy", theme="structure", kind="break_cycle"),
        "secret": _secret(),
        "acked": _unit("ak", status="ack"),
    }
    wide_extract = _unit("we", kind="extract_method", facts={"dependents": 40})
    deletion = _unit(
        "dl", theme="dead-code", kind="unused_export", tested=False, safe_to_delete=True
    )
    wins = _plan([ok, wide_extract, deletion, *cases.values()]).quick_wins
    assert set(wins) == {ok["id"], wide_extract["id"], deletion["id"]}


def test_quick_wins_rank_by_value_and_cap_per_theme_and_overall() -> None:
    units = [_unit(f"c{i}", path=f"src/c/c{i}.py") for i in range(8)]
    units[3]["facts"] = {**units[3]["facts"], "hotspot": True, "fix_count_6m": 2}
    for theme, kind in (
        ("performance", "perf_fix"),
        ("dead-code", "unused_export"),
        ("structure", "move_method"),
    ):
        units += [_unit(f"{kind}{i}", theme=theme, kind=kind) for i in range(6)]
    wins = _plan(units).quick_wins
    assert len(wins) == 15
    assert wins[0] == units[3]["id"]
    themes = [next(u["theme"] for u in units if u["id"] == w) for w in wins]
    assert max(themes.count(t) for t in set(themes)) <= 5


# ---------------------------------------------------------------------------
# Phases
# ---------------------------------------------------------------------------


def _phase_units() -> list[dict]:
    return [
        _secret(),
        _unit("calc", tested=False, bucket="L"),
        _unit("old", theme="dead-code", kind="unused_export", bucket="M"),
        _unit("kt", theme="knowledge", kind="bus_factor", bucket="L"),
        _unit("split", theme="structure", kind="split_file", component="core", bucket="L"),
        _unit("quiet", component="legacy", bucket="L"),
    ]


def test_phases_follow_theme_and_disposition_and_never_precede_a_dependency() -> None:
    ctx = BacklogContext(dispositions={("app", None): "invest", ("app", "legacy"): "contain"})
    backlog = _plan(_phase_units(), ctx)
    got = _by_id(backlog)
    assert got["wp-app-config-security"]["phase"] == 0
    assert got["wp-app-core-dead-code"]["phase"] == 1
    assert got["wp-app-core-tests"]["phase"] == 1
    assert got["wp-app-core-complexity"]["phase"] == 2
    assert got["wp-app-root-knowledge"]["phase"] == 3
    assert got["wp-app-core-structure"]["phase"] == 3
    assert got["wp-app-legacy-complexity"]["phase"] == 3
    for pkg in backlog.packages:
        for dep in pkg["depends_on"]:
            assert got[dep["package"]]["phase"] <= pkg["phase"]
    assert [p["phase"] for p in backlog.packages] == sorted(p["phase"] for p in backlog.packages)
    assert [r["phase"] for r in backlog.roadmap] == [0, 1, 2, 3]


def test_a_phase_override_is_applied_recorded_and_pushes_dependents() -> None:
    ctx = BacklogContext(phase_overrides={"wp-app-core-dead-code": 3, "wp-app-gone": 1})
    got = _by_id(_plan(_phase_units(), ctx))
    assert got["wp-app-core-dead-code"]["phase"] == 3
    assert got["wp-app-core-dead-code"]["phase_override"] == {"computed": 1, "requested": 3}
    assert got["wp-app-core-complexity"]["phase"] == 3  # depends on dead code (dep.dead_first)
    assert "phase_override" not in got["wp-app-core-complexity"]

    early = BacklogContext(phase_overrides={"wp-app-core-complexity": 0})
    got = _by_id(_plan(_phase_units(), early))
    assert got["wp-app-core-complexity"]["phase"] == 1  # its dependencies sit in phase 1
    assert got["wp-app-core-complexity"]["phase_override"] == {"computed": 2, "requested": 0}


def test_an_invalid_phase_override_is_refused() -> None:
    with pytest.raises(ValueError, match="phase override"):
        _plan(_phase_units(), BacklogContext(phase_overrides={"wp-app-core-tests": 7}))


def test_invest_packages_lead_their_phase() -> None:
    units = [_unit("a", component="aaa", bucket="L"), _unit("z", component="zzz", bucket="L")]
    ctx = BacklogContext(dispositions={("app", "aaa"): "maintain", ("app", "zzz"): "invest"})
    assert [p["component"] for p in _plan(units, ctx).packages] == ["zzz", "aaa"]


# ---------------------------------------------------------------------------
# Package fields
# ---------------------------------------------------------------------------


def test_owner_team_and_reassess_after() -> None:
    ctx = BacklogContext(
        owner_teams={("app", None): "platform", ("app", "core"): "payments-team"},
        start_date=date(2027, 1, 4),
    )
    got = _by_id(_plan(_phase_units(), ctx))
    assert got["wp-app-core-complexity"]["owner_team"] == "payments-team"
    assert got["wp-app-config-security"]["owner_team"] == "platform"
    assert got["wp-app-config-security"]["reassess_after"] == "2027-03-01"  # phase 0 + 8 weeks
    assert got["wp-app-core-complexity"]["reassess_after"] == "2027-04-12"  # week 6 + 8
    assert _by_id(_plan(_phase_units()))["wp-app-core-tests"]["reassess_after"] is None


def test_package_fields_from_units() -> None:
    lead = _unit(
        "allocate",
        bucket="L",
        facts={"ccn": 48, "fix_count_6m": 6, "lines_touched": 160, "reaching_tests": 3},
    )
    plan = {
        "plan_id": "rp_1",
        "type": "extract_method",
        "applicability": "mechanical",
        "steps": 3,
        "command": "repowise health --plan rp_1",
    }
    small = _unit(
        "late_fee",
        kind="extract_method",
        path=lead["locations"][0]["path"],
        plan=plan,
        risk_if_not_done=["risk of allocate", "Hotspot"],
    )
    pkg = _by_id(_plan([lead, small]))["wp-app-core-complexity"]
    assert pkg["title"] == "Reduce complexity in core (app)"
    assert pkg["scope"] == (
        "2 units in 1 file and 2 functions. Lead finding: finding allocate (CCN 48, 6 bug-fix commits in 6 months)."
    )
    assert pkg["files"] == [
        {
            "path": "src/core/allocate.py",
            "functions": ["allocate", "late_fee"],
            "lines_touched": 170,
        }
    ]
    assert pkg["effort"] == {
        "hours": None,
        "breakdown": None,
        "size_points": 4,
        "buckets": {"S": 1, "L": 1},
    }
    assert pkg["risk_if_not_done"] == ["risk of allocate", "Hotspot"]
    assert pkg["protecting_tests"] == {
        "reaching": 3,
        "top_files": ["tests/test_x.py"],
        "missing": [],
    }
    assert pkg["agent_plans"] == {"units": [small["id"]], "share": 0.25}
    assert pkg["acceptance"][0] == "all 2 units closed when this report is re-run against this one"


def test_unit_weight_reads_hours_when_a_sizer_wrote_them() -> None:
    sized = _unit("x", effort={"hours": [4.0, 6.0, 9.0], "breakdown": {}})
    assert unit_weight(sized) == 6.0
    assert unit_weight(_unit("y", bucket="XL")) == 5.0


def test_marked_units_stay_in_the_document_but_out_of_packages() -> None:
    acked = _unit("ak", status="false_positive")
    backlog = _plan([acked, _unit("ok")])
    assert acked["id"] in {u["id"] for u in backlog.units}
    assert all(acked["id"] not in p["units"] for p in backlog.packages)


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------


def test_backlog_units_are_ordered_by_id() -> None:
    units = [_unit("b"), _unit("a"), _unit("c", tested=False)]
    ids = [u["id"] for u in _plan(units).units]
    assert ids == sorted(ids) and len(ids) == 4


def test_explicit_none_extra_is_handled() -> None:
    unit = _unit("calc", tested=False, facts={"ccn": 4, "extra": None})
    linked = link_tests_first([unit])
    assert next(u for u in linked if u["id"] == unit["id"])["facts"]["extra"]["tests_unit"]


def test_a_marked_tests_unit_is_not_linked_or_replaced() -> None:
    src = _unit("calc", tested=False)
    acked = _unit("calc", theme="tests", kind="untested_complexity", tested=False, status="ack")
    linked = link_tests_first([src, acked])
    assert len(linked) == 2
    assert "extra" not in next(u for u in linked if u["id"] == src["id"])["facts"]


def test_slug_colliding_components_get_distinct_package_ids() -> None:
    units = [
        _unit("a", component=None, bucket="M", path="src/a.py"),
        _unit("b", component="root", bucket="M", path="src/b.py"),
    ]
    backlog = _plan(units)
    ids = [p["id"] for p in backlog.packages]
    assert len(set(ids)) == 2 and "wp-app-root-complexity" in ids
    assert (
        validate(
            dict(
                _doc(),
                units=backlog.units,
                packages=backlog.packages,
                quick_wins=[],
                roadmap=backlog.roadmap,
            )
        )
        == []
    )


def test_slug_colliding_repos_get_distinct_package_ids() -> None:
    units = [
        {**_unit(repo, bucket="M", path="src/a.py"), "repo": repo}
        for repo in ("foo-bar", "foo_bar", "foo.bar")
    ]
    ids = [p["id"] for p in _plan(units).packages]
    assert len(ids) == 3 and len(set(ids)) == 3


def test_mutual_cycle_prerequisites_keep_one_direction() -> None:
    grouping = {"max_package": 40, "min_package": 1}
    units = [
        _unit("brA", theme="structure", kind="break_cycle", component="ca", path="src/a.py"),
        _unit("spA", theme="structure", kind="split_file", component="ca", path="src/b.py"),
        _unit("brB", theme="structure", kind="break_cycle", component="cb", path="src/b.py"),
        _unit("spB", theme="structure", kind="split_file", component="cb", path="src/a.py"),
    ]
    ctx = BacklogContext(cycle_files={"app": frozenset({"src/a.py", "src/b.py"})})
    got = _by_id(_plan(units, ctx, grouping))
    assert got["wp-app-ca-structure"]["depends_on"] == [
        {"package": "wp-app-cb-structure", "rule": "dep.cycle_before_split"}
    ]
    assert got["wp-app-cb-structure"]["depends_on"] == []


def test_a_package_follows_its_prerequisite_inside_a_phase() -> None:
    units = [
        _unit("adv", component="a", theme="dependencies", kind="upgrade"),
        _secret(component="z"),
    ]
    assert [p["id"] for p in _plan(units).packages] == [
        "wp-app-z-security",
        "wp-app-a-dependencies",
    ]


def test_lowering_a_prerequisite_lowers_its_dependents() -> None:
    grouping = {"max_package": 40, "min_package": 1}
    units = [
        _unit(
            "br", theme="structure", kind="break_cycle", component="g", path="src/a.py", bucket="L"
        ),
        _unit(
            "ex",
            theme="structure",
            kind="extract_class",
            component="c",
            path="src/a.py",
            bucket="L",
        ),
    ]
    ctx = BacklogContext(cycle_files={"app": frozenset({"src/a.py"})})
    assert _by_id(_plan(units, ctx, grouping))["wp-app-c-structure"]["phase"] == 3
    ctx = dataclasses.replace(ctx, phase_overrides={"wp-app-g-structure": 2})
    assert _by_id(_plan(units, ctx, grouping))["wp-app-c-structure"]["phase"] == 2


def test_a_medium_security_code_kind_is_not_phase_zero() -> None:
    medium = _unit(
        "tls",
        theme="security",
        kind="tls_verify_false",
        bucket="M",
        facts={"extra": {"severity": "medium"}},
    )
    high = _unit("ev", component="other", theme="security", kind="eval_call", bucket="M")
    got = _by_id(_plan([medium, high]))
    assert got["wp-app-core-security"]["phase"] == 2
    assert got["wp-app-other-security"]["phase"] == 0


def test_small_fixes_take_the_earliest_phase_of_their_components() -> None:
    units = [_unit(c, component=c, confidence="medium") for c in ("q1", "q2")]
    ctx = BacklogContext(
        dispositions={("app", None): "invest", ("app", "q1"): "contain", ("app", "q2"): "contain"}
    )
    assert _by_id(_plan(units, ctx))["wp-app-small-fixes-complexity"]["phase"] == 3
    ctx = dataclasses.replace(ctx, dispositions={**ctx.dispositions, ("app", "q2"): "invest"})
    assert _by_id(_plan(units, ctx))["wp-app-small-fixes-complexity"]["phase"] == 2


def test_a_fold_over_the_max_splits() -> None:
    units = [_unit(f"u{i}", component=f"c{i}", path=f"src/c{i}/u.py") for i in range(5)]
    got = _plan(units, grouping={"max_package": 3, "min_package": 2}).packages
    assert sorted(p["id"] for p in got) == [
        "wp-app-small-fixes-complexity-1",
        "wp-app-small-fixes-complexity-2",
    ]
    assert all(p["effort"]["size_points"] <= 3 for p in got)
    assert sorted(p["title"] for p in got) == [
        "Reduce complexity: small fixes (app), part 1",
        "Reduce complexity: small fixes (app), part 2",
    ]


def test_an_unknown_blast_radius_is_not_a_quick_win() -> None:
    unknown = _unit("u", facts={})
    assert _plan([unknown]).quick_wins == []


def test_inside_a_phase_risk_then_change_frequency_then_effort_order_packages() -> None:
    quiet = _unit("quiet", component="a", bucket="L")
    busy = _unit("busy", component="b", bucket="L", facts={"ccn": 12, "churn_90d": 9})
    hot = _unit("hot", component="c", bucket="L", facts={"ccn": 12, "hotspot": True})
    cheap = _unit("cheap", component="d", bucket="M")
    order = [p["component"] for p in _plan([quiet, busy, hot, cheap]).packages]
    # hot has the highest value, busy changes most, cheap is the smaller of the rest.
    assert order == ["c", "b", "d", "a"]
    assert _by_id(_plan([hot]))["wp-app-c-complexity"]["priority"] == {
        "value": 2,
        "bug_fixes_6m": 0,
        "commits_90d": 0,
    }


def test_first_engagement_is_phases_0_and_1_then_the_top_of_the_next_code_phase() -> None:
    from repowise.core.report.remediation.backlog import first_engagement

    units = [_unit(n, component=n, bucket="L") for n in ("a", "b", "c")]
    packages = _plan(units).packages
    assert all(p["phase"] == 2 for p in packages)
    assert first_engagement(packages) == [p["id"] for p in packages[:2]]
    packages[2]["phase"] = 1
    assert first_engagement(packages) == [packages[2]["id"], packages[0]["id"], packages[1]["id"]]
    for p in packages[:2]:
        p["theme"] = "knowledge"
    assert first_engagement(packages) == [packages[2]["id"]]


def test_a_repos_knowledge_units_make_one_package_with_contract_acceptance() -> None:
    units = [
        _unit(
            n,
            component=n,
            theme="knowledge",
            kind="bus_factor_1",
            locations=[],
            facts={"nloc": 100, "bus_factor": 1, "extra": {"files": 3}},
        )
        for n in ("billing", "ledger", "auth")
    ]
    (pkg,) = _plan(units).packages
    assert pkg["id"] == "wp-app-root-knowledge"
    assert pkg["title"] == "Spread knowledge: 3 components (app)"
    assert "Folded from 3 components: auth, billing, ledger." in pkg["scope"]
    assert any("walkthrough" in a for a in pkg["acceptance"])
    assert any("second engineer" in a for a in pkg["acceptance"])


def test_lead_note_does_not_repeat_a_ccn_the_title_quotes() -> None:
    unit = _unit(
        "f", title="Start breaking up f (CCN 29, 118 lines)", facts={"ccn": 34, "fix_count_6m": 11}
    )
    (pkg,) = _plan([unit]).packages
    assert pkg["scope"].endswith("(CCN 29, 118 lines) (11 bug-fix commits in 6 months).")


def test_annotations_mark_unsplittable_and_coordinate_by_shared_file_and_import() -> None:
    from repowise.core.report.remediation.backlog import annotate_packages

    big = _unit("big", component="a", path="src/a/big.py", bucket="XL")
    dead = _unit("gone", component="a", path="src/a/big.py", theme="dead-code", kind="unused")
    user = _unit("user", component="b", path="src/b/user.py")
    ctx = BacklogContext(imports={"app": [("src/b/user.py", "src/a/big.py")]})
    backlog = _plan([big, dead, user], ctx)
    annotate_packages(
        backlog.packages, backlog.units, context=ctx, max_package=4, weight=unit_weight
    )
    got = _by_id(backlog)
    assert got["wp-app-a-complexity"]["unsplittable"] is True
    assert {"package": "wp-app-a-dead-code", "reason": "both change src/a/big.py"} in got[
        "wp-app-a-complexity"
    ]["coordinate_with"]
    assert got["wp-app-b-complexity"]["coordinate_with"] == [
        {"package": p, "reason": "src/b/user.py imports src/a/big.py"}
        for p in ("wp-app-a-complexity", "wp-app-a-dead-code")
    ]
