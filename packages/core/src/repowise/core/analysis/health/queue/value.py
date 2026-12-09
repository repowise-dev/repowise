"""How much a unit of work is worth, and the tier it earns.

The value band, 0 to :data:`VALUE_MAX`, is code shape plus reach: a file in the
top fifth by importers adds one step, which never lifts a unit into a higher
tier (:func:`tier` reads the value without it). Inside a band, :func:`worth`
orders by complexity removed times reach times history (how often the function
changed, or, with no function history, whether its file changes often); history
only re-orders units there.
"""

from __future__ import annotations

from collections.abc import Mapping
from math import ceil, log1p, log2
from typing import Any

from ...execution_roles import COLD_ROLES, LEADING_ROLES
from ..rows import field
from ..worth import LOW_PRIORITY_LABEL, SIZE_CCN, execution_role, lead_reason, magnitude
from .eligibility import measured_investigate
from .order import LEVEL_RANK

#: Credited health gain cut points for value 1, 2 and 3.
GAIN_CUTS = (0.5, 1.5, 3.0)
#: A critical finding or a brain method is at least this size. Problem size
#: (:func:`size_value`) reads ``worth.SIZE_*`` because health credit is
#: calibrated per finding and saturates: a function far past every bar would
#: rank with a tidy one on gain alone.
SIZE_SEVERE = 2
#: The highest value any unit reaches.
VALUE_MAX = 4
#: One health point recoverable counts as this much complexity removed (the
#: first CCN bar), so a plan with no measured CCN removal still has a worth.
GAIN_CCN = SIZE_CCN[0]
#: A performance cause counts as a function at the worth bar (CCN 40), times
#: the reach of the call sites one fix settles.
PERF_CCN = SIZE_CCN[1]
#: On a file in the top fifth by churn, where the repository keeps no
#: function history, and for a performance cause. History re-orders inside a
#: band only.
CHURN_WEIGHT = 1.25
#: One change in 90 days is not changing often. Where the top fifth starts
#: below this (a shallow clone, a young repository), history tells nothing.
MIN_CHURN_COMMITS = 2


def gain_value(gain: float, central: bool) -> int:
    return min(3, sum(gain >= cut for cut in GAIN_CUTS) + int(central))


def size_value(shape: Mapping[str, int], central: bool) -> int:
    """How big the problem is, 0 to 4; a widely imported file counts one more."""
    base = max(magnitude(shape), SIZE_SEVERE if shape.get("severe") else 0)
    return min(VALUE_MAX, base + int(central and base > 0))


def shape_value(gain: float, shape: Mapping[str, int], cloned: bool, *, central: bool) -> int:
    """A refactoring's or a finding's value: the larger of the gain and the
    problem size, one step more when a duplicate sits in the same function:
    raters accepted that shape almost every time."""
    value = max(gain_value(gain, central), size_value(shape, central))
    return min(VALUE_MAX, value + 1) if cloned else value


def removed(ccn: int, gain: float) -> float:
    """Complexity a unit removes: the CCN it takes out, or its health gain
    counted at :data:`GAIN_CCN` per point, whichever is larger."""
    return max(float(ccn), gain * GAIN_CCN)


def reach(dependents: int | None) -> float:
    """How far a change reaches: 1 plus log2 of one more than its importers."""
    return 1 + log2(1 + max(dependents or 0, 0))


#: A function under this share of its file's code lines gets that share of
#: the file's importers, not all of them: in a file that holds many modules'
#: worth of code, the importers come for the rest. Chosen after seeing the
#: dogfood lists (no own-repo function in them is under 8% of its file).
HUB_SHARE = 0.05


def function_reach(dependents: int | None, function_nloc: int, file_nloc: int | None) -> int | None:
    """The importers a function is credited with: its file's, or, under
    :data:`HUB_SHARE` of the file, that share of them, rounded up."""
    if not dependents or not function_nloc or not file_nloc:
        return dependents
    share = function_nloc / file_nloc
    return dependents if share >= HUB_SHARE else ceil(dependents * share)


def churn_weight(changes: int | None) -> float:
    """A function's history: 1 plus the log of the commits that changed it
    (distinct commits owning its lines in blame), so none weighs 1."""
    return 1 + log1p(max(changes or 0, 0))


def history_weight(changes: int | None, churning: bool) -> float:
    """:func:`churn_weight` of a function's changes. ``None``, a repository
    that keeps no function history, weighs :data:`CHURN_WEIGHT` on a file
    that changes often instead."""
    if changes is None:
        return CHURN_WEIGHT if churning else 1.0
    return churn_weight(changes)


