"""Build the remediation document over a repository or a workspace.

:func:`build_remediation` opens each member's index once
(:func:`repowise.core.report.estate.read_member`, so a member with no index
is listed the way ``report estate`` lists it), reads its evidence
(:mod:`.member`), then plans the estate as one backlog:

1. units of every member, with ``dep.tests_first`` test units linked, sized
   by the sizer (``size_unit``);
2. dispositions per repo and per component, then :func:`.backlog.plan_backlog`
   (with ``--baseline``, baseline packages are frozen first and only new
   units are planned, into ``-r<k>`` packages);
3. each package sized (``size_package``), the roadmap summed, the portfolio
   backlog column filled;
4. the ``delta`` block against the baseline, then :func:`.model.validate`.
   A document that does not validate raises :class:`RemediationError`.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import yaml

from repowise.core.analysis.health.effort import EFFORT_WEIGHT
from repowise.core.report.model import ReportContext
from repowise.core.report.remediation.backlog import (
    DEFAULT_GROUPING_HOURS,
    DEFAULT_GROUPING_POINTS,
    Backlog,
    BacklogContext,
    annotate_packages,
    link_tests_first,
    plan_backlog,
    roadmap,
    settle_phases,
    sum_hours,
    unit_weight,
)
from repowise.core.report.remediation.backlog_links import dependency_edges, is_open
from repowise.core.report.remediation.backlog_package import quick_wins, refresh_package
from repowise.core.report.remediation.finding_precision import (
    FindingPrecision,
    load_finding_precision,
)
from repowise.core.report.remediation.member import MemberEvidence, read_member_evidence
from repowise.core.report.remediation.model import (
    DISPOSITIONS,
    PHASES,
    REMEDIATION_KIND,
    REMEDIATION_SCHEMA_VERSION,
    Package,
    Unit,
    validate,
)
from repowise.core.report.remediation.seams import Sizer, remediation_sizers


class RemediationError(ValueError):
    """The built (or given) document does not match the remediation shape."""


def resolve_sizer(name: str | None, sizing: Path | None) -> tuple[str, Sizer]:
    """``(name, sizer)``: *name*, else the profile's ``sizer:`` key, else the default.

    Raises ``KeyError`` naming the registered sizers when none matches.
    """
    if name is None and sizing is not None:
        data = yaml.safe_load(Path(sizing).read_text(encoding="utf-8")) or {}
        name = data.get("sizer") if isinstance(data, dict) else None
    name = name or remediation_sizers.default
    return str(name), remediation_sizers.get(name)


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------


def _dispositions(
    members: list[MemberEvidence], overrides: Mapping[str, str]
) -> dict[tuple[str, str | None], str]:
    from repowise.core.report.remediation.portfolio import (
        assign_dispositions,
        component_dispositions,
    )

    open_units = {m.alias: sum(u.get("status", "open") == "open" for u in m.units) for m in members}
    assign_dispositions([m.row for m in members], overrides, open_units)
    out: dict[tuple[str, str | None], str] = {}
    for m in members:
        if m.row.get("disposition"):
            out[(m.alias, None)] = m.row["disposition"]
        for comp, got in component_dispositions(m.alias, m.axes, overrides).items():
            if got["disposition"]:
                out[(m.alias, comp)] = got["disposition"]
    return out


def _cycle_files(units: list[Unit]) -> dict[str, frozenset[str]]:
    """Per repo, the files a Break Cycle unit names: the files known to sit in a cycle.

    Ceiling: a cycle with no Break Cycle plan is not seen, so a split inside
    it gets no ``dep.cycle_before_split`` edge (there is no package to wait for).
    """
    out: dict[str, set[str]] = {}
    for unit in units:
        if unit["kind"] == "break_cycle":
            out.setdefault(unit["repo"], set()).update(
                loc["path"] for loc in unit["locations"] if loc.get("path")
            )
    return {repo: frozenset(paths) for repo, paths in out.items()}


def _context(
    members: list[MemberEvidence], units: list[Unit], profile: Mapping[str, Any]
) -> BacklogContext:
    criticality: dict = {}
    teams: dict = {}
    for m in members:
        criticality.update(m.criticality)
        teams.update(m.owner_teams)
    return BacklogContext(
        criticality=criticality,
        owner_teams=teams,
        dispositions=_dispositions(members, profile.get("disposition_overrides") or {}),
        cycle_files=_cycle_files(units),
        co_change={m.alias: m.co_change for m in members},
        imports={m.alias: m.imports for m in members},
        phase_overrides=profile.get("phase_overrides") or {},
    )


def _grouping(units: list[Unit], profile: Mapping[str, Any]) -> Mapping[str, float]:
    """The profile's limits, else hours when the sizer wrote any, else size points."""
    if profile.get("grouping"):
        return profile["grouping"]
    return DEFAULT_GROUPING_HOURS if any(map(_has_hours, units)) else DEFAULT_GROUPING_POINTS


