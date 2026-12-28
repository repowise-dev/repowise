"""The shared worth rule: which problems lead a default list and which wait, labelled."""

from __future__ import annotations

import subprocess
import sys
from typing import get_args

import pytest

from repowise.core.analysis.health.fix_first import build_fix_first
from repowise.core.analysis.health.worth import LOW_PRIORITY_LABEL, LowPriority, low_priority


@pytest.mark.parametrize(
    "module",
    [
        "repowise.core.analysis.health.worth",
        "repowise.core.analysis.health.perf.opportunities",
        "repowise.core.analysis.health.perf.actionability",
        "repowise.core.analysis.health.perf.opportunity_rank",
    ],
)
def test_health_module_imports_cleanly_in_fresh_interpreter(module: str) -> None:
    """Importing worth must not pull complexity before worth is initialized."""
    subprocess.run([sys.executable, "-c", f"import {module}"], check=True)


@pytest.mark.parametrize(
    ("marker", "shape", "expected"),
    [
        # Far past a bar on code shape: worth doing first.
        ("complex_method", {"ccn": 47, "nloc": 191, "max_nesting": 5}, None),
        ("nested_complexity", {"ccn": 30, "nloc": 160, "max_nesting": 9}, None),
        ("large_method", {"ccn": 25, "nloc": 260, "max_nesting": 3}, None),
        # Past the bar, not by much.
        ("complex_method", {"ccn": 13, "nloc": 56, "max_nesting": 5}, "near_bar"),
        ("nested_complexity", {"ccn": 9, "nloc": 46, "max_nesting": 4}, "near_bar"),
        # Big, but one dispatch on one value, or one else-if chain.
        ("complex_method", {"ccn": 75, "nloc": 251, "max_nesting": 5, "dispatch_pct": 93}, "dispatch"),
        ("nested_complexity", {"ccn": 35, "nloc": 37, "max_nesting": 34}, "chain"),
        # Deep in one block of a short function.
        ("nested_complexity", {"ccn": 13, "nloc": 35, "max_nesting": 6}, "deep_block"),
        # Long, with simple control flow.
        ("large_method", {"ccn": 18, "nloc": 212, "max_nesting": 3}, "straight"),
        # Flat: nesting under 4 and cognitive within 1.15 of CCN, so nearly
        # every decision sits at the top level (a per-field validator or
        # mapper), however large. Unmeasured nesting or cognitive (an older
        # store) is no ground to call it flat.
        ("large_method", {"ccn": 25, "nloc": 260, "max_nesting": 3, "cognitive": 27}, "flat"),
        # The share boundary, and nesting 3 against 4, at the same share.
        ("complex_method", {"ccn": 100, "nloc": 300, "max_nesting": 3, "cognitive": 114}, "flat"),
        ("complex_method", {"ccn": 100, "nloc": 300, "max_nesting": 3, "cognitive": 116}, None),
        ("complex_method", {"ccn": 100, "nloc": 300, "max_nesting": 4, "cognitive": 110}, None),
        ("complex_method", {"ccn": 114, "nloc": 595, "max_nesting": 2, "cognitive": 120}, "flat"),
        # A dispatch that big leads, flat or not: its arms are worth splitting out.
        ("complex_method", {"ccn": 100, "nloc": 420, "max_nesting": 1, "cognitive": 3,
                            "dispatch_pct": 95}, None),
        ("brain_method", {"ccn": 41, "nloc": 207, "max_nesting": 2, "cognitive": 43}, "flat"),
        ("complex_method", {"ccn": 114, "nloc": 595, "cognitive": 120}, None),
        ("complex_method", {"ccn": 114, "nloc": 595, "max_nesting": 2}, None),
        # Shallow but with loops or state across blocks: cognitive past 1.15.
        ("complex_method", {"ccn": 41, "nloc": 77, "max_nesting": 2, "cognitive": 49}, None),
        ("complex_method", {"ccn": 50, "nloc": 349, "max_nesting": 2, "cognitive": 67}, None),
        # Nesting 4 is not flat, whatever the cognitive share.
        ("complex_method", {"ccn": 94, "nloc": 369, "max_nesting": 4, "cognitive": 100}, None),
        # Under the size bars a flat function stays near the bar.
        ("complex_method", {"ccn": 30, "nloc": 90, "max_nesting": 2, "cognitive": 31}, "near_bar"),
        # Extreme size is worth doing whatever the branching looks like.
        ("complex_method", {"ccn": 530, "nloc": 2564, "max_nesting": 9, "dispatch_pct": 90}, None),
        # Length alone stays lower priority however long it is.
        ("large_method", {"ccn": 13, "nloc": 809, "max_nesting": 3}, "straight"),
        ("large_method", {"ccn": 14, "nloc": 60, "max_nesting": 3}, "near_bar"),
        # Nesting 8 counts at any length; under it, only past 100 lines.
        ("nested_complexity", {"ccn": 12, "nloc": 34, "max_nesting": 8}, None),
        ("nested_complexity", {"ccn": 12, "nloc": 99, "max_nesting": 6}, "deep_block"),
        ("nested_complexity", {"ccn": 12, "nloc": 100, "max_nesting": 6}, None),
        ("nested_complexity", {"ccn": 12, "nloc": 150, "max_nesting": 5}, "near_bar"),
        # The size bars, either side.
        ("complex_method", {"ccn": 39, "nloc": 120, "max_nesting": 4}, "near_bar"),
        ("complex_method", {"ccn": 40, "nloc": 120, "max_nesting": 4}, None),
        ("large_method", {"ccn": 22, "nloc": 199, "max_nesting": 4}, "near_bar"),
        ("large_method", {"ccn": 22, "nloc": 200, "max_nesting": 4}, None),
        # Branchy and deep under the bars, either side.
        ("nested_complexity", {"ccn": 25, "nloc": 73, "max_nesting": 5}, None),
        ("nested_complexity", {"ccn": 24, "nloc": 73, "max_nesting": 5}, "near_bar"),
        ("complex_method", {"ccn": 30, "nloc": 90, "max_nesting": 4}, "near_bar"),
        # Local fixes.
        ("complex_conditional", {"ccn": 32, "nloc": 75}, "condition"),
        ("error_handling", {}, "handler"),
        # Other kinds keep their own rules.
        ("split_file", {"ccn": 3}, None),
        ("god_class", {}, "design"),
        ("low_cohesion", {"lcom4": 4}, "design"),
        # Nothing measured is no ground to call a function small.
        ("complex_method", {}, None),
    ],
)
def test_low_priority_reads_code_shape(marker, shape, expected) -> None:
    assert low_priority(marker, shape) == expected


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("swallowed_catch", "swallow"),
        ("go_swallow", "swallow"),
        ("broad_except", "broad_catch"),
        ("unsafe_unwrap", "unwrap"),
        ("panic_macro", "unwrap"),
        (None, "handler"),
    ],
)
def test_an_error_site_is_labelled_by_what_it_does(kind, expected) -> None:
    assert low_priority("error_handling", {}, error_kind=kind) == expected


