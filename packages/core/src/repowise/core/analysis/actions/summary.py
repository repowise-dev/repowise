"""The one sentence that says where things stand, per horizon.

Composed here so the CLI, the web app and every other surface print the same
words; they render ``view["summary"][horizon]`` rather than rebuilding it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .rules._text import plural
from .setup import LADDER_RUNGS


def work(horizon: dict[str, Any]) -> int:
    """``act_now`` plus ``plan``: the part of a horizon that is real work."""
    by_tier = horizon.get("by_tier", {})
    return int(by_tier.get("act_now", 0)) + int(by_tier.get("plan", 0))


def setup_steps(horizon: dict[str, Any]) -> int:
    """The ladder rungs the horizon's ``improve_signal`` rows stand on.

    The setup count is rungs, not rows (``setup.ladder_left``); this is its
    reading from the rows alone, for a view built without the setup facts.
    """
    return len(
        {
            a.get("rung")
            for a in horizon.get("actions") or ()
            if a.get("tier") == "improve_signal" and a.get("rung") in LADDER_RUNGS
        }
    )


def _setup_part(steps: int, *, after_work: bool) -> str:
    """The setup steps after the work count: rungs with a step left, as every surface counts them."""
    if not steps:
        return ""
    if after_work:
        return f" · {plural(steps, 'setup step')}"
    return f" {plural(steps, 'setup step')} to finish."


def _sentence(
    horizons: dict[str, Any], name: str, anchor: datetime | None, steps: int | None
) -> str:
    # The window is named because "this week" is the repository's last week of
    # commits, which is not always the calendar's.
    if name == "week":
        until = f"{anchor:%b} {anchor.day}" if anchor else None
        window = f"in the week to {until}, the last indexed commit" if until else "this week"
    else:
        window = "this quarter"
    total = work(horizons[name])
    left = setup_steps(horizons[name]) if steps is None else steps
    setup = _setup_part(left, after_work=total > 0)
    if total == 0:
        other = work(horizons["quarter" if name == "week" else "week"])
        if other == 0:
            return f"Nothing stands out {window}.{setup}"
        if name == "week":
            tail = f"{'is' if other == 1 else 'are'} worth planning this quarter"
        else:
            tail = "came up this week"
        return f"Nothing needs you {window}. {plural(other, 'thing')} {tail}.{setup}"
    now = int(horizons[name].get("by_tier", {}).get("act_now", 0))
    now_part = f", {now} of them now" if now else ""
    return f"{plural(total, 'thing')} worth doing {window}{now_part}{setup}."


def summarize(
    horizons: dict[str, Any], anchor: datetime | None, steps: int | None = None
) -> dict[str, str]:
    """``{horizon: sentence}`` over the ranked horizons ``compose_actions`` built.

    *steps* is the setup count (the view's ``setup.open``) when the setup
    facts were read; without it the rows' rungs are counted.
    """
    return {name: _sentence(horizons, name, anchor, steps) for name in horizons}