def _has_hours(unit: Unit) -> bool:
    return bool((unit.get("effort") or {}).get("hours"))


def _weigher(units: list[Unit]) -> Callable[[Unit], float]:
    """:func:`unit_weight` in one measure for the run: hours when the sizer wrote any.

    A unit the sizer left without hours then weighs its size points at the
    run's own hours per point. Only grouping and shares read that weight: the
    unit's ``effort`` stays empty.
    """
    sized = [u for u in units if _has_hours(u)]
    points = sum(EFFORT_WEIGHT[u["size"]["bucket"]] for u in sized)
    rate = sum(unit_weight(u) for u in sized) / points if points else 1.0

    def weigh(unit: Unit) -> float:
        return unit_weight(unit) if _has_hours(unit) else unit_weight(unit) * rate

    return weigh


def _relink(packages: list[Package], units: list[Unit], new: set[str], ctx: BacklogContext) -> None:
    """Dependencies of the *new* packages over every package, then phases settled.

    A frozen package keeps the edges the baseline gave it; a new package can
    depend on a frozen one (a live secret in a baseline package, say), and is
    never placed in an earlier phase than what it depends on.
    """
    pkg_of = {u: p["id"] for p in packages for u in p["units"]}
    sold = [u for u in units if u["id"] in pkg_of and is_open(u)]
    edges = dependency_edges(sold, pkg_of, ctx.cycle_files, sources=new)
    for pkg in packages:
        if pkg["id"] in new:
            pkg["depends_on"] = edges.get(pkg["id"], [])
    deps = {p["id"]: p["depends_on"] for p in packages}
    phases = settle_phases({p["id"]: p["phase"] for p in packages}, deps)
    for pkg in packages:
        pkg["phase"] = phases[pkg["id"]]


def _freeze(
    baseline: Mapping[str, Any], units: list[Unit], payoff: Any, weight: Callable[[Unit], float]
) -> tuple[list[Package], list[Unit]]:
    """Baseline packages over the open units of this run, and the units left over."""
    from repowise.core.report.remediation.delta import freeze_packages, relocations

    moved = relocations(baseline.get("units") or (), units, payoff=payoff)
    frozen, fresh = freeze_packages(baseline, units, relocated=moved)
    by_id = {u["id"]: u for u in units}
    packages = [
        refresh_package(
            cast(Package, pkg), [by_id[u] for u in pkg["units"] if is_open(by_id[u])], weight
        )
        for pkg in frozen
    ]
    return packages, cast(list[Unit], fresh)


