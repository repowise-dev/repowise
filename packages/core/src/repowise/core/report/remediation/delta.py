"""Progress against a baseline: the ``delta`` block of a re-run (``--baseline``).

:func:`compute_delta` reads two remediation documents and nothing else. It
gives every baseline unit one of :data:`~.model.DELTA_STATES` with the
evidence for it, lists the units new since the baseline, burns the baseline
packages down in the baseline's own size points (or hours), never
re-estimated, and puts the portfolio KPIs side by side.

Three checks come before any unit counts as progress:

- **Stamp.** The documents' ``generator.stamp`` is the analyzer and parser
  versions the facts were computed under (:func:`~repowise.core.events.snapshot.current_stamp`).
  Two runs under different stamps are not comparable, the rule snapshots and
  events follow. The delta still lists every unit, but no unit is resolved.
- **Scope and inputs.** A unit whose repo is missing from the re-run, or whose
  layer lost its input (a coverage report, an advisory file, see
  :data:`LAYER_INPUTS`), or that the re-run judged under another
  ``finding_precision.yaml`` version, is ``not_assessed``. KPIs compare only the repos
  in both runs, and the block names the repos left out.
- **A fresh look.** A resolved claim needs the unit's file analysed again in
  the re-run, asked of *file_state*. A file the re-run could not parse or did
  not index leaves the unit ``unknown``. A finding that is simply gone also
  needs its file changed since the baseline commit (*file_changed*), or the
  detector moved rather than the code.

Relocation: a unit that disappears while a unit of the same kind on the same
symbol name appears elsewhere (a Split File moved it), or whose plan payoff
names its new target, maps to that unit and stays ``open``. It is neither
resolved nor new.

Packages are frozen at the baseline by :func:`freeze_packages`. The reads
that feed *file_state*, *payoff* and *file_changed* are :func:`index_file_states`,
:func:`index_plan_payoffs` and :func:`changed_since_baseline`. The core
function stays pure.
"""

from __future__ import annotations

import copy
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, Literal

from repowise.core.report.remediation.model import DELTA_STATES

FileState = Literal["analysed", "missing", "parse_error", "not_indexed"]
#: ``(repo alias, path) -> FileState`` for the re-run.
FileStateFn = Callable[[str, str], FileState]
#: ``(repo alias, plan id) -> {"outcome": ..., "new_symbol": ...}`` or ``None``.
PayoffFn = Callable[[str, str], Mapping[str, Any] | None]
#: ``(repo alias, path) -> bool``: changed since the baseline, ``None`` when unknown.
FileChangedFn = Callable[[str, str], bool | None]
#: ``(repo alias, path) -> files that still import it`` in the re-run.
ReferencedFn = Callable[[str, str], list[str]]

#: The input each layer needs, by its key in a document's ``repos[].inputs``.
#: A unit of the layer is ``not_assessed`` when the baseline had the input and
#: the re-run did not.
LAYER_INPUTS: dict[str, str] = {"coverage": "coverage", "advisories": "advisories"}

#: Layers whose detector runs over every analysed file, so a finding gone from
#: a re-analysed file is the evidence. Refactoring plans are ranked and can
#: drop out for reasons other than a fix: they need a payoff or a measure.
_DETECTOR_LAYERS = frozenset(
    {"health", "fix_first", "security", "dead_code", "advisories", "coverage"}
)
#: Mark statuses that take a unit out of the sold scope.
_WITHDRAWN = frozenset({"false_positive", "ack"})
_RESOLVED = frozenset({"resolved_verified", "resolved_removed"})
_RELOCATING_PAYOFFS = frozenset({"superseded", "target_changed"})
_DEFAULT_WEIGHTS = {"S": 1, "M": 2, "L": 3, "XL": 5}

#: Portfolio KPIs: name, reader over a portfolio row, and which way is better.
_KPIS: tuple[tuple[str, Callable[[Mapping[str, Any]], Any], str], ...] = (
    ("health_avg", lambda r: (r.get("health") or {}).get("avg"), "higher"),
    ("health_hotspot", lambda r: (r.get("health") or {}).get("hotspot"), "higher"),
    ("at_risk_share", lambda r: r.get("at_risk_share"), "lower"),
    ("live_secrets", lambda r: (r.get("critical_risks") or {}).get("live_secrets"), "lower"),
    (
        "reached_advisories",
        lambda r: (r.get("critical_risks") or {}).get("reached_advisories"),
        "lower",
    ),
    ("test_reach_measured_pct", lambda r: _reach(r, "measured", "pct"), "higher"),
    ("test_reach_inferred_share", lambda r: _reach(r, "inferred", "share"), "higher"),
    ("bus_factor_1_critical", lambda r: r.get("bus_factor_1_critical"), "lower"),
)


