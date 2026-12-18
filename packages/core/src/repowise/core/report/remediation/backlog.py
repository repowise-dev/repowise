"""The remediation backlog: units grouped into work packages, ordered into a roadmap.

:func:`plan_backlog` is pure. It reads no index: what it needs from elsewhere
(declared owner teams and criticality, dispositions, files in cycles,
co-change pairs, a start date and the profile's phase overrides) arrives in
a :class:`BacklogContext`. It follows section 3.5 of the remediation spec:

1. ``dep.tests_first`` adds a characterization-test unit per untested
   target function (:func:`.backlog_links.link_tests_first`).
2. Open units group by ``(repo, component, theme)``. A group over
   ``grouping["max_package"]`` splits by directory, co-change partners kept
   together. Groups under ``grouping["min_package"]`` fold into the repo's
   "small fixes" package of their theme.
3. Dependency edges, each with its rule, then quick wins, then phases 0 to 3
   (never earlier than a dependency, profile overrides applied and recorded).

``grouping`` and ``weight`` share a unit: hours when a sizer wrote effort,
else bucket points (:func:`unit_weight` does both).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from repowise.core.analysis.health.effort import EFFORT_WEIGHT
from repowise.core.report.remediation.backlog_group import Group, group_units
from repowise.core.report.remediation.backlog_links import (
    dependency_edges,
    extra,
    is_live_secret,
    is_open,
    link_tests_first,
)
from repowise.core.report.remediation.backlog_package import build_package, quick_wins
from repowise.core.report.remediation.model import (
    PHASES,
    Dependency,
    Package,
    Phase,
    PhaseOverride,
    Unit,
)

#: Grouping limits in hours (a sizer wrote effort): about one engineer-month, and a day.
DEFAULT_GROUPING_HOURS: dict[str, float] = {"max_package": 160, "min_package": 8}
#: Grouping limits in bucket points (S1 M2 L3 XL5), the OSS default. 40 points is
#: about eight XL or forty S units; under 2 is a single S unit.
DEFAULT_GROUPING_POINTS: dict[str, float] = {"max_package": 40, "min_package": 2}
#: Weeks after the start date each phase starts (phase 0 is weeks 1 and 2).
DEFAULT_PHASE_START_WEEKS: dict[int, int] = {0: 0, 1: 2, 2: 6, 3: 12}
#: ``reassess_after`` is this many weeks after the package's phase starts.
DEFAULT_REASSESS_WEEKS = 8

#: Plan kinds that are phase 3 structural work (cycles and splits).
_LATE_STRUCTURE = ("break_cycle", "split_file")
#: Phase order inside a phase: Invest first, then Maintain, unknown, Contain, Leave.
_DISPOSITION_RANK = {"invest": 0, "maintain": 1, None: 2, "contain": 3, "leave": 4}

Key = tuple[str, str | None]
"""``(repo, component)``. ``(repo, None)`` holds the repo-wide value."""


@dataclass(frozen=True, slots=True)
class BacklogContext:
    """Everything :func:`plan_backlog` needs that is not in the units."""

    #: Declared criticality per ``(repo, component)`` (``critical`` sorts first in a phase).
    criticality: Mapping[Key, str] = field(default_factory=dict)
    #: Declared owner team per ``(repo, component)``. A team, never a person.
    owner_teams: Mapping[Key, str] = field(default_factory=dict)
    #: ``invest``, ``contain``, ``maintain`` or ``leave`` per ``(repo, component)``.
    dispositions: Mapping[Key, str] = field(default_factory=dict)
    #: Per repo, the files that sit in an import cycle.
    cycle_files: Mapping[str, frozenset[str]] = field(default_factory=dict)
    #: Per repo, file pairs that change together (kept in one part when a package splits).
    co_change: Mapping[str, list[tuple[str, str]]] = field(default_factory=dict)
    #: Per repo, ``(importer, imported)`` file pairs among the units' files.
    imports: Mapping[str, list[tuple[str, str]]] = field(default_factory=dict)
    #: The engagement start, for ``reassess_after``. ``None`` leaves it null.
    start_date: date | None = None
    #: The profile's ``phase_overrides``: package id to phase.
    phase_overrides: Mapping[str, int] = field(default_factory=dict)
    phase_start_weeks: Mapping[int, int] = field(
        default_factory=lambda: dict(DEFAULT_PHASE_START_WEEKS)
    )
    reassess_weeks: int = DEFAULT_REASSESS_WEEKS


@dataclass(frozen=True, slots=True)
class Backlog:
    """The document's ``units`` (with any added test units), ``packages``,
    ``quick_wins`` and ``roadmap``. ``hours`` stay ``None`` for the sizer."""

    units: list[Unit]
    packages: list[Package]
    quick_wins: list[str]
    roadmap: list[Phase]


def unit_weight(unit: Unit) -> float:
    """The unit's hours point when a sizer wrote effort, else its bucket weight."""
    effort = unit.get("effort")
    if effort and effort.get("hours"):
        return float(effort["hours"][1])
    return float(EFFORT_WEIGHT[unit["size"]["bucket"]])