def _plan_against_baseline(
    units: list[Unit],
    baseline: Mapping[str, Any],
    *,
    context: BacklogContext,
    grouping: Mapping[str, float],
    weight: Callable[[Unit], float],
    payoff: Any,
) -> Backlog:
    """Baseline packages frozen over *units*; new units planned into ``-r<k>`` packages.

    *units* are linked already (:func:`link_tests_first`), so a new unit whose
    test unit sits in a frozen package waits for that package.
    """
    from repowise.core.report.remediation.delta import run_number

    frozen, fresh = _freeze(baseline, units, payoff, weight)
    suffix = f"-r{run_number(baseline) + 1}"
    # A profile names a new package by the id the report printed, suffix included.
    asked = {pid.removesuffix(suffix): phase for pid, phase in context.phase_overrides.items()}
    planned = plan_backlog(
        fresh,
        context=replace(context, phase_overrides=asked),
        grouping=grouping,
        weight=weight,
        linked=True,
    )
    new: list[Package] = [{**p, "id": p["id"] + suffix} for p in planned.packages]
    packages = [*frozen, *new]
    _relink(packages, units, {p["id"] for p in new}, context)
    wins = quick_wins([u for u in units if is_open(u)])
    return Backlog(units, packages, wins, roadmap(packages))


def _size_packages(
    packages: list[Package], units: list[Unit], sizer: Sizer, profile: dict[str, Any]
) -> None:
    by_id = {u["id"]: u for u in units}
    for pkg in packages:
        if not pkg["units"]:
            continue  # a closed baseline package: no work left, so no setup either
        members = [cast(dict[str, Any], by_id[u]) for u in pkg["units"]]
        extra = sizer.size_package(cast(dict[str, Any], pkg), members, profile)
        cast(dict[str, Any], pkg["effort"]).update(extra)


def _backlog_column(alias: str, backlog: Backlog) -> dict[str, Any]:
    packages = [p for p in backlog.packages if p["repo"] == alias and p["units"]]
    sold = [u for u in backlog.units if u["repo"] == alias and is_open(u)]
    out: dict[str, Any] = {
        "units": len(sold),
        "packages": len(packages),
        "size_points": sum(p["effort"]["size_points"] for p in packages),
    }
    hours = sum_hours([p["effort"]["hours"] for p in packages if p["effort"].get("hours")])
    if hours:
        out["hours"] = hours
    return out


# ---------------------------------------------------------------------------
# The document
# ---------------------------------------------------------------------------


def _observations(members: list[MemberEvidence]) -> dict[str, Any]:
    counts: Counter[str] = Counter()
    items: list[dict[str, Any]] = []
    for m in members:
        counts.update(m.observations["counts"])
        items += m.observations["items"]
    return {"counts": dict(sorted(counts.items())), "items": items}


def _per_repo(members: list[MemberEvidence], reader: str, missing: Any) -> Any:
    """``(repo, key) -> answer`` from each member's *reader*; *missing* for a repo with none."""
    readers = {m.alias: getattr(m, reader) for m in members}

    def answer(repo: str, key: str) -> Any:
        fn = readers.get(repo)
        return fn(repo, key) if fn is not None else missing

    return answer


def _delta(
    baseline: Mapping[str, Any], document: dict[str, Any], members: list[MemberEvidence]
) -> dict[str, Any]:
    from repowise.core.report.remediation.delta import compute_delta

    return compute_delta(
        baseline,
        document,
        file_state=_per_repo(members, "file_state", "not_indexed"),
        payoff=_per_repo(members, "payoff", None),
        file_changed=_per_repo(members, "file_changed", None),
        referenced=_per_repo(members, "referenced", []),
    )


def check_document(document: Any) -> None:
    """Raise :class:`RemediationError` listing every shape error in *document*."""
    if not isinstance(document, Mapping):
        raise RemediationError("not a valid remediation document: the top level is not an object")
    try:
        errors = validate(dict(document))
        for key in ("repos", "sections", "roadmap"):  # read by the renderers, not by validate
            if not all(isinstance(row, Mapping) for row in document.get(key) or ()):
                errors.append(f"{key}: an entry is not an object")
    except (AttributeError, TypeError) as exc:  # a list or a field of the wrong type
        errors = [f"malformed field ({exc})"]
    if errors:
        shown = "; ".join(errors[:10])
        more = f" (and {len(errors) - 10} more)" if len(errors) > 10 else ""
        raise RemediationError(f"not a valid remediation document: {shown}{more}")