def _reach(row: Mapping[str, Any], basis: str, key: str) -> Any:
    reach = row.get("test_reach") or {}
    return reach.get(key) if reach.get("basis") == basis else None


# ---------------------------------------------------------------------------
# Small readers
# ---------------------------------------------------------------------------


def run_number(document: Mapping[str, Any]) -> int:
    """The run a document is in its engagement: 1 without a baseline."""
    return int((document.get("delta") or {}).get("run") or 1)


def _aliases(document: Mapping[str, Any]) -> list[str]:
    return [r.get("alias") or r.get("name") for r in document.get("repos") or ()]


def _inputs(document: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        r.get("alias") or r.get("name"): r.get("inputs") or {} for r in document.get("repos") or ()
    }


def _location(unit: Mapping[str, Any]) -> Mapping[str, Any]:
    locations = unit.get("locations") or ()
    return (locations[0] if locations else None) or {}


def _symbol_name(symbol: str | None) -> str | None:
    return symbol.rsplit("::", 1)[-1].rsplit(".", 1)[-1] if symbol else None


def stamps_comparable(
    baseline: Mapping[str, Any], current: Mapping[str, Any]
) -> tuple[bool, str | None]:
    """Whether the two runs' figures were computed under the same analyzer stamp.

    The stamp is compared whole, as snapshots and events compare it, and a
    gap marker never matches a real stamp.
    """
    from repowise.core.events.store import GAP_STAMP

    before = (baseline.get("generator") or {}).get("stamp")
    after = (current.get("generator") or {}).get("stamp")
    if not before or not after:
        return False, "a document has no analyzer stamp"
    if before.startswith(GAP_STAMP) or before != after:
        return False, f"analyzer stamp {before} in the baseline, {after} in the re-run"
    return True, None


# ---------------------------------------------------------------------------
# Relocation
# ---------------------------------------------------------------------------


def _payoff_of(unit: Mapping[str, Any], payoff: PayoffFn | None) -> Mapping[str, Any] | None:
    plan = unit.get("plan")
    if payoff is None or not plan or not plan.get("plan_id"):
        return None
    return payoff(unit["repo"], plan["plan_id"])


_ByName = Mapping[tuple[str, str, str], list[tuple[str, str]]]


def _successor(
    unit: Mapping[str, Any],
    by_name: _ByName,
    name: str | None,
    *,
    path: str | None = None,
    other_than: str | None = None,
) -> str | None:
    """The one new unit of *unit*'s repo and kind on *name*, or ``None``.

    *path* pins the file, *other_than* excludes one.
    """
    hits = [
        uid
        for uid, where in by_name.get((unit["repo"], unit["kind"], name or ""), [])
        if (path is None or where == path) and where != other_than
    ]
    return hits[0] if len(hits) == 1 else None


def relocations(
    baseline_units: Iterable[Mapping[str, Any]],
    current_units: Iterable[Mapping[str, Any]],
    *,
    payoff: PayoffFn | None = None,
) -> dict[str, str]:
    """``old unit id -> new unit id`` for units that moved rather than closed.

    A baseline unit gone from the re-run maps to the one new unit of the same
    repo and kind on the same symbol name in another file (a Split File moved
    the symbol). A plan whose payoff is ``superseded`` or ``target_changed``
    maps to the new unit on the payoff's ``new_symbol`` (that file and name),
    or, with no new symbol, to the same name in any file, its own included.
    An ambiguous match (two candidates) maps nothing. A plan payoff
    ``applied`` is a fix, so it never relocates.
    """
    current = list(current_units)
    baseline = list(baseline_units)
    old_ids = {u["id"] for u in baseline}
    by_name = _new_by_name(u for u in current if u["id"] not in old_ids)
    current_ids = {u["id"] for u in current}
    out: dict[str, str] = {}
    taken: set[str] = set()
    for unit in baseline:
        if unit["id"] in current_ids:
            continue
        new_id = _relocated_to(unit, by_name, _payoff_of(unit, payoff) or {})
        if new_id and new_id not in taken:
            out[unit["id"]] = new_id
            taken.add(new_id)
    return out


