"""The Do next sentence: worded once in core and carried in the actions view."""

from __future__ import annotations

from datetime import UTC, datetime

from repowise.core.analysis.actions import RepoFacts, compose_actions
from repowise.core.analysis.actions.summary import summarize

ANCHOR = datetime(2026, 9, 28, 12, 0)


def _h(**by_tier: int) -> dict:
    return {"actions": [], "total": sum(by_tier.values()), "hidden": 0, "by_tier": by_tier}


def test_counts_work_and_names_the_week_by_its_last_commit() -> None:
    out = summarize({"week": _h(act_now=1, plan=2, improve_signal=6), "quarter": _h()}, ANCHOR, 4)
    assert out["week"] == (
        "3 things worth doing in the 7 days to Sep 28, the last indexed commit, 1 of them now"
        " · 4 setup steps."
    )


def test_no_act_now_leaves_out_the_now_clause() -> None:
    out = summarize({"week": _h(), "quarter": _h(plan=2, improve_signal=1)}, ANCHOR, 1)
    assert (
        out["quarter"]
        == "2 things worth doing in the 90 days to Sep 28, the last indexed commit · 1 setup step."
    )


def test_a_tz_aware_anchor_names_its_own_day() -> None:
    late = datetime(2026, 9, 28, 23, 30, tzinfo=UTC)
    out = summarize({"week": _h(plan=1), "quarter": _h(plan=1)}, late)
    assert out["week"] == "1 thing worth doing in the 7 days to Sep 28, the last indexed commit."


def test_a_clear_week_points_at_the_quarter() -> None:
    out = summarize({"week": _h(improve_signal=1), "quarter": _h(plan=1)}, ANCHOR, 1)
    assert out["week"] == (
        "Nothing needs you in the 7 days to Sep 28, the last indexed commit. "
        "1 thing is worth planning over 90 days. 1 setup step to finish."
    )
    assert out["quarter"] == (
        "1 thing worth doing in the 90 days to Sep 28, the last indexed commit · 1 setup step."
    )


def test_a_clear_week_counts_the_quarter_in_the_plural() -> None:
    out = summarize({"week": _h(), "quarter": _h(plan=3)}, ANCHOR)
    assert out["week"] == (
        "Nothing needs you in the 7 days to Sep 28, the last indexed commit. "
        "3 things are worth planning over 90 days."
    )


def test_a_clear_quarter_names_the_week_it_points_at() -> None:
    out = summarize({"week": _h(plan=2), "quarter": _h()}, ANCHOR)
    assert out["quarter"] == (
        "Nothing needs you in the 90 days to Sep 28, the last indexed commit. "
        "2 things came up in the 7 days to Sep 28."
    )


def test_a_clear_quarter_points_at_the_week_and_both_clear_says_so() -> None:
    out = summarize({"week": _h(plan=2), "quarter": _h()}, None)
    assert (
        out["quarter"]
        == "Nothing needs you in the last 90 days. 2 things came up in the last 7 days."
    )
    assert summarize({"week": _h(), "quarter": _h()}, None) == {
        "week": "Nothing stands out in the last 7 days.",
        "quarter": "Nothing stands out in the last 90 days.",
    }


def test_setup_steps_alone_are_named_after_a_clear_window() -> None:
    out = summarize({"week": _h(improve_signal=2), "quarter": _h(improve_signal=2)}, None, 2)
    assert out["week"] == "Nothing stands out in the last 7 days. 2 setup steps to finish."


def test_the_view_carries_one_sentence_per_horizon() -> None:
    view = compose_actions(RepoFacts(anchor=ANCHOR), now=ANCHOR)
    assert view["summary"] == summarize(view["horizons"], ANCHOR)
    assert set(view["summary"]) == set(view["horizons"])


def test_without_the_setup_facts_the_rows_rungs_are_counted_not_the_rows() -> None:
    rows = [{"tier": "improve_signal", "rung": rung} for rung in (1, 3, 5, 5, 5, 7)]
    week = {**_h(plan=1, improve_signal=6), "actions": [*rows, {"tier": "plan", "rung": None}]}

    out = summarize({"week": week, "quarter": _h()}, None)

    # Three plugin rows sit under one rung heading; depth is tuning, not setup.
    assert out["week"] == "1 thing worth doing in the last 7 days · 3 setup steps."


def test_the_view_counts_setup_as_its_setup_block_does() -> None:
    from repowise.core.analysis.actions.engine import rank_actions, rule_actions
    from repowise.core.analysis.actions.setup import SetupFacts

    ruled = rule_actions(RepoFacts(anchor=ANCHOR))
    view = rank_actions(ruled, now=ANCHOR, setup=SetupFacts(root="."))
    steps = view["setup"]["open"]

    # No agent has called: that rung is a step even with no row for it.
    assert steps >= 1
    assert view["summary"] == summarize(view["horizons"], ANCHOR, steps)
