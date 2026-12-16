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
  ``sellable.yaml`` version, is ``not_assessed``. KPIs compare only the repos
  in both runs, and the block names the repos left out.
- **A fresh look.** A resolved claim needs the unit's file analysed again in
  the re-run, asked of *file_state*. A file the re-run could not parse or did
  not index leaves the unit ``unknown``.

Relocation: a unit that disappears while a unit of the same kind on the same
symbol name appears elsewhere (a Split File moved it), or whose plan payoff
names its new target, maps to that unit and stays ``open``. It is neither
resolved nor new.

Packages are frozen at the baseline by :func:`freeze_packages`. The index
reads that feed *file_state* and *payoff* are :func:`index_file_states` and
:func:`index_plan_payoffs`. The core function stays pure.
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
    return locations[0] if locations else {}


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


def _successor(
    unit: Mapping[str, Any], by_name: Mapping[tuple[str, str, str], list[str]], name: str | None
) -> str | None:
    hits = by_name.get((unit["repo"], unit["kind"], name or ""), [])
    return hits[0] if len(hits) == 1 else None


def relocations(
    baseline_units: Iterable[Mapping[str, Any]],
    current_units: Iterable[Mapping[str, Any]],
    *,
    payoff: PayoffFn | None = None,
) -> dict[str, str]:
    """``old unit id -> new unit id`` for units that moved rather than closed.

    A baseline unit gone from the re-run maps to the one new unit of the same
    repo and kind on the same symbol name (a Split File moved the symbol). A
    plan whose payoff is ``superseded`` or ``target_changed`` maps to the new
    unit on its payoff's ``new_symbol`` when it names one. An ambiguous match
    (two candidates) maps nothing. A plan payoff ``applied`` is a fix, so it
    never relocates.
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


def _new_by_name(fresh: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str, str], list[str]]:
    """New units by ``(repo, kind, symbol name)``."""
    by_name: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    for unit in fresh:
        name = _symbol_name(_location(unit).get("symbol"))
        if name:
            by_name[(unit["repo"], unit["kind"], name)].append(unit["id"])
    return by_name


def _relocated_to(
    unit: Mapping[str, Any],
    by_name: Mapping[tuple[str, str, str], list[str]],
    got: Mapping[str, Any],
) -> str | None:
    if got.get("outcome") == "applied":
        return None
    if got.get("outcome") in _RELOCATING_PAYOFFS and got.get("new_symbol"):
        new_id = _successor(unit, by_name, _symbol_name(got["new_symbol"]))
        if new_id:
            return new_id
    return _successor(unit, by_name, _symbol_name(_location(unit).get("symbol")))


# ---------------------------------------------------------------------------
# Unit states
# ---------------------------------------------------------------------------


def _moved(before: Mapping[str, Any], after: Mapping[str, Any]) -> str | None:
    """CCN down or measured coverage up, between two units' facts."""
    was_ccn, now_ccn = before.get("ccn"), after.get("ccn")
    if isinstance(was_ccn, int) and isinstance(now_ccn, int) and now_ccn < was_ccn:
        return f"CCN {was_ccn} -> {now_ccn}"
    was = (before.get("coverage") or {}).get("pct")
    now = (after.get("coverage") or {}).get("pct")
    if was is not None and now is not None and now > was:
        return f"coverage {was}% -> {now}%"
    return None


def _facts_moved(unit: Mapping[str, Any], peers: list[Mapping[str, Any]]) -> str | None:
    """Evidence that a current unit on the same target measures it better."""
    before = unit.get("facts") or {}
    return next((m for p in peers if (m := _moved(before, p.get("facts") or {}))), None)