def _new_by_name(
    fresh: Iterable[Mapping[str, Any]],
) -> dict[tuple[str, str, str], list[tuple[str, str]]]:
    """New units' ``(id, path)`` by ``(repo, kind, symbol name)``."""
    by_name: dict[tuple[str, str, str], list[tuple[str, str]]] = defaultdict(list)
    for unit in fresh:
        loc = _location(unit)
        name = _symbol_name(loc.get("symbol"))
        if name:
            by_name[(unit["repo"], unit["kind"], name)].append((unit["id"], loc.get("path") or ""))
    return by_name


def _relocated_to(unit: Mapping[str, Any], by_name: _ByName, got: Mapping[str, Any]) -> str | None:
    loc = _location(unit)
    name = _symbol_name(loc.get("symbol"))
    if got.get("outcome") not in _RELOCATING_PAYOFFS:
        if got.get("outcome") == "applied":
            return None
        return _successor(unit, by_name, name, other_than=loc.get("path") or "")
    target = got.get("new_symbol")
    if not target:
        return _successor(unit, by_name, name)
    path = target.split("::", 1)[0] if "::" in target else None
    return _successor(unit, by_name, _symbol_name(target), path=path)


# ---------------------------------------------------------------------------
# Unit states
# ---------------------------------------------------------------------------


def _ccn_down(before: Mapping[str, Any], after: Mapping[str, Any]) -> str | None:
    was, now = before.get("ccn"), after.get("ccn")
    if isinstance(was, int) and isinstance(now, int) and now < was:
        return f"CCN {was} -> {now}"
    return None


def _coverage_up(before: Mapping[str, Any], after: Mapping[str, Any]) -> str | None:
    was = (before.get("coverage") or {}).get("pct")
    now = (after.get("coverage") or {}).get("pct")
    if was is not None and now is not None and now > was:
        return f"coverage {was}% -> {now}%"
    return None


def _facts_moved(unit: Mapping[str, Any], peers: list[Mapping[str, Any]]) -> str | None:
    """Evidence that a current unit on the same target measures it better.

    The measure has to be the one the unit is about: coverage for a test
    unit, CCN for the rest. Better coverage says nothing about complexity.
    """
    moved = _coverage_up if unit.get("theme") == "tests" else _ccn_down
    before = unit.get("facts") or {}
    return next((m for p in peers if (m := moved(before, p.get("facts") or {}))), None)


def _carried_open(unit: Mapping[str, Any]) -> bool:
    """A unit the build carried open: its file is gone, the references to it are not."""
    return bool(((unit.get("facts") or {}).get("extra") or {}).get("still_referenced_from"))