def worth(removed_ccn: float, dependents: int | None, history: float) -> float:
    """The order inside a value band: complexity removed times :func:`reach`
    times ``history`` (:func:`history_weight`). Unbounded on purpose: the band
    saturates, so a CCN 963 loop and a CCN 150 wizard share it, and only this
    tells them apart."""
    return removed_ccn * reach(dependents) * history


#: The band a production database or network call in a loop that grows with
#: the data earns, by the role running it. Once per request or message is the
#: costliest work Fix first holds, so it shares the top band with the largest
#: functions; a scheduled job's is one step below. With no role evidence
#: (``unknown``) it is valued as any proven cause.
_ROLE_VALUE = {"scheduled_job": 3, **dict.fromkeys(LEADING_ROLES, VALUE_MAX)}


def perf_value(row: Any, facets: Mapping[str, Any]) -> int:
    """A performance cause's value, read off the role running its loop
    (``execution_roles``): request or message, then a scheduled job, then no
    evidence; a cold role (startup, CLI, UI, tooling, tests) never leads,
    unless a leading run measured its loop above the lead bar (``confirmed``
    ``measured``), which answers the role (``eligibility._unconfirmed``)."""
    production = field(row, "execution_context") == "production"
    role = execution_role(row)
    if (
        production
        and role in _ROLE_VALUE
        and facets.get("loop_magnitude") == "grows_with_data"
        and field(row, "boundary_kind") in ("db", "network")
    ):
        return _ROLE_VALUE[role]
    reason = lead_reason(field(row, "biomarker_type"), facets)
    cold = role in COLD_ROLES and facets.get("confirmed") != "measured"
    value = 2 if production and reason is None and not cold else 1
    # No traffic data: a loop of unknown size that no request, message or job
    # runs is most often an admin or maintenance path, where an N+1 is cheap.
    if reason == "unmeasured_cost" and role not in _ROLE_VALUE:
        value -= 1
    return value


def perf_worth(call_sites: int, churning: bool) -> float:
    """A performance cause's :func:`worth`: :data:`PERF_CCN`, reaching as far
    as the call sites one fix settles."""
    return worth(PERF_CCN, call_sites - 1, history_weight(None, churning))


def perf_confidence(facets: Mapping[str, Any]) -> str:
    """How sure the strategy is; ``low`` when it was not recorded."""
    level = facets.get("actionability_confidence") or "low"
    return level if level in LEVEL_RANK else "low"


def perf_ready(row: Any, plan: Mapping[str, Any]) -> bool:
    """Whether a cause's fix is safe to start: a ready or proven strategy,
    or a stored plan whose every step is mechanical. A measured hotspot stored
    ``investigate`` is valued as before its state moved; Fix first labels it
    ``investigate`` whatever its tier."""
    if (
        field(row, "actionability_state") == "plan_ready"
        or field(row, "fix_safety") == "proven"
        or measured_investigate(row)
    ):
        return True
    steps = plan.get("steps") or []
    return bool(steps) and all(s.get("applicability") == "mechanical" for s in steps)


def tier(value: int, confidence: str, ready: bool, low: str | None) -> tuple[str, str]:
    """The tier and its reason, from a value that leaves the hot-file bonus
    out: history orders items within a tier but never lifts one. A problem
    the shape rule calls lower priority (``worth.low_priority``) is ``later``
    whatever its value."""
    if low is not None:
        return "later", LOW_PRIORITY_LABEL[low]
    if value >= 2 and LEVEL_RANK.get(confidence, 0) >= 1 and ready:
        return "now", "worth doing, and the plan is safe to start"
    if value >= 2:
        return "next", "worth doing; the fix needs judgment"
    return "later", "smaller payoff"


__all__ = [
    "CHURN_WEIGHT",
    "GAIN_CCN",
    "GAIN_CUTS",
    "HUB_SHARE",
    "MIN_CHURN_COMMITS",
    "PERF_CCN",
    "SIZE_SEVERE",
    "VALUE_MAX",
    "churn_weight",
    "function_reach",
    "gain_value",
    "history_weight",
    "perf_confidence",
    "perf_ready",
    "perf_value",
    "perf_worth",
    "reach",
    "removed",
    "shape_value",
    "size_value",
    "tier",
    "worth",
]
