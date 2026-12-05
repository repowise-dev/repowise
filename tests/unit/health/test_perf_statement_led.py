"""A production statement row's N+1 step confirms its loop cause and leads Fix first (a32439c7)."""

from __future__ import annotations

from repowise.core.analysis.health.fix_first._parts import _Unit
from repowise.core.analysis.health.fix_first.build import measured_lead
from repowise.core.analysis.health.models import HealthFindingData, Severity
from repowise.core.analysis.health.perf.opportunities import build_performance_opportunities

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


def test_a_loop_on_another_line_a_chunked_loop_or_no_line_leads_nothing() -> None:
    for findings, row in (
        ([_loop(30)], _row(20)),
        ([_loop(20, chunked_iteration=True)], _row(20)),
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
    assert [u.id for u in measured_lead([static, window, hotspot])] == ["c", "a", "b"]


def test_with_no_hotspot_the_largest_window_share_leads() -> None:
    small, static, large = _unit("a", 5, window=0.01), _unit("b", 9), _unit("c", 3, window=0.2)
    assert [u.id for u in measured_lead([static, small, large])] == ["c", "b", "a"]
    # A stepless hotspot never leads, and leaves the window item free to.
    stepless = _unit("d", 8, measured=0.5, may_lead=False)
    assert measured_lead([static, stepless, small])[0].id == "a"
