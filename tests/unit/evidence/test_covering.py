"""``evidence.covering``: the function that holds a run's time through one shared helper."""

from __future__ import annotations

from repowise.core.evidence.covering import CostRow, covering_callers
from repowise.core.evidence.verdict import (
    ACT,
    COVERED,
    EXPECTED,
    INVESTIGATE,
    WAITS,
    Verdict,
    covered_by,
)

P = "src/cli/persist.py"
H = "src/cli/console.py::run_async"
BODY = 200


def _row(name: str, inclusive: float, self_share: float = 0.0, drivers=()) -> CostRow:
    sid = name if "::" in name else f"{P}::{name}"
    return CostRow(
        sid,
        inclusive,
        self_share,
        (),
        tuple({"symbol": d if "::" in d else f"{P}::{d}", "share": s} for d, s in drivers),
    )


def _health() -> list[CostRow]:
    """The L3 ``repowise health`` shape: ``load_queue`` holds 77% of the run
    through ``run_async``, which other loaders call too, under a table renderer
    that the CLI framework calls."""
    return [
        CostRow(f"{P}::render", 0.79, 0.0, (), ({"name": "click.invoke", "share": 1.0},)),
        _row("load_queue", 0.77, 0.0002, [("render", 1.0)]),
        _row(H, 0.88, 0.0, [("load_queue", 0.86), ("load_report", 0.13)]),
        _row("load_report", 0.11, 0.0, [("render", 1.0)]),
        _row("leaf", 0.10, 0.10, [("load_queue", 1.0)]),
    ]


def _bodies(rows) -> dict[str, int]:
    return {r.symbol_id: BODY for r in rows}


def _found(rows, *, ranked=(), bodies=None, eligible=None):
    return covering_callers(
        rows,
        eligible=eligible if eligible is not None else {r.symbol_id for r in rows},
        ranked=set(ranked),
        bodies=bodies if bodies is not None else _bodies(rows),
    )


def test_a_caller_holding_the_run_through_a_shared_helper_is_named() -> None:
    (held,) = _found(_health())
    assert held.symbol_id == f"{P}::load_queue"
    assert held.through == H
    assert held.as_dict() == {
        "symbol_id": f"{P}::load_queue",
        "share": 0.77,
        "through": H,
        "reason": "holds 77% of the run, 0% in its own code and 98% through run_async, a helper "
        "other callers share: act here before the rows under it, then measure the run again",
    }


def test_an_entry_the_framework_calls_is_never_named() -> None:
    """``render`` holds the run through ``load_queue``; were ``load_queue``
    shared, ``render`` would still be the CLI framework's entry."""
    rows = [
        CostRow(f"{P}::main", 0.6, 0.0, (), ({"name": "click.invoke", "share": 1.0},)),
        _row(H, 0.7, 0.0, [("main", 0.85), ("other", 0.15)]),
        _row("other", 0.1, 0.0, [("x", 1.0)]),
    ]
    assert _found(rows) == []


def test_a_dispatcher_whose_time_is_spread_is_never_named() -> None:
    rows = [
        _row("dispatch", 0.6, 0.0, [("top", 1.0)]),
        _row("a", 0.3, 0.0, [("dispatch", 1.0)]),
        _row("b", 0.3, 0.0, [("dispatch", 1.0)]),
        _row(H, 0.35, 0.0, [("a", 0.5), ("b", 0.5)]),
    ]
    assert [c.symbol_id for c in _found(rows)] == []


def test_a_child_that_is_the_callers_alone_is_the_same_path() -> None:
    """``load_queue`` drives all of its helper: the helper is its own next
    link, not a shared mechanism, so neither is named."""
    rows = [
        _row("load_queue", 0.5, 0.0, [("render", 1.0)]),
        _row("build", 0.5, 0.45, [("load_queue", 1.0)]),
    ]
    assert _found(rows) == []


def test_a_wrapper_or_a_function_with_no_known_body_is_never_named() -> None:
    rows = _health()
    assert _found(rows, bodies={**_bodies(rows), f"{P}::load_queue": 35}) == []
    assert _found(rows, bodies={}) == []


def test_guards_on_share_self_rank_and_eligibility() -> None:
    rows = _health()
    queue = f"{P}::load_queue"
    assert _found(rows, ranked={queue}) == []
    assert _found(rows, eligible={r.symbol_id for r in rows} - {queue}) == []
    # Nearly the whole run is the workload itself.
    whole = [
        r if r.symbol_id != queue else _row("load_queue", 0.92, 0.0, [("render", 1.0)])
        for r in rows
    ]
    assert _found(whole) == []
    # Under the share floor, and a caller whose own code holds its time.
    small = [
        r if r.symbol_id != queue else _row("load_queue", 0.15, 0.0, [("render", 1.0)])
        for r in rows
    ]
    assert _found(small) == []
    busy = [
        r if r.symbol_id != queue else _row("load_queue", 0.77, 0.4, [("render", 1.0)])
        for r in rows
    ]
    assert _found(busy) == []