def _lookup(mapping: Mapping[Key, Any], repo: str, component: str | None) -> Any:
    if component is not None and (repo, component) in mapping:
        return mapping[(repo, component)]
    return mapping.get((repo, None))


# ---------------------------------------------------------------------------
# Phases
# ---------------------------------------------------------------------------


def _security_phase(group: Group) -> int:
    """Phase 0 for live secrets and high security code kinds, else 2.

    A unit with no ``facts.extra["severity"]`` counts as high: the security
    layer sells only high and medium code kinds, and unknown leans early.
    """
    for unit in group.units:
        if is_live_secret(unit) or extra(unit).get("severity", "high") in ("high", "critical"):
            return 0
    return 2


def _theme_phase(group: Group, wins: set[str]) -> int | None:
    """The phase the theme alone decides, or ``None`` when the disposition decides."""
    if group.theme == "security":
        return _security_phase(group)
    if group.theme == "dependencies":
        return 0
    if group.theme in ("tests", "dead-code") or all(u["id"] in wins for u in group.units):
        return 1
    if group.theme == "knowledge":
        return 3
    if group.theme == "structure" and any(u["kind"] in _LATE_STRUCTURE for u in group.units):
        return 3
    return None


def _base_phase(group: Group, wins: set[str], ctx: BacklogContext) -> int:
    """Phase from theme, then disposition: 3 for Contain and Leave, else 2.

    A "small fixes" package takes the earliest phase its components would.
    """
    phase = _theme_phase(group, wins)
    if phase is not None:
        return phase
    components = (
        {u.get("component") or None for u in group.units} if group.small else {group.component}
    )
    dispositions = {_lookup(ctx.dispositions, group.repo, c) for c in components}
    return 2 if dispositions - {"contain", "leave"} else 3


def settle_phases(phases: dict[str, int], deps: Mapping[str, list[Dependency]]) -> dict[str, int]:
    """Raise each phase to its dependencies' latest. Terminates: phases only rise, to 3."""
    out = dict(phases)
    changed = True
    while changed:
        changed = False
        for pid in sorted(out):
            floor = max((out[d["package"]] for d in deps.get(pid, ())), default=0)
            if out[pid] < floor:
                out[pid], changed = floor, True
    return out


def _check_overrides(overrides: Mapping[str, int]) -> None:
    for pid, phase in overrides.items():
        if phase not in PHASES:
            raise ValueError(f"phase override for {pid}: {phase!r} is not one of {list(PHASES)}")


def _phases(
    groups: list[Group], deps: Mapping[str, list[Dependency]], wins: set[str], ctx: BacklogContext
) -> tuple[dict[str, int], dict[str, PhaseOverride]]:
    """Final phases, and ``{package: {"computed", "requested"}}`` for each override applied."""
    _check_overrides(ctx.phase_overrides)
    base = {g.id: _base_phase(g, wins, ctx) for g in groups}
    computed = settle_phases(base, deps)
    applied = {pid: p for pid, p in ctx.phase_overrides.items() if pid in base}
    final = settle_phases({**base, **applied}, deps)
    record = {pid: PhaseOverride(computed=computed[pid], requested=p) for pid, p in applied.items()}
    return final, record


