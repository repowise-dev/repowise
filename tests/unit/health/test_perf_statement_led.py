"""A production statement row's N+1 step confirms its loop cause and leads Fix first (a32439c7)."""

from __future__ import annotations

from repowise.core.analysis.health.fix_first._parts import _Unit
from repowise.core.analysis.health.fix_first.build import _stepless_by_share, measured_lead
from repowise.core.analysis.health.models import HealthFindingData, Severity
from repowise.core.analysis.health.perf.opportunities import build_performance_opportunities
from repowise.core.analysis.health.refactoring.performance_fix import (
    performance_fix_suggestions,
)

OWNER = "app/jobs/sync.py::run"
HELPER = "app/jobs/notify.py::send"


def _loop(line: int, *, function: str = "run", owner: str = OWNER, **details) -> HealthFindingData:
    return HealthFindingData(
        biomarker_type="io_in_loop",
        severity=Severity.MEDIUM,
        file_path="app/jobs/sync.py",
        function_name=function,
        line_start=line,
        line_end=line,
        details={"boundary_kind": "db", "role_owner": owner, **details},
        health_impact=0.0,
        dimension="performance",
    )


def _row(line: int | None = 20, share: float = 0.02) -> tuple[str, dict]:
    step = {"rule": "statement_per_item", "why": "its update", "next": "N+1: batch", "line": line}
    row = {"symbol_id": OWNER, "share": share, "statements": {"calls": 500}, "next_step": step}
    return "prod db", row


def _by_symbol(findings, rows) -> dict:
    return {
        o.intervention_symbol: o
        for o in build_performance_opportunities(findings, statement_rows=rows)
    }


def test_the_loop_on_the_statements_line_is_confirmed_and_may_lead() -> None:
    plain = _by_symbol([_loop(20)], {})[OWNER]
    led = _by_symbol([_loop(20)], {OWNER: _row()})[OWNER]
    assert (plain.measured_row, plain.facets.get("confirmed")) == (None, None)
    assert led.may_lead and led.measured_row == _row()[1]
    assert (led.facets["confirmed"], led.facets["measured"]) == ("measured", "prod db")
    assert led.opportunity_id == plain.opportunity_id


def test_the_plan_says_the_step_once_on_the_statements_line() -> None:
    findings = [_loop(12), _loop(20)]
    (led,) = build_performance_opportunities(findings, statement_rows={OWNER: _row()})
    (plain,) = build_performance_opportunities(findings)
    steps = performance_fix_suggestions([led])[0].plan["steps"]
    before = performance_fix_suggestions([plain])[0].plan["steps"]
    assert [s["action"] for s in steps if "N+1" in s["action"]] == ["N+1: batch"]
    assert [s for s in steps if s.get("line") != 20] == [s for s in before if s.get("line") != 20]


def test_a_loop_on_another_line_a_chunked_loop_or_no_line_leads_nothing() -> None:
    for findings, row in (
        ([_loop(30)], _row(20)),
        ([_loop(20, chunked_iteration=True)], _row(20)),
        ([_loop(20, loop_not_batchable=True)], _row(20)),
        ([_loop(20)], _row(None)),
    ):
        (item,) = build_performance_opportunities(findings, statement_rows={OWNER: row})
        assert item.measured_row is None and item.facets.get("confirmed") is None


def test_a_helper_the_loop_calls_never_takes_the_row() -> None:
    """The cause the item names must be the function that sends the statements."""
    helper = _loop(20, cross_function=True, path=[OWNER, HELPER, "app/db.py::execute"])
    (item,) = build_performance_opportunities([helper], statement_rows={OWNER: _row()})
    assert item.intervention_kind == "shared_helper"
    assert item.measured_row is None and item.facets.get("confirmed") is None


def _unit(name: str, value: int, *, measured=None, window=None, may_lead=True) -> _Unit:
    return _Unit(
        name,
        "perf_fix",
        "now",
        value,
        1.0,
        "high",
        "M",
        "performance",
        lambda rank: None,
        may_lead,
        measured,
        window,
    )


def test_a_measured_hotspot_that_may_lead_goes_before_a_window_item() -> None:
    static, window, hotspot = _unit("a", 9), _unit("b", 5, window=0.9), _unit("c", 1, measured=0.05)
    # Both lift ahead of static work: the hotspot first, then the window item.
    assert [u.id for u in measured_lead([static, window, hotspot])] == ["c", "b", "a"]