class _Judge:
    """Holds the run-wide reads one unit's state is decided from."""

    def __init__(
        self,
        baseline: Mapping[str, Any],
        current: Mapping[str, Any],
        file_state: FileStateFn,
        payoff: PayoffFn | None,
        relocated: Mapping[str, str],
    ) -> None:
        self.current_units = {u["id"]: u for u in current.get("units") or ()}
        self.file_state = file_state
        self.payoff = payoff
        self.relocated = relocated
        self.repos = set(_aliases(current))
        before_inputs, after_inputs = _inputs(baseline), _inputs(current)
        self.lost_inputs = {
            repo: {k for k, v in had.items() if v and not after_inputs.get(repo, {}).get(k)}
            for repo, had in before_inputs.items()
        }
        self.sellable_changed = _sellable_version(baseline) != _sellable_version(current)
        self.by_target: dict[tuple[str, str, str], list[Mapping[str, Any]]] = defaultdict(list)
        for unit in self.current_units.values():
            loc = _location(unit)
            if loc.get("symbol"):
                self.by_target[(unit["repo"], loc.get("path") or "", loc["symbol"])].append(unit)

    def state(self, unit: Mapping[str, Any]) -> dict[str, Any]:
        row = self._scope(unit) or self._present(unit) or self._gone(unit)
        return {"id": unit["id"], **row}

    def _scope(self, unit: Mapping[str, Any]) -> dict[str, Any] | None:
        if unit["repo"] not in self.repos:
            return {
                "state": "not_assessed",
                "evidence": [f"repo {unit['repo']} is not in the re-run"],
            }
        lost = LAYER_INPUTS.get(unit.get("layer", ""))
        if lost and lost in self.lost_inputs.get(unit["repo"], ()):
            return {"state": "not_assessed", "evidence": [f"the re-run had no {lost} input"]}
        return None

    def _present(self, unit: Mapping[str, Any]) -> dict[str, Any] | None:
        now = self.current_units.get(unit["id"])
        mark = (now or unit).get("status")
        if mark in _WITHDRAWN:
            reason = (now or unit).get("status_reason") or mark
            return {"state": "withdrawn", "reason": reason, "evidence": [f"marked {mark}"]}
        if now is not None:
            return {"state": "open", "evidence": ["still detected"]}
        if unit["id"] in self.relocated:
            new_id = self.relocated[unit["id"]]
            return {
                "state": "open",
                "relocated_to": new_id,
                "evidence": [f"moved: detected again as {new_id}"],
            }
        return None

    def _gone(self, unit: Mapping[str, Any]) -> dict[str, Any]:
        if self.sellable_changed:
            return {"state": "not_assessed", "evidence": ["the re-run used another sellable.yaml"]}
        loc = _location(unit)
        if not loc.get("path"):
            return {"state": "unknown", "evidence": ["no longer detected, the unit names no file"]}
        seen = self.file_state(unit["repo"], loc["path"])
        if seen == "missing":
            return {"state": "resolved_removed", "evidence": [f"{loc['path']} was deleted"]}
        if seen != "analysed":
            return {"state": "unknown", "evidence": [f"{loc['path']} was not re-analysed ({seen})"]}
        return self._verified(unit, loc)

    def _verified(self, unit: Mapping[str, Any], loc: Mapping[str, Any]) -> dict[str, Any]:
        got = _payoff_of(unit, self.payoff) or {}
        if got.get("outcome") == "applied":
            return {"state": "resolved_verified", "evidence": ["plan payoff: applied"]}
        peers = self.by_target.get((unit["repo"], loc["path"], loc.get("symbol") or ""), [])
        moved = _facts_moved(unit, peers)
        if moved:
            return {"state": "resolved_verified", "evidence": [f"no longer detected, {moved}"]}
        if unit.get("layer") in _DETECTOR_LAYERS:
            return {
                "state": "resolved_verified",
                "evidence": [
                    f"no longer detected in {loc['path']}, re-analysed under the same stamp"
                ],
            }
        return {"state": "unknown", "evidence": ["no longer detected, with no payoff or measure"]}


def _not_comparable(row: dict[str, Any], reason: str) -> dict[str, Any]:
    if row["state"] in _RESOLVED:
        row["evidence"] = [*row["evidence"], f"not counted: {reason}"]
        row["state"] = "unknown"
    return row


# ---------------------------------------------------------------------------
# Packages and KPIs
# ---------------------------------------------------------------------------


def _hours(units: list[Mapping[str, Any]]) -> list[float] | None:
    efforts = [(u.get("effort") or {}).get("hours") for u in units]
    if not efforts or any(not h for h in efforts):
        return None
    return [round(sum(h[i] for h in efforts), 2) for i in range(3)]


def _package_rows(baseline: Mapping[str, Any], states: Mapping[str, str]) -> list[dict[str, Any]]:
    """Burn-down per baseline package, from the baseline's own per-unit sizes."""
    weights = ((baseline.get("sizing") or {}).get("values") or {}).get(
        "bucket_weights"
    ) or _DEFAULT_WEIGHTS
    units = {u["id"]: u for u in baseline.get("units") or ()}
    return [
        _package_row(
            pkg["id"], [units[i] for i in pkg.get("units") or () if i in units], states, weights
        )
        for pkg in baseline.get("packages") or ()
    ]


def _package_row(
    package: str,
    members: list[Mapping[str, Any]],
    states: Mapping[str, str],
    weights: Mapping[str, int],
) -> dict[str, Any]:
    done = [u for u in members if states.get(u["id"]) in _RESOLVED]
    hours_total = _hours(members)
    return {
        "id": package,
        "units_total": len(members),
        "units_resolved": len(done),
        "size_points_total": _points(members, weights),
        "size_points_resolved": _points(done, weights),
        "hours_total": hours_total,
        "hours_resolved": (_hours(done) or [0.0, 0.0, 0.0]) if hours_total else None,
    }


def _points(units: list[Mapping[str, Any]], weights: Mapping[str, int]) -> int:
    return sum(weights.get((u.get("size") or {}).get("bucket"), 0) for u in units)


def _dead_lines(document: Mapping[str, Any], repo: str) -> int:
    return sum(
        int(((u.get("facts") or {}).get("extra") or {}).get("lines_removed") or 0)
        for u in document.get("units") or ()
        if u["repo"] == repo and u.get("theme") == "dead-code" and u.get("status") not in _WITHDRAWN
    )