# ---------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------


def _reassess(phase: int, ctx: BacklogContext) -> str | None:
    if ctx.start_date is None:
        return None
    weeks = ctx.phase_start_weeks.get(phase, 0) + ctx.reassess_weeks
    return (ctx.start_date + timedelta(weeks=weeks)).isoformat()


def _order_key(pkg: Package, ctx: BacklogContext) -> tuple[Any, ...]:
    repo, component = pkg["repo"], pkg["component"]
    disposition = _lookup(ctx.dispositions, repo, component)
    critical = _lookup(ctx.criticality, repo, component) == "critical"
    prio = pkg.get("priority") or {}
    return (
        pkg["phase"],
        _DISPOSITION_RANK.get(disposition, 2),
        0 if critical else 1,
        -prio.get("value", 0),
        -prio.get("bug_fixes_6m", 0),
        -prio.get("commits_90d", 0),
        pkg["effort"]["size_points"],
        pkg["id"],
    )


def _ordered(packages: list[Package], ctx: BacklogContext) -> list[Package]:
    """Packages by phase, Invest first, critical first, then risk (highest unit
    value), change frequency (bug fixes, then commits) and smaller effort, id
    last, with every package after the packages it depends on (the edges have
    no loop)."""
    pending = sorted(packages, key=lambda p: _order_key(p, ctx))
    done: set[str] = set()
    out: list[Package] = []
    while pending:
        pick = next(
            (p for p in pending if all(d["package"] in done for d in p["depends_on"])),
            pending[0],
        )
        pending.remove(pick)
        done.add(pick["id"])
        out.append(pick)
    return out


def sum_hours(ranges: list[list[float]]) -> list[float] | None:
    """``[lo, point, hi]`` summed over *ranges*, or ``None`` when there is none."""
    return [round(sum(h[i] for h in ranges), 1) for i in range(3)] if ranges else None


def _phase_hours(packages: list[Package]) -> list[float] | None:
    return sum_hours([p["effort"]["hours"] for p in packages if p["effort"].get("hours")])


def roadmap(packages: list[Package]) -> list[Phase]:
    """One entry per phase: its packages, size points and, once a sizer wrote them, hours."""
    out: list[Phase] = []
    for phase, name in PHASES.items():
        members = [p for p in packages if p["phase"] == phase]
        out.append(
            {
                "phase": phase,
                "name": name,
                "packages": [p["id"] for p in members],
                "hours": _phase_hours(members),
                "size_points": sum(p["effort"]["size_points"] for p in members),
            }
        )
    return out


#: Code packages the first engagement takes from the first phase after 1 with code work.
FIRST_ENGAGEMENT_FALLBACK = 2
#: Packages a package lists in ``coordinate_with``.
COORDINATE_CAP = 5


def first_engagement(packages: list[Package]) -> list[str]:
    """The packages to sell first: every open package of phases 0 and 1, then the
    first :data:`FIRST_ENGAGEMENT_FALLBACK` code packages (not knowledge transfer)
    of the next phase with code work, in order: a safety net alone may sit on
    quiet code, and the engagement should also reach where change happens."""
    open_ = [p for p in packages if p["units"]]
    early = [p["id"] for p in open_ if p["phase"] in (0, 1)]
    later = [p for p in open_ if p["phase"] > 1]
    code = [p for p in later if p["theme"] != "knowledge"] or ([] if early else later)
    if not code:
        return early
    phase = min(p["phase"] for p in code)
    return early + [p["id"] for p in code if p["phase"] == phase][:FIRST_ENGAGEMENT_FALLBACK]


def _file_owners(
    packages: list[Package], units: Mapping[str, Unit]
) -> dict[tuple[str, str], set[str]]:
    """``(repo, path)`` to the packages whose units sit in that file."""
    owners: dict[tuple[str, str], set[str]] = {}
    for pkg in packages:
        for uid in pkg["units"]:
            path = (units[uid].get("locations") or [{}])[0].get("path")
            if path:
                owners.setdefault((pkg["repo"], path), set()).add(pkg["id"])
    return owners