class _Judge:
    """Holds the run-wide reads one unit's state is decided from."""

    def __init__(
        self,
        baseline: Mapping[str, Any],
        current: Mapping[str, Any],
        file_state: FileStateFn,
        payoff: PayoffFn | None,
        file_changed: FileChangedFn | None,
        referenced: ReferencedFn | None = None,
    ) -> None:
        self.current_units = {u["id"]: u for u in current.get("units") or ()}
        self.file_state = file_state
        self.payoff = payoff
        self.file_changed = file_changed
        self.referenced = referenced
        self.relocated: Mapping[str, str] = {}
        self.repos = set(_aliases(current))
        before_inputs, after_inputs = _inputs(baseline), _inputs(current)
        self.lost_inputs = {
            repo: _lost(had, after_inputs.get(repo, {})) for repo, had in before_inputs.items()
        }
        self.finding_precision_changed = _finding_precision_version(
            baseline
        ) != _finding_precision_version(current)
        self.by_target: dict[tuple[str, str, str], list[Mapping[str, Any]]] = defaultdict(list)
        for unit in self.current_units.values():
            loc = _location(unit)
            if loc.get("symbol"):
                self.by_target[(unit["repo"], loc.get("path") or "", loc["symbol"])].append(unit)

    def state(self, unit: Mapping[str, Any]) -> dict[str, Any]:
        row = self._scope(unit) or self._present(unit) or self._gone(unit)
        return {"id": unit["id"], **row}

    def in_scope(self, unit: Mapping[str, Any]) -> bool:
        return self._scope(unit) is None

    def _scope(self, unit: Mapping[str, Any]) -> dict[str, Any] | None:
        if unit["repo"] not in self.repos:
            return {
                "state": "not_assessed",
                "evidence": [f"repo {unit['repo']} is not in the re-run"],
            }
        lost = LAYER_INPUTS.get(unit.get("layer", ""))
        if lost and lost in self.lost_inputs.get(unit["repo"], ()):
            return {"state": "not_assessed", "evidence": [f"the re-run had no {lost} input"]}
        if self.finding_precision_changed:
            return {
                "state": "not_assessed",
                "evidence": ["the re-run used another finding_precision.yaml"],
            }
        return None

    def _present(self, unit: Mapping[str, Any]) -> dict[str, Any] | None:
        """Withdrawn by a mark, or open where it is or where it moved to."""
        new_id = self.relocated.get(unit["id"])
        now = self.current_units.get(new_id or unit["id"])
        seen = now or unit
        mark = seen.get("status")
        if mark in _WITHDRAWN:
            reason = seen.get("status_reason") or mark
            row = {"state": "withdrawn", "reason": reason, "evidence": [f"marked {mark}"]}
        elif now is None:
            return None
        elif _carried_open(now):
            # Carried open by the build: its file is gone, the references are not.
            return self._deleted(unit["repo"], _location(unit)["path"])
        else:
            moved = f"moved: detected again as {new_id}" if new_id else "still detected"
            row = {"state": "open", "evidence": [moved]}
        if new_id:
            row["relocated_to"] = new_id
        return row

    def _gone(self, unit: Mapping[str, Any]) -> dict[str, Any]:
        loc = _location(unit)
        if not loc.get("path"):
            return {"state": "unknown", "evidence": ["no longer detected, the unit names no file"]}
        seen = self.file_state(unit["repo"], loc["path"])
        if seen == "missing":
            return self._deleted(unit["repo"], loc["path"])
        if seen != "analysed":
            return {"state": "unknown", "evidence": [f"{loc['path']} was not re-analysed ({seen})"]}
        return self._verified(unit, loc)

    def _deleted(self, repo: str, path: str) -> dict[str, Any]:
        """Removed only when no file left in the re-run still imports the deleted one."""
        users = self.referenced(repo, path) if self.referenced else []
        if users:
            more = f" and {len(users) - 1} more" if len(users) > 1 else ""
            return {
                "state": "open",
                "evidence": [f"{path} was deleted, still referenced from {users[0]}{more}"],
                "still_referenced_from": users,
            }
        return {"state": "resolved_removed", "evidence": [f"{path} was deleted"]}

    def _verified(self, unit: Mapping[str, Any], loc: Mapping[str, Any]) -> dict[str, Any]:
        got = _payoff_of(unit, self.payoff) or {}
        if got.get("outcome") == "applied":
            return {"state": "resolved_verified", "evidence": ["plan payoff: applied"]}
        peers = self.by_target.get((unit["repo"], loc["path"], loc.get("symbol") or ""), [])
        moved = _facts_moved(unit, peers)
        if moved:
            return {"state": "resolved_verified", "evidence": [f"no longer detected, {moved}"]}
        if unit.get("layer") in _DETECTOR_LAYERS:
            return self._detector(unit, loc["path"])
        return {"state": "unknown", "evidence": ["no longer detected, with no payoff or measure"]}

    def _detector(self, unit: Mapping[str, Any], path: str) -> dict[str, Any]:
        """A finding gone counts only when its file changed since the baseline.

        Gone from an unchanged file means the detector moved, not the code.
        """
        changed = self.file_changed(unit["repo"], path) if self.file_changed else None
        if changed:
            return {
                "state": "resolved_verified",
                "evidence": [f"no longer detected, {path} changed since the baseline"],
            }
        why = "is unchanged" if changed is False else "may not have changed"
        return {"state": "unknown", "evidence": [f"no longer detected, but {path} {why}"]}


def _lost(before: Mapping[str, Any], after: Mapping[str, Any]) -> set[str]:
    """Inputs the re-run lacks that the baseline had, or did not say it lacked.

    A key named on either side counts: the re-run saying ``False`` loses the
    input even when the baseline document predates the ``inputs`` record.
    """
    return {k for k in {*before, *after} if before.get(k) is not False and not after.get(k)}


def _not_comparable(row: dict[str, Any], reason: str) -> dict[str, Any]:
    if row["state"] in _RESOLVED:
        row["evidence"] = [*row["evidence"], f"not counted: {reason}"]
        row["state"] = "unknown"
    return row


# ---------------------------------------------------------------------------
# Packages and KPIs
# ---------------------------------------------------------------------------


def _unit_hours(unit: Mapping[str, Any]) -> list[float] | None:
    """A unit's ``[lo, point, hi]`` hours, ``None`` when it has no well-formed estimate."""
    hours = (unit.get("effort") or {}).get("hours")
    if not isinstance(hours, list) or len(hours) != 3:
        return None
    return hours if all(isinstance(h, int | float) for h in hours) else None