def test_an_extract_method_plan_is_judged_by_its_function() -> None:
    small = {"ccn": 10, "nloc": 40}
    assert low_priority("split_file", small) is None
    assert low_priority(None, small, function_size=True) == "near_bar"
    assert low_priority("complex_conditional", small, function_size=True) == "condition"


def test_every_reason_has_a_label_that_does_not_ask_for_action() -> None:
    for reason in get_args(LowPriority):
        assert LOW_PRIORITY_LABEL[reason].startswith("lower priority: ")


def _finding(path: str, name: str, details: dict, impact: float, marker="complex_method"):
    return {
        "file_path": path,
        "biomarker_type": marker,
        "severity": "high",
        "function_name": name,
        "line_start": 10,
        "line_end": 200,
        "health_impact": impact,
        "public_id": f"f_{name}",
        "dimension": "defect",
        "details": {**details, "deepest_block": {"start": 20, "end": 30}},
    }


def test_history_orders_within_a_tier_but_never_lifts_a_small_function() -> None:
    metrics = [
        # The near-bar function sits in the busiest, most imported file.
        {"file_path": "src/hot.py", "nloc": 90, "is_test": False, "commit_count_90d": 40,
         "dependents": 30, "code_origin": "production"},
        {"file_path": "src/big.py", "nloc": 400, "is_test": False, "commit_count_90d": 1,
         "dependents": 1, "code_origin": "production"},
        *[
            {"file_path": f"src/quiet{i}.py", "nloc": 10, "is_test": False,
             "commit_count_90d": 0, "dependents": 0, "code_origin": "production"}
            for i in range(8)
        ],
    ]
    findings = [
        _finding("src/hot.py", "tidy", {"ccn": 14, "nloc": 40, "max_nesting": 4}, 3.0),
        _finding("src/big.py", "sprawl", {"ccn": 52, "nloc": 240, "max_nesting": 5}, 0.4),
    ]
    queue = build_fix_first(metrics=metrics, findings=findings)
    assert [(i.target.symbol, i.tier) for i in queue.items] == [
        ("sprawl", "next"),
        ("tidy", "later"),
    ]
    tidy = queue.items[1]
    assert ("tier", LOW_PRIORITY_LABEL["near_bar"]) in [
        (f.factor, f.value) for f in tidy.why_ranked
    ]
    # Still listed, still true: the item names the finding it came from, and
    # no rank fact or severity reads as top-tier work beside the tier reason.
    assert tidy.title == "Reduce the branching in tidy"
    ranked = {f.factor: f.value for f in tidy.why_ranked}
    assert "value" not in ranked and "value within later" in ranked
    assert ranked["problem size"] == "0"
    assert ("severity", "high; lower priority by shape") in [
        (f.label, f.value) for f in tidy.facts
    ]


