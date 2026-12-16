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
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from repowise.core.report.remediation.backlog import (
    DEFAULT_GROUPING_HOURS,
    DEFAULT_GROUPING_POINTS,
    Backlog,
    BacklogContext,
    link_tests_first,
    plan_backlog,
    roadmap,
    unit_weight,
)
from repowise.core.report.remediation.backlog_links import is_open
from repowise.core.report.remediation.backlog_package import package_effort, quick_wins
from repowise.core.report.remediation.finding_precision import (
    FindingPrecision,
    load_finding_precision,
)
from repowise.core.report.remediation.member import MemberEvidence, read_member_evidence
from repowise.core.report.remediation.model import (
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

    assign_dispositions([m.row for m in members], overrides)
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
        phase_overrides=profile.get("phase_overrides") or {},
    )


def _grouping(units: list[Unit], profile: Mapping[str, Any]) -> Mapping[str, float]:
    """The profile's limits, else hours when the sizer wrote any, else size points."""
    if profile.get("grouping"):
        return profile["grouping"]
    sized = any(u.get("effort") for u in units)
    return DEFAULT_GROUPING_HOURS if sized else DEFAULT_GROUPING_POINTS


def _rerun_suffix(backlog: Backlog, run: int, held: set[str], taken: set[str]) -> list[Package]:
    """*backlog*'s packages renamed ``-r<run>``, without units a frozen package holds.

    A package left empty is dropped with the edges to it.
    """
    rename = {p["id"]: f"{p['id']}-r{run}" for p in backlog.packages}
    kept: list[Package] = []
    for pkg in backlog.packages:
        units = [u for u in pkg["units"] if u not in held]
        if units:
            kept.append({**pkg, "id": rename[pkg["id"]], "units": units})
    live = {p["id"] for p in kept} | taken
    for pkg in kept:
        pkg["depends_on"] = [
            {**d, "package": rename.get(d["package"], d["package"])}
            for d in pkg["depends_on"]
            if rename.get(d["package"], d["package"]) in live
        ]
    return kept


def _plan_against_baseline(
    units: list[Unit],
    baseline: Mapping[str, Any],
    *,
    context: BacklogContext,
    grouping: Mapping[str, float],
    payoff: Any,
) -> Backlog:
    """Baseline packages frozen over *units*; new units planned into ``-r<k>`` packages."""
    from repowise.core.report.remediation.delta import freeze_packages, relocations, run_number

    moved = relocations(baseline.get("units") or (), units, payoff=payoff)
    frozen, fresh = freeze_packages(baseline, units, relocated=moved)
    by_id = {u["id"]: u for u in units}
    for pkg in frozen:
        pkg["effort"] = package_effort([by_id[u] for u in pkg["units"]])
    planned = plan_backlog(
        fresh,
        context=context,
        grouping=grouping,
        weight=unit_weight,  # type: ignore[arg-type]
    )
    held = {u for p in frozen for u in p["units"]}
    taken = {p["id"] for p in frozen}
    new = _rerun_suffix(planned, run_number(baseline) + 1, held, taken)
    all_units = list({u["id"]: u for u in [*units, *planned.units]}.values())
    wins = quick_wins([u for u in all_units if is_open(u)])
    packages = [*frozen, *new]  # type: ignore[list-item]
    return Backlog(all_units, packages, wins, roadmap(packages))


def _size_packages(
    packages: list[Package], units: list[Unit], sizer: Sizer, profile: dict[str, Any]
) -> None:
    by_id = {u["id"]: u for u in units}
    for pkg in packages:
        extra = sizer.size_package(
            dict(pkg),
            [dict(by_id[u]) for u in pkg["units"]],
            profile,  # type: ignore[arg-type]
        )
        pkg["effort"].update(extra)  # type: ignore[typeddict-item]


