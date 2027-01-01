"""The ``symbol_hotness`` rules: ranked, lead candidates, ordering only, freshness and origin."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from repowise.core.analysis.lineage import FunctionBody
from repowise.core.evidence.hotness import (
    TIERS,
    CostFacts,
    CurrentFunctions,
    HotnessRules,
    RunFacts,
    derive_hotness,
    hotness_rules,
)

HEAD = "a" * 40
OLD = "b" * 40
RULES = HotnessRules(top_n=10, min_samples=30, lead_min_share=0.025, lead_min_lower_bound=0.02,
                     lead_min_runs=2)


def _run(run_id: str = "r1", *, cls: str = "entry_point", commit: str = HEAD, total: float | None = 1000,
         samples: int | None = None, unit: str = "samples", explained: float | None = 400,
         day: int = 1, split: tuple[float, float, float] | None = None,
         workload: str | None = None, dirty: bool | None = None,
         truncated: int | None = None) -> RunFacts:
    repo_self, waits, libraries = split or (None, None, None)
    return RunFacts(
        id=run_id, workload_name=workload or f"w-{run_id}", workload_class=cls, value_kind="wall",
        unit=unit, dirty=dirty, truncated=truncated,
        commit_sha=commit, measured_at=datetime(2026, 11, day, tzinfo=UTC), total_value=total,
        explained_value=explained, total_samples=samples, repo_self_value=repo_self,
        wait_value=waits, library_value=libraries,
    )


def _cost(name: str, cost: float, *, total: float | None = None, path: str = "src/m.py",
          digest: str | None = "d", lineage: str | None = None, samples: int | None = None,
          calls: int | None = None) -> CostFacts:
    """A row whose self time (the cost) is *cost*; inclusive is twice that unless given."""
    return CostFacts(
        symbol_id=f"{path}::{name}", lineage_id=lineage, body_digest=digest,
        total_value=total if total is not None else cost * 2, self_value=cost,
        total_samples=None if samples is None else samples * 2, call_count=calls,
        self_samples=samples,
    )


def _current(*ids: str, digest: str = "d", lineage: dict[str, str] | None = None) -> CurrentFunctions:
    lineage = lineage or {}
    return CurrentFunctions.from_bodies(
        FunctionBody(sid, digest, 40, lineage.get(sid)) for sid in ids
    )


def _origins(*paths: str, origin: str = "production") -> dict[str, str]:
    return dict.fromkeys(paths, origin)


def _derive(runs, costs, current=None, origins=None, head=HEAD, rules=RULES):
    ids = {c.symbol_id for rows in costs.values() for c in rows}
    current = current if current is not None else _current(*ids)
    origins = origins if origins is not None else _origins(*{i.split("::")[0] for i in ids})
    rows = derive_hotness(runs, costs, current, origins, head_commit=head, rules=rules).symbols
    return {r["symbol_id"]: r for r in rows}


def test_tier_names_never_say_hot() -> None:
    assert TIERS == ("measured", "ranked", "lead_candidate")
    assert not any("hot" in tier or "cold" in tier for tier in TIERS)


def test_rules_read_the_evidence_settings() -> None:
    assert hotness_rules(None) == RULES
    custom = hotness_rules({"evidence": {"rank_top_n": 3, "lead_min_share": 0.1}})
    assert (custom.top_n, custom.lead_min_share, custom.min_samples) == (3, 0.1, 30)


def test_top_functions_with_enough_samples_are_ranked_else_measured() -> None:
    costs = [_cost(f"f{i}", 100 - i) for i in range(12)] + [_cost("thin", 20)]
    # Each under 5% of the run: ranked at most, never a lead from one run.
    rows = _derive([_run(total=10000)], {"r1": costs})
    assert (rows["src/m.py::f0"]["rank"], rows["src/m.py::f0"]["tier"]) == (1, "ranked")
    assert rows["src/m.py::f9"]["rank"] == 10
    assert rows["src/m.py::f9"]["tier"] == "ranked"
    # Outside the top 10.
    assert (rows["src/m.py::f10"]["rank"], rows["src/m.py::f10"]["tier"]) == (11, "measured")
    # Not enough samples in repo code: the count stays for the reader to say so.
    assert (rows["src/m.py::thin"]["tier"], rows["src/m.py::thin"]["samples"]) == ("measured", 20)


def test_the_row_carries_the_run_summary_and_an_interval() -> None:
    run = _run(split=(470, 300, 120))
    row = _derive([run], {"r1": [_cost("f", 100)]})["src/m.py::f"]
    assert (row["repo_self_share"], row["wait_share"], row["library_share"]) == (0.47, 0.3, 0.12)
    # Samples and the interval are the cost's: self, not inclusive.
    assert (row["samples"], row["run_samples"]) == (100, 1000)
    assert (row["self_share"], row["total_share"]) == (0.1, 0.2)
    assert row["share_low"] < 0.1 < row["share_high"]
    assert (row["workload_name"], row["workload_class"], row["run_id"]) == ("w-r1", "entry_point",
                                                                           "r1")
    assert (row["evidence_commit_sha"], row["freshness"], row["ordering_only"]) == (HEAD, "current",
                                                                                  False)
    assert row["run_count"] == 1


def test_a_time_unit_run_uses_its_counted_samples() -> None:
    run = _run(unit="ms", total=5000.0, samples=500)
    row = _derive([run], {"r1": [_cost("f", 1000.0, samples=100)]})["src/m.py::f"]
    assert (row["samples"], row["run_samples"]) == (100, 500)
    assert row["share_low"] is not None


def test_the_interval_brackets_the_time_share_when_samples_weigh_unequally() -> None:
    # A sampler's samples carry unequal time: 3.6% of the time on 4% of the samples.
    run = _run(unit="ms", total=10000.0, samples=50000)
    row = _derive([run], {"r1": [_cost("f", 356.0, samples=2000)]})["src/m.py::f"]
    assert row["self_share"] == 0.0356
    assert row["share_low"] < row["self_share"] < row["share_high"]
    # The counts' relative width is kept.
    assert row["share_low"] > 0.0356 * 0.9
    assert row["share_high"] < 0.0356 * 1.1


def test_a_run_without_a_time_total_never_clears_the_share_rule() -> None:
    run = _run(unit="ms", total=None, samples=1000)
    row = _derive([run], {"r1": [_cost("f", 400.0, samples=400)]})["src/m.py::f"]
    assert (row["tier"], row["self_share"]) == ("ranked", None)


def test_a_function_under_the_sample_floor_takes_no_place() -> None:
    # Costlier in time than "next" but too few samples: the places run 1, 2.
    run = _run(unit="ms", total=10000.0, samples=10000)
    costs = [_cost("top", 900.0, samples=900), _cost("thin", 500.0, samples=10),
             _cost("next", 400.0, samples=400)]
    rows = _derive([run], {"r1": costs})
    assert [rows[f"src/m.py::{n}"]["rank"] for n in ("top", "thin", "next")] == [1, None, 2]
    assert rows["src/m.py::thin"]["tier"] == "measured"


def test_a_function_that_only_calls_things_ranks_below_the_one_doing_the_work() -> None:
    # The entry function is on every stack (inclusive 95%) and costs nothing itself.
    costs = [_cost("main", 1, total=950), _cost("dispatch", 2, total=900), _cost("scan", 120)]
    rows = _derive([_run(unit="s", total=1000.0)], {"r1": costs})
    assert [rows[f"src/m.py::{n}"]["rank"] for n in ("scan", "dispatch", "main")] == [1, 2, 3]
    assert rows["src/m.py::main"]["total_share"] == 0.95


def test_a_function_that_costs_nothing_itself_is_never_ranked() -> None:
    # Fewer costly functions than the top: the pure callers still take no place.
    costs = [_cost("leaf", 50, total=60), _cost("main", 0, total=100)]
    rows = _derive([_run(unit="s", total=100.0)], {"r1": costs})
    assert (rows["src/m.py::leaf"]["rank"], rows["src/m.py::leaf"]["tier"]) == (1, "ranked")
    assert (rows["src/m.py::main"]["rank"], rows["src/m.py::main"]["tier"]) == (None, "measured")


def test_a_stored_run_without_a_split_says_unknown() -> None:
    row = _derive([_run()], {"r1": [_cost("f", 100)]})["src/m.py::f"]
    assert row["repo_self_share"] is row["wait_share"] is row["library_share"] is None


def test_an_uncounted_run_ranks_by_order_without_an_interval() -> None:
    run = _run(unit="s", total=10.0)
    rows = _derive([run], {"r1": [_cost("f", 6.0), _cost("g", 1.0)]})
    assert rows["src/m.py::f"]["tier"] == "ranked"
    assert rows["src/m.py::f"]["samples"] is None
    assert rows["src/m.py::f"]["share_low"] is None


def test_a_big_share_in_a_class_that_may_lead_is_a_lead_candidate() -> None:
    rows = _derive([_run(total=4000)], {"r1": [_cost("big", 200), _cost("small", 40)]})
    assert rows["src/m.py::big"]["tier"] == "lead_candidate"
    # 1% of the run: ranked, not a lead.
    assert rows["src/m.py::small"]["tier"] == "ranked"


def test_unit_test_evidence_clears_the_share_rule_but_never_the_runs_rule() -> None:
    # Above the share bar: a measured cost, which readers keep apart as in tests.
    big = _derive([_run("r1", cls="unit_test")], {"r1": [_cost("big", 500)]})["src/m.py::big"]
    assert (big["tier"], big["workload_class"]) == ("lead_candidate", "unit_test")
    # Under it, ranked in two test runs is not enough.
    runs = [_run("r1", cls="unit_test", total=10000), _run("r2", cls="unit_test", total=10000)]
    costs = {"r1": [_cost("f", 100)], "r2": [_cost("f", 100)]}
    assert _derive(runs, costs)["src/m.py::f"]["tier"] == "ranked"


def test_a_leading_run_stays_the_basis_over_a_stronger_test_run() -> None:
    runs = [_run("r1", day=1, total=10000), _run("r2", cls="unit_test", day=2, total=10000)]
    costs = {"r1": [_cost("f", 100)], "r2": [_cost("f", 5000)]}
    row = _derive(runs, costs)["src/m.py::f"]
    assert (row["run_id"], row["tier"]) == ("r1", "ranked")


def test_ranked_in_two_runs_makes_a_lead_candidate() -> None:
    runs = [_run("r1", total=4000), _run("r2", day=2, total=4000)]
    costs = {"r1": [_cost("f", 40)], "r2": [_cost("f", 40)]}
    row = _derive(runs, costs)["src/m.py::f"]
    assert (row["tier"], row["run_count"]) == ("lead_candidate", 2)
    # The newest of the equal runs is the basis.
    assert row["run_id"] == "r2"
    one = _derive([_run("r1", total=4000)], {"r1": [_cost("f", 40)]})["src/m.py::f"]
    assert one["tier"] == "ranked"


def test_a_benchmark_profile_never_ranks_leads_or_counts_toward_a_lead() -> None:
    # A gin-shaped run: one micro-benchmark's target holds a quarter of the time.
    bench = _run("r1", cls="benchmark", total=4000)
    costs = {"r1": [_cost("getMapFromFormData", 1000), _cost("serve", 200)]}
    hotness = derive_hotness(
        [bench], costs, _current("src/m.py::getMapFromFormData", "src/m.py::serve"),
        _origins("src/m.py"), head_commit=HEAD, rules=RULES,
    )
    assert (hotness.symbols, hotness.workloads) == ([], [])
    # Ranked once by an entry point and once by a benchmark: one leading run, no lead.
    runs = [_run("r1", total=10000), _run("r2", cls="benchmark", day=2, total=10000)]
    costs = {"r1": [_cost("f", 100)], "r2": [_cost("f", 100)]}
    row = _derive(runs, costs)["src/m.py::f"]
    assert (row["tier"], row["run_id"], row["run_count"]) == ("ranked", "r1", 1)


def test_a_tracer_run_orders_only() -> None:
    costs = [_cost("f", 900, calls=3), _cost("g", 100, calls=1000)]
    rows = _derive([_run(unit="s", total=1.0)], {"r1": costs})
    f = rows["src/m.py::f"]
    assert (f["rank"], f["tier"], f["ordering_only"]) == (1, "ranked", True)
    assert f["total_share"] is f["self_share"] is f["share_low"] is None
    # Two tracer runs never make a lead either.
    two = _derive([_run("r1", unit="s"), _run("r2", unit="s")],
                  {"r1": [_cost("f", 9, calls=1)], "r2": [_cost("f", 9, calls=1)]})
    assert two["src/m.py::f"]["tier"] == "ranked"


def test_an_older_commit_with_the_same_body_counts_and_an_edited_body_is_stale() -> None:
    costs = {"r1": [_cost("same", 300, digest="d"), _cost("edited", 200, digest="old")]}
    rows = _derive([_run(commit=OLD)], costs)
    assert rows["src/m.py::same"]["freshness"] == "body_unchanged"
    assert rows["src/m.py::same"]["rank"] == 1
    edited = rows["src/m.py::edited"]
    assert (edited["freshness"], edited["rank"], edited["tier"]) == ("stale", None, "measured")


def test_an_older_commit_without_a_measured_body_is_stale() -> None:
    row = _derive([_run(commit=OLD)], {"r1": [_cost("f", 300, digest=None)]})["src/m.py::f"]
    assert row["freshness"] == "stale"


def test_fresh_evidence_is_the_basis_over_stale() -> None:
    runs = [_run("old", commit=OLD, day=5), _run("new", day=1)]
    costs = {"old": [_cost("f", 900, digest="x")], "new": [_cost("f", 50)]}
    row = _derive(runs, costs)["src/m.py::f"]
    assert (row["run_id"], row["freshness"]) == ("new", "current")


def test_a_moved_function_follows_its_lineage() -> None:
    cost = _cost("f", 300, path="src/old.py", lineage="L1")
    current = _current("src/new.py::f", lineage={"src/new.py::f": "L1"})
    rows = _derive([_run()], {"r1": [cost]}, current=current, origins=_origins("src/new.py"))
    assert list(rows) == ["src/new.py::f"]
    assert rows["src/new.py::f"]["lineage_id"] == "L1"


def test_a_costlier_deleted_function_does_not_hide_the_one_that_took_its_name() -> None:
    costs = [_cost("f", 300, path="src/a.py", digest="gone", lineage="L1"),
             _cost("f", 100, path="src/b.py", lineage="L2")]
    current = _current("src/a.py::f", lineage={"src/a.py::f": "L2"})
    rows = _derive([_run(commit=OLD)], {"r1": costs}, current=current, origins=_origins("src/a.py"))
    row = rows["src/a.py::f"]
    assert (row["freshness"], row["lineage_id"], row["rank"]) == ("body_unchanged", "L2", 1)


def test_only_production_code_is_listed_and_the_rest_is_counted() -> None:
    costs = [_cost("test_f", 900, path="tests/test_m.py"), _cost("f", 300),
             _cost("gen", 200, path="gen/pb.py")]
    origins = {"tests/test_m.py": "test", "src/m.py": "production", "gen/pb.py": "generated"}
    rows = _derive([_run(cls="unit_test")], {"r1": costs}, origins=origins)
    assert list(rows) == ["src/m.py::f"]
    # The test function took no ranking slot.
    assert rows["src/m.py::f"]["rank"] == 1
    assert rows["src/m.py::f"]["run_unlisted"] == 2


def test_no_runs_no_rows() -> None:
    assert derive_hotness([], {}, _current(), {}, head_commit=HEAD, rules=RULES).symbols == []


def test_an_unknown_indexed_commit_lets_only_the_stored_body_decide() -> None:
    costs = {"r1": [_cost("same", 300, digest="d"), _cost("unknown", 200, digest=None)]}
    rows = _derive([_run()], costs, head=None)
    assert rows["src/m.py::same"]["freshness"] == "body_unchanged"
    assert rows["src/m.py::unknown"]["freshness"] == "stale"


def test_the_unlisted_count_from_ingest_wins_over_the_rows_kept() -> None:
    run = RunFacts(**{**_run().__dict__, "unlisted_symbols": 7})
    row = _derive([run], {"r1": [_cost("f", 300)]})["src/m.py::f"]
    assert row["run_unlisted"] == 7


def _workloads(runs, costs):
    ids = {c.symbol_id for rows in costs.values() for c in rows}
    hotness = derive_hotness(runs, costs, _current(*ids), _origins("src/m.py"), head_commit=HEAD,
                             rules=RULES)
    return hotness.workloads


def test_each_workload_lists_its_own_ranked_functions_from_its_newest_run() -> None:
    # Two workloads rank the same function; one workload has a superseded run.
    runs = [_run("init"), _run("update-old", day=1), _run("update", day=2)]
    runs = [RunFacts(**{**r.__dict__, "workload_name": "update"}) if r.id.startswith("update")
            else r for r in runs]
    costs = {
        "init": [_cost("parse", 200), _cost("walk", 100)],
        "update-old": [_cost("parse", 300)],
        "update": [_cost("parse", 50), _cost("scan", 400)],
    }
    got = [(w["run_id"], w["rank"], w["symbol_id"].split("::")[1]) for w in _workloads(runs, costs)]
    assert got == [
        ("init", 1, "parse"), ("init", 2, "walk"), ("update", 1, "scan"), ("update", 2, "parse"),
    ]
    # The symbol view still keeps one basis row per function.
    hotness = derive_hotness(runs, costs, _current(*{c.symbol_id for r in costs.values() for c in r}),
                             _origins("src/m.py"), head_commit=HEAD, rules=RULES)
    assert sorted(r["symbol_id"] for r in hotness.symbols) == [
        "src/m.py::parse", "src/m.py::scan", "src/m.py::walk",
    ]


def test_a_workload_row_carries_its_cost_and_never_a_measured_row() -> None:
    costs = {"r1": [_cost("f", 100, samples=100), _cost("thin", 5, samples=5),
                    _cost("edited", 300, digest="old")]}
    (row,) = _workloads([_run(commit=OLD)], {"r1": [costs["r1"][0]]})
    assert row["freshness"] == "body_unchanged"
    rows = {w["symbol_id"]: w for w in _workloads([_run()], costs)}
    # Under the sample floor: measured, not listed.
    assert "src/m.py::thin" not in rows
    f = rows["src/m.py::f"]
    assert (f["self_share"], f["total_share"], f["samples"], f["ordering_only"]) == (
        0.1, 0.2, 100, False,
    )
    assert f["share_low"] < 0.1 < f["share_high"]


def test_a_newer_run_that_ranks_nothing_leaves_the_one_before_it_listed() -> None:
    # The newest run of the workload was measured at a commit the index has not
    # reached: no stored body matches, so it ranks nothing. The run before it,
    # at the indexed commit, is what the workload view lists.
    runs = [_run("at-index", day=1), _run("ahead", commit=OLD, day=2)]
    runs = [RunFacts(**{**r.__dict__, "workload_name": "init"}) for r in runs]
    costs = {
        "at-index": [_cost("parse", 200), _cost("walk", 100)],
        "ahead": [_cost("parse", 300, digest=None)],
    }
    got = [(w["run_id"], w["rank"], w["symbol_id"].split("::")[1]) for w in _workloads(runs, costs)]
    assert got == [("at-index", 1, "parse"), ("at-index", 2, "walk")]


def test_a_newer_run_that_ranks_lists_alone_as_before() -> None:
    runs = [_run("old", day=1), _run("new", day=2)]
    runs = [RunFacts(**{**r.__dict__, "workload_name": "init"}) for r in runs]
    costs = {"old": [_cost("parse", 200)], "new": [_cost("walk", 100)]}
    got = [(w["run_id"], w["symbol_id"].split("::")[1]) for w in _workloads(runs, costs)]
    assert got == [("new", "walk")]


def test_commit_position_reads_ingest_order_within_the_runs_history() -> None:
    from types import SimpleNamespace

    from repowise.core.evidence.hotness import commit_position

    def run(commit: str, measured: int, ingested: int, *, kind: str = "profile",
            workload: str = "init") -> SimpleNamespace:
        return SimpleNamespace(
            commit_sha=commit, kind=kind, workload_name=workload, environment="ci",
            measured_at=datetime(2026, 11, measured, tzinfo=UTC),
            ingested_at=datetime(2026, 11, ingested),  # SQLite drops the zone
        )

    anchor = run(HEAD, 2, 2)
    assert commit_position(anchor, [anchor], HEAD) == "indexed"
    # Measured before the index's run but added after it: ahead, as the runs list reads it.
    late = run(OLD, 1, 3)
    assert commit_position(late, [anchor, late], HEAD) == "ahead"
    # Measured after but added before it: older.
    early = run(OLD, 3, 1)
    assert commit_position(early, [anchor, early], HEAD) == "older"
    # A test run, or another workload, at the indexed commit never places a profile.
    junit = run(HEAD, 4, 4, kind="test_timing")
    other = run(HEAD, 4, 4, workload="serve")
    assert commit_position(late, [junit, other, late], HEAD) == "other"
    assert commit_position(late, [anchor, junit, late], HEAD) == "ahead"
    # No indexed commit.
    assert commit_position(late, [anchor, late], None) == "other"


def test_inside_comes_from_the_basis_run_and_a_caller_gone_from_the_index_keeps_its_file() -> None:
    import json
    from dataclasses import replace

    inside = '[{"kind": "own", "name": "(own code)", "share": 1.0}]'
    drivers = json.dumps([
        {"name": "main", "share": 0.6, "symbol": "src/app.py::main"},
        {"name": "old", "share": 0.4, "symbol": "src/gone.py::old"},
    ])
    cost = replace(_cost("f", 100), inside_json=inside, drivers_json=drivers)
    rows = _derive([_run()], {"r1": [cost]}, current=_current("src/m.py::f", "src/app.py::main"))
    row = rows["src/m.py::f"]
    assert row["inside_json"] == inside
    assert json.loads(row["drivers_json"]) == [
        {"name": "main", "share": 0.6, "symbol": "src/app.py::main"},
        {"name": "old", "path": "src/gone.py", "share": 0.4},
    ]


# -- Each workload's newest run decides (F-L3-1) ---------------------------------


def _status_runs(*, dirty: bool | None = None) -> list[RunFacts]:
    """An older and a newer run of one workload, both ranking something."""
    return [_run("old", day=1, workload="status"), _run("new", day=8, workload="status", dirty=dirty)]


def test_a_newer_run_of_the_workload_replaces_an_older_rank() -> None:
    # The older run ranked f first; the newer one measured it under the sample floor.
    costs = {"old": [_cost("f", 200), _cost("g", 100)], "new": [_cost("g", 150), _cost("f", 20)]}
    f = _derive(_status_runs(), costs)["src/m.py::f"]
    assert (f["run_id"], f["tier"], f["rank"], f["samples"]) == ("new", "measured", None, 20)
    assert f["freshness"] == "current"
    assert f["run_count"] == 2


def test_a_function_the_newest_run_does_not_hold_is_superseded_history() -> None:
    costs = {"old": [_cost("f", 200), _cost("g", 100)], "new": [_cost("g", 150)]}
    rows = _derive(_status_runs(), costs)
    f = rows["src/m.py::f"]
    assert (f["run_id"], f["freshness"], f["tier"], f["rank"]) == ("old", "superseded", "measured",
                                                                   None)
    # The older run's numbers stay as history; nothing to act on.
    assert f["self_share"] == 0.2
    assert (f["inside_json"], f["drivers_json"]) == (None, None)
    assert (rows["src/m.py::g"]["run_id"], rows["src/m.py::g"]["rank"]) == ("new", 1)


def test_a_dropped_function_whose_older_row_is_stale_stays_stale() -> None:
    runs = [_run("old", day=1, workload="status", commit=OLD), _run("new", day=8, workload="status")]
    costs = {"old": [_cost("f", 200, digest="before")], "new": [_cost("g", 150)]}
    f = _derive(runs, costs)["src/m.py::f"]
    assert (f["run_id"], f["freshness"], f["rank"]) == ("old", "stale", None)


def test_a_dirty_newest_run_decides_only_for_what_it_holds() -> None:
    # Frames in uncommitted edits are not joined, so a dirty run's silence is no evidence.
    costs = {"old": [_cost("f", 200), _cost("g", 100)], "new": [_cost("g", 150), _cost("h", 90)]}
    rows = _derive(_status_runs(dirty=True), costs)
    f = rows["src/m.py::f"]
    assert (f["run_id"], f["freshness"], f["rank"]) == ("old", "current", 1)
    assert (rows["src/m.py::g"]["run_id"], rows["src/m.py::g"]["rank"]) == ("new", 1)


def test_a_capped_newest_run_decides_only_for_what_it_holds() -> None:
    runs = [_run("old", day=1, workload="status"),
            _run("new", day=8, workload="status", truncated=40)]
    costs = {"old": [_cost("f", 200), _cost("g", 100)], "new": [_cost("g", 150)]}
    f = _derive(runs, costs)["src/m.py::f"]
    assert (f["run_id"], f["freshness"], f["rank"]) == ("old", "current", 1)


def test_a_later_run_that_ranks_nothing_is_never_superseded_by_an_older_one() -> None:
    # The older run ranks g only; the later one measured f under the floor and ranks nothing.
    runs = [_run("old", day=1, workload="status"), _run("later", day=8, workload="status")]
    costs = {"old": [_cost("g", 150)], "later": [_cost("f", 20)]}
    f = _derive(runs, costs)["src/m.py::f"]
    assert (f["run_id"], f["freshness"], f["samples"]) == ("later", "current", 20)


def test_every_ranking_run_dirty_and_silent_keeps_the_rows_as_before() -> None:
    runs = [_run("old", day=1, workload="status", dirty=True),
            _run("new", day=8, workload="status", dirty=True)]
    costs = {"old": [_cost("g", 150), _cost("f", 20)], "new": [_cost("g", 160)]}
    f = _derive(runs, costs)["src/m.py::f"]
    assert (f["run_id"], f["freshness"], f["samples"]) == ("old", "current", 20)


def test_another_workload_still_ranks_a_function_one_workload_dropped() -> None:
    runs = [*_status_runs(), _run("t", cls="unit_test", day=2, workload="tests")]
    costs = {"old": [_cost("f", 200), _cost("g", 100)], "new": [_cost("g", 150)],
             "t": [_cost("f", 50)]}
    f = _derive(runs, costs)["src/m.py::f"]
    assert (f["run_id"], f["freshness"], f["rank"]) == ("t", "current", 1)


def test_a_newer_run_that_ranks_nothing_never_decides() -> None:
    # Measured ahead of the index: every row stale, nothing ranked; the run before decides.
    runs = [_run("old", day=1, workload="status"),
            _run("ahead", day=9, workload="status", commit=OLD)]
    costs = {"old": [_cost("f", 200)], "ahead": [_cost("f", 300, digest="other")]}
    f = _derive(runs, costs)["src/m.py::f"]
    assert (f["run_id"], f["rank"], f["freshness"]) == ("old", 1, "current")


def test_one_run_per_workload_keeps_the_basis_it_had() -> None:
    # Runs of different workloads: none supersedes another (rows byte-identical to before).
    costs = {"r1": [_cost("f", 200)], "r2": [_cost("f", 100)]}
    f = _derive([_run("r1"), _run("r2", day=2)], costs)["src/m.py::f"]
    # Both rank it first: the newer run is the basis, as before.
    assert (f["run_id"], f["rank"], f["tier"]) == ("r2", 1, "lead_candidate")


def test_older_runs_of_a_workload_never_count_toward_the_runs_rule() -> None:
    # Ranked in two older runs of one workload and fifth in its newest: one deciding run.
    runs = [_run("a", day=1, workload="status", total=4000),
            _run("b", day=2, workload="status", total=4000),
            _run("c", day=8, workload="status", total=4000)]
    newest = [_cost(name, 60) for name in "ghij"]
    costs = {"a": [_cost("f", 40)], "b": [_cost("f", 40)], "c": [*newest, _cost("f", 40)]}
    f = _derive(runs, costs)["src/m.py::f"]
    assert (f["run_id"], f["rank"], f["tier"], f["run_count"]) == ("c", 5, "ranked", 3)


def test_the_deciding_runs_of_two_workloads_still_make_a_lead_candidate() -> None:
    # An older run of the first workload is history; its newest run and the other workload count.
    runs = [_run("a", day=1, workload="status", total=4000),
            _run("b", day=2, workload="status", total=4000),
            _run("t", day=3, workload="init", total=4000)]
    costs = {"a": [_cost("f", 40)], "b": [_cost("f", 40)], "t": [_cost("f", 40)]}
    f = _derive(runs, costs)["src/m.py::f"]
    assert (f["run_id"], f["tier"]) == ("t", "lead_candidate")
    one = _derive(runs[:2], {"a": costs["a"], "b": costs["b"]})["src/m.py::f"]
    assert (one["run_id"], one["tier"]) == ("b", "ranked")


def test_a_workload_that_dropped_the_function_lends_it_no_run() -> None:
    # The newest status run ranks g and not f; only init still ranks f.
    runs = [_run("old", day=1, workload="status", total=4000),
            _run("init", day=2, workload="init", total=4000),
            _run("new", day=8, workload="status", total=4000)]
    costs = {"old": [_cost("f", 40)], "init": [_cost("f", 40)], "new": [_cost("g", 40)]}
    f = _derive(runs, costs)["src/m.py::f"]
    assert (f["run_id"], f["tier"], f["run_count"]) == ("init", "ranked", 2)
    # A dirty newest run that does not hold f says nothing: the run before still decides.
    dirty = [*runs[:2], _run("new", day=8, workload="status", total=4000, dirty=True)]
    assert _derive(dirty, costs)["src/m.py::f"]["tier"] == "lead_candidate"


def test_a_run_stored_without_a_measurement_time_orders_by_ingest_and_claims_no_date() -> None:
    # Two equal runs of different workloads, neither stored with a measurement time:
    # the later-added one is the newest basis, and the row says no date it ran.
    runs = [
        RunFacts(**{**_run(rid).__dict__, "measured_at": None,
                    "ingested_at": datetime(2026, 11, day, tzinfo=UTC)})
        for rid, day in (("r1", 2), ("r2", 1))
    ]
    row = _derive(runs, {"r1": [_cost("parse", 200)], "r2": [_cost("parse", 200)]})["src/m.py::parse"]
    assert (row["run_id"], row["measured_at"]) == ("r1", None)


# Wait owners: a function whose own waits hold the run takes a place.


def _waiter(name: str, *, total: float, wait: float, cost: float = 0.0,
            samples: int | None = None) -> CostFacts:
    """A row blocked *wait* of its *total* directly below it (its ``inside``)."""
    inside = [{"name": "subprocess.run", "kind": "wait", "share": wait,
               "leaf": {"name": "poll.poll", "kind": "wait", "share": wait}}]
    if wait < 1.0:
        inside.append({"name": "(own code)", "kind": "own", "share": round(1.0 - wait, 4)})
    return CostFacts(
        symbol_id=f"src/m.py::{name}", lineage_id=None, body_digest="d", total_value=total,
        self_value=cost, total_samples=None, call_count=None, self_samples=samples,
        inside_json=json.dumps(inside),
    )


def _workloads(runs, costs):
    ids = {c.symbol_id for rows in costs.values() for c in rows}
    return derive_hotness(
        runs, costs, _current(*ids), _origins("src/m.py"), head_commit=HEAD, rules=RULES
    ).workloads


def test_the_function_owning_the_runs_waits_ranks_when_no_self_time_does() -> None:
    # `hermes --version`: 90% waits, 66% of the run blocked in `_run_git`'s subprocess.
    run = _run(total=1000, samples=1890, split=(10, 900, 80))
    owner = _waiter("_run_git", total=660, wait=0.99, samples=1)
    caller = _waiter("_git_version_info", total=780, wait=0.14, samples=2)
    rows = _workloads([run], {"r1": [owner, caller]})
    assert [(w["symbol_id"], w["rank"], w["tier"]) for w in rows] == [
        ("src/m.py::_run_git", 1, "ranked")
    ]
    assert rows[0]["wait_share"] == pytest.approx(0.6534)
    assert (rows[0]["self_share"], rows[0]["total_share"], rows[0]["samples"]) == (0, 0.66, 1)


def test_wait_share_counts_only_blocked_leaves_and_respects_the_runs_waits() -> None:
    from dataclasses import replace

    # Of the 75% in fetch, 55 percentage points block and 20 do active work.
    inside = [{"name": "fetch", "kind": "wait", "share": 0.75,
               "leaf": {"name": "poll", "kind": "wait", "share": 0.55}}]
    cost = replace(_cost("fetch", 0, total=800), inside_json=json.dumps(inside))
    for waits, expected in [(600, 0.44), (400, 0.40)]:
        run = _run(total=1000, split=(100, waits, 200))
        (row,) = _workloads([run], {"r1": [cost]})
        assert row["wait_share"] == pytest.approx(expected)
        assert (row["rank"], row["tier"]) == (1, "ranked")


def test_the_wait_owner_follows_the_self_ranked_rows() -> None:
    run = _run(total=1000, samples=2000, split=(300, 500, 100))
    hot = _cost("hot", 200, samples=400)
    owner = _waiter("waits", total=400, wait=0.95)
    rows = _workloads([run], {"r1": [hot, owner]})
    assert [(w["symbol_id"], w["rank"]) for w in rows] == [
        ("src/m.py::hot", 1), ("src/m.py::waits", 2)
    ]
    # Never a lead: its cost is a wait, not its own code.
    assert rows[1]["tier"] == "ranked"


def test_no_wait_owner_under_a_quarter_of_the_run_or_mostly_busy() -> None:
    run = _run(total=1000, samples=2000, split=(10, 900, 80))
    cases = {
        # Under a quarter of the run.
        "small": [_waiter("a", total=240, wait=1.0)],
        # Mostly its own work, not waiting.
        "busy": [_waiter("a", total=1000, wait=0.4)],
    }
    for name, costs in cases.items():
        assert _workloads([run], {"r1": costs}) == [], name


def test_a_wait_owner_owns_no_more_than_the_runs_waits() -> None:
    # py-spy: a caller blocked 60% of the run on a future whose work a sampled
    # thread ran, which the run's waits leave out, and 10% on a real lock.
    run = _run(total=1000, samples=2000, split=(300, 100, 0))
    caller = _waiter("submit", total=700, wait=0.99)
    assert _workloads([run], {"r1": [caller]}) == []
    # The same caller in a run whose waits hold it ranks as before.
    held = _run(total=1000, samples=2000, split=(300, 700, 0))
    assert [w["symbol_id"] for w in _workloads([held], {"r1": [caller]})] == ["src/m.py::submit"]


def test_two_functions_sharing_the_waits_both_rank_most_waits_first() -> None:
    # A cold `hermes --version`: `git status` in one function, the update check in another.
    run = _run(total=6.0, samples=290, unit="s", split=(0.02, 5.8, 0.15))
    status = _waiter("_git_version_info", total=3.45, wait=0.76)
    update = _waiter("_git_run", total=2.36, wait=0.99)
    small = _waiter("_run_git", total=0.81, wait=0.99)
    rows = _workloads([run], {"r1": [small, update, status]})
    assert [(w["symbol_id"], w["rank"]) for w in rows] == [
        ("src/m.py::_git_version_info", 1), ("src/m.py::_git_run", 2)
    ]


def test_the_wait_owner_needs_the_sample_floor_in_its_share_of_counted_ticks() -> None:
    owner = _waiter("a", total=600, wait=1.0)
    few = _run(total=1000, samples=40, split=(10, 900, 80))  # 60% of 40 samples: 24 < 30
    assert _workloads([few], {"r1": [owner]}) == []
    enough = _run(total=1000, samples=60, split=(10, 900, 80))
    assert [w["rank"] for w in _workloads([enough], {"r1": [owner]})] == [1]
    # A timed sampler (pyinstrument, seconds): a long wait is a few samples
    # carrying its measured length, so the waits' own count is no floor...
    timed = _run(total=1.8, samples=40, unit="s", split=(0.02, 1.6, 0.15))
    owner = _waiter("a", total=1.19, wait=0.99, samples=1)
    assert [w["rank"] for w in _workloads([timed], {"r1": [owner]})] == [1]
    # ...but a run holding fewer samples than one function needs to rank ranks
    # no wait owner either (`pre-commit run`: 1 sample of 27).
    short = _run(total=0.72, samples=27, unit="s", split=(0.01, 0.55, 0.1))
    owner = _waiter("cmd_output_b", total=0.42, wait=0.99, samples=1)
    assert _workloads([short], {"r1": [owner]}) == []


def test_a_run_without_its_wait_split_ranks_no_wait_owner() -> None:
    run = _run(total=1000, samples=2000)
    assert _workloads([run], {"r1": [_waiter("a", total=900, wait=1.0)]}) == []


@pytest.mark.parametrize("total", [None, 0])
def test_a_run_without_a_positive_total_has_no_wait_share(total: float | None) -> None:
    run = _run(unit="ms", total=total, samples=1000, split=(100, 900, 0))
    costs = [_waiter("blocked", total=900, wait=1.0), _cost("hot", 100, samples=100)]
    (row,) = _workloads([run], {"r1": costs})
    assert row["symbol_id"] == "src/m.py::hot"
    assert row["wait_share"] is None


@pytest.mark.parametrize("flags", [{"dirty": True}, {"truncated": 1}, {}])
def test_wait_share_follows_the_retained_basis_after_a_newer_run(flags) -> None:
    old = _run("old", day=1, workload="w", split=(10, 900, 80), samples=1890)
    new = _run("new", day=2, workload="w", **flags)
    costs = {
        "old": [_waiter("fetch", total=660, wait=0.99, samples=1)],
        "new": [_cost("other", 100, samples=100)],
    }
    row = _derive([old, new], costs)["src/m.py::fetch"]
    assert row["run_id"] == "old"
    if flags:
        assert row["rank"] == 1
        assert row["own_wait_share"] == pytest.approx(0.6534)
        assert row["wait_share"] == 0.9
    else:
        assert row["freshness"] == "superseded"
        assert row["own_wait_share"] is None


def test_a_wait_owner_past_the_top_keeps_its_place_but_is_not_ranked() -> None:
    rules = HotnessRules(top_n=1, min_samples=30, lead_min_share=0.025,
                         lead_min_lower_bound=0.02, lead_min_runs=2)
    run = _run(total=1000, samples=2000, split=(300, 500, 100))
    costs = {"r1": [_cost("hot", 200, samples=400), _waiter("waits", total=400, wait=0.95)]}
    ids = {c.symbol_id for c in costs["r1"]}
    hotness = derive_hotness([run], costs, _current(*ids), _origins("src/m.py"),
                             head_commit=HEAD, rules=rules)
    rows = {r["symbol_id"]: r for r in hotness.symbols}
    assert (rows["src/m.py::waits"]["rank"], rows["src/m.py::waits"]["tier"]) == (2, "measured")
    assert [w["symbol_id"] for w in hotness.workloads] == ["src/m.py::hot"]


def test_a_function_ranked_by_its_self_time_is_not_placed_again_as_a_wait_owner() -> None:
    run = _run(total=1000, samples=2000, split=(300, 500, 100))
    both = _waiter("both", total=500, wait=0.6, cost=200, samples=400)
    rows = _workloads([run], {"r1": [both]})
    assert [(w["symbol_id"], w["rank"]) for w in rows] == [("src/m.py::both", 1)]
    assert rows[0]["wait_share"] is None


def test_a_wait_bucket_counts_only_the_time_its_stacks_end_blocked() -> None:
    # A library call holding 70% of the function, of which 40 points end in a
    # wait and 30 in active work: 40% of the function is known to block.
    inside = [{"name": "client.fetch", "kind": "wait", "share": 0.7,
               "leaf": {"name": "select.select", "kind": "wait", "share": 0.4}},
              {"name": "(own code)", "kind": "own", "share": 0.3}]
    cost = CostFacts(symbol_id="src/m.py::fetch", lineage_id=None, body_digest="d",
                     total_value=1000, self_value=0.0, total_samples=None, call_count=None,
                     inside_json=json.dumps(inside))
    run = _run(total=1000, samples=2000, split=(300, 600, 100))
    assert _workloads([run], {"r1": [cost]}) == []  # 40% < half its own time
    # An item whose heaviest leaf is not a wait, or that names none, counts nothing.
    for leaf in ({"name": "parse", "kind": "library", "share": 0.9}, None):
        item = {"name": "client.fetch", "kind": "wait", "share": 1.0}
        if leaf:
            item["leaf"] = leaf
        quiet = CostFacts(symbol_id="src/m.py::fetch", lineage_id=None, body_digest="d",
                          total_value=1000, self_value=0.0, total_samples=None,
                          call_count=None, inside_json=json.dumps([item]))
        assert _workloads([run], {"r1": [quiet]}) == []


def test_a_wait_owner_ranked_in_two_workloads_never_becomes_a_lead() -> None:
    runs = [_run("r1", total=1000, samples=2000, split=(10, 900, 80)),
            _run("r2", total=1000, samples=2000, split=(10, 900, 80), day=2)]
    owner = _waiter("a", total=900, wait=0.99)
    rows = _derive(runs, {"r1": [owner], "r2": [owner]})
    assert rows["src/m.py::a"]["tier"] == "ranked"


def test_of_two_runs_measured_at_once_the_one_added_later_is_the_basis() -> None:
    from dataclasses import replace

    older = replace(_run("a-older", workload="status"), ingested_at=datetime(2026, 11, 2, tzinfo=UTC))
    newer = replace(_run("z-newer", workload="status"), ingested_at=datetime(2026, 11, 3, tzinfo=UTC))
    costs = {"a-older": [_cost("f", 1)], "z-newer": [_cost("f", 1)]}
    assert _derive([older, newer], costs)["src/m.py::f"]["run_id"] == "z-newer"