def test_with_no_hotspot_the_largest_window_share_leads() -> None:
    small, static, large = _unit("a", 5, window=0.01), _unit("b", 9), _unit("c", 3, window=0.2)
    assert [u.id for u in measured_lead([static, small, large])] == ["c", "a", "b"]
    # A stepless hotspot never leads, and leaves the window item free to.
    stepless = _unit("d", 8, measured=0.5, may_lead=False)
    assert measured_lead([static, stepless, small])[0].id == "a"


def test_a_scheduled_job_loop_the_window_counted_is_queued() -> None:
    from repowise.core.analysis.health.queue.eligibility import perf_queue_verdict

    job = [_loop(20, execution_role="scheduled_job")]
    (plain,) = build_performance_opportunities(job)
    (led,) = build_performance_opportunities(job, statement_rows={OWNER: _row()})
    assert perf_queue_verdict(plain).reason in {"background_unproven", "unmeasured_cost"}
    assert perf_queue_verdict(led).eligible


def test_with_no_plan_step_on_the_line_the_step_goes_first_on_its_own_line() -> None:
    from repowise.core.analysis.health.fix_first.perf_units import _PerfCause, _verify_and_steps

    stored = {
        "rank_position": 0,
        "opportunity_id": "p",
        "file_path": "app/jobs/sync.py",
        "intervention_symbol": OWNER,
        "affected_call_sites_total": 1,
        "details": {"plan": {"steps": [{"order": 1, "action": "Collect the keys", "line": 12}]}},
    }
    cause = _PerfCause.read([stored], None, {})
    _, steps = _verify_and_steps(cause, _row(20)[1])
    assert [(s.order, s.line, s.text) for s in steps] == [
        (1, 20, "N+1: batch"),
        (2, 12, "Collect the keys"),
    ]
    empty = _PerfCause.read([{**stored, "details": {"plan": {}}}], None, {})
    _, alone = _verify_and_steps(empty, _row(20)[1])
    assert [(s.order, s.line, s.text) for s in alone] == [(1, 20, "N+1: batch")]
    _, on_line = _verify_and_steps(cause, _row(12)[1])
    assert [(s.order, s.line, s.text) for s in on_line] == [(1, 12, "N+1: batch")]


def test_a_lift_passes_a_stepless_measured_item_only_when_larger() -> None:
    lead = _unit("lead", 1, measured=0.3)
    small = _unit("small", 1, measured=0.03)
    big_stepless = _unit("stepless", 8, measured=0.08, may_lead=False)
    static = _unit("static", 9)
    # The 3% item stays behind the 8% stepless one, and still goes ahead of
    # static work; at its own place it never moves down.
    assert [u.id for u in measured_lead([big_stepless, static, small, lead])] == [
        "lead", "stepless", "small", "static"
    ]
    assert [u.id for u in measured_lead([small, big_stepless, lead])] == [
        "lead", "small", "stepless"
    ]
    # Nor does it pass static work to get ahead of the larger stepless item.
    assert [u.id for u in measured_lead([static, big_stepless, small, lead])] == [
        "lead", "static", "stepless", "small"
    ]


def _lifts(u: _Unit) -> bool:
    return (u.measured_share is not None and u.may_lead) or u.window_share is not None


def _random_units(rng) -> list[_Unit]:
    units = []
    for i in range(rng.randint(1, 9)):
        kind = rng.choice(("static", "step", "stepless", "window"))
        share = rng.choice((0.03, 0.05, 0.1, 0.2))
        units.append(_unit(
            f"u{i}", rng.randint(1, 9),
            measured=share if kind in ("step", "stepless") else None,
            window=share if kind == "window" else None,
            may_lead=kind != "stepless",
        ))
    return units


def _held_places(units: list[_Unit], out: list[_Unit], u: _Unit) -> None:
    """*u* is below no unlifted item it was ahead of, and above no stepless
    measured item at least as large that was ahead of it."""
    place = {w.id: i for i, w in enumerate(units)}
    at = out.index(u)
    after = units[place[u.id] + 1 :]
    assert all(_lifts(w) or out.index(w) > at for w in after)
    larger = [
        w for w in units[: place[u.id]]
        if w.measured_share is not None and not w.may_lead
        and (u.measured_share is None or w.measured_share >= u.measured_share)
    ]
    assert all(out.index(w) < at for w in larger)


def test_measured_lead_is_a_permutation() -> None:
    import random

    rng = random.Random(46)
    for _ in range(2000):
        units = _random_units(rng)
        out = measured_lead(units)
        assert sorted(u.id for u in out) == sorted(u.id for u in units)
        # Places after the stepless items' own reorder by share.
        units = _stepless_by_share(units)
        for u in out[1:]:
            if _lifts(u):
                _held_places(units, out, u)