async def _read_all(
    members: Sequence[tuple[str | None, Path]],
    read: Callable[[ReportContext], Awaitable[MemberEvidence]],
    contexts: Mapping[Path, Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[MemberEvidence]]:
    from repowise.core.report.estate import read_member

    entries: list[dict[str, Any]] = []
    found: list[MemberEvidence] = []
    for alias, root in members:
        root = Path(root)
        entry, ev = await read_member(alias or root.name, root, read, **contexts.get(root, {}))
        entries.append(ev.entry if ev is not None else entry)
        if ev is not None:
            found.append(ev)
    return entries, found


def _check_overrides(profile: Mapping[str, Any]) -> None:
    for key, allowed in (("phase_overrides", PHASES), ("disposition_overrides", DISPOSITIONS)):
        overrides = profile.get(key) or {}
        if not isinstance(overrides, Mapping):
            raise ValueError(f"{key}: expected a mapping, got {type(overrides).__name__}")
        for name, value in overrides.items():
            if value not in list(allowed):
                raise ValueError(f"{key}: {name}: {value!r} is not one of {list(allowed)}")


def load_profile(sizer: str | None, sizing: Path | None) -> tuple[Sizer, dict[str, Any]]:
    """The sizer and its loaded profile. A profile that cannot be read raises
    :class:`RemediationError`; an unknown sizer raises ``KeyError``."""
    try:
        _, chosen = resolve_sizer(sizer, sizing)
        profile = chosen.load(sizing)
        _check_overrides(profile)
        return chosen, profile
    except (OSError, ValueError, yaml.YAMLError) as exc:
        name = Path(sizing).name if sizing else "the sizing profile"
        raise RemediationError(f"{name}: {exc}") from exc


def _still_referenced(
    baseline: Mapping[str, Any], units: list[Unit], read: list[MemberEvidence]
) -> list[Unit]:
    """Baseline units whose file was deleted while other files still import it.

    The work is not done: the deletion left references to remove (or the file to
    restore). The unit stays open in its baseline package, with that as its step,
    so the roadmap, the totals and the delta (which reads it as ``open``) agree.
    """
    referenced = _per_repo(read, "referenced", [])
    here = {u["id"] for u in units}
    out: list[Unit] = []
    for old in baseline.get("units") or ():
        path = ((old.get("locations") or [{}])[0]).get("path")
        if old["id"] in here or old.get("status", "open") != "open" or not path:
            continue
        users = referenced(old["repo"], path) or []
        if not users:
            continue
        more = f" and {len(users) - 1} more" if len(users) > 1 else ""
        out.append(
            cast(
                Unit,
                {
                    **old,
                    "facts": {
                        **old["facts"],
                        "extra": {
                            **(old["facts"].get("extra") or {}),
                            "still_referenced_from": users,
                        },
                    },
                    "first_step": f"Remove the references to {path} left in {users[0]}{more}, "
                    "or restore the file",
                    "risk_if_not_done": [
                        f"{path} was deleted, still referenced from {users[0]}{more}"
                    ],
                },
            )
        )
    return out


def _plan(
    read: list[MemberEvidence],
    sizer: Sizer,
    profile: dict[str, Any],
    baseline: Mapping[str, Any] | None,
) -> Backlog:
    """Units linked and sized, planned (against *baseline* when given), packages sized."""
    units = [u for m in read for u in m.units]
    if baseline is not None:
        units += _still_referenced(baseline, units, read)
    units = link_tests_first(units)
    for unit in units:
        unit["effort"] = cast(Any, sizer.size_unit(cast(dict[str, Any], unit), profile))
    context = _context(read, units, profile)
    grouping, weight = _grouping(units, profile), _weigher(units)
    if baseline is None:
        backlog = plan_backlog(
            units, context=context, grouping=grouping, weight=weight, linked=True
        )
    else:
        payoff = _per_repo(read, "payoff", None)
        backlog = _plan_against_baseline(
            units, baseline, context=context, grouping=grouping, weight=weight, payoff=payoff
        )
    _size_packages(backlog.packages, backlog.units, sizer, profile)
    cap = grouping.get("max_package", DEFAULT_GROUPING_POINTS["max_package"])
    annotate_packages(
        backlog.packages, backlog.units, context=context, max_package=cap, weight=weight
    )
    for m in read:
        m.row["backlog"] = _backlog_column(m.alias, backlog)
    return backlog


def _document(
    scope: Mapping[str, Any],
    client: str | None,
    entries: list[dict[str, Any]],
    read: list[MemberEvidence],
    backlog: Backlog,
    sizing: dict[str, Any],
    precision: FindingPrecision,
    generated_at: datetime | None,
) -> dict[str, Any]:
    from repowise.core import __version__
    from repowise.core.events.snapshot import current_stamp
    from repowise.core.report.build import NOTICE

    return {
        "schema_version": REMEDIATION_SCHEMA_VERSION,
        "kind": REMEDIATION_KIND,
        "generated_at": (generated_at or datetime.now(UTC)).replace(microsecond=0).isoformat(),
        "generator": {"name": "repowise", "version": __version__, "stamp": current_stamp()},
        "scope": dict(scope),
        "client": client,
        "notice": NOTICE,
        "repos": entries,
        "portfolio": [m.row for m in read],
        "units": backlog.units,
        "observations": _observations(read),
        "packages": backlog.packages,
        "quick_wins": backlog.quick_wins,
        "roadmap": roadmap(backlog.packages),
        "sizing": sizing,
        "finding_precision": precision.summary(),
        "coverage": {"repos": {m.alias: m.coverage for m in read}},
        "sections": [s for m in read for s in m.sections],
        "delta": None,
    }


async def build_remediation(
    members: Sequence[tuple[str | None, Path]],
    scope: Mapping[str, Any],
    *,
    sizer: str | None = None,
    sizing: Path | None = None,
    client: str | None = None,
    include_observations: bool = False,
    baseline: Mapping[str, Any] | None = None,
    contexts: Mapping[Path, Mapping[str, Any]] | None = None,
    finding_precision: FindingPrecision | None = None,
    generated_at: datetime | None = None,
) -> dict[str, Any]:
    """The remediation document over *members* (``(alias, repo root)`` pairs).

    *scope* is ``{"kind": "repo"|"workspace", "name": ...}``. *sizer* names a
    registered ``remediation-sizer`` (default: the one *sizing* names, else
    ``buckets``); *sizing* is the profile path handed to its ``load``.
    *baseline* is an earlier document: its packages are kept and a ``delta``
    block is added. *contexts* maps a member root to extra
    :class:`ReportContext` arguments (``cross_repo`` for a workspace member).
    Raises :class:`RemediationError` when the profile cannot be read or the
    result (or *baseline*) does not validate, ``KeyError`` for an unknown sizer.
    """
    if baseline is not None:
        check_document(baseline)
    chosen, profile = load_profile(sizer, sizing)
    table = finding_precision or load_finding_precision()

    def read(ctx: ReportContext) -> Awaitable[MemberEvidence]:
        return read_member_evidence(
            ctx, table, include_observations=include_observations, baseline=baseline
        )

    entries, found = await _read_all(members, read, contexts or {})
    backlog = _plan(found, chosen, profile, baseline)
    document = _document(
        scope, client, entries, found, backlog, chosen.describe(profile), table, generated_at
    )
    if baseline is not None:
        document["delta"] = _delta(baseline, document, found)
    check_document(document)
    return document


__all__ = [
    "RemediationError",
    "build_remediation",
    "check_document",
    "load_profile",
    "resolve_sizer",
]