def test_later_items_rank_by_problem_size_not_by_file_gain() -> None:
    """Among later items the larger problem ranks first, though a short
    function in a small file recovers more of its file's health. A size the
    shape makes inherent (a flat run of checks) counts none."""
    metrics = [
        {"file_path": "src/small.py", "nloc": 40, "is_test": False, "code_origin": "production"},
        {"file_path": "src/big.py", "nloc": 900, "is_test": False, "code_origin": "production"},
        {"file_path": "src/form.py", "nloc": 900, "is_test": False, "code_origin": "production"},
        {"file_path": "src/gate.py", "nloc": 900, "is_test": False, "code_origin": "production"},
    ]
    findings = [
        _finding("src/small.py", "short", {"ccn": 14, "nloc": 30, "max_nesting": 3}, 3.0),
        _finding("src/big.py", "longer", {"ccn": 30, "nloc": 140, "max_nesting": 4}, 0.4),
        _finding("src/form.py", "checks", {"ccn": 90, "nloc": 420, "max_nesting": 2,
                                            "cognitive": 92}, 0.4),
        # One condition in a large function: the fix is the condition alone.
        _finding("src/gate.py", "guard", {"ccn": 70, "nloc": 300, "max_nesting": 5,
                                           "operator_count": 6}, 2.5,
                 marker="complex_conditional"),
    ]
    items = build_fix_first(metrics=metrics, findings=findings).items
    assert {i.tier for i in items} == {"later"}
    assert items[0].target.symbol == "longer"
    value = {i.target.symbol: _value_within_later(i) for i in items}
    assert value == {"longer": 1, "short": 0, "checks": 0, "guard": 0}


def _value_within_later(item) -> int:
    return int(next(f.value for f in item.why_ranked if f.factor == "value within later"))


