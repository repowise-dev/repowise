"""The estate view of the remediation document: portfolio rows, dispositions and the heat map.

:func:`portfolio_row` reads one repository's stored evidence into its row:
size, production health, the share of code at "Needs work" or "At risk",
critical risks open, test reach, bus factor 1 on critical components, 90-day
activity and the coverage caveat. Nothing is recomputed: health comes from the
stored per-file metrics through the one KPI implementation
(:mod:`repowise.core.analysis.health.scoring`), production scope from the
stored ``code_origin`` through ``ranking.split_in_scope``, the rest from the
component rollups, the security and advisory stores and git history.

:func:`assign_dispositions` and :func:`component_dispositions` place each repo
(or component) in the disposition quadrant. The axes are change activity and
code health, never business value:

- x: commits in the last 90 indexed days against a reference. The reference is
  the median over the rows when there are two or more with history and that
  median is above :data:`ACTIVE_FLOOR` (one commit a week); otherwise it is the
  floor, so a quiet estate never makes its own median active. A row at or
  above its reference, with at least one commit, is *active*.
- y: hotspot health (production, NLOC-weighted over hotspot files), falling
  back to average production health when the row has no scored hotspot.
  Below :data:`HEALTH_LINE` is low.

Active and low is ``invest``, active and healthy ``maintain``, quiet and low
``contain``, quiet and healthy ``leave``. A quiet row declared
``repowise.dev/criticality: critical`` with a critical risk open moves to
``invest``. A repo with nothing open in its backlog is never ``invest``: there
is nothing to invest in, so it is ``maintain``. A ``leave`` repo with
:data:`AT_RISK_REVIEW` or more of its scored code at risk keeps ``leave``, with
a basis that asks for a review of its business criticality. A firm profile
override (``disposition_overrides``, keyed by repo or ``repo/component``) wins
and is recorded in the basis next to the measured disposition.

:func:`heat_map` is pure over a finished document's packages and units.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable, Mapping
from datetime import timedelta
from typing import Any

from repowise.core.analysis.health.effort import EFFORT_WEIGHT
from repowise.core.report.index_coverage import (
    coverage_caveat,
    coverage_for,
    reach_not_analysed,
)
from repowise.core.report.model import ReportContext
from repowise.core.report.remediation.model import DISPOSITIONS, THEMES, Disposition, PortfolioRow

#: Health below this is low on the quadrant's y axis (the 1-10 file health scale).
HEALTH_LINE = 7.0
#: Commits in 90 days that count as active when there is no estate median to
#: compare with: one commit a week over the quarter.
ACTIVE_FLOOR = 13
#: Bands whose NLOC counts toward ``at_risk_share``.
AT_RISK_BANDS = ("needs_work", "at_risk")
#: Share of scored code at risk from which a ``leave`` asks for a criticality review.
AT_RISK_REVIEW = 0.25
#: The declared criticality that moves a quiet row with live risks to ``invest``.
CRITICAL = "critical"
#: Said wherever a disposition is printed.
DISPOSITION_NOTE = (
    "Dispositions are placed on change activity and code health, not on business value. "
    "A firm may override one in its sizing profile, and the override is printed."
)

_WINDOW = timedelta(days=90)


# ---------------------------------------------------------------------------
# Reading one repository
# ---------------------------------------------------------------------------


async def _production(ctx: ReportContext) -> tuple[list[Any], int]:
    """``(scored production rows, production NLOC)``, by stored origin.

    The NLOC counts every production row, scored or not (a language health has
    no dialect for still stores its size); the rows carry a score, and
    held-back languages are left out of them.
    """
    from repowise.core.analysis.finding_registry import gate_for
    from repowise.core.analysis.health.ranking import split_in_scope
    from repowise.core.analysis.health.rows import scored_rows
    from repowise.core.persistence.crud import get_health_metrics

    production, _tests = split_in_scope(await get_health_metrics(ctx.session, ctx.repository_id))
    nloc = sum(r.nloc or 0 for r in production)
    return [r for r in scored_rows(production) if not gate_for("health", r.file_path)], nloc


def _health(rows: list[Any], hotspots: set[str]) -> dict[str, float | None]:
    from repowise.core.analysis.health.scoring import hotspot_health, nloc_weighted_score

    if not rows:
        return {"avg": None, "hotspot": None, "worst": None}
    return {
        "avg": round(nloc_weighted_score(rows), 2),
        "hotspot": hotspot_health(rows, hotspots),
        "worst": round(min(float(r.score) for r in rows), 2),
    }


def _scored_nloc(rows: list[Any]) -> int:
    return sum(max(r.nloc or 0, 1) for r in rows)


def _at_risk_share(rows: list[Any]) -> float | None:
    from repowise.core.analysis.health.grading import band_for

    total = _scored_nloc(rows)
    if not total:
        return None
    low = sum(max(r.nloc or 0, 1) for r in rows if band_for(float(r.score)) in AT_RISK_BANDS)
    return round(low / total, 4)


async def _live_secrets(ctx: ReportContext) -> list[str]:
    """The path of every live secret, once per distinct credential in it: a
    provider's key format in the working tree.

    Read through the rows and the ``live_secret`` rule ``repowise next`` uses
    (outside tests), keeping provider key formats only: a keyword match or a
    public environment variable is worth a look, not a critical risk. A finding
    dismissed or marked is answered, so it is not open.
    """
    from repowise.core.analysis.actions.facts import RepoFacts
    from repowise.core.analysis.actions.rules.hygiene import live_secret
    from repowise.core.analysis.security.paths import is_provider_key
    from repowise.core.persistence.crud.analysis.actions import _secrets

    facts = RepoFacts(anchor=None, **await _secrets(ctx.session, ctx.repository_id, {}))
    outcome = live_secret(facts, None)  # the rule reads no context
    live = {
        (d.path, d.marker)
        for a in outcome.actions
        for d in a.details
        if is_provider_key(d.marker or "")
    }
    if not live:
        return []
    from repowise.core.report.remediation.units import open_secrets

    still_open = await open_secrets(ctx)
    return [path for path, kind in sorted(live) for _ in range(still_open.get((path, kind), 0))]


async def _reached_advisories(ctx: ReportContext) -> list[list[str]] | None:
    """Evidence paths per advisory shown ``package_called`` or ``imported``; ``None`` when
    no advisory file was imported."""
    from repowise.core.inventory.advisory_tiers import tier_advisories

    rows = await tier_advisories(ctx.session, ctx.repository_id, ctx.repo_root)
    if rows is None:
        return None
    # Ceiling: the tier keeps a few evidence sites per advisory, so a component
    # owning only a later import site is not credited; the repo count is exact.
    return [
        [s.path for s in r.shown_sites]
        for r in rows
        if r.shown_tier in ("package_called", "imported")
    ]


async def _at_risk_hotspots_fixed(
    ctx: ReportContext, rows: list[Any], hotspots: set[str]
) -> list[str]:
    """At-risk production hotspots with a bug-fix commit in the defect window (about six months)."""
    from sqlalchemy import select

    from repowise.core.analysis.health.grading import band_for
    from repowise.core.components.store import _rows_for
    from repowise.core.persistence.models import GitMetadata

    candidates = [
        r.file_path
        for r in rows
        if r.file_path in hotspots and band_for(float(r.score)) == "at_risk"
    ]
    if not candidates:
        return []
    query = select(GitMetadata.file_path).where(
        GitMetadata.repository_id == ctx.repository_id, GitMetadata.prior_defect_count > 0
    )
    fixed = await _rows_for(ctx.session, query, GitMetadata.file_path, candidates)
    return sorted(p for (p,) in fixed)


async def _languages(ctx: ReportContext) -> tuple[int, list[str]]:
    """``(files, main languages)``: the code languages covering most files, most first."""
    from repowise.core.analysis.health.scope import scores_language

    cov = await coverage_for(ctx)
    code = [lang for lang in cov["languages"] if scores_language(lang)]
    return cov["files"], code[:3]


async def _facts(ctx: ReportContext) -> dict[str, Any]:
    """Every read the row and the component axes share, once per context."""
    if "remediation_portfolio" in ctx._cache:
        return ctx._cache["remediation_portfolio"]
    from repowise.core.components.store import load_activity
    from repowise.core.persistence.crud import get_hotspot_file_paths

    found = await ctx.components()
    files = {n: p for n, p in found.resolved.files.items() if p}
    everything = sorted(
        {f for paths in files.values() for f in paths} | set(found.resolved.unassigned)
    )
    production, nloc = await _production(ctx)
    hotspots = await get_hotspot_file_paths(ctx.session, ctx.repository_id)
    advisories = await _reached_advisories(ctx)
    activity = await load_activity(ctx.session, ctx.repository_id, everything)
    fixed = await _at_risk_hotspots_fixed(ctx, production, hotspots) if activity.available else None
    facts = {
        "components": found.resolved.components,
        "files": files,
        "production": production,
        "nloc": nloc,
        "hotspots": hotspots,
        "activity": activity,
        "everything": everything,
        "risks": {
            "live_secrets": await _live_secrets(ctx),
            "reached_advisories": advisories,
            "at_risk_hotspots_fixed": fixed,
        },
    }
    ctx._cache["remediation_portfolio"] = facts
    return facts


def _activity(activity: Any, paths: Iterable[str]) -> dict[str, int] | None:
    """Human commits and authors (counted, bots left out) on *paths* in the 90 days
    up to the newest indexed commit; ``None``
    when the index holds no history."""
    if not activity.available:
        return None
    commits: set[str] = set()
    authors: set[str] = set()
    for path in paths:
        commits |= activity.recent_commits.get(path, set())
        authors |= activity.recent.get(path, set())
    return {"commits": len(commits), "authors": len(authors)}


def _test_reach(whole: dict[str, Any] | None, unread: str | None) -> dict[str, Any]:
    """Measured coverage, else the inferred share; *unread* (from
    :func:`reach_not_analysed`) leaves it unresolved with that reason."""
    reach = (whole or {}).get("test_reach") or {"basis": "unavailable"}
    if unread:
        return {"pct": None, "basis": "unresolved", "reason": unread}
    if reach["basis"] == "unavailable":
        return {"pct": None, "basis": "unresolved"}
    measured = reach.get("line_coverage")
    if measured:
        return {"pct": measured["pct"], "basis": "measured"}
    return {"pct": None, "basis": "inferred", "share": reach["share"]}


def _bus_factor_1(components: list[Any], rollups: dict[Any, dict[str, Any]]) -> int | None:
    """Critical components one person holds; ``None`` when none is found but one is unknown."""
    from repowise.core.components.ownership import CRITICAL_LEVELS

    values = [
        (rollups.get(c.name) or {}).get("bus_factor", {}).get("value")
        for c in components
        if c.criticality in CRITICAL_LEVELS
    ]
    held = sum(v == 1 for v in values)
    return None if not held and None in values else held


def _risk_counts(risks: dict[str, Any]) -> dict[str, int | None]:
    """A count per critical risk; ``None``, never 0, for one with no evidence to count."""
    return {k: None if v is None else len(v) for k, v in risks.items()}


def _declared_critical(components: list[Any]) -> str | None:
    return CRITICAL if any(c.criticality == CRITICAL for c in components) else None


async def portfolio_row(ctx: ReportContext) -> PortfolioRow:
    """One repository's portfolio row, every column but ``backlog`` and ``disposition``.

    ``disposition`` is ``None`` until :func:`assign_dispositions` runs over the
    estate's rows. Adds the optional ``criticality`` (``"critical"`` when a
    component declares it, else ``None``), read by the disposition rule.
    """
    facts = await _facts(ctx)
    rows = facts["production"]
    files, languages = await _languages(ctx)
    rollups = await ctx.rollups()
    return {
        "repo": ctx.alias or ctx.repo_root.name,
        "nloc": facts["nloc"],
        "files": files,
        "languages": languages,
        "health": _health(rows, facts["hotspots"]),
        "at_risk_share": _at_risk_share(rows),
        "scored_nloc": _scored_nloc(rows),
        "critical_risks": _risk_counts(facts["risks"]),
        "test_reach": _test_reach(
            rollups.get(None),
            await reach_not_analysed(ctx, (rollups.get(None) or {}).get("test_reach")),
        ),
        "bus_factor_1_critical": _bus_factor_1(facts["components"], rollups),
        "activity_90d": _activity(facts["activity"], facts["everything"]),
        "disposition": None,
        "disposition_basis": "",
        "quadrant": None,
        "coverage_caveat": coverage_caveat(await coverage_for(ctx)),
        "criticality": _declared_critical(facts["components"]),
    }


async def component_axes(ctx: ReportContext) -> list[dict[str, Any]]:
    """Per component: the disposition inputs :func:`component_dispositions` reads.

    Each entry: ``component``, ``activity_90d`` (``None`` without history),
    ``health`` (``avg`` and ``hotspot`` over the component's production files),
    ``criticality`` (as declared) and ``live_risks`` (critical risks open in its files).
    """
    facts = await _facts(ctx)
    by_path = {r.file_path: r for r in facts["production"]}
    risk_paths = [
        *facts["risks"]["live_secrets"],
        *(facts["risks"]["at_risk_hotspots_fixed"] or ()),
    ]
    advisory_paths = facts["risks"]["reached_advisories"] or []
    out = []
    for comp in facts["components"]:
        paths = set(facts["files"].get(comp.name, ()))
        if not paths:
            continue
        health = _health([by_path[p] for p in sorted(paths) if p in by_path], facts["hotspots"])
        live = sum(p in paths for p in risk_paths) + sum(
            any(p in paths for p in sites) for sites in advisory_paths
        )
        out.append(
            {
                "component": comp.name,
                "activity_90d": _activity(facts["activity"], paths),
                "health": {"avg": health["avg"], "hotspot": health["hotspot"]},
                "criticality": comp.criticality,
                "live_risks": live,
            }
        )
    return out


# ---------------------------------------------------------------------------
# The disposition quadrant (pure)
# ---------------------------------------------------------------------------


def activity_reference(commits: Iterable[int | None]) -> tuple[float, str]:
    """``(reference, wording)`` the x axis compares 90-day commits with.

    The median over the rows with history when there are two or more and it is
    above :data:`ACTIVE_FLOOR`, else the floor (named beside a lower median).
    """
    known = [c for c in commits if c is not None]
    floor = f"the floor of {ACTIVE_FLOOR} (one a week)"
    if len(known) >= 2:
        median = statistics.median(known)
        if median > ACTIVE_FLOOR:
            return float(median), f"the estate median of {median:g}"
        if median > 0:
            return float(ACTIVE_FLOOR), f"{floor}, above the estate median of {median:g}"
    return float(ACTIVE_FLOOR), floor


def _y(health: Mapping[str, Any] | None) -> tuple[float | None, str]:
    health = health or {}
    if health.get("hotspot") is not None:
        return float(health["hotspot"]), "hotspot health"
    if health.get("avg") is not None:
        return float(health["avg"]), "average health (no scored hotspot)"
    return None, ""


def _quadrant(
    activity: Mapping[str, Any] | None, health: Mapping[str, Any] | None, reference: float
) -> Disposition | None:
    """The cell activity and health place a row in; ``None`` when either is unknown."""
    y, _ = _y(health)
    if activity is None or y is None:
        return None
    commits = int(activity.get("commits") or 0)
    active = commits > 0 and commits >= reference
    low = y < HEALTH_LINE
    cells: dict[tuple[bool, bool], Disposition] = {
        (True, True): "invest",
        (True, False): "maintain",
        (False, True): "contain",
        (False, False): "leave",
    }
    return cells[(active, low)]


def _measured(
    activity: Mapping[str, Any] | None,
    health: Mapping[str, Any] | None,
    reference: tuple[float, str],
    *,
    critical: bool,
    live_risks: int,
) -> tuple[str | None, str]:
    """The measured disposition and the sentence that explains it."""
    if activity is None:
        return None, "no git history indexed, so change activity is unknown"
    y, y_label = _y(health)
    if y is None:
        return None, "no production file has a health score"
    commits = int(activity.get("commits") or 0)
    disposition: str | None = _quadrant(activity, health, reference[0])
    active, low = disposition in ("invest", "maintain"), disposition in ("invest", "contain")
    x_text = (
        f"{'active' if active else 'quiet'}: {commits} commit(s) in 90 days against {reference[1]}"
    )
    y_text = f"{y_label} {y:g} {'below' if low else 'at or above'} {HEALTH_LINE:g}"
    basis = f"{x_text}; {y_text}"
    if not active and critical and live_risks:
        disposition = "invest"
        basis += f"; declared criticality {CRITICAL} with {live_risks} critical risk(s) open"
    return disposition, basis


def _qualified(
    measured: tuple[str | None, str], *, open_units: int | None, at_risk: float | None
) -> tuple[str | None, str]:
    """No ``invest`` without open work; a ``leave`` over much code at risk asks for a review."""
    disposition, basis = measured
    if disposition == "invest" and open_units == 0:
        return "maintain", f"{basis}; maintain, not invest: nothing in the backlog to invest in"
    if disposition == "leave" and at_risk is not None and at_risk >= AT_RISK_REVIEW:
        return disposition, (
            f"{basis}; leave as is: low change activity, but {at_risk * 100:.0f}% of scored "
            "code is at risk, so review its business criticality"
        )
    return measured


def _override(
    measured: tuple[str | None, str], key: str, overrides: Mapping[str, str] | None
) -> tuple[str | None, str]:
    wanted = (overrides or {}).get(key)
    if wanted is None:
        return measured
    if wanted not in DISPOSITIONS:
        raise ValueError(f"disposition override for {key!r}: {wanted!r} not in {DISPOSITIONS}")
    disposition, basis = measured
    return (
        wanted,
        f"{basis}; set to {wanted} by the sizing profile (measured: {disposition or 'none'})",
    )


def assign_dispositions(
    rows: list[PortfolioRow],
    overrides: Mapping[str, str] | None = None,
    open_units: Mapping[str, int] | None = None,
) -> None:
    """Fill ``disposition`` and ``disposition_basis`` on every row, in place.

    *overrides* maps a repo alias to a disposition (the profile's
    ``disposition_overrides``); an unknown disposition raises ``ValueError``.
    *open_units* maps a repo alias to its open units: a repo with none is
    never ``invest``. Without it the backlog is not read.
    """
    reference = activity_reference((r.get("activity_90d") or {}).get("commits") for r in rows)
    for row in rows:
        measured = _measured(
            row.get("activity_90d"),
            row.get("health"),
            reference,
            critical=row.get("criticality") == CRITICAL,
            live_risks=sum(n or 0 for n in (row.get("critical_risks") or {}).values()),
        )
        measured = _qualified(
            measured,
            open_units=None if open_units is None else open_units.get(row["repo"], 0),
            at_risk=row.get("at_risk_share"),
        )
        row["quadrant"] = _quadrant(row.get("activity_90d"), row.get("health"), reference[0])
        row["disposition"], row["disposition_basis"] = _override(measured, row["repo"], overrides)
        gaps = _unread(row, None if open_units is None else open_units.get(row["repo"], 0))
        if gaps:
            row["disposition_basis"] += f"; provisional: {gaps}"


def _unread(row: PortfolioRow, open_units: int | None) -> str | None:
    """What the disposition could not weigh: an analysis that does not cover the
    repository's languages, or a hotspot at risk while nothing is in the backlog."""
    gaps = []
    reach = row.get("test_reach") or {}
    if reach.get("basis") == "unresolved" and reach.get("reason"):
        gaps.append(f"test reach {reach['reason']}")
    hot = (row.get("critical_risks") or {}).get("at_risk_hotspots_fixed")
    if hot and open_units == 0:
        gaps.append(f"{hot} at-risk hotspot(s) with no unit sized, see the observations")
    return ", ".join(gaps) or None


def component_dispositions(
    repo: str, axes: list[dict[str, Any]], overrides: Mapping[str, str] | None = None
) -> dict[str, dict[str, Any]]:
    """``component -> {"disposition", "basis"}`` for one repo's :func:`component_axes`.

    The same rule as :func:`assign_dispositions`, with the median taken over the
    repo's components. Override keys are ``repo/component``.
    """
    reference = activity_reference((a.get("activity_90d") or {}).get("commits") for a in axes)
    out: dict[str, dict[str, Any]] = {}
    for axis in axes:
        measured = _measured(
            axis.get("activity_90d"),
            axis.get("health"),
            reference,
            critical=axis.get("criticality") == CRITICAL,
            live_risks=int(axis.get("live_risks") or 0),
        )
        disposition, basis = _override(measured, f"{repo}/{axis['component']}", overrides)
        out[axis["component"]] = {"disposition": disposition, "basis": basis}
    return out


# ---------------------------------------------------------------------------
# Heat map (pure)
# ---------------------------------------------------------------------------

#: Risk levels a heat-map cell carries, worst first.
RISK_LEVELS = ("critical", "high", "medium", "low")


def unit_risk_level(unit: Mapping[str, Any]) -> str:
    """A unit's risk level, from its theme and measured facts.

    ``critical``: security and dependency units (live credentials, reached
    advisories: the critical risks of the portfolio). ``high``: a hotspot with
    a bug fix in six months. ``medium``: a hotspot or a recent bug fix.
    ``low``: the rest.
    """
    if unit.get("theme") in ("security", "dependencies"):
        return "critical"
    facts = unit.get("facts") or {}
    hot, fixed = bool(facts.get("hotspot")), bool(facts.get("fix_count_6m"))
    if hot and fixed:
        return "high"
    return "medium" if hot or fixed else "low"


#: Heat-map rows of a single repo that name no component.
OUTSIDE_COMPONENTS = "code outside any component"
FOLDED_COMPONENTS = "small fixes across components"


def package_place(pkg: Mapping[str, Any], units: Mapping[str, Any]) -> str:
    """Where a package sits inside one repository: its component, or what it has instead.

    A repo's small-fixes package folds several components, so it names none.
    """
    if pkg.get("component"):
        return str(pkg["component"])
    held = {(units.get(u) or {}).get("component") for u in pkg.get("units") or ()}
    if len(held) == 1:  # what is left of the fold, or never folded
        return held.pop() or OUTSIDE_COMPONENTS
    return FOLDED_COMPONENTS if held else OUTSIDE_COMPONENTS


def _worst(levels: Iterable[str]) -> str:
    return min(levels, key=RISK_LEVELS.index, default="low")


def _has_hours(item: Mapping[str, Any] | None) -> bool:
    return bool(((item or {}).get("effort") or {}).get("hours"))


def _all_in_hours(packages: list[Mapping[str, Any]], units: Mapping[str, Any]) -> bool:
    """Every package, and every unit in it, has hours: else a sum of hours is partial."""
    return bool(packages) and all(
        _has_hours(p) and all(_has_hours(units.get(u)) for u in p["units"]) for p in packages
    )


def heat_map(document: Mapping[str, Any]) -> dict[str, Any]:
    """Rows by themes, each cell the effort in it and its worst risk level.

    Rows are repos, or a single repo's components (:func:`package_place` for a
    package with none).
    The measure is ``hours`` (the point estimate, with ``range``) when every
    package with a unit, and every unit in them, has hours, else
    ``size_points``: a partial sum of hours would understate some rows. The
    executive summary's shares are these rows' totals, so the two agree.
    Returns ``{"by", "measure", "rows", "columns", "cells"}``;
    ``cells[row][theme]`` is ``{"value", "level", "packages"}`` plus ``range``
    with hours.
    """
    # A baseline package with no open unit left holds no work to place.
    packages = [p for p in document.get("packages") or [] if p.get("units")]
    units = {u["id"]: u for u in document.get("units") or []}
    by = "component" if len({p["repo"] for p in packages}) == 1 else "repo"
    hours = _all_in_hours(packages, units)
    cells: dict[str, dict[str, dict[str, Any]]] = {}
    for pkg in packages:
        places = (
            {pkg["repo"]: (1.0, pkg.get("units") or [])}
            if by == "repo"
            else _places(pkg, units, hours)
        )
        for row, (share, members) in places.items():
            cell = cells.setdefault(row, {}).setdefault(
                pkg["theme"], {"value": 0, "level": "low", "packages": 0}
            )
            _add(cell, pkg, hours, units, share=share, members=members)
    columns = [t for t in THEMES if any(t in r for r in cells.values())]
    return {
        "by": by,
        "measure": "hours" if hours else "size_points",
        "rows": sorted(cells),
        "columns": columns,
        "cells": cells,
    }


def _unit_weight(unit: Mapping[str, Any], hours: bool) -> float:
    if hours:
        return float(((unit.get("effort") or {}).get("hours") or (0, 0, 0))[1])
    return float(EFFORT_WEIGHT.get((unit.get("size") or {}).get("bucket"), 0))


def _places(
    pkg: Mapping[str, Any], units: Mapping[str, Any], hours: bool
) -> dict[str, tuple[float, list[str]]]:
    """Each component a package's units sit in, with its share of the package's effort.

    A package of one component is one row. A package folded over several (small
    fixes, a repo's knowledge) is split by its units' own weights, so each
    component's row carries its part and the rows still add up to the package.
    """
    members = [u for u in pkg.get("units") or () if u in units]
    by_row: dict[str, list[str]] = {}
    for uid in members:
        row = pkg.get("component") or units[uid].get("component") or OUTSIDE_COMPONENTS
        by_row.setdefault(str(row), []).append(uid)
    if len(by_row) <= 1:
        return {package_place(pkg, units): (1.0, members)}
    weights = {r: sum(_unit_weight(units[u], hours) for u in ids) for r, ids in by_row.items()}
    total = sum(weights.values())
    if not total:
        return {FOLDED_COMPONENTS: (1.0, members)}
    return {r: (weights[r] / total, by_row[r]) for r in by_row}


def _add(
    cell: dict[str, Any],
    pkg: Mapping[str, Any],
    hours: bool,
    units: Mapping[str, Any],
    *,
    share: float = 1.0,
    members: Iterable[str] = (),
) -> None:
    """Add *share* of one package's effort, and its *members*' worst risk level, to *cell*."""
    levels = [unit_risk_level(units[u]) for u in members if u in units]
    cell["level"] = _worst([cell["level"], *levels])
    effort = pkg.get("effort") or {}
    cell["packages"] += 1
    if not hours:
        cell["value"] = round(cell["value"] + share * int(effort.get("size_points") or 0), 1)
        return
    lo, point, hi = effort.get("hours") or (0, 0, 0)
    cell["value"] = round(cell["value"] + share * point, 1)
    low, high = cell.get("range", (0, 0))
    cell["range"] = [round(low + share * lo, 1), round(high + share * hi, 1)]


__all__ = [
    "ACTIVE_FLOOR",
    "AT_RISK_REVIEW",
    "DISPOSITION_NOTE",
    "FOLDED_COMPONENTS",
    "HEALTH_LINE",
    "OUTSIDE_COMPONENTS",
    "RISK_LEVELS",
    "activity_reference",
    "assign_dispositions",
    "component_axes",
    "component_dispositions",
    "coverage_for",
    "heat_map",
    "package_place",
    "portfolio_row",
    "unit_risk_level",
]