def _backlog_column(alias: str, backlog: Backlog) -> dict[str, Any]:
    packages = [p for p in backlog.packages if p["repo"] == alias]
    sold = [u for u in backlog.units if u["repo"] == alias and is_open(u)]
    out: dict[str, Any] = {
        "units": len(sold),
        "packages": len(packages),
        "size_points": sum(p["effort"]["size_points"] for p in packages),
    }
    hours = [p["effort"]["hours"] for p in packages if p["effort"].get("hours")]
    if hours:
        out["hours"] = [round(sum(h[i] for h in hours), 1) for i in range(3)]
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
    )


def check_document(document: Mapping[str, Any]) -> None:
    """Raise :class:`RemediationError` listing every shape error in *document*."""
    errors = validate(dict(document))
    if errors:
        shown = "; ".join(errors[:10])
        more = f" (and {len(errors) - 10} more)" if len(errors) > 10 else ""
        raise RemediationError(f"not a valid remediation document: {shown}{more}")


async def _read_all(
    members: Sequence[tuple[str | None, Path]],
    finding_precision: FindingPrecision,
    include_observations: bool,
    baseline: Mapping[str, Any] | None,
) -> tuple[list[dict[str, Any]], list[MemberEvidence]]:
    from repowise.core.report.estate import read_member

    entries: list[dict[str, Any]] = []
    read: list[MemberEvidence] = []
    for alias, root in members:
        name = alias or Path(root).name
        entry, ev = await read_member(
            name,
            Path(root),
            lambda ctx: read_member_evidence(
                ctx,
                finding_precision,
                include_observations=include_observations,
                baseline=baseline,
            ),
        )
        entries.append(ev.entry if ev is not None else entry)
        if ev is not None:
            read.append(ev)
    return entries, read


async def build_remediation(
    members: Sequence[tuple[str | None, Path]],
    scope: Mapping[str, Any],
    *,
    sizer: str | None = None,
    sizing: Path | None = None,
    client: str | None = None,
    include_observations: bool = False,
    baseline: Mapping[str, Any] | None = None,
    finding_precision: FindingPrecision | None = None,
    generated_at: datetime | None = None,
) -> dict[str, Any]:
    """The remediation document over *members* (``(alias, repo root)`` pairs).

    *scope* is ``{"kind": "repo"|"workspace", "name": ...}``. *sizer* names a
    registered ``remediation-sizer`` (default: the one *sizing* names, else
    ``buckets``); *sizing* is the profile path handed to its ``load``.
    *baseline* is an earlier document: its packages are kept and a ``delta``
    block is added. Raises :class:`RemediationError` when the result (or
    *baseline*) does not validate, ``KeyError`` for an unknown sizer.
    """
    from repowise.core import __version__
    from repowise.core.events.snapshot import current_stamp
    from repowise.core.report.build import NOTICE

    if baseline is not None:
        check_document(baseline)
    _, chosen = resolve_sizer(sizer, sizing)
    profile = chosen.load(sizing)
    table = finding_precision or load_finding_precision()
    entries, read = await _read_all(members, table, include_observations, baseline)

    units = link_tests_first([u for m in read for u in m.units])
    for unit in units:
        unit["effort"] = chosen.size_unit(dict(unit), profile)  # type: ignore[typeddict-item]
    context = _context(read, units, profile)
    grouping = _grouping(units, profile)
    if baseline is not None:
        backlog = _plan_against_baseline(
            units,
            baseline,
            context=context,
            grouping=grouping,
            payoff=_per_repo(read, "payoff", None),
        )
    else:
        backlog = plan_backlog(units, context=context, grouping=grouping, weight=unit_weight)
    _size_packages(backlog.packages, backlog.units, chosen, profile)
    for m in read:
        m.row["backlog"] = _backlog_column(m.alias, backlog)

    document: dict[str, Any] = {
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
        "sizing": chosen.describe(profile),
        "finding_precision": table.summary(),
        "coverage": {"repos": {m.alias: m.coverage for m in read}},
        "sections": [s for m in read for s in m.sections],
        "delta": None,
    }
    if baseline is not None:
        document["delta"] = _delta(baseline, document, read)
    check_document(document)
    return document


__all__ = ["RemediationError", "build_remediation", "check_document", "resolve_sizer"]