def test_a_cloned_dispatcher_stays_listed_but_waits() -> None:
    """A dispatcher with a duplicate inside is no longer excluded, so it is a
    candidate; the shape rule keeps it out of the top tier."""
    metrics = [{"file_path": "src/p.py", "nloc": 500, "is_test": False,
                "code_origin": "production"}]
    findings = [_finding("src/p.py", "parse", {"ccn": 75, "nloc": 251, "max_nesting": 5,
                                                "dispatch_share": 0.93}, 1.6)]
    plans = [{"public_id": "h1", "refactoring_type": "extract_helper",
              "plan": {"occurrences": [{"file": "src/p.py", "line_start": 40, "line_end": 60}]}}]
    (item,) = build_fix_first(metrics=metrics, findings=findings, plans=plans).items
    assert item.tier == "later"
    assert ("tier", LOW_PRIORITY_LABEL["dispatch"]) in [(f.factor, f.value) for f in item.why_ranked]
    # Its size is inherent, so the duplicate inside lifts it no more than a clean one.
    assert _value_within_later(item) == 0


def test_findings_are_tiered_per_function_and_history_waits() -> None:
    from repowise.core.analysis.health.worth import finding_priorities

    big = _finding("src/a.py", "big", {"ccn": 47, "nloc": 191, "max_nesting": 5}, 0.4)
    # Two findings on one function: the nesting finding alone says nothing
    # about size, the function's other finding does.
    deep = _finding("src/a.py", "big", {"max_nesting": 5}, 0.9, marker="nested_complexity")
    small = _finding("src/b.py", "small", {"ccn": 12, "nloc": 40}, 1.5)
    churn = {"file_path": "src/c.py", "biomarker_type": "change_entropy",
             "severity": "high", "health_impact": 2.5, "dimension": "defect"}
    rows = [churn, small, deep, big]
    assert finding_priorities(rows) == ["history", "near_bar", None, None]


def test_stored_rows_tier_as_the_findings_they_were_read_from() -> None:
    """A server reads narrow tuples with the details still JSON text; the tier
    must match the in-memory findings, each function measured over all its rows."""
    import json
    from collections import namedtuple

    from repowise.core.analysis.health.worth import finding_priorities

    big = _finding("src/a.py", "big", {"ccn": 47, "nloc": 191, "max_nesting": 5}, 0.4)
    deep = _finding("src/a.py", "big", {"max_nesting": 5}, 0.9, marker="nested_complexity")
    small = _finding("src/b.py", "small", {"ccn": 12, "nloc": 40}, 1.5)
    loose = {**_finding("src/b.py", "", {"ccn": 90}, 0.2), "function_name": None}
    in_memory = [small, deep, big, loose, small]
    Row = namedtuple(
        "Row", "file_path biomarker_type severity function_name line_start line_end details_json"
    )
    stored = [
        Row(*(f[k] for k in Row._fields[:-1]), json.dumps(f["details"])) for f in in_memory
    ]
    assert finding_priorities(stored) == finding_priorities(in_memory)
    assert finding_priorities(stored) == ["near_bar", None, None, None, "near_bar"]


@pytest.mark.parametrize(
    ("context", "facets", "expected"),
    [
        ("production", {"loop_magnitude": "grows_with_data"}, None),
        ("production", {"loop_magnitude": "bounded"}, "bounded_loop"),
        ("production", {"loop_magnitude": "unknown"}, "unmeasured_cost"),
        ("production", {}, "unmeasured_cost"),
        ("tooling", {"loop_magnitude": "grows_with_data"}, "not_production"),
        ("unknown", {"loop_magnitude": "grows_with_data"}, "unknown_context"),
    ],
)
def test_a_perf_cause_leads_only_on_a_loop_that_grows(context, facets, expected) -> None:
    from repowise.core.analysis.health.queue.eligibility import perf_low_priority

    row = {"execution_context": context, "biomarker_type": "io_in_loop",
           "details": {"facets": facets}}
    assert perf_low_priority(row) == expected


