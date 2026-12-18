"""A work package's fields from its units, and the quick-win list.

Every sentence comes from a template over the units' facts. No model.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from typing import Any

from repowise.core.analysis.actions.model import shared_priority
from repowise.core.analysis.health.effort import EFFORT_WEIGHT
from repowise.core.ingestion.git_indexer._constants import PRIOR_DEFECT_WINDOW_LABEL
from repowise.core.report.remediation.backlog_group import SMALL_FIXES, Group
from repowise.core.report.remediation.backlog_links import (
    BREAK_CYCLE,
    extra,
    is_live_secret,
    is_open,
    is_tested,
    target,
)
from repowise.core.report.remediation.model import (
    SIZE_BUCKETS,
    AgentPlans,
    Dependency,
    Package,
    PackageEffort,
    PackageFile,
    ProtectingTests,
    Unit,
)

#: The most quick wins a document lists, and the most from one theme.
QUICK_WIN_CAP = 15
QUICK_WIN_PER_THEME = 5
#: A unit with at most this many dependents (or callers) has a local blast radius.
QUICK_WIN_MAX_DEPENDENTS = 3
#: Evidence lines a package keeps in ``risk_if_not_done``; test files in ``top_files``.
RISK_LINES = 3
TOP_TEST_FILES = 5
#: Component names a folded package's scope lists before "and N more".
FOLDED_NAMES = 8

_VERB = {
    "security": "Fix security findings",
    "dependencies": "Upgrade vulnerable packages",
    "complexity": "Reduce complexity",
    "performance": "Fix slow code paths",
    "structure": "Restructure code",
    "dead-code": "Remove dead code",
    "tests": "Add a test safety net",
    "knowledge": "Spread knowledge",
}
#: A behaviour-changing package is done only when the client's own checks agree.
_REGRESSION = "the client's build and the regression scenarios agreed for these functions pass"
_ACCEPTANCE = {
    "security": ["no new security finding of these kinds in these files"],
    "dependencies": ["no reached advisory on these packages"],
    # What the sized work can promise: the named functions simpler than today. A
    # file health target would sell work the package does not size.
    "complexity": [
        "each named function's CCN below its value in this report when it is re-run",
        "no new complexity finding in the functions changed",
        _REGRESSION,
    ],
    "performance": ["no new performance finding in these files", _REGRESSION],
    "structure": ["no new structure finding in these files", _REGRESSION],
    "dead-code": ["no new dead code in these files"],
    "tests": ["every target function reached by a test"],
    # Deliverables a contract can name and a client can check, then the measure
    # the next run reads. Bus factor alone moves with git history, not with skill.
    "knowledge": [
        "a walkthrough of each component given by its current owner to at least one more "
        "engineer, with notes kept",
        "design notes for each component written and checked in beside its code",
        "a second engineer has made, and merged, a change in each component, reviewed by its owner",
        "bus factor of each component at 2 or above when this report is re-run",
    ],
}
_REACHED_BY_TEST = "every target function reached by a test"


# ---------------------------------------------------------------------------
# Value and quick wins
# ---------------------------------------------------------------------------


def unit_value(unit: Unit) -> int:
    """The unit's value, 0 to 4, as the Fix first queue values work.

    ``facts.extra["value"]`` when the source layer wrote one, else one point
    each for being a hotspot, having bug fixes in 6 months, and being
    security or dependency work, on top of 1.
    """
    own = extra(unit).get("value")
    if isinstance(own, int):
        return own
    facts = unit["facts"]
    points = 1 + bool(facts.get("hotspot")) + bool(facts.get("fix_count_6m"))
    return min(4, points + (unit["theme"] in ("security", "dependencies")))


def _judgment(unit: Unit) -> bool:
    plan = unit.get("plan") or {}
    return unit["kind"] == BREAK_CYCLE or plan.get("applicability") == "judgment"


def _local(unit: Unit) -> bool:
    """Extract Method, dead code (nothing uses it), or a known count of 3 or fewer dependents.

    An unknown blast radius is not local.
    """
    if unit["kind"] == "extract_method" or unit["theme"] == "dead-code":
        return True
    facts = unit["facts"]
    reach = facts.get("dependents", facts.get("callers"))
    return reach is not None and reach <= QUICK_WIN_MAX_DEPENDENTS


def is_quick_win_candidate(unit: Unit) -> bool:
    """Spec 3.5: S, high confidence, local, tested or safe to delete, not judgment.

    A live secret never is: it is phase 0 work.
    """
    return (
        is_open(unit)
        and unit["size"]["bucket"] == "S"
        and unit["confidence"] == "high"
        and not is_live_secret(unit)
        and not _judgment(unit)
        and _local(unit)
        and (is_tested(unit) or bool(unit.get("safe_to_delete")))
    )


def _priority(unit: Unit) -> float:
    return shared_priority(unit_value(unit), "medium", unit["confidence"], unit["size"]["bucket"])


def quick_wins(units: list[Unit]) -> list[str]:
    """Up to :data:`QUICK_WIN_CAP` unit ids by ``value x confidence / effort``, at most
    :data:`QUICK_WIN_PER_THEME` per theme."""
    ranked = sorted(
        (u for u in units if is_quick_win_candidate(u)), key=lambda u: (-_priority(u), u["id"])
    )
    picked: list[str] = []
    per_theme: Counter[str] = Counter()
    for unit in ranked:
        if per_theme[unit["theme"]] >= QUICK_WIN_PER_THEME:
            continue
        per_theme[unit["theme"]] += 1
        picked.append(unit["id"])
        if len(picked) == QUICK_WIN_CAP:
            break
    return picked


# ---------------------------------------------------------------------------
# Package fields
# ---------------------------------------------------------------------------


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _title(group: Group) -> str:
    secrets_only = group.theme == "security" and all(is_live_secret(u) for u in group.units)
    verb = "Remove live secrets" if secrets_only else _VERB[group.theme]
    part = f", part {group.part}" if group.part else ""
    if group.theme == "knowledge" and group.component is None:
        components = sorted({u.get("component") or "root" for u in group.units})
        if len(components) == 1:
            return f"{verb} in {components[0]} ({group.repo}){part}"
        return f"{verb}: {_plural(len(components), 'component')} ({group.repo}){part}"
    if group.small:
        return f"{verb}: small fixes ({group.repo}){part}"
    where = f" in {group.component}" if group.component else " outside any component"
    return f"{verb}{where} ({group.repo}){part}"


def _lines_touched(unit: Unit) -> int:
    """The unit's lines touched or removed, else its first location's span."""
    own = unit["facts"].get("lines_touched") or extra(unit).get("lines_removed")
    if own:
        return int(own)
    loc = (unit.get("locations") or [{}])[0]
    start, end = loc.get("line_start"), loc.get("line_end")
    return end - start + 1 if start and end and end >= start else 0


def _files(units: list[Unit]) -> list[PackageFile]:
    functions: dict[str, set[str]] = {}
    lines: Counter[str] = Counter()
    for unit in units:
        lines[target(unit)[0]] += _lines_touched(unit)
        # A dependency unit's symbol names the package, not a function.
        named = unit["theme"] != "dependencies"
        for loc in unit.get("locations") or ():
            names = functions.setdefault(loc.get("path") or "", set())
            if named and loc.get("symbol"):
                names.add(loc["symbol"])
    return [
        {"path": path, "functions": sorted(functions[path]), "lines_touched": lines[path]}
        for path in sorted(functions)
    ]


def _lead(group: Group, weight: Callable[[Unit], float]) -> list[Unit]:
    """The units strongest first: weight, then value, then id."""
    return sorted(group.units, key=lambda u: (-weight(u), -unit_value(u), u["id"]))


def _lead_note(unit: Unit) -> str:
    facts = unit["facts"]
    notes = []
    # A title that quotes the CCN already ("Start breaking up f (CCN 29, 118 lines)").
    if facts.get("ccn") and "CCN" not in unit["title"]:
        notes.append(f"CCN {facts['ccn']}")
    fixes = facts.get("fix_count_6m")
    if fixes:
        notes.append(f"{_plural(fixes, 'bug-fix commit')} in {PRIOR_DEFECT_WINDOW_LABEL}")
    return f" ({', '.join(notes)})" if notes else ""


def _scope(group: Group, files: list[PackageFile], lead: Unit) -> str:
    functions = sum(len(f["functions"]) for f in files)
    where = _plural(len(group.units), "unit")
    if files:  # a knowledge unit names a component, not files
        where += f" in {_plural(len(files), 'file')}"
    if functions:
        where += f" and {_plural(functions, 'function')}"
    folded = ""
    if group.small or (group.theme == "knowledge" and group.component is None):
        components = sorted({u.get("component") or "root" for u in group.units})
        named = ", ".join(components[:FOLDED_NAMES])
        more = (
            f" and {len(components) - FOLDED_NAMES} more" if len(components) > FOLDED_NAMES else ""
        )
        folded = f" Folded from {_plural(len(components), 'component')}: {named}{more}."
    return f"{where}. Lead finding: {lead['title']}{_lead_note(lead)}.{folded}"


def _risk(ordered: list[Unit]) -> list[str]:
    seen: dict[str, None] = {}
    for unit in ordered:
        for line in unit.get("risk_if_not_done") or ():
            seen.setdefault(line)
            if len(seen) == RISK_LINES:
                return list(seen)
    return list(seen)


def _protecting_tests(units: list[Unit]) -> ProtectingTests:
    files: Counter[str] = Counter()
    counted = 0
    missing: set[str] = set()
    for unit in units:
        tests = unit.get("tests") or {}
        files.update(tests.get("reaching") or ())
        counted = max(counted, int(unit["facts"].get("reaching_tests") or 0))
        if tests.get("missing"):
            missing.add(target(unit)[0])
    top = sorted(files, key=lambda f: (-files[f], f))[:TOP_TEST_FILES]
    return {"reaching": max(len(files), counted), "top_files": top, "missing": sorted(missing)}


def _agent_plans(units: list[Unit], weight: Callable[[Unit], float], total: float) -> AgentPlans:
    planned = [
        u
        for u in units
        if (u.get("plan") or {}).get("applicability") == "mechanical" and u["confidence"] == "high"
    ]
    share = sum(weight(u) for u in planned) / total if total else 0.0
    return {"units": sorted(u["id"] for u in planned), "share": round(share, 2)}


def _acceptance(group: Group) -> list[str]:
    n = len(group.units)
    lines = [
        f"all {n} units closed when this report is re-run against this one"
        if n > 1
        else "its unit closed when this report is re-run against this one"
    ]
    if group.theme == "security":
        secrets = [is_live_secret(u) for u in group.units]
        lines += _ACCEPTANCE["security"] if not all(secrets) else []
        lines += ["no new secret in these files"] if any(secrets) else []
    else:
        lines += _ACCEPTANCE[group.theme]
    if _REACHED_BY_TEST not in lines and any(
        (u.get("tests") or {}).get("missing") for u in group.units
    ):
        lines.append(_REACHED_BY_TEST)
    return lines


def package_priority(units: list[Unit]) -> dict[str, int]:
    """What orders a package inside its phase: the highest unit value (risk), then
    bug fixes and commits over its files (change frequency). Each file counts once."""
    per_file: dict[str, dict[str, Any]] = {}
    for unit in units:
        per_file.setdefault(target(unit)[0] or unit.get("component") or "", unit["facts"])
    return {
        "value": max((unit_value(u) for u in units), default=0),
        "bug_fixes_6m": sum(int(f.get("fix_count_6m") or 0) for f in per_file.values()),
        "commits_90d": sum(int(f.get("churn_90d") or 0) for f in per_file.values()),
    }


def package_effort(units: list[Unit]) -> PackageEffort:
    """Summed size points and bucket counts; ``hours`` stay ``None`` for the sizer."""
    counts = Counter(u["size"]["bucket"] for u in units)
    return {
        "hours": None,
        "breakdown": None,
        "size_points": sum(EFFORT_WEIGHT[b] * n for b, n in counts.items()),
        "buckets": {b: counts[b] for b in SIZE_BUCKETS if counts[b]},
    }


def build_package(
    group: Group,
    *,
    depends_on: list[Dependency],
    phase: int,
    owner_team: str | None,
    reassess_after: str | None,
    weight: Callable[[Unit], float],
) -> Package:
    """The package dict for *group*. ``effort.hours`` stays ``None`` for the sizer to fill."""
    ordered = _lead(group, weight)
    files = _files(group.units)
    return {
        "id": group.id,
        "repo": group.repo,
        "component": group.component,
        "theme": group.theme,
        "title": _title(group),
        "scope": _scope(group, files, ordered[0]),
        "units": [u["id"] for u in group.units],
        "files": files,
        "effort": package_effort(group.units),
        "risk_if_not_done": _risk(ordered),
        "depends_on": depends_on,
        "protecting_tests": _protecting_tests(group.units),
        "agent_plans": _agent_plans(group.units, weight, group.weight),
        "acceptance": _acceptance(group),
        "priority": package_priority(group.units),
        "phase": phase,
        "owner_team": owner_team,
        "reassess_after": reassess_after,
    }


def refresh_package(pkg: Package, units: list[Unit], weight: Callable[[Unit], float]) -> Package:
    """A baseline package over *units*, the ones of it still open in this run.

    Its id, title, phase, edges, owner team and baseline record stay. Scope,
    files, effort, risks, tests, plans and acceptance follow *units*.
    """
    if not units:
        return {
            **pkg,
            "scope": "No unit of this package is open in this run.",
            "units": [],
            "files": [],
            "effort": package_effort([]),
            "risk_if_not_done": [],
            "protecting_tests": _protecting_tests([]),
            "agent_plans": _agent_plans([], weight, 0.0),
            "priority": package_priority([]),
        }
    small = pkg["component"] is None and f"-{SMALL_FIXES}-" in pkg["id"]
    group = Group(
        pkg["id"],
        pkg["repo"],
        pkg["component"],
        pkg["theme"],
        units,
        sum(weight(u) for u in units),
        small=small,
    )
    fresh = build_package(
        group,
        depends_on=pkg["depends_on"],
        phase=pkg["phase"],
        owner_team=pkg.get("owner_team"),
        reassess_after=pkg.get("reassess_after"),
        weight=weight,
    )
    return {**pkg, **fresh, "title": pkg["title"]}
