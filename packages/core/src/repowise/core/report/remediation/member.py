"""What the remediation report reads from one member's index, once, while it is open.

:func:`read_member_evidence` runs every index read the document needs for one
repository (units, portfolio row, component axes, index coverage, the
per-repo report sections, declared owner teams and criticality, co-change
pairs, and the delta's readers when a baseline is given) and returns plain
data, so the index can close before the estate is planned.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from repowise.core.report.model import ReportContext
from repowise.core.report.remediation.finding_precision import FindingPrecision
from repowise.core.report.remediation.model import Observations, PortfolioRow, Unit

#: The existing report sections a remediation document carries per repo
#: (section 7 of the document). Index coverage has its own block.
DETAIL_SECTIONS = ("components", "hotspots", "bus-factor", "test-reach", "dead-code")

Key = tuple[str, str | None]


@dataclass
class MemberEvidence:
    """One indexed member's reads. ``alias`` is the name every unit and row carries."""

    alias: str
    entry: dict[str, Any]
    sections: list[dict[str, Any]]
    units: list[Unit]
    observations: Observations
    row: PortfolioRow
    axes: list[dict[str, Any]]
    coverage: dict[str, Any]
    criticality: dict[Key, str] = field(default_factory=dict)
    owner_teams: dict[Key, str] = field(default_factory=dict)
    co_change: list[tuple[str, str]] = field(default_factory=list)
    imports: list[tuple[str, str]] = field(default_factory=list)
    #: The delta's index readers for this repo (``None`` without a baseline).
    file_state: Callable[[str, str], Any] | None = None
    payoff: Callable[[str, str], Any] | None = None
    file_changed: Callable[[str, str], Any] | None = None
    referenced: Callable[[str, str], Any] | None = None


def detail_sections() -> list[tuple[str, Any]]:
    from repowise.core.report.build import available_sections

    return [(n, s) for n, s in available_sections("assessment") if n in DETAIL_SECTIONS]


def _declared(alias: str, components: list[Any]) -> tuple[dict[Key, str], dict[Key, str]]:
    """Declared criticality and owner team per ``(alias, component)``.

    A Backstage owner ref is read as ``ownership`` reads it: a ``user:`` ref
    is a person and is never named. Ceiling: CODEOWNERS and ``teams.yaml``
    owners are not read here; a component they cover has no owner team.
    """
    from repowise.core.ownership.directory import DeclaredOwnership

    refs = DeclaredOwnership()
    criticality: dict[Key, str] = {}
    teams: dict[Key, str] = {}
    for comp in components:
        if comp.criticality:
            criticality[(alias, comp.name)] = comp.criticality
        ref = refs.from_backstage(comp.owner) if comp.owner else None
        if ref is not None and ref.kind == "team":
            teams[(alias, comp.name)] = ref.name
    return criticality, teams


async def _co_change(ctx: ReportContext, paths: set[str]) -> list[tuple[str, str]]:
    """File pairs that change together, over the files *paths* names."""
    if not paths:
        return []
    from sqlalchemy import select

    from repowise.core.co_change import parse_partners
    from repowise.core.persistence.models import GitMetadata

    result = await ctx.session.execute(
        select(GitMetadata.file_path, GitMetadata.co_change_partners_json).where(
            GitMetadata.repository_id == ctx.repository_id, GitMetadata.file_path.in_(paths)
        )
    )
    return sorted(
        (path, partner.file_path)
        for path, raw in result.all()
        for partner in parse_partners(raw)
        if partner.file_path in paths
    )


async def _imports(ctx: ReportContext, paths: set[str]) -> list[tuple[str, str]]:
    """``(importer, imported)`` file pairs among *paths*, from the stored import graph."""
    if len(paths) < 2:
        return []
    from sqlalchemy import select

    from repowise.core.persistence.models import GraphEdge as E

    result = await ctx.session.execute(
        select(E.source_node_id, E.target_node_id).where(
            E.repository_id == ctx.repository_id,
            E.edge_type == "imports",
            E.source_node_id.in_(paths),
            E.target_node_id.in_(paths),
        )
    )
    return sorted({(src, dst) for src, dst in result.all() if src != dst})


def _inputs(coverage: Mapping[str, Any]) -> dict[str, bool]:
    """What the delta compares per repo: a coverage report ingested, an advisory file imported."""
    return {
        "coverage": bool((coverage.get("coverage_report") or {}).get("ingested")),
        "advisories": bool((coverage.get("advisories") or {}).get("imported")),
    }


async def _delta_readers(ev: MemberEvidence, ctx: ReportContext, baseline: Mapping) -> None:
    from repowise.core.report.remediation.delta import (
        changed_since_baseline,
        index_file_states,
        index_plan_payoffs,
        index_references,
    )

    contexts = {ev.alias: ctx}
    ev.file_state = await index_file_states(contexts)
    ev.payoff = await index_plan_payoffs(contexts)
    ev.file_changed = changed_since_baseline(contexts, baseline)
    ev.referenced = await index_references(contexts)


async def read_member_evidence(
    ctx: ReportContext,
    finding_precision: FindingPrecision,
    *,
    include_observations: bool = False,
    baseline: Mapping[str, Any] | None = None,
) -> MemberEvidence:
    """Every read of *ctx*'s repository the remediation document needs."""
    from repowise.core.report.build import collect_repo
    from repowise.core.report.remediation.portfolio import (
        component_axes,
        coverage_for,
        portfolio_row,
    )
    from repowise.core.report.remediation.units import collect_units

    alias = ctx.alias or ctx.repo_root.name
    entry, sections = await collect_repo(ctx, detail_sections())
    units, observations = await collect_units(
        ctx, finding_precision, include_observations=include_observations
    )
    coverage = await coverage_for(ctx)
    entry["inputs"] = _inputs(coverage)
    found = await ctx.components()
    criticality, teams = _declared(alias, found.resolved.components)
    paths = {loc["path"] for u in units for loc in u["locations"] if loc.get("path")}
    ev = MemberEvidence(
        alias=alias,
        entry=entry,
        sections=sections,
        units=units,
        observations=observations,
        row=await portfolio_row(ctx),
        axes=await component_axes(ctx),
        coverage=coverage,
        criticality=criticality,
        owner_teams=teams,
        co_change=await _co_change(ctx, paths),
        imports=await _imports(ctx, paths),
    )
    if baseline is not None:
        await _delta_readers(ev, ctx, baseline)
    return ev


__all__ = ["DETAIL_SECTIONS", "MemberEvidence", "detail_sections", "read_member_evidence"]