@pytest.mark.parametrize(
    ("marker", "facets", "expected"),
    [
        ("hot_path_sync_io", {"exposure": "entry_reachable"}, None),
        ("hot_path_sync_io", {"exposure": "not_entry_reachable"}, "unreached_call"),
        ("blocking_sync_in_async", {}, "unreached_call"),
        ("goroutine_in_unbounded_loop", {}, None),
        ("sql_cartesian_join", {"loop_magnitude": "unknown"}, None),
        ("unbounded_read_reduced_in_memory", {"exposure": "entry_reachable"}, None),
        ("unbounded_read_reduced_in_memory", {"loop_magnitude": "n/a"}, "unreached_call"),
        # A marker with no loop is judged per call, never as an unmeasured loop.
        ("some_new_marker", {"loop_magnitude": "n/a", "exposure": "entry_reachable"}, None),
        ("some_new_marker", {"loop_magnitude": "n/a"}, "unreached_call"),
    ],
)
def test_a_perf_cause_is_judged_by_its_kind(marker, facets, expected) -> None:
    from repowise.core.analysis.health.queue.eligibility import perf_low_priority

    row = {"execution_context": "production", "biomarker_type": marker,
           "details": {"facets": facets}}
    assert perf_low_priority(row) == expected


@pytest.mark.parametrize(
    ("marker", "facets", "proof"),
    [
        ("io_in_loop", {"loop_magnitude": "unknown"}, "unproven"),
        ("io_in_loop", {}, "unproven"),
        ("io_in_loop", {"loop_magnitude": "bounded"}, "proven"),
        ("io_in_loop", {"loop_magnitude": "grows_with_data"}, "proven"),
        ("hot_path_sync_io", {"exposure": "not_entry_reachable"}, "proven"),
        ("sql_cartesian_join", {}, "proven"),
        ("unbounded_read_reduced_in_memory", {"loop_magnitude": "n/a"}, "proven"),
        ("some_new_marker", {"loop_magnitude": "n/a"}, "proven"),
    ],
)
def test_only_an_unmeasured_loop_is_unproven(marker, facets, proof) -> None:
    from repowise.core.analysis.health.queue.eligibility import perf_queue_verdict
    from repowise.core.analysis.health.worth import cost_proof

    row = {"execution_context": "production", "actionability_state": "advisory",
           "biomarker_type": marker, "details": {"facets": facets}}
    assert cost_proof(row) == proof
    # The default queue leaves an unproven cause out under the shared reason.
    assert perf_queue_verdict(row).reason == ("unmeasured_cost" if proof == "unproven" else None)


@pytest.mark.parametrize(
    ("marker", "facets", "static"),
    [
        ("io_in_loop", {"loop_magnitude": "unknown"}, "size_unknown"),
        ("io_in_loop", {}, "size_unknown"),
        ("io_in_loop", {"loop_magnitude": "bounded"}, "bounded"),
        ("io_in_loop", {"loop_magnitude": "grows_with_data"}, "grows_with_data"),
        ("sql_cartesian_join", {"loop_magnitude": "bounded"}, "grows_by_shape"),
        ("hot_path_sync_io", {"exposure": "entry_reachable"}, "per_call_reached"),
        ("hot_path_sync_io", {"exposure": "not_entry_reachable"}, "per_call_unreached"),
        ("some_new_marker", {"loop_magnitude": "n/a"}, "per_call_unreached"),
    ],
)
def test_static_cost_reads_the_code_alone(marker, facets, static) -> None:
    from repowise.core.analysis.health.worth import cost_proof, static_cost

    assert static_cost(marker, facets) == static
    # A run that measured the loop owner proves the cost; the static part stays.
    measured = {**facets, "confirmed": "measured"}
    assert static_cost(marker, measured) == static
    row = {"biomarker_type": marker, "details": {"facets": measured}}
    assert cost_proof(row) == "proven"


