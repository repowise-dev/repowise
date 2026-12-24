"""Tests for architecture conformance — matchers, rule checking, cycles, IO.

The negative cases are load-bearing: a clean graph must produce no violations,
a behavioral co-change edge must never count as a dependency, and an ``allow``
exception must suppress an otherwise-denied edge.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from repowise.core.build_units.services import RepoServices
from repowise.core.workspace.config import (
    ConformanceConfig,
    ConformanceRule,
    RepoEntry,
    WorkspaceConfig,
)
from repowise.core.workspace.conformance import (
    CONFORMANCE_FILENAME,
    ConformanceReport,
    build_conformance_report,
    check_conformance,
    compile_matcher,
    load_conformance_report,
    rule_matchers,
    run_conformance_check,
    save_conformance_report,
    tags_by_repo_from_config,
)
from repowise.core.workspace.cycles import detect_cycles
from repowise.core.workspace.system_graph import (
    SystemEdge,
    SystemGraph,
    SystemNode,
    _keep_former_names,
)

# ---------------------------------------------------------------------------
# Fixture builders
# ---------------------------------------------------------------------------


def _node(node_id, repo=None, name=None, service_path=None) -> SystemNode:
    return SystemNode(
        id=node_id,
        repo=repo or node_id.split("::", 1)[0],
        service_path=service_path,
        name=name or node_id,
    )


def _edge(source, target, kind="http", structural=True, match="exact") -> SystemEdge:
    return SystemEdge(
        id=f"{source}->{target}:{kind}",
        source=source,
        target=target,
        kind=kind,
        match_type=match,
        confidence=1.0,
        weight=1,
        structural=structural,
    )


def _graph(nodes, edges) -> SystemGraph:
    return SystemGraph(nodes=nodes, edges=edges)


# ---------------------------------------------------------------------------
# Matchers
# ---------------------------------------------------------------------------


def test_wildcard_matcher_matches_any():
    pred = compile_matcher("*")
    assert pred(_node("frontend"), {}) is True
    assert pred(_node("db"), {}) is True


def test_tag_matcher_matches_repo_tag():
    pred = compile_matcher("tag:edge")
    tags = {"frontend": ["edge", "ui"], "db": []}
    assert pred(_node("frontend"), tags) is True
    assert pred(_node("db"), tags) is False


def test_glob_matcher_matches_id_repo_and_name():
    # bare alias matches the repo
    assert compile_matcher("frontend")(_node("frontend"), {}) is True
    # glob over a service node id
    svc = _node("api::services/auth", repo="api", name="auth", service_path="services/auth")
    assert compile_matcher("api::*")(svc, {}) is True
    # name match
    assert compile_matcher("auth")(svc, {}) is True
    # non-match
    assert compile_matcher("payments")(_node("frontend"), {}) is False


# ---------------------------------------------------------------------------
# Rule checking — violation + clean
# ---------------------------------------------------------------------------


def test_deny_rule_flags_violating_dependency():
    g = _graph(
        [_node("frontend"), _node("db")],
        [_edge("frontend", "db")],
    )
    violations = check_conformance(g, [ConformanceRule(source="frontend", target="db")])
    assert len(violations) == 1
    v = violations[0]
    assert v.source == "frontend"
    assert v.target == "db"
    assert v.edge_kind == "http"
    assert v.rule_source == "frontend"
    assert v.rule_target == "db"


def test_clean_graph_has_no_violations():
    g = _graph(
        [_node("frontend"), _node("api"), _node("db")],
        [_edge("frontend", "api"), _edge("api", "db")],
    )
    # frontend must not talk to db directly; it doesn't (only api -> db).
    violations = check_conformance(g, [ConformanceRule(source="frontend", target="db")])
    assert violations == []


def test_wildcard_deny_rule():
    g = _graph(
        [_node("frontend"), _node("api"), _node("legacy")],
        [_edge("frontend", "legacy"), _edge("api", "legacy")],
    )
    violations = check_conformance(g, [ConformanceRule(source="*", target="legacy")])
    assert {v.source for v in violations} == {"frontend", "api"}


def test_allow_rule_whitelists_exception():
    g = _graph(
        [_node("frontend"), _node("migrations"), _node("db")],
        [_edge("frontend", "db"), _edge("migrations", "db")],
    )
    rules = [
        ConformanceRule(source="*", target="db"),  # deny all -> db
        ConformanceRule(source="migrations", target="db", allow=True),  # except migrations
    ]
    violations = check_conformance(g, rules)
    assert [v.source for v in violations] == ["frontend"]


def test_behavioral_edge_is_never_a_violation():
    g = _graph(
        [_node("frontend"), _node("db")],
        [_edge("frontend", "db", kind="co_change", structural=False)],
    )
    violations = check_conformance(g, [ConformanceRule(source="frontend", target="db")])
    assert violations == []


def test_tag_based_rule():
    g = _graph(
        [_node("frontend"), _node("admin"), _node("db")],
        [_edge("frontend", "db"), _edge("admin", "db")],
    )
    tags = {"frontend": ["ui"], "admin": ["ui"], "db": ["data"]}
    violations = check_conformance(g, [ConformanceRule(source="tag:ui", target="tag:data")], tags)
    assert {v.source for v in violations} == {"frontend", "admin"}


def test_no_deny_rules_yields_no_violations():
    g = _graph([_node("a"), _node("b")], [_edge("a", "b")])
    # only an allow rule present
    assert check_conformance(g, [ConformanceRule(source="a", target="b", allow=True)]) == []


# ---------------------------------------------------------------------------
# Cycle detection
# ---------------------------------------------------------------------------


def test_two_node_cycle():
    g = _graph(
        [_node("a"), _node("b")],
        [_edge("a", "b"), _edge("b", "a")],
    )
    cycles, total, _capped = detect_cycles(g)
    assert len(cycles) == 1
    assert total == 1
    assert set(cycles[0].nodes) == {"a", "b"}
    assert len(cycles[0].edge_ids) == 2


def test_longer_cycle():
    g = _graph(
        [_node("a"), _node("b"), _node("c")],
        [_edge("a", "b"), _edge("b", "c"), _edge("c", "a")],
    )
    cycles, total, _capped = detect_cycles(g)
    assert len(cycles) == 1
    assert total == 1
    assert set(cycles[0].nodes) == {"a", "b", "c"}
    assert cycles[0].length == 3


def test_cycles_start_at_smallest_node_id():
    # Regression test for #4507: nx.simple_cycles begins each cycle at whatever
    # node its iteration order lands on (varies with PYTHONHASHSEED). Every
    # rotation of the same loop must canonicalize to the same cycle, so the
    # loop printed by `repowise workspace check` and the `cycles` in
    # conformance.json never change between runs on the same graph.
    import networkx as nx

    g = _graph(
        [_node("b"), _node("c"), _node("a")],
        [_edge("a", "b"), _edge("b", "c"), _edge("c", "a")],
    )
    for rotation in (["a", "b", "c"], ["b", "c", "a"], ["c", "a", "b"]):
        with patch.object(nx, "simple_cycles", return_value=[rotation]):
            (cycle,), total, _capped = detect_cycles(g)
        assert cycle.nodes == ["a", "b", "c"]
        assert cycle.edge_ids == ["a->b:http", "b->c:http", "c->a:http"]
        assert cycle.leg_kinds == [["http"], ["http"], ["http"]]
        assert total == 1


def test_acyclic_graph_has_no_cycles():
    g = _graph(
        [_node("a"), _node("b"), _node("c")],
        [_edge("a", "b"), _edge("b", "c")],
    )
    assert detect_cycles(g) == ([], 0, False)


def test_a_cycle_closed_by_an_event_counts_and_names_each_legs_kinds():
    g = _graph(
        [_node("a"), _node("b")],
        [_edge("a", "b", kind="event"), _edge("b", "a"), _edge("b", "a", kind="db")],
    )
    [cycle], total, _capped = detect_cycles(g)
    assert total == 1
    legs = dict(zip(cycle.nodes, cycle.leg_kinds, strict=True))
    assert legs == {"a": ["event"], "b": ["db", "http"]}
    assert cycle.async_legs == 1
    assert cycle.to_dict()["async_legs"] == 1
    assert type(cycle).from_dict(cycle.to_dict()).leg_kinds == cycle.leg_kinds


def test_cycles_ignore_behavioral_edges():
    # a->b structural, b->a only via co-change → not a real cycle
    g = _graph(
        [_node("a"), _node("b")],
        [_edge("a", "b"), _edge("b", "a", kind="co_change", structural=False)],
    )
    assert detect_cycles(g) == ([], 0, False)


# ---------------------------------------------------------------------------
# Report assembly
# ---------------------------------------------------------------------------


def test_build_report_combines_violations_and_cycles():
    g = _graph(
        [_node("frontend"), _node("db")],
        [_edge("frontend", "db"), _edge("db", "frontend")],
    )
    report = build_conformance_report(g, [ConformanceRule(source="frontend", target="db")])
    assert report.to_dict()["violation_count"] == 1
    assert len(report.violations) == 1
    assert len(report.cycles) == 1
    assert report.rules_evaluated == 1
    assert report.has_findings
    assert set(report.violating_repos) == {"frontend", "db"}


def test_report_to_dict_round_trip():
    g = _graph([_node("a"), _node("b")], [_edge("a", "b"), _edge("b", "a")])
    report = build_conformance_report(g, [ConformanceRule(source="a", target="b")])
    restored = ConformanceReport.from_dict(report.to_dict())
    assert len(restored.violations) == len(report.violations)
    assert len(restored.cycles) == len(report.cycles)
    assert restored.rules_evaluated == report.rules_evaluated


# ---------------------------------------------------------------------------
# Config parsing
# ---------------------------------------------------------------------------


def test_config_round_trips_rules_and_tags():
    cfg = WorkspaceConfig(
        repos=[
            RepoEntry(path="fe", alias="frontend", tags=["ui", "edge"]),
            RepoEntry(path="db", alias="db"),
        ],
        conformance=ConformanceConfig(
            rules=[
                ConformanceRule(source="frontend", target="db", description="no direct db"),
                ConformanceRule(source="migrations", target="db", allow=True),
            ]
        ),
    )
    restored = WorkspaceConfig.from_dict(cfg.to_dict())
    assert restored.repos[0].tags == ["ui", "edge"]
    assert len(restored.conformance.rules) == 2
    r0 = restored.conformance.rules[0]
    assert r0.source == "frontend" and r0.target == "db" and r0.allow is False
    assert r0.description == "no direct db"
    assert restored.conformance.rules[1].allow is True


def test_config_omits_empty_conformance():
    cfg = WorkspaceConfig(repos=[RepoEntry(path="a", alias="a")])
    assert "conformance" not in cfg.to_dict()


def test_tags_by_repo_from_config():
    cfg = WorkspaceConfig(
        repos=[
            RepoEntry(path="fe", alias="frontend", tags=["ui"]),
            RepoEntry(path="db", alias="db"),
        ]
    )
    assert tags_by_repo_from_config(cfg) == {"frontend": ["ui"], "db": []}


# ---------------------------------------------------------------------------
# Persistence + orchestrator
# ---------------------------------------------------------------------------


def test_save_and_load_report(tmp_path: Path):
    g = _graph([_node("a"), _node("b")], [_edge("a", "b"), _edge("b", "a")])
    report = build_conformance_report(g, [ConformanceRule(source="a", target="b")])
    out = save_conformance_report(report, tmp_path)
    assert out.name == CONFORMANCE_FILENAME
    loaded = load_conformance_report(tmp_path)
    assert loaded is not None
    assert len(loaded.violations) == 1
    assert len(loaded.cycles) == 1


def test_load_missing_report_returns_none(tmp_path: Path):
    assert load_conformance_report(tmp_path) is None


def test_run_conformance_check_persists(tmp_path: Path):
    cfg = WorkspaceConfig(
        repos=[RepoEntry(path="fe", alias="frontend"), RepoEntry(path="db", alias="db")],
        conformance=ConformanceConfig(rules=[ConformanceRule(source="frontend", target="db")]),
    )
    g = _graph([_node("frontend"), _node("db")], [_edge("frontend", "db")])
    report = run_conformance_check(cfg, tmp_path, g)
    assert len(report.violations) == 1
    # persisted
    loaded = load_conformance_report(tmp_path)
    assert loaded is not None and len(loaded.violations) == 1


# ---------------------------------------------------------------------------
# Never-ran vs found-nothing
# ---------------------------------------------------------------------------


def test_building_a_report_stamps_it():
    """Producing a report is running the check. Before this, run_conformance_check
    left generated_at empty on every run, so a real all-clear was
    indistinguishable from a check that never happened."""
    g = _graph([_node("a"), _node("b")], [_edge("a", "b")])
    report = build_conformance_report(g, [])
    assert report.ran
    assert report.generated_at
    assert report.to_dict()["generated_at"]


def test_an_unbuilt_report_is_not_a_clean_one():
    report = ConformanceReport()
    assert not report.ran
    assert report.generated_at is None
    assert not report.has_findings  # zero findings...
    # ...but the zero is meaningless, and the artifact says so.
    assert report.to_dict()["generated_at"] is None


def test_legacy_empty_string_stamp_reads_as_never_ran():
    """Artifacts written before the check was clocked carry "". They cannot be
    told apart from never-ran, so they must not read as a pass."""
    restored = ConformanceReport.from_dict({"generated_at": "", "rules_evaluated": 3})
    assert restored.generated_at is None
    assert not restored.ran


def test_report_carries_the_true_cycle_count_past_the_cap():
    import repowise.core.workspace.cycles as cy

    nodes = [_node(n) for n in "abcd"]
    # Every ordered pair, so there are far more elementary cycles than the cap.
    edges = [_edge(s, t) for s in "abcd" for t in "abcd" if s != t]
    g = _graph(nodes, edges)
    with patch.object(cy, "MAX_CYCLES", 2):
        report = build_conformance_report(g, [])
    assert len(report.cycles) == 2
    assert report.total_cycles > 2
    assert report.to_dict()["total_cycles"] == report.total_cycles
    assert report.total_capped is False


def _complete_graph(n: int):
    names = [f"s{i:02d}" for i in range(n)]
    return _graph(
        [_node(x) for x in names], [_edge(s, t) for s in names for t in names if s != t]
    )


def test_a_dense_tangle_stops_at_the_budget_and_lists_the_shortest_cycles():
    import repowise.core.workspace.cycles as cy

    # K6 has 409 elementary cycles; a budget of 100 stops the count.
    g = _complete_graph(6)
    with patch.object(cy, "MAX_ENUMERATED_CYCLES", 100):
        cycles, total, capped = detect_cycles(g)
        report = build_conformance_report(g, [])
    assert capped is True
    assert total == 100
    # The bounded pass lists the 15 two-service loops and then the triangles.
    assert [c.length for c in cycles] == sorted(c.length for c in cycles)
    assert cycles[0].length == 2
    assert sum(1 for c in cycles if c.length == 2) == 15
    assert len(cycles) == cy.MAX_CYCLES
    assert report.total_capped is True
    restored = type(report).from_dict(report.to_dict())
    assert restored.total_capped is True
    assert restored.total_cycles == 100


def test_cycles_under_the_budget_keep_the_exact_count():
    import repowise.core.workspace.cycles as cy

    g = _complete_graph(6)
    with patch.object(cy, "MAX_ENUMERATED_CYCLES", 409):
        _, total, capped = detect_cycles(g)
    assert (total, capped) == (409, False)


def test_cycle_total_says_at_least_when_capped():
    from repowise.core.workspace.cycles import cycle_total

    assert cycle_total(7, False) == "7"
    assert cycle_total(20000, True) == "at least 20000"


def test_a_capped_count_with_only_long_cycles_still_lists_one():
    import repowise.core.workspace.cycles as cy

    # Two 7-service rings through "a": no cycle within MAX_CYCLE_LENGTH.
    rings = [list("abcdefg"), ["a", *"hijklm"]]
    names = sorted({n for ring in rings for n in ring})
    edges = [_edge(r[i], r[(i + 1) % len(r)]) for r in rings for i in range(len(r))]
    g = _graph([_node(n) for n in names], edges)
    with patch.object(cy, "MAX_ENUMERATED_CYCLES", 1):
        cycles, total, capped = detect_cycles(g)
    assert (total, capped) == (1, True)
    assert [c.length for c in cycles] == [7]


# ---------------------------------------------------------------------------
# Matchers that cover nothing
# ---------------------------------------------------------------------------


def _shop() -> SystemGraph:
    return _graph([_node("shop::web", name="web"), _node("shop::db", name="db")], [])


def test_a_rule_side_that_covers_no_service_is_named_with_its_closest_name():
    rules = [
        ConformanceRule(source="web", target="db"),
        ConformanceRule(source="*", target="shop::webb"),
        ConformanceRule(source="tag:uii", target="legacy-*", allow=True),
    ]
    report = build_conformance_report(_shop(), rules, {"shop": ["ui", "store"]})
    assert report.matchers == {
        "empty_matchers": [
            {"where": "Rule * !-> shop::webb", "matcher": "shop::webb", "suggestion": "shop::web"},
            {"where": "Rule tag:uii -> legacy-*", "matcher": "tag:uii", "suggestion": "tag:ui"},
            {"where": "Rule tag:uii -> legacy-*", "matcher": "legacy-*", "suggestion": None},
        ],
        "matchers_not_checked": None,
        "renamed_matchers": [],
    }
    # A warning only: nothing is violated.
    assert not report.has_findings
    assert ConformanceReport.from_dict(report.to_dict()).matchers == report.matchers


def test_a_rule_under_the_folder_name_still_covers_the_service():
    """Services were named by their folder up to 0.65."""
    cart = SystemNode(id="shop::cart/src", repo="shop", service_path="cart/src", name="cart")
    graph = _graph(
        [cart, _node("shop::web", name="web"), _node("shop::db", name="db")],
        [_edge("shop::cart/src", "shop::db"), _edge("shop::web", "shop::db")],
    )
    rules = [ConformanceRule(source="src", target="db")]
    report = build_conformance_report(graph, rules, {"shop": []})
    assert [v.source_name for v in report.violations] == ["cart"]
    assert report.matchers["empty_matchers"] == []
    assert report.matchers["renamed_matchers"] == [
        {
            "where": "Rule src !-> db",
            "matcher": "src",
            "suggestion": "cart",
            "covers": "earlier",
            "message": "Rule src !-> db: 'src' is now called 'cart' (cart/src). "
            "It still covers that. Write the new name.",
        }
    ]
    # An exception written that way still holds too.
    exception = ConformanceRule(source="src", target="db", allow=True)
    rules = [ConformanceRule(source="*", target="db"), exception]
    assert [v.source for v in check_conformance(graph, rules)] == ["shop::web"]


def _novu(folder: str, name: str, former: list[str] | None = None) -> SystemNode:
    node = SystemNode(id=f"novu::{folder}", repo="novu", service_path=folder, name=name)
    node.former = former
    return node


def _moved_api(api_was: list[str] | None, sdk_was: list[str] | None) -> SystemGraph:
    """The name `api` has moved from ``apps/api`` to the package `@novu/api`, an SDK."""
    nodes = [
        _novu("apps/api", "api-service", api_was),
        _novu("libs/internal-sdk", "api", sdk_was),
        _novu("libs/dal", "dal", []),
    ]
    edges = [_edge(n.id, "novu::libs/dal") for n in nodes[:2]]
    return _graph(nodes, edges)


@pytest.mark.parametrize("allow", [False, True])
def test_a_name_that_moved_keeps_what_it_meant_before(allow: bool) -> None:
    graph = _moved_api(["api"], ["internal-sdk"])
    rules = [ConformanceRule(source="api", target="dal", allow=allow)]
    if allow:
        rules.insert(0, ConformanceRule(source="*", target="dal"))
    covered = "novu::libs/internal-sdk" if allow else "novu::apps/api"
    assert [v.source for v in check_conformance(graph, rules)] == [covered]
    [renamed] = rule_matchers(graph, rules, {"novu": []}).to_dict()["renamed_matchers"]
    assert (renamed["suggestion"], renamed["covers"]) == ("api-service", "earlier")
    assert renamed["message"].endswith(
        "'api' meant 'api-service' (apps/api) before the names changed, and it still covers "
        "that. The name now belongs to 'novu::libs/internal-sdk'. Write 'api-service' for the "
        "first, or 'novu::libs/internal-sdk' for the other."
    )


def test_a_name_that_moved_could_be_either_when_nothing_was_stored() -> None:
    graph = _moved_api(None, None)
    rules = [ConformanceRule(source="api", target="dal")]
    covered = [v.source for v in check_conformance(graph, rules)]
    assert covered == ["novu::apps/api", "novu::libs/internal-sdk"]
    [renamed] = rule_matchers(graph, rules, {"novu": []}).renamed
    assert not renamed.renaming.kept
    assert "could be either 'api-service' (apps/api)" in renamed.sentence()


@pytest.mark.parametrize("text", ["api-service", "novu::libs/internal-sdk", "*", "novu", "dal"])
def test_a_name_that_can_mean_one_thing_is_not_questioned(text: str) -> None:
    rules = [ConformanceRule(source=text, target="dal")]
    for graph in (_moved_api(["api"], ["internal-sdk"]), _moved_api(None, None)):
        assert rule_matchers(graph, rules, {"novu": []}).renamed == ()


def test_a_graph_keeps_the_names_of_the_ones_before_it() -> None:
    first = _graph([_novu("apps/api", "api"), _novu("libs/dal", "dal")], [])
    first.version = 2  # up to 0.65 a service had its folder's name
    second = _graph([_novu("apps/api", "api-service"), _novu("libs/dal", "dal")], [])
    _keep_former_names(second, first, (), {})
    assert [n.former for n in second.nodes] == [["api"], []]
    third = _graph([_novu("apps/api", "gateway"), _novu("libs/new", "new")], [])
    _keep_former_names(third, SystemGraph.from_dict(second.to_dict()), (), {})
    assert [n.former for n in third.nodes] == [["api", "api-service"], None]


def test_a_name_nothing_stored_explains_is_read_strictly() -> None:
    graph = _moved_api(None, None)  # as in a clean CI checkout
    sdk = "novu::libs/internal-sdk"
    graph.edges = [_edge("novu::apps/api", "novu::libs/dal")]
    forbids = ConformanceRule(source="api", target="dal")
    report = build_conformance_report(graph, [forbids], {})
    assert [v.source for v in report.violations] == ["novu::apps/api"]
    (said,) = report.to_dict()["renamed_matchers"]
    assert said["covers"] == "both"
    assert "It covers both until you write which one." in said["message"]
    assert f"Write 'api-service' for the first, or '{sdk}' for the other." in said["message"]

    # An exception that could be for either excuses neither.
    anyone = ConformanceRule(source="*", target="dal")
    excuses = ConformanceRule(source="api", target="dal", allow=True)
    graph.edges.append(_edge(sdk, "novu::libs/dal"))
    report = build_conformance_report(graph, [anyone, excuses], {})
    assert len(report.violations) == 2
    assert "It covers neither until" in report.to_dict()["renamed_matchers"][0]["message"]

    # The full name ends it, for either service.
    for name, covered in (("api-service", "novu::apps/api"), (sdk, sdk)):
        rule = ConformanceRule(source=name, target="dal")
        report = build_conformance_report(graph, [rule], {})
        assert [v.source for v in report.violations] == [covered]
        assert report.to_dict()["renamed_matchers"] == []

    # So does a stored graph that says what the name meant.
    known = _moved_api(["api"], ["internal-sdk"])
    known.edges = graph.edges
    assert [v.source for v in check_conformance(known, [forbids])] == ["novu::apps/api"]
    assert [v.source for v in check_conformance(known, [anyone, excuses])] == [sdk]


@pytest.mark.parametrize("allow", [False, True])
def test_a_repo_s_alias_always_covers_the_repo(allow: bool) -> None:
    web = SystemNode("web", "web", None, "web")
    dashboard = SystemNode("shop::apps/web", "shop", "apps/web", "dashboard")
    db = SystemNode("db", "db", None, "db")
    graph = _graph([web, dashboard, db], [_edge("web", "db"), _edge("shop::apps/web", "db")])
    rules = [ConformanceRule(source="web", target="db", allow=allow)]
    if allow:
        rules.append(ConformanceRule(source="*", target="db"))
    # Only the folder is in doubt: forbidden with the repo, and not excused with it.
    found = [v.source for v in check_conformance(graph, rules)]
    assert found == (["shop::apps/web"] if allow else ["shop::apps/web", "web"])
    (said,) = rule_matchers(graph, rules).renamed
    assert said.sentence().endswith(
        "It covers 'web' either way, so keep this rule and add one for 'dashboard'."
    )
    assert said.renaming.covers == ("neither" if allow else "both")


@pytest.mark.parametrize("former", [None, ("web",)])
def test_the_message_never_says_to_drop_a_repo_the_name_covers(former) -> None:
    nodes = [
        SystemNode("web", "web", None, "web"),
        SystemNode("shop::apps/web", "shop", "apps/web", "dashboard", former=former),
        SystemNode("shop::x", "shop", "x", "web", former=former and ("x",)),
    ]
    rules = [ConformanceRule(source="web", target="*")]
    (said,) = rule_matchers(_graph(nodes, []), rules).renamed
    assert "It covers 'web' either way, so keep this rule" in said.sentence()
    assert said.renaming.now == ("shop::x",)


def test_a_repo_of_several_services_is_named_by_its_alias() -> None:
    nodes = [SystemNode(f"web::{n}", "web", n, n) for n in "abcd"]
    nodes.append(SystemNode("shop::apps/web", "shop", "apps/web", "dashboard"))
    (said,) = rule_matchers(
        _graph(nodes, []), [ConformanceRule(source="web", target="*")]
    ).renamed
    assert said.renaming.always == ("web",)


def test_a_pattern_says_which_services_new_names_brought_in(tmp_path: Path) -> None:
    last = _graph([_novu("apps/api", "api"), _novu("libs/sdk", "sdk"), _novu("libs/dal", "dal")], [])
    now = _graph(
        [_novu("apps/api", "api-service"), _novu("libs/sdk", "api"), _novu("libs/dal", "dal")], []
    )
    config = WorkspaceConfig(repos=[RepoEntry(path="novu", alias="novu")])
    config.conformance.rules = [
        ConformanceRule(source="ap*", target="s*"),
        ConformanceRule(source="ap?", target="dal"),
        ConformanceRule(source="novu::*", target="*"),
        ConformanceRule(source="api", target="dal"),
    ]

    def notes(before: SystemGraph) -> list[str] | None:
        run_conformance_check(config, tmp_path, now, last=before)
        stored = load_conformance_report(tmp_path)
        assert stored is not None and stored.matchers is not None
        return stored.matchers.get("pattern_changes")

    _keep_former_names(now, last, (), {})
    # `ap?` and `s*` keep the service they had, and the check says so.
    assert notes(last) == [
        "The pattern 'ap*' in a rule now also covers novu::libs/sdk ('sdk' to 'api'), as service "
        "names changed. Write an id to name one service."
    ]
    renamed = rule_matchers(now, config.conformance.rules, {"novu": []}).renamed
    assert {(r.text, r.renaming.kept) for r in renamed} == {
        ("s*", True),
        ("ap?", True),
        ("api", True),
    }
    # Said once: the next update has the names already.
    assert notes(now) is None


def test_a_service_that_loses_its_links_keeps_its_earlier_name() -> None:
    first = _moved_api(["api"], ["internal-sdk"])
    names = {"apps/api": "api-service", "libs/internal-sdk": "api"}
    here = {"novu": RepoServices(tuple(names), names)}
    rules = [ConformanceRule(source="api", target="dal")]
    alone = _moved_api(None, None)
    alone.nodes = [n for n in alone.nodes if n.service_path != "apps/api"]
    _keep_former_names(alone, first, here, here)
    assert [(n.id, n.former) for n in alone.unlinked] == [("novu::apps/api", ["api"])]
    assert check_conformance(alone, rules) == []
    unread = _graph([], [])
    _keep_former_names(unread, alone, here, {})  # an index that did not load
    back = _moved_api(None, None)
    _keep_former_names(back, SystemGraph.from_dict(unread.to_dict()), here, here)
    assert "api" in next(n for n in back.nodes if n.service_path == "apps/api").former
    # A folder that is no service any more has no node, and its name back when it returns.
    gone = _graph([], [])
    _keep_former_names(gone, first, here, {"novu": RepoServices(("libs/internal-sdk",))})
    assert [n.id for n in gone.unlinked] == ["novu::libs/internal-sdk"]
    not_read = _graph([], [])
    _keep_former_names(not_read, gone, here, {})
    assert "novu::apps/api" in [n.id for n in not_read.gone]
    for update in range(2):
        again = _moved_api(None, None) if update else _graph([], [])
        paths = here if update else {"novu": RepoServices(("libs/internal-sdk",))}
        _keep_former_names(again, SystemGraph.from_dict(gone.to_dict()), here, paths)
        gone = again
    (said,) = rule_matchers(again, rules).renamed
    assert "'api' meant 'api-service' (apps/api)" in said.sentence()
    assert again.gone == []


def test_a_service_added_after_the_names_changed_has_no_earlier_name():
    paths = {"shop": RepoServices(("api-old", "db", "cache"))}
    db = SystemNode("shop::db", "shop", "db", "db")
    first = _graph([SystemNode("shop::api-old", "shop", "api-old", "api-old"), db], [])
    first.version = 2
    second = _graph([SystemNode("shop::api-old", "shop", "api-old", "legacy"), db], [])
    _keep_former_names(second, first, ["shop"], paths)
    added = {"shop": RepoServices(("api-old", "db", "cache", "gw", "tools/api-old"))}
    new = [
        SystemNode("shop::gw", "shop", "gw", "api-gateway"),
        SystemNode("shop::tools/api-old", "shop", "tools/api-old", "mock"),
        SystemNode("shop::cache", "shop", "cache", "redis"),
    ]
    edges = [_edge(n.id, "shop::db") for n in new]
    third = _graph([*[SystemNode.from_dict(n.to_dict()) for n in second.nodes], *new], edges)
    _keep_former_names(third, SystemGraph.from_dict(second.to_dict()), ["shop"], added)
    # Not linked until now, but there when the names changed: nobody knows.
    assert [n.former for n in new] == [[], [], None]

    rule = ConformanceRule(source="api*", target="db")
    assert [v.source for v in check_conformance(third, [rule])] == ["shop::gw"]
    (said,) = rule_matchers(third, [rule]).renamed
    assert "'api*' is now called 'legacy' (api-old)" in said.sentence()
    assert third.undated == {"shop": ["api-old", "cache", "db"]}

    # A repo that joins later is new as a whole. One no update could read yet may not be.
    tools = SystemNode("tools::api-old", "tools", "api-old", "mock")
    later = {**added, "tools": RepoServices(("api-old",))}
    joined = _graph([tools], [])
    _keep_former_names(joined, third, ["shop", "tools"], later)
    assert tools.former == []
    unread = _graph([], [])
    _keep_former_names(unread, None, ["shop", "tools"], added)
    read = _graph([replace(tools, former=None)], [])
    _keep_former_names(read, SystemGraph.from_dict(unread.to_dict()), ["shop", "tools"], later)
    assert read.nodes[0].former is None


def test_a_repo_the_update_did_not_read_holds_every_name_back():
    rules = [ConformanceRule(source="invoices", target="db")]
    check = rule_matchers(_shop(), rules, {"shop": [], "billing": []})
    assert check.empty == ()
    assert check.not_checked == "the last workspace update did not read billing"

    read = _shop()
    read.repo_provenance = {"billing": {"head": "abc"}}
    billing = [ConformanceRule(source="billing", target="db")]
    named = rule_matchers(read, billing, {"shop": [], "billing": []})
    assert named.empty == ()  # it exists, and no link was found for it


def test_a_tag_of_a_repo_with_no_link_is_not_empty():
    graph = _shop()
    graph.repo_provenance = {"vault": {"head": "abc"}}
    rules = [ConformanceRule(source="web", target="tag:storage")]
    assert rule_matchers(graph, rules, {"shop": [], "vault": ["storage"]}).lines() == []


def test_a_graph_with_no_service_names_no_matcher():
    check = rule_matchers(_graph([], []), [ConformanceRule(source="web", target="db")])
    assert (check.empty, check.not_checked) == ((), "no service in the system graph is known")


def test_a_report_from_before_the_matcher_check_says_nothing_about_it():
    assert ConformanceReport.from_dict({"generated_at": "2026-01-01"}).matchers is None