def _kpis(
    baseline: Mapping[str, Any], current: Mapping[str, Any], repos: list[str]
) -> list[dict[str, Any]]:
    before = {r.get("repo"): r for r in baseline.get("portfolio") or ()}
    after = {r.get("repo"): r for r in current.get("portfolio") or ()}
    rows = []
    for repo in repos:
        for name, read, better in _KPIS:
            was = read(before.get(repo) or {})
            now = read(after.get(repo) or {})
            if was is not None or now is not None:
                rows.append(
                    {"repo": repo, "kpi": name, "before": was, "after": now, "better": better}
                )
        rows.append(
            {
                "repo": repo,
                "kpi": "dead_lines_high_tier",
                "before": _dead_lines(baseline, repo),
                "after": _dead_lines(current, repo),
                "better": "lower",
            }
        )
    return rows


# ---------------------------------------------------------------------------
# The delta block
# ---------------------------------------------------------------------------


def compute_delta(
    baseline: Mapping[str, Any],
    current: Mapping[str, Any],
    *,
    file_state: FileStateFn,
    payoff: PayoffFn | None = None,
) -> dict[str, Any]:
    """The re-run document's ``delta`` block against *baseline*.

    *file_state* answers for the re-run whether a file was analysed, is gone,
    failed to parse or is not indexed. *payoff* gives a plan's stored payoff
    by plan id, when the index has one.
    """
    comparable, why = stamps_comparable(baseline, current)
    current_units = current.get("units") or []
    baseline_units = baseline.get("units") or []
    moved = relocations(baseline_units, current_units, payoff=payoff)
    judge = _Judge(baseline, current, file_state, payoff, moved)
    rows = [judge.state(u) for u in baseline_units]
    if not comparable:
        rows = [_not_comparable(r, why or "") for r in rows]
    states = {r["id"]: r["state"] for r in rows}
    skip = {u["id"] for u in baseline_units} | set(moved.values())
    new_units = [u["id"] for u in current_units if u["id"] not in skip]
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
            "sellable": {
                "baseline": _sellable_version(baseline),
                "current": _sellable_version(current),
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
        "packages": _package_rows(baseline, states),
        "kpis": _kpis(baseline, current, repos["compared"]),
    }


def _sellable_version(document: Mapping[str, Any]) -> Any:
    return (document.get("sellable") or {}).get("version")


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
    ``baseline_units``. Its ``units`` are the re-run units it already held
    (a relocated unit stays in its old package under its new id), so grouping
    thresholds never move a baseline unit. The units left over are new: the
    caller groups them into new packages with ``package_id(..., rerun=k)``,
    ``k`` being :func:`run_number` of the baseline plus one. Derived fields
    (files, effort, scope) are the baseline's until the caller refreshes them.
    """
    moved = dict(relocated or {})
    current = list(units)
    present = {u["id"] for u in current}
    kept: list[dict[str, Any]] = []
    held: set[str] = set()
    for pkg in baseline.get("packages") or ():
        frozen = list(pkg.get("units") or ())
        now = [moved.get(i, i) for i in frozen]
        now = [i for i in now if i in present]
        held.update(now)
        kept.append({**copy.deepcopy(dict(pkg)), "units": now, "baseline_units": frozen})
    return kept, [u for u in current if u["id"] not in held]


# ---------------------------------------------------------------------------
# Index-backed readers
# ---------------------------------------------------------------------------


async def index_file_states(contexts: Mapping[str, Any]) -> FileStateFn:
    """*file_state* over the re-run's index, one :class:`ReportContext` per repo alias.

    A file with a graph node was analysed, or failed to parse when the node
    has a parse error. A file with no node is ``missing`` when it is gone from
    the working tree, else ``not_indexed`` (excluded, or a language the index
    does not parse). A repo with no context is ``not_indexed``.
    """
    from sqlalchemy import select

    from repowise.core.persistence.models import GraphNode

    nodes: dict[str, dict[str, bool]] = {}
    roots: dict[str, Path] = {}
    for alias, ctx in contexts.items():
        result = await ctx.session.execute(
            select(GraphNode.node_id, GraphNode.has_error).where(
                GraphNode.repository_id == ctx.repository_id, GraphNode.node_type == "file"
            )
        )
        nodes[alias] = {path: bool(error) for path, error in result.all()}
        roots[alias] = Path(ctx.repo_root)

    def file_state(repo: str, path: str) -> FileState:
        if repo not in nodes:
            return "not_indexed"
        if path in nodes[repo]:
            return "parse_error" if nodes[repo][path] else "analysed"
        return "not_indexed" if (roots[repo] / path).exists() else "missing"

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


__all__ = [
    "LAYER_INPUTS",
    "FileStateFn",
    "PayoffFn",
    "compute_delta",
    "freeze_packages",
    "index_file_states",
    "index_plan_payoffs",
    "relocations",
    "run_number",
    "stamps_comparable",
]