def _hours(units: list[Mapping[str, Any]]) -> list[float] | None:
    """Summed hours, ``None`` unless every unit has an estimate (a partial sum misleads)."""
    efforts = [_unit_hours(u) for u in units]
    if not efforts or any(h is None for h in efforts):
        return None
    return [round(sum(h[i] for h in efforts if h), 2) for i in range(3)]


def _frozen_sizes(
    package: Mapping[str, Any], units: Mapping[str, Mapping[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Each frozen unit's baseline size, and the id it has in this document (``now``).

    A document that is itself a re-run carries the record of its own baseline,
    so a unit resolved in an earlier run stays in the package total.
    """
    held = package.get("baseline_sizes")
    if held is not None:
        return {i: dict(rec) for i, rec in held.items()}
    return {
        i: {
            "bucket": (units[i].get("size") or {}).get("bucket"),
            "hours": _unit_hours(units[i]),
            "now": i,
        }
        for i in package.get("units") or ()
        if i in units
    }


def _package_rows(
    baseline: Mapping[str, Any], states: Mapping[str, str], present: set[str]
) -> list[dict[str, Any]]:
    """Burn-down per baseline package, from the sizes its units were frozen at.

    A unit resolved in an earlier run stays resolved unless this run detects
    it again (*present* holds this run's unit ids).
    """
    weights = ((baseline.get("sizing") or {}).get("values") or {}).get(
        "bucket_weights"
    ) or _DEFAULT_WEIGHTS
    units = {u["id"]: u for u in baseline.get("units") or ()}
    before = {
        row["id"]: set(row.get("resolved_units") or ())
        for row in (baseline.get("delta") or {}).get("packages") or ()
    }
    rows = []
    for pkg in baseline.get("packages") or ():
        sizes = _frozen_sizes(pkg, units)
        earlier = before.get(pkg["id"], set())
        done = [
            i
            for i, rec in sizes.items()
            if states.get(rec["now"]) in _RESOLVED
            or (rec["now"] not in states and i in earlier and rec["now"] not in present)
        ]
        rows.append(_package_row(pkg["id"], sizes, done, weights))
    return rows


def _package_row(
    package: str,
    sizes: Mapping[str, Mapping[str, Any]],
    resolved: list[str],
    weights: Mapping[str, int],
) -> dict[str, Any]:
    frozen = {
        i: {"size": {"bucket": rec["bucket"]}, "effort": {"hours": rec["hours"]}}
        for i, rec in sizes.items()
    }
    members, done = list(frozen.values()), [frozen[i] for i in resolved]
    hours_total = _hours(members)
    return {
        "id": package,
        "units_total": len(members),
        "units_resolved": len(done),
        "resolved_units": resolved,
        "size_points_total": _points(members, weights),
        "size_points_resolved": _points(done, weights),
        "hours_total": hours_total,
        "hours_resolved": (_hours(done) or [0.0, 0.0, 0.0]) if hours_total else None,
    }


def _points(units: list[Mapping[str, Any]], weights: Mapping[str, int]) -> int:
    return sum(weights.get((u.get("size") or {}).get("bucket"), 0) for u in units)


def _dead_lines(document: Mapping[str, Any], repo: str) -> int:
    """The repo's open dead-code lines, each counted once (an export inside an
    unreachable file is one line count, not two)."""
    from repowise.core.analysis.dead_code.serving import unique_lines

    return unique_lines(
        {
            "kind": u["kind"],
            "file_path": _location(u).get("path") or "",
            "start_line": _location(u).get("line_start"),
            "end_line": _location(u).get("line_end"),
            "lines": int(((u.get("facts") or {}).get("extra") or {}).get("lines_removed") or 0),
        }
        for u in document.get("units") or ()
        if u["repo"] == repo and u.get("theme") == "dead-code" and u.get("status") not in _WITHDRAWN
    )


def _kpis(
    baseline: Mapping[str, Any],
    current: Mapping[str, Any],
    repos: list[str],
    *,
    comparable: bool,
    states: Mapping[str, str],
) -> list[dict[str, Any]]:
    """Before and after per repo. ``comparable`` is false across analyzer stamps."""
    before = {r.get("repo"): r for r in baseline.get("portfolio") or ()}
    after = {r.get("repo"): r for r in current.get("portfolio") or ()}
    rows = []
    for repo in repos:
        for name, read, better in _KPIS:
            was = read(before.get(repo) or {})
            now = read(after.get(repo) or {})
            if was is not None or now is not None:
                known = was is not None and now is not None
                rows.append(_kpi(repo, name, was, now, better, comparable and known))
        rows.append(_dead_kpi(baseline, current, repo, comparable, states))
    return rows


def _kpi(repo: str, name: str, was: Any, now: Any, better: str, comparable: bool) -> dict:
    return {
        "repo": repo,
        "kpi": name,
        "before": was,
        "after": now,
        "better": better,
        "comparable": comparable,
    }


def _dead_kpi(
    baseline: Mapping[str, Any],
    current: Mapping[str, Any],
    repo: str,
    comparable: bool,
    states: Mapping[str, str],
) -> dict:
    """Sold dead-code units are high tier only, so their lines are the high-tier lines.

    A baseline dead-code unit the re-run could not assess, or one withdrawn by
    an answer, drops lines nobody removed, so the row is not comparable.
    """
    unassessed = any(
        states.get(u["id"]) in ("unknown", "not_assessed", "withdrawn")
        for u in baseline.get("units") or ()
        if u["repo"] == repo and u.get("theme") == "dead-code"
    )
    was, now = _dead_lines(baseline, repo), _dead_lines(current, repo)
    return _kpi(repo, "dead_lines_high_tier", was, now, "lower", comparable and not unassessed)


# ---------------------------------------------------------------------------
# The delta block
# ---------------------------------------------------------------------------


def compute_delta(
    baseline: Mapping[str, Any],
    current: Mapping[str, Any],
    *,
    file_state: FileStateFn,
    payoff: PayoffFn | None = None,
    file_changed: FileChangedFn | None = None,
    referenced: ReferencedFn | None = None,
) -> dict[str, Any]:
    """The re-run document's ``delta`` block against *baseline*.

    *file_state* answers for the re-run whether a file was analysed, is gone,
    failed to parse or is not indexed. *payoff* gives a plan's stored payoff
    by plan id, when the index has one. *file_changed* says whether a file
    changed since the baseline. Without it a finding that is simply gone
    stays ``unknown``. *referenced* names the files that still import a path:
    a deleted file one of them still imports is ``open``, not removed.
    """
    comparable, why = stamps_comparable(baseline, current)
    current_units = current.get("units") or []
    baseline_units = baseline.get("units") or []
    judge = _Judge(baseline, current, file_state, payoff, file_changed, referenced)
    # A unit out of scope is not_assessed, so it never claims a successor.
    in_scope = [u for u in baseline_units if judge.in_scope(u)]
    moved = relocations(in_scope, current_units, payoff=payoff)
    judge.relocated = moved
    rows = [judge.state(u) for u in baseline_units]
    if not comparable:
        rows = [_not_comparable(r, why or "") for r in rows]
    states = {r["id"]: r["state"] for r in rows}
    skip = {u["id"] for u in baseline_units} | set(moved.values())
    new_units = [
        u["id"] for u in current_units if u["id"] not in skip and u.get("status", "open") == "open"
    ]
    repos = _repos_block(baseline, current)
    counts = Counter({s: 0 for s in DELTA_STATES}) + Counter(states.values())
    return {
        "baseline": {
            "generated_at": baseline.get("generated_at"),
            "generator": dict(baseline.get("generator") or {}),
            "run": run_number(baseline),
        },
        "run": run_number(baseline) + 1,
        "comparable": comparable,
        "comparable_reason": why,
        "repos": repos,
        "inputs": {
            "finding_precision": {
                "baseline": _finding_precision_version(baseline),
                "current": _finding_precision_version(current),
            },
            "lost": {repo: sorted(lost) for repo, lost in judge.lost_inputs.items() if lost},
        },
        "counts": {
            **{s: counts[s] for s in DELTA_STATES},
            "new": len(new_units),
            "relocated": len(moved),
        },
        "units": rows,
        "new_units": new_units,
        "relocated": moved,
        "packages": _package_rows(baseline, states, {u["id"] for u in current_units}),
        "kpis": _kpis(baseline, current, repos["compared"], comparable=comparable, states=states),
    }


def _finding_precision_version(document: Mapping[str, Any]) -> Any:
    return (document.get("finding_precision") or {}).get("version")


def _repos_block(baseline: Mapping[str, Any], current: Mapping[str, Any]) -> dict[str, list[str]]:
    before, after = _aliases(baseline), _aliases(current)
    return {
        "compared": [r for r in before if r in after],
        "left_out": [r for r in before if r not in after],
        "added": [r for r in after if r not in before],
    }


# ---------------------------------------------------------------------------
# Frozen packages
# ---------------------------------------------------------------------------


def freeze_packages(
    baseline: Mapping[str, Any],
    units: Iterable[Mapping[str, Any]],
    *,
    relocated: Mapping[str, str] | None = None,
) -> tuple[list[dict[str, Any]], list[Mapping[str, Any]]]:
    """Baseline packages kept over the re-run's units, and the units left over.

    Every baseline package keeps its id, and its frozen unit list in
    ``baseline_units`` (carried over from a baseline that was itself a
    re-run), with the size each unit was frozen at in ``baseline_sizes``.
    Its ``units`` are the re-run units it already held
    (a relocated unit stays in its old package under its new id), so grouping
    thresholds never move a baseline unit. The units left over are new: the
    caller groups them into new packages with ``package_id(..., rerun=k)``,
    ``k`` being :func:`run_number` of the baseline plus one. Derived fields
    (files, effort, scope) are the baseline's until the caller refreshes them.
    """
    moved = dict(relocated or {})
    current = list(units)
    present = {u["id"] for u in current}
    before = {u["id"]: u for u in baseline.get("units") or ()}
    packages = list(baseline.get("packages") or ())
    sizes_of = {p["id"]: _frozen_sizes(p, before) for p in packages}
    owner = _owners(packages, sizes_of, moved, present)
    kept: list[dict[str, Any]] = []
    for pkg in packages:
        frozen = list(pkg.get("baseline_units") or pkg.get("units") or ())
        sizes = sizes_of[pkg["id"]]
        known = [*(pkg.get("units") or ()), *frozen, *(rec["now"] for rec in sizes.values())]
        now = [
            i for i in dict.fromkeys(moved.get(i, i) for i in known) if owner.get(i) == pkg["id"]
        ]
        for rec in sizes.values():
            if owner.get(moved.get(rec["now"], "")) == pkg["id"]:
                rec["now"] = moved[rec["now"]]
        kept.append(
            {
                **copy.deepcopy(dict(pkg)),
                "units": now,
                "baseline_units": frozen,
                "baseline_sizes": sizes,
            }
        )
    return kept, [u for u in current if u["id"] not in owner]


def _owners(
    packages: list[Mapping[str, Any]],
    sizes_of: Mapping[str, Mapping[str, Mapping[str, Any]]],
    moved: Mapping[str, str],
    present: set[str],
) -> dict[str, str]:
    """``unit id -> package id`` for the re-run's units a baseline package holds.

    One package per unit. The package that first held it wins, then the one that
    held it last or under an id it moved to earlier, then the one it moved from now.
    """
    first = {p["id"]: list(p.get("baseline_units") or p.get("units") or ()) for p in packages}
    last = {
        p["id"]: [*(p.get("units") or ()), *(r["now"] for r in sizes_of[p["id"]].values())]
        for p in packages
    }
    now = {pid: [moved[i] for i in (*first[pid], *last[pid]) if i in moved] for pid in first}
    owner: dict[str, str] = {}
    for claims in (first, last, now):
        for pid, ids in claims.items():
            for i in ids:
                if i in present:
                    owner.setdefault(i, pid)
    return owner


# ---------------------------------------------------------------------------
# Index-backed readers
# ---------------------------------------------------------------------------


async def index_file_states(contexts: Mapping[str, Any]) -> FileStateFn:
    """*file_state* over the re-run's index, one :class:`ReportContext` per repo alias.

    A file gone from the working tree that git does not track either is
    ``missing``, whatever node a stale index still holds (a sparse checkout
    leaves tracked files off disk, and they are not deleted). Otherwise a
    file with a graph node was analysed, or failed to parse when the node has
    a parse error, and a file with none is ``not_indexed`` (excluded, or a
    language the index does not parse). A repo with no context is
    ``not_indexed``.
    """
    from sqlalchemy import select

    from repowise.core.git_refs import tracked_paths
    from repowise.core.persistence.models import GraphNode

    nodes: dict[str, dict[str, bool]] = {}
    roots: dict[str, Path] = {}
    tracked: dict[str, frozenset[str]] = {}
    for alias, ctx in contexts.items():
        result = await ctx.session.execute(
            select(GraphNode.node_id, GraphNode.has_error).where(
                GraphNode.repository_id == ctx.repository_id, GraphNode.node_type == "file"
            )
        )
        nodes[alias] = {path: bool(error) for path, error in result.all()}
        roots[alias] = Path(ctx.repo_root)
        tracked[alias] = tracked_paths(str(ctx.repo_root))

    def file_state(repo: str, path: str) -> FileState:
        if repo not in nodes:
            return "not_indexed"
        if not (roots[repo] / path).exists() and path not in tracked[repo]:
            return "missing"
        if path in nodes[repo]:
            return "parse_error" if nodes[repo][path] else "analysed"
        return "not_indexed"

    return file_state


async def index_plan_payoffs(contexts: Mapping[str, Any]) -> PayoffFn:
    """*payoff* over the re-run's index: each repo's stored plan payoffs by plan id."""
    from sqlalchemy import select

    from repowise.core.persistence.models import RefactoringPayoff

    payoffs: dict[str, dict[str, dict[str, Any]]] = {}
    for alias, ctx in contexts.items():
        result = await ctx.session.execute(
            select(
                RefactoringPayoff.suggestion_id,
                RefactoringPayoff.outcome,
                RefactoringPayoff.new_symbol,
            ).where(RefactoringPayoff.repository_id == ctx.repository_id)
        )
        payoffs[alias] = {
            sid: {"outcome": outcome, "new_symbol": new_symbol}
            for sid, outcome, new_symbol in result.all()
        }

    def payoff(repo: str, plan_id: str) -> Mapping[str, Any] | None:
        return payoffs.get(repo, {}).get(plan_id)

    return payoff


def _module_name(path: str) -> str:
    """A file path as a dotted module name, extension dropped: ``a/b/C.java`` -> ``a.b.C``."""
    stem = path.rsplit(".", 1)[0] if "." in path.rsplit("/", 1)[-1] else path
    return stem.replace("/", ".")


async def index_references(contexts: Mapping[str, Any]) -> ReferencedFn:
    """*referenced* over the re-run's index: the files whose imports still name a path.

    A deleted file's importers keep their import, which the re-run can no
    longer resolve, so it is stored as an ``external:`` target named for the
    module (``external:dev.jbang.catalog.Alias``). A path is still referenced
    when such a name, of two segments or more, is the tail of its dotted module
    name. Ceiling: a relative import that resolves to no module name (a
    JavaScript ``./foo``) is not matched, and a symbol imported from a deleted
    module is matched only by its module.
    """
    from sqlalchemy import select

    from repowise.core.persistence.models import GraphEdge

    imports: dict[str, dict[str, set[str]]] = {}
    for alias, ctx in contexts.items():
        result = await ctx.session.execute(
            select(GraphEdge.source_node_id, GraphEdge.target_node_id).where(
                GraphEdge.repository_id == ctx.repository_id,
                GraphEdge.edge_type == "imports",
                GraphEdge.target_node_id.startswith("external:"),
            )
        )
        named = imports.setdefault(alias, {})
        for source, target in result.all():
            name = target.removeprefix("external:")
            if name.count(".") >= 1:
                named.setdefault(name, set()).add(source)

    def referenced(repo: str, path: str) -> list[str]:
        module = "." + _module_name(path)
        users = {
            src
            for name, sources in imports.get(repo, {}).items()
            if module.endswith("." + name)
            for src in sources
        }
        return sorted(users - {path})

    return referenced


def changed_since_baseline(
    contexts: Mapping[str, Any], baseline: Mapping[str, Any]
) -> FileChangedFn:
    """*file_changed* from git: the paths each repo changed since the baseline's commit.

    A repo whose baseline commit is unknown or not in its history (a shallow
    clone, a rewritten branch) answers ``None`` for every path.
    """
    from repowise.core.git_refs import changed_files, commit_exists

    heads = {
        r.get("alias") or r.get("name"): r.get("head_commit") for r in baseline.get("repos") or ()
    }
    changed: dict[str, frozenset[str] | None] = {}
    for alias, ctx in contexts.items():
        root, base = str(ctx.repo_root), heads.get(alias)
        if base and commit_exists(root, base):
            changed[alias] = frozenset(changed_files(root, base, ctx.head_commit or "HEAD"))
        else:
            changed[alias] = None

    def file_changed(repo: str, path: str) -> bool | None:
        paths = changed.get(repo)
        return None if paths is None else path in paths

    return file_changed


__all__ = [
    "LAYER_INPUTS",
    "FileChangedFn",
    "FileStateFn",
    "PayoffFn",
    "ReferencedFn",
    "changed_since_baseline",
    "compute_delta",
    "freeze_packages",
    "index_file_states",
    "index_plan_payoffs",
    "index_references",
    "relocations",
    "run_number",
    "stamps_comparable",
]