def _coordinate(
    packages: list[Package], units: Mapping[str, Unit], imports: Mapping[str, list[tuple[str, str]]]
) -> dict[str, list[dict[str, str]]]:
    """Per package, other packages over files it shares or whose files its files import."""
    owners = _file_owners(packages, units)
    out: dict[str, dict[str, str]] = {}
    for (_repo, path), pids in sorted(owners.items()):
        for a in sorted(pids):
            for b in sorted(pids - {a}):
                out.setdefault(a, {}).setdefault(b, f"both change {path}")
    for repo, pairs in sorted(imports.items()):
        for src, dst in pairs:
            for a in sorted(owners.get((repo, src), ())):
                for b in sorted(owners.get((repo, dst), set()) - {a}):
                    out.setdefault(a, {}).setdefault(b, f"{src} imports {dst}")
    return {
        a: [{"package": b, "reason": why} for b, why in list(found.items())[:COORDINATE_CAP]]
        for a, found in out.items()
    }


def annotate_packages(
    packages: list[Package],
    units: list[Unit],
    *,
    context: BacklogContext,
    max_package: float,
    weight: Callable[[Unit], float],
) -> None:
    """The fields read across packages: first engagement, unsplittable, coordinate with."""
    by_id = {u["id"]: u for u in units}
    first = set(first_engagement(packages))
    linked = _coordinate(packages, by_id, context.imports)
    for pkg in packages:
        for key in ("first_engagement", "unsplittable", "coordinate_with"):
            pkg.pop(key, None)  # type: ignore[misc]
        if pkg["id"] in first:
            pkg["first_engagement"] = True
        members = [by_id[u] for u in pkg["units"]]
        if len(members) == 1 and weight(members[0]) > max_package:
            pkg["unsplittable"] = True
        if pkg["id"] in linked:
            pkg["coordinate_with"] = linked[pkg["id"]]


def plan_backlog(
    units: list[Unit],
    *,
    context: BacklogContext,
    grouping: Mapping[str, float],
    weight: Callable[[Unit], float],
    linked: bool = False,
) -> Backlog:
    """Group *units* into packages with dependencies, quick wins, phases and a roadmap.

    *grouping* holds ``max_package`` and ``min_package`` in *weight*'s unit
    (:data:`DEFAULT_GROUPING_POINTS` fill a missing key). The input units are
    not changed: :attr:`Backlog.units` holds copies, plus the added test units.
    *linked* says :func:`link_tests_first` already ran over a wider set than
    *units* (a re-run plans only its new units), so no test unit is added here.
    """
    all_units = list(units) if linked else link_tests_first(units)
    sold = [u for u in all_units if is_open(u)]
    groups = group_units(
        sold,
        weight,
        max_package=grouping.get("max_package", DEFAULT_GROUPING_POINTS["max_package"]),
        min_package=grouping.get("min_package", DEFAULT_GROUPING_POINTS["min_package"]),
        co_change=context.co_change,
    )
    pkg_of = {u["id"]: g.id for g in groups for u in g.units}
    deps = dependency_edges(sold, pkg_of, context.cycle_files)
    wins = quick_wins(sold)
    phases, overrides = _phases(groups, deps, set(wins), context)
    packages: list[Package] = []
    for g in groups:
        pkg = build_package(
            g,
            depends_on=deps.get(g.id, []),
            phase=phases[g.id],
            owner_team=_lookup(context.owner_teams, g.repo, g.component),
            reassess_after=_reassess(phases[g.id], context),
            weight=weight,
        )
        if g.id in overrides:
            pkg["phase_override"] = overrides[g.id]
        packages.append(pkg)
    packages = _ordered(packages, context)
    return Backlog(all_units, packages, wins, roadmap(packages))


__all__ = [
    "DEFAULT_GROUPING_HOURS",
    "DEFAULT_GROUPING_POINTS",
    "DEFAULT_PHASE_START_WEEKS",
    "DEFAULT_REASSESS_WEEKS",
    "Backlog",
    "BacklogContext",
    "annotate_packages",
    "first_engagement",
    "link_tests_first",
    "plan_backlog",
    "roadmap",
    "settle_phases",
    "sum_hours",
    "unit_weight",
]