def test_a_runtime_driver_is_not_another_caller() -> None:
    """An async function resumed from the job queue is the same caller's work."""
    rows = [
        _row("try_render", 0.48, 0.0, [("render", 1.0)]),
        CostRow(
            f"{P}::view_render",
            0.6,
            0.48,
            (),
            (
                {"symbol": f"{P}::try_render", "share": 0.8},
                {"name": "processTicksAndRejections", "share": 0.2},
            ),
        ),
    ]
    assert _found(rows) == []


def test_the_outermost_of_two_on_one_path_is_kept() -> None:
    rows = [
        _row("outer", 0.6, 0.0, [("top", 1.0)]),
        _row("shared_a", 0.65, 0.0, [("outer", 0.85), ("z", 0.15)]),
        _row("inner", 0.5, 0.0, [("shared_a", 1.0)]),
        _row("shared_b", 0.55, 0.0, [("inner", 0.8), ("z", 0.2)]),
    ]
    assert [c.symbol_id for c in _found(rows)] == [f"{P}::outer"]


def test_ranked_function_rows_it_drives_are_covered_import_rows_are_not() -> None:
    rows = [
        *_health(),
        _row("deep", 0.05, 0.05, [("leaf", 0.95)]),
        _row("src/cli/queue.py::<module>", 0.02, 0.02, [("load_queue", 1.0)]),
        _row("other", 0.04, 0.04, [("load_report", 1.0)]),
    ]
    ranked = {f"{P}::leaf", f"{P}::deep", "src/cli/queue.py::<module>", f"{P}::other"}
    (held,) = _found(rows, ranked=ranked)
    assert held.covers == {f"{P}::leaf": 1.0, f"{P}::deep": 0.95}


def test_a_walk_through_a_driver_with_no_symbol_covers_nothing() -> None:
    rows = [*_health(), CostRow(f"{P}::nested", 0.05, 0.05, (), ({"name": "_do", "share": 1.0},))]
    (held,) = _found(rows, ranked={f"{P}::nested"})
    assert held.covers == {}


def test_covered_by_replaces_investigate_and_keeps_act_and_expected() -> None:
    (held,) = _found(
        [*_health(), _row("other", 0.05, 0.05, [("load_queue", 1.0)])],
        ranked={f"{P}::leaf", f"{P}::other"},
    )
    verdicts = {
        f"{P}::leaf": Verdict(INVESTIGATE, "no rule names what its time is"),
        f"{P}::other": Verdict(ACT),
        f"{P}::elsewhere": Verdict(EXPECTED, "the work"),
    }
    out = covered_by(verdicts, [held])
    assert out[f"{P}::leaf"] == Verdict(
        COVERED,
        "load_queue drives 100% of it and holds 77% of the run: act there first, then "
        "measure this again",
        f"{P}::load_queue",
    )
    assert out[f"{P}::other"] == verdicts[f"{P}::other"]
    assert out[f"{P}::elsewhere"] == verdicts[f"{P}::elsewhere"]
    assert covered_by(verdicts, []) == verdicts


def test_a_function_driving_itself_is_not_its_own_repo_caller() -> None:
    """Recursion is not a caller: an entry that calls itself is still an entry."""
    rows = [
        CostRow(
            f"{P}::walk",
            0.6,
            0.0,
            (),
            ({"symbol": f"{P}::walk", "share": 0.7}, {"name": "click.invoke", "share": 0.3}),
        ),
        _row(H, 0.7, 0.0, [("walk", 0.85), ("other", 0.15)]),
        _row("other", 0.1, 0.0, [("x", 1.0)]),
    ]
    assert _found(rows) == []


def test_waits_rows_are_covered_too() -> None:
    rows = [*_health(), _row("waiting", 0.05, 0.0, [("load_queue", 1.0)])]
    (held,) = _found(rows, ranked={f"{P}::waiting"})
    out = covered_by({f"{P}::waiting": Verdict(WAITS, "blocked")}, [held])
    assert out[f"{P}::waiting"].kind == COVERED


def test_a_partial_hop_above_the_first_never_claims_the_caller() -> None:
    """``mid`` takes 91% of its time from ``load_queue`` and the rest from
    another caller, which may have driven all of ``leaf2``: aggregate shares
    cannot say, so ``leaf2`` is not covered."""
    rows = [
        *_health(),
        _row("mid", 0.08, 0.0, [("load_queue", 0.91), ("load_report", 0.09)]),
        _row("leaf2", 0.011, 0.011, [("mid", 1.0)]),
        _row("leaf3", 0.02, 0.02, [("mid", 0.95)]),
    ]
    (held,) = _found(rows, ranked={f"{P}::leaf2", f"{P}::leaf3"})
    assert held.covers == {}
