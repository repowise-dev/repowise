"""The function that holds a run's time through one shared helper: act there first.

Rows rank by self time (``evidence.hotness``), so a caller whose time is all
in what it calls never ranks, and the agent is pointed at a leaf. This fold
finds, per run, the production function that pushes a large share of the run
through one helper other repo callers share too (``run_async``, a serializer,
a loader). Its own use of that helper is the lever: whether it should ask for
that work at all, how often, or in what shape decides more than any leaf
under it.

Read from what the run already stores per function (``evidence_symbol_costs``:
inclusive and self time, and ``drivers``: the nearest repo frame above, with
the share of the function's time it drove), so nothing new is stored and older
runs read the same way. A library between a caller and its callee never hides
the edge.

Precision guards, calibrated on the frozen perf corpus (30 profiles, dev and
held-out kept apart; ``PREREG_L13``), never to name an entry, a dispatcher or
a wrapper:

- it holds at least :data:`MIN_SHARE` of the run and less than
  :data:`WHOLE_RUN` (a function holding nearly the whole run is the workload's
  entry), and repo functions drive at least :data:`ENTRY` of it (one the
  runtime, a CLI framework or a console script calls is an entry too);
- its own self time is at most :data:`MAX_SELF` of its inclusive time (else
  its own row already says it);
- one child holds :data:`ONE_PATH` of its time (a dispatcher whose time is
  spread over several children is never named), and the function drives less
  than :data:`ONE_PATH` of that child: a child that is the function's alone is
  the next link of the same path, judged on its own;
- its body has at least :data:`MIN_BODY_TOKENS` tokens (a wrapper of a line or
  two makes no decision of its own);
- it ranks no row of the run, and no other such function reaches it down its
  dominant path (the outermost is kept).

A ranked row that no rule gives a step and that the function drives at least
:data:`COVERS` of, directly or through functions only one caller drives,
reads covered by it
(``evidence.verdict.covered_by``). Ceiling: a driver the index does not hold
(a nested coroutine such as ``_do``, an anonymous callback) has no symbol, so
that walk stops there and the row keeps its own verdict.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .format_v1 import is_import_row

#: Least share of the run a covering function holds.
MIN_SHARE = 0.2
#: A function holding this share of the run or more is the workload's entry.
WHOLE_RUN = 0.9
#: Most of its own inclusive time a covering function may spend itself.
MAX_SELF = 0.25
#: Share of a function's time one child must hold, and of the child's time the
#: function must drive for the child to be the function's own.
ONE_PATH = 0.9
#: Fewest body tokens (``function_facts.body_tokens``) a covering function has:
#: a wrapper of a line or two makes no decision of its own.
MIN_BODY_TOKENS = 60
#: Share of a function's time repo callers must drive, else it is the run's entry.
ENTRY = 0.5
#: Share of a ranked row's time the covering function must drive, hop by hop.
COVERS = 0.9
#: A driver share that reads as the whole of a function's time (stored rounded).
_WHOLE = 0.999
#: Hops the walk from a ranked row up to its covering function takes at most.
_MAX_HOPS = 24
#: Least share of a ranked row's time a caller drives (:func:`driven_share`)
#: for the row to read as under that caller.
DRIVES = 0.5
#: Least share of a caller's inclusive time a ranked row's self time under it
#: holds (:func:`part_under`) for the row to read as under that caller, though
#: the caller drives under :data:`DRIVES` of it: a cost every request runs (an
#: ORM event listener, a shared helper) is mostly driven elsewhere, yet a large
#: part of this caller's time. The caller must also drive this share of the
#: row itself, so a sliver of estimate through a shared function, scaled up by
#: a small caller, never places a row.
HOLDS_PART = 0.1


@dataclass(frozen=True)
class CostRow:
    """One function's stored costs in one run, as shares of the run's time."""

    symbol_id: str
    inclusive: float
    self_share: float
    inside: Sequence[Mapping[str, Any]] = ()
    drivers: Sequence[Mapping[str, Any]] = ()


@dataclass(frozen=True)
class Covering:
    """A function that holds ``inclusive`` of its run through ``through``
    (``through_share`` of its time), and the ranked rows it covers
    (``covers``: symbol id -> the share of that row's time it drives)."""

    symbol_id: str
    inclusive: float
    self_share: float
    through: str
    through_share: float
    covers: Mapping[str, float]

    def reason(self) -> str:
        """``holds 77% of the run, 0% in its own code and 98% through run_async, ...``."""
        return (
            f"holds {_pct(self.inclusive)} of the run, {_pct(self.self_share / self.inclusive)} "
            f"in its own code and {_pct(self.through_share)} through {_fn(self.through)}, a "
            "helper other callers share: act here before the rows under it, then measure the "
            "run again"
        )

    def as_dict(self) -> dict[str, Any]:
        """The run's ``covering`` item: shares rounded as rows round theirs."""
        return {
            "symbol_id": self.symbol_id,
            "share": round(self.inclusive, 4),
            "through": self.through,
            "reason": self.reason(),
        }


def covering_callers(
    costs: Iterable[CostRow],
    *,
    eligible: Collection[str],
    ranked: Collection[str],
    bodies: Mapping[str, int | None],
) -> list[Covering]:
    """The covering functions of one run, largest first (module docstring).

    *eligible* are the functions that may be named (current production code
    whose body is the one the run measured); *ranked* the run's ranked rows,
    which are never named and are the rows a covering function may cover
    (function rows only); *bodies* each function's body tokens (a function
    with none known is never named)."""
    by_id = {c.symbol_id: c for c in costs}
    kids = _children(by_id.values())
    dominant = {sid: _dominant(row, kids.get(sid, ()), by_id) for sid, row in by_id.items()}
    found = [
        row
        for row in by_id.values()
        if row.symbol_id in eligible
        and row.symbol_id not in ranked
        and (bodies.get(row.symbol_id) or 0) >= MIN_BODY_TOKENS
        and _holds(row, dominant[row.symbol_id], by_id)
    ]
    named = {row.symbol_id for row in found}
    kept = [row for row in found if not _below_another(row.symbol_id, named, dominant)]
    kept.sort(key=lambda r: (-r.inclusive, r.symbol_id))
    return [_covering(row, dominant[row.symbol_id], ranked, by_id) for row in kept]


def _covering(
    row: CostRow, dominant: tuple[str, float], ranked: Collection[str], by_id: Mapping[str, CostRow]
) -> Covering:
    """*row* as a :class:`Covering`, with the ranked function rows it drives
    :data:`COVERS` of. A module body runs once per process: how often its
    importer runs does not move it, so it is never covered."""
    held = {
        sid: drive
        for sid in sorted(ranked)
        if sid in by_id
        and not is_import_row(sid)
        and (drive := _drives_up(sid, row.symbol_id, by_id)) >= COVERS
    }
    child, share = dominant
    return Covering(row.symbol_id, row.inclusive, row.self_share, child, share, held)


def _children(rows: Iterable[CostRow]) -> dict[str, list[tuple[str, float]]]:
    """``{caller: [(child, share of the child's time the caller drove)]}``."""
    out: dict[str, list[tuple[str, float]]] = {}
    for row in rows:
        for driver in row.drivers:
            caller = driver.get("symbol")
            if caller and caller != row.symbol_id:
                out.setdefault(str(caller), []).append((row.symbol_id, _num(driver.get("share"))))
    return out


def _dominant(
    row: CostRow, kids: Sequence[tuple[str, float]], by_id: Mapping[str, CostRow]
) -> tuple[str, float]:
    """The child holding most of *row*'s time and that share of it (``("", 0)`` for none)."""
    best, flow = "", 0.0
    for child, drive in kids:
        held = by_id[child].inclusive * drive
        if held > flow or (held == flow and child < best):
            best, flow = child, held
    if not best or row.inclusive <= 0:
        return "", 0.0
    return best, min(flow / row.inclusive, 1.0)


def _holds(
    row: CostRow,
    dominant: tuple[str, float],
    by_id: Mapping[str, CostRow],
) -> bool:
    child, share = dominant
    return (
        not is_import_row(row.symbol_id)
        and MIN_SHARE <= row.inclusive < WHOLE_RUN
        and row.self_share <= MAX_SELF * row.inclusive
        and share >= ONE_PATH
        and _called_by_repo(row)
        and _shared(by_id[child], row.symbol_id)
    )


def _called_by_repo(row: CostRow) -> bool:
    """Whether repo functions drive at least half of *row*'s time. A function
    the runtime, a CLI framework or a console script calls is the run's entry
    (``launch_new_instance``, a click option wrapper): its time is the work the
    workload asked for, never a cause."""
    callers = (d for d in row.drivers if d.get("symbol") not in (None, "", row.symbol_id))
    return sum(_num(d.get("share")) for d in callers) >= ENTRY


def _shared(child: CostRow, caller: str) -> bool:
    """Whether *child* is a helper other repo callers share: *caller* drives
    less than :data:`ONE_PATH` of what repo functions drive of it, so the
    caller's own use of it is the lever, not the helper.

    A driver with no symbol (``processTicksAndRejections``, a runtime frame) is
    not another caller: an async function resumed from the job queue is the
    same caller's work, so it is left out of the share. A wait alone (a run
    loop, a join) is not a mechanism: the profile cannot tell whether the work
    under it is written in the caller (a nested coroutine) or in a function of
    its own that the walk would reach with a symbol."""
    by_repo = [d for d in child.drivers if d.get("symbol")]
    whole = sum(_num(d.get("share")) for d in by_repo)
    drive = next((_num(d.get("share")) for d in by_repo if d.get("symbol") == caller), 0.0)
    return whole <= 0 or drive / whole < ONE_PATH


def _below_another(
    symbol_id: str,
    named: Collection[str],
    dominant: Mapping[str, tuple[str, float]],
) -> bool:
    """Whether another named function reaches *symbol_id* down its dominant path."""
    for start in named:
        if start == symbol_id:
            continue
        seen, at = {start}, start
        while True:
            child, share = dominant.get(at, ("", 0.0))
            if not child or share < ONE_PATH or child in seen:
                break
            if child == symbol_id:
                return True
            seen.add(child)
            at = child
    return False


def _drives_up(symbol_id: str, caller: str, by_id: Mapping[str, CostRow]) -> float:
    """The share of *symbol_id*'s time *caller* drives: its top driver's share,
    when that driver is *caller* or reaches it through functions each driven
    whole by one caller (:data:`_WHOLE`). 0 otherwise.

    Only the first hop may be partial: aggregate shares cannot say which of an
    intermediate's callers drove the part that reached this row, so a product
    of partial hops could claim a caller that drove far less of it."""
    row = by_id.get(symbol_id)
    first = _top_driver(row) if row else None
    if first is None:
        return 0.0
    up, share = first
    seen = {symbol_id}
    for _ in range(_MAX_HOPS):
        if up == caller:
            return share
        if up in seen or up not in by_id:
            return 0.0
        seen.add(up)
        nxt = _top_driver(by_id[up])
        if nxt is None or nxt[1] < _WHOLE:
            return 0.0
        up = nxt[0]
    return 0.0


def driven_share(symbol_id: str, caller: str, by_id: Mapping[str, CostRow]) -> float:
    """The share of *symbol_id*'s time *caller* drives, over every driver path
    up to it: each driver's share times what *caller* drives of that driver,
    summed. 1 for *caller* itself; 0 when no path within :data:`_MAX_HOPS`
    reaches it (a driver with no symbol, or one under the read floor, ends a path).

    Ceiling: drivers are stored per function, not per path, so through a
    function several callers share the estimate assumes each caller's part of
    it flowed alike. Used to order rows under a caller (``get_answer`` on a
    route), never shown as a share and never a verdict (:func:`_drives_up` is
    the strict walk)."""
    # Only a value no cycle or hop limit cut short is kept: one cut on this
    # path could be whole on another.
    memo: dict[str, float] = {}

    def walk(sid: str, depth: int, path: frozenset[str]) -> tuple[float, bool]:
        if sid == caller:
            return 1.0, False
        if depth >= _MAX_HOPS or sid in path:
            return 0.0, True
        if sid in memo or sid not in by_id:
            return memo.get(sid, 0.0), False
        total, cut = 0.0, False
        for d in by_id[sid].drivers:
            if d.get("symbol"):
                share, short = walk(str(d["symbol"]), depth + 1, path | {sid})
                total += _num(d.get("share")) * share
                cut = cut or short
        if not cut:
            memo[sid] = total
        return total, cut

    return min(walk(symbol_id, 0, frozenset())[0], 1.0)


def part_under(symbol_id: str, caller: str, by_id: Mapping[str, CostRow], driven: float) -> float:
    """The share of *caller*'s inclusive time that *symbol_id*'s self time
    under it holds: *driven* (:func:`driven_share` of the row by *caller*)
    times the row's self share, over the caller's inclusive share. 0 when
    either function is not in *by_id*.

    Ceiling: :func:`driven_share`'s per-function estimate, which assumes each
    caller of a shared function sent its part of that function's time alike,
    so it can read high or low; the ratio scales that error by the row's size
    over the caller's, which is why :data:`HOLDS_PART` also floors *driven*."""
    row, top = by_id.get(symbol_id), by_id.get(caller)
    if row is None or top is None or top.inclusive <= 0:
        return 0.0
    return min(driven * row.self_share / top.inclusive, 1.0)


def pass_through_drivers(
    symbol_id: str, by_id: Mapping[str, CostRow], k: int = 3
) -> dict[str, dict[str, Any]]:
    """``{caller: {"drivers": {driver: share}, "via": [...]}}``: for a measured
    caller of *symbol_id* on one path with it, the callers driving that
    caller, each with the least share of *symbol_id*'s time it can have
    driven, at most *k*, heaviest first. ``via`` names, per driver reached
    past other callers on one path, those callers nearest first, so none is
    hidden (absent when no driver was).

    A caller is on one path with the function under it when it drives
    :data:`ONE_PATH` of that function's time and that function holds
    :data:`ONE_PATH` of the caller's (a wrapper, ``next`` over
    ``next_event_range``, a loader that only parses): the next link of the
    same path, as :func:`covering_callers` reads a child that is the
    function's alone. The walk goes on to the caller's own drivers, and past
    each one on one path in turn, up to :data:`_MAX_HOPS`. The caller stays
    named first: it may still decide something.

    Drivers are stored per function, not per path, so a driver of the caller
    may have driven only the caller's other work. Each share is the least the
    stored shares allow: of the caller's time, all but the part spent off
    the path could have come from the driver, so a driver whose share of the
    caller is under that part may have driven none of the function and is
    not named. A driver with no symbol (the runtime, a framework frame) ends a
    path, and one under half a percent, the function itself or one of its own
    listed callers is not named.
    """
    row = by_id.get(symbol_id)
    if row is None or row.inclusive <= 0:
        return {}
    listed = {str(d.get("symbol") or "") for d in row.drivers} | {symbol_id}
    for driver in row.drivers:
        caller = str(driver.get("symbol") or "")
        share = _num(driver.get("share"))
        if caller == symbol_id or not _one_path(row, caller, share, by_id):
            continue
        found: dict[str, float] = {}
        paths: dict[str, tuple[str, ...]] = {}
        _through(caller, share * row.inclusive, by_id, (found, paths), {symbol_id, caller}, ())
        return _named(caller, found, paths, listed, row.inclusive, k)
    return {}


def driven_from_above(
    symbol_id: str, by_id: Mapping[str, CostRow], floor: float
) -> dict[str, float]:
    """``{caller: share}``: the callers of *symbol_id*'s measured callers, each
    with the least share of *symbol_id*'s time it can have driven through
    them, kept when it holds *floor* or more. A function called through two
    thin wrappers (``user_stats`` and ``admin_stats`` over ``_stats``, each
    driving half) has no caller on one path with it
    (:func:`pass_through_drivers`), yet one function above both may drive
    nearly all of it.

    Each share is the least the stored shares allow, as in
    :func:`pass_through_drivers`: of a caller's time, all but the part spent
    on *symbol_id* could have come from the caller's driver, so only what is
    left over counts, each stored share taken at the least its rounding
    allows. The parts through different callers are separate time
    of *symbol_id* and add up. One hop only: a driver of a driver of a
    caller is not read. A caller with no stored row, the function itself and
    its own callers are not named."""
    row = by_id.get(symbol_id)
    if row is None or row.inclusive <= 0:
        return {}
    listed = {str(d.get("symbol") or "") for d in row.drivers} | {symbol_id}
    found: dict[str, float] = {}
    for driver in row.drivers:
        caller = str(driver.get("symbol") or "")
        held = by_id.get(caller)
        if caller != symbol_id and held is not None and held.inclusive > 0:
            amount = max(_num(driver.get("share")) - _ROUNDED, 0.0) * row.inclusive
            _add_least_above(held, amount, listed, found)
    shares = {name: min(amount / row.inclusive, 1.0) for name, amount in found.items()}
    return {name: round(share, 4) for name, share in sorted(shares.items()) if share >= floor}


def drivers_through(
    symbol_id: str, caller: str, share: float, by_id: Mapping[str, CostRow], floor: float
) -> list[str]:
    """The callers of *caller* that drove at least *floor* of *symbol_id*'s
    time through it, *share* being the least of that time *caller* drove
    (:func:`driven_from_above`); each the least the stored shares allow, so a
    caller that drove most of *caller* on other work is never one."""
    row, held = by_id.get(symbol_id), by_id.get(caller)
    if row is None or held is None or row.inclusive <= 0 or held.inclusive <= 0:
        return []
    found: dict[str, float] = {}
    _add_least_above(held, max(share - _ROUNDED, 0.0) * row.inclusive, {symbol_id, caller}, found)
    return sorted(name for name, amount in found.items() if amount / row.inclusive >= floor)


#: Most a stored driver share (rounded to four places) may read above its
#: true value: :func:`driven_from_above` takes each share this much lower.
_ROUNDED = 0.00005


def _add_least_above(
    held: CostRow, amount: float, listed: Collection[str], found: dict[str, float]
) -> None:
    """Add to *found* the least of *amount* (the row's time under *held*) each
    of *held*'s drivers outside *listed* can have driven."""
    off_path = max(held.inclusive - amount, 0.0)
    for above in held.drivers:
        name = str(above.get("symbol") or "")
        least = (_num(above.get("share")) - _ROUNDED) * held.inclusive - off_path
        if name and name not in listed and least > 0:
            found[name] = found.get(name, 0.0) + least


def _named(
    caller: str,
    found: Mapping[str, float],
    paths: Mapping[str, tuple[str, ...]],
    listed: Collection[str],
    total: float,
    k: int,
) -> dict[str, dict[str, Any]]:
    """The heaviest *k* of *found* as :func:`pass_through_drivers` returns them."""
    kept = [(sid, amount / total) for sid, amount in found.items() if sid not in listed]
    top = sorted([kv for kv in kept if kv[1] >= _NAMED], key=lambda kv: (-kv[1], kv[0]))
    top = top[: max(k, 0)]
    if not top:
        return {}
    out: dict[str, Any] = {"drivers": {sid: round(part, 4) for sid, part in top}}
    via = {sid: list(paths[sid]) for sid, _ in top if paths.get(sid)}
    if via:
        out["via"] = via
    return {caller: out}


#: Least share of the function's time a driver past a caller on one path holds
#: to be named: under it the row would print 0%.
_NAMED = 0.005


def _one_path(inner: CostRow, caller: str, drives: float, by_id: Mapping[str, CostRow]) -> bool:
    """Whether *caller*, which drives *drives* of *inner*, is on one path with it."""
    held = by_id.get(caller)
    return (
        held is not None
        and held.inclusive > 0
        and drives >= ONE_PATH
        and inner.inclusive >= ONE_PATH * held.inclusive
    )


def _through(
    caller: str,
    amount: float,
    by_id: Mapping[str, CostRow],
    into: tuple[dict[str, float], dict[str, tuple[str, ...]]],
    seen: set[str],
    path: tuple[str, ...],
) -> None:
    """Add to *found* the least of the row's time each driver of *caller* can
    have driven, *amount* of the row's time going through *caller*, walking
    on past each driver on one path with it. *path* holds the callers walked
    past so far, nearest first, which each driver found records."""
    found, paths = into
    held = by_id[caller]
    off_path = max(held.inclusive - amount, 0.0)
    for driver in held.drivers:
        above = str(driver.get("symbol") or "")
        drives = _num(driver.get("share"))
        if not above or above in seen:
            continue
        if _passes_requests_on(by_id.get(above), caller):
            continue
        least = max(drives * held.inclusive - off_path, 0.0)
        if least <= 0:
            continue
        if len(seen) <= _MAX_HOPS and _one_path(held, above, drives, by_id):
            _through(above, least, by_id, into, seen | {above}, (*path, above))
        else:
            found[above] = found.get(above, 0.0) + least
            paths.setdefault(above, path)


#: Share of a function's time its stored callees must hold for the list to be
#: read as whole: only rounding may be missing.
_LISTED_IN_FULL = 0.995


def _passes_requests_on(row: CostRow | None, callee: str) -> bool:
    """Whether *row* is a middleware that passes each request on: its time is
    the framework's request chain (:func:`.next_step.is_request_chain` on a library
    callee holding :data:`DRIVES` of it) and it never calls *callee* itself. Such a frame is above every request's code, so
    like a framework frame it ends a path and is no driver; one that calls
    *callee* directly still is. A repo callee is stored by its qualified name,
    so a direct call is read by the function's own name: a same-named callee
    keeps the driver. The stored callee list is cut at its heaviest few, so
    it proves *callee* absent only when it is whole (:data:`_LISTED_IN_FULL`)."""
    from .next_step import is_request_chain

    if row is None:
        return False
    if sum(_num(c.get("share")) for c in row.inside) < _LISTED_IN_FULL:
        return False
    own = callee.rsplit("::", 1)[-1]
    if any(
        c.get("kind") == "repo" and str(c.get("name") or "").rsplit(".", 1)[-1] == own
        for c in row.inside
    ):
        return False
    top = max(row.inside, key=lambda c: _num(c.get("share")), default=None)
    return (
        top is not None
        and top.get("kind") != "repo"
        and _num(top.get("share")) >= DRIVES
        and is_request_chain(str(top.get("name") or ""))
    )


def _top_driver(row: CostRow) -> tuple[str, float] | None:
    """A row's heaviest driver as ``(symbol, share)``; ``None`` when it has no symbol."""
    top = max(row.drivers, key=lambda d: _num(d.get("share")), default=None)
    symbol = str(top.get("symbol") or "") if top else ""
    return (symbol, _num(top.get("share"))) if symbol else None


def _fn(symbol: str) -> str:
    """``console.py::run_async`` -> ``run_async``; a method keeps its class."""
    return symbol.rsplit("/", 1)[-1].split("::", 1)[-1].replace("::", ".")


def _pct(share: float) -> str:
    return f"{round(share * 100)}%"


def _num(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


__all__ = [
    "COVERS",
    "DRIVES",
    "ENTRY",
    "HOLDS_PART",
    "MAX_SELF",
    "MIN_BODY_TOKENS",
    "MIN_SHARE",
    "ONE_PATH",
    "WHOLE_RUN",
    "CostRow",
    "Covering",
    "covering_callers",
    "driven_from_above",
    "driven_share",
    "drivers_through",
    "part_under",
    "pass_through_drivers",
]