def test_an_unknown_loop_ranks_no_higher_than_a_bounded_one() -> None:
    from repowise.core.analysis.health.perf.opportunity_rank import MAGNITUDE_POINTS

    assert MAGNITUDE_POINTS["unknown"] <= MAGNITUDE_POINTS["bounded"]
    assert MAGNITUDE_POINTS["unknown"] < MAGNITUDE_POINTS["grows_with_data"]


def test_the_default_queue_counts_an_unproven_cause_and_still_adds_up() -> None:
    from repowise.core.analysis.health.queue.eligibility import perf_queue_counts

    def row(context: str, magnitude: str) -> dict:
        return {"execution_context": context, "actionability_state": "advisory",
                "biomarker_type": "io_in_loop",
                "details": {"facets": {"loop_magnitude": magnitude}}}

    rows = [row("production", "grows_with_data"), row("production", "unknown"),
            row("test", "unknown")]
    counts = perf_queue_counts(rows)
    assert counts["total"] == 1
    assert counts["excluded"]["unmeasured_cost"] == 1 and counts["excluded"]["test"] == 1
    assert counts["total"] + sum(counts["excluded"].values()) == len(rows)


def test_a_critical_code_shape_marker_ranks_as_high() -> None:
    """A detector-critical long method is not a reason to lift its value band;
    a brain method still is a size claim, and coverage keeps its severity."""
    from repowise.core.analysis.health.scoring import ranked_severity
    from repowise.core.analysis.health.worth import measure

    assert ranked_severity("complex_method", "critical") == "high"
    assert ranked_severity("large_method", "high") == "high"
    assert ranked_severity("coverage_gap", "critical") == "critical"
    assert ranked_severity("change_entropy", "critical") == "critical"
    assert ranked_severity("io_in_loop", "critical") == "critical"
    row = {"biomarker_type": "complex_method", "severity": "critical", "details": {"ccn": 12}}
    assert "severe" not in measure([row])
    assert measure([row, {**row, "biomarker_type": "brain_method"}])["severe"] == 1


def test_flat_reads_the_nesting_and_cognitive_the_detectors_store() -> None:
    """Nesting comes from every size finding, cognitive from complex_method:
    measured together they make a large shallow function flat."""
    from repowise.core.analysis.health.worth import measure

    rows = [
        {
            "biomarker_type": "complex_method",
            "details": {"ccn": 114, "cognitive": 120, "nloc": 595, "max_nesting": 2},
        },
        {"biomarker_type": "large_method", "details": {"ccn": 114, "nloc": 595, "max_nesting": 2}},
    ]
    assert low_priority("large_method", measure(rows)) == "flat"
    # An older store kept nesting on no complex_method or large_method row.
    old = [
        {"biomarker_type": "complex_method", "details": {"ccn": 114, "cognitive": 120, "nloc": 595}}
    ]
    assert low_priority("complex_method", measure(old)) is None


def test_a_flat_overload_never_makes_a_nested_one_flat() -> None:
    """Overloads share a name, so their findings measure as one function: one
    past the cognitive share keeps the name from flat."""
    from repowise.core.analysis.health.worth import measure

    flat = {"ccn": 101, "cognitive": 100, "nloc": 420, "max_nesting": 1}
    nested = {"ccn": 43, "cognitive": 63, "nloc": 150, "max_nesting": 2}
    rows = [{"biomarker_type": "complex_method", "details": d} for d in (flat, nested)]
    assert low_priority("complex_method", measure(rows[:1])) == "flat"
    assert low_priority("complex_method", measure(rows)) is None


def test_a_measured_nesting_of_zero_is_flat() -> None:
    from repowise.core.analysis.health.worth import measure

    row = {
        "biomarker_type": "complex_method",
        "details": {"ccn": 46, "cognitive": 45, "nloc": 210, "max_nesting": 0},
    }
    assert low_priority("complex_method", measure([row])) == "flat"
