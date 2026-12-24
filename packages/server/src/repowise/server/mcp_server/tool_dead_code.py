"""MCP Tool 7: get_dead_code — tiered refactor plan for unused code."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from sqlalchemy import select

from repowise.core.analysis.dead_code.models import DeadCodeKind
from repowise.core.analysis.dead_code.risk_factors import RISK_CAP_CONFIDENCE
from repowise.core.analysis.dead_code.serving import (
    TIER_FLOORS,
    FindingFilters,
    apply_filters,
    build_summary,
    build_tiers,
    compute_impact,
    coverage_line,
    dead_code_finding_id,
    excluded_kinds,
    judged_split,
    merge_summary_counts,
    not_judged_text,
    rollup_by_directory,
    rollup_by_owner,
    serialize_finding,
    serve_findings,
    split_production,
    summary_counts,
)
from repowise.core.analysis.finding_registry import excluded_types, is_shown, served_previews
from repowise.core.components.store import dead_code_failed
from repowise.core.persistence.crud import get_dead_code_findings
from repowise.core.persistence.crud.analysis.dead_code import (
    finding_origins,
    production_languages,
)
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import GitMetadata, GraphNode
from repowise.core.registry import mcp_tool_registry as mcp
from repowise.server.mcp_server._argument_shapes import numeric_argument
from repowise.server.mcp_server._basis import RESOLVED_NOTE, call_resolution_bases
from repowise.server.mcp_server._budget import OmissionCollector
from repowise.server.mcp_server._federation import Federation, merge_findings
from repowise.server.mcp_server._helpers import (
    _cross_repo_cut,
    _get_exclude_spec,
    _get_repo,
    _is_workspace_mode,
    _resolve_repo_context,
    attach_ignored_arguments,
    filter_rows_by_attr,
    resolve_enum_argument,
)
from repowise.server.mcp_server._index_state import index_state_key
from repowise.server.mcp_server._meta import build_meta as _build_meta
from repowise.server.mcp_server._savings.interaction import error_reply


async def _get_dead_code_all_repos(
    filters: FindingFilters,
    limit: int,
    tier: str | None,
    apply_limit_note: Callable[[dict[str, Any]], None],
) -> dict:
    """Aggregate dead-code findings across every repo in the workspace."""

    async def _one_repo(
        ctx: Any,
    ) -> tuple[list[dict], dict[str, Any], dict, dict, dict[str, int], bool, dict[str, int]]:
        async with get_session(ctx.session_factory) as session:
            repository = await _get_repo(session)
            failed = await dead_code_failed(session, repository.id)
            repo_findings = filter_rows_by_attr(
                await get_dead_code_findings(session, repository.id, include_withheld=True),
                "file_path",
                _get_exclude_spec(ctx.path),
            )
            repo_findings, withheld = filters.split_withheld(repo_findings)
            repo_findings, gated = filters.split_gated(repo_findings)
            origins = await finding_origins(session, repository.id, repo_findings)
            not_judged = judged_split(await production_languages(session, repository.id))[1]
        served, outside = split_production(
            serve_findings(repo_findings, **_cross_repo_cut(ctx.alias)), origins
        )
        serialized = [
            serialize_finding(f, repository=ctx.alias) for f in apply_filters(served, filters)
        ]
        return serialized, summary_counts(served), withheld, gated, outside, failed, not_judged

    fed = Federation()
    answered = await fed.run(_one_repo)
    merged_findings = merge_findings((ctx.alias, part[0]) for ctx, part in answered)
    merged_withheld: dict[str, dict] = {}
    merged_gated: dict[str, dict] = {}
    merged_outside: dict[str, int] = {}
    merged_not_judged: dict[str, int] = {}
    for _, (_, _, withheld, gated, outside, _, not_judged) in answered:
        for into, held in ((merged_withheld, withheld), (merged_gated, gated)):
            for name, entry in held.items():
                merged = into.setdefault(name, {**entry, "count": 0})
                merged["count"] += entry["count"]
        for origin, count in outside.items():
            merged_outside[origin] = merged_outside.get(origin, 0) + count
        for language, files in not_judged.items():
            merged_not_judged[language] = merged_not_judged.get(language, 0) + files

    summary = build_summary(
        merge_summary_counts([part[1] for _, part in answered]),
        len(merged_findings),
        filters,
        merged_withheld,
        merged_gated,
        merged_outside,
    )
    if merged_not_judged:
        summary["not_judged"] = merged_not_judged
    tiers = build_tiers(merged_findings, limit, tier)
    _drop_empty_tier_descriptions(tiers)

    unfinished = [ctx.alias for ctx, part in answered if part[5]]
    result_ws: dict[str, Any] = {
        "headline": _headline(summary, tiers, unfinished=unfinished),
        "workspace": True,
        "summary": summary,
        "tiers": tiers,
        "impact": compute_impact(tiers),
    }
    apply_limit_note(result_ws)
    result_ws["_meta"] = _build_meta()
    _attach_preview(result_ws)
    fed.annotate(result_ws, merged_findings)
    return result_ws


# The four kinds the analyzer writes, taken from the enum it writes them with
# rather than re-listed here, so a fifth kind never reads as a caller's typo.
_DEAD_CODE_KINDS = frozenset(k.value for k in DeadCodeKind)


async def _load_git_meta_map(session: Any, repository_id: Any, findings: list) -> dict[str, Any]:
    """Load git metadata keyed by file path for the given findings."""
    finding_paths = list({f.file_path for f in findings})
    if not finding_paths:
        return {}
    git_res = await session.execute(
        select(GitMetadata).where(
            GitMetadata.repository_id == repository_id,
            GitMetadata.file_path.in_(finding_paths),
        )
    )
    return {g.file_path: g for g in git_res.scalars().all()}


def _resolve_min_confidence(value: float | str, ignored: list[dict[str, Any]]) -> float:
    """Resolve ``min_confidence`` to a float, accepting this tool's tier names.

    The response is organised by ``high`` / ``medium`` / ``low`` and each tier
    description states its band, so those are the words a caller reaches for;
    the parameter used to reject them outright (#1496). A numeric string is
    accepted too, because widening the annotation to ``float | str`` is what
    lets one through in the first place.
    """
    if isinstance(value, bool) or not isinstance(value, str):
        return float(value)
    name = value.strip()
    if name in TIER_FLOORS:
        return TIER_FLOORS[name]
    try:
        return float(name)
    except ValueError:
        resolve_enum_argument(name, TIER_FLOORS, argument="min_confidence", ignored=ignored)
        return RISK_CAP_CONFIDENCE


#: Findings per tier when ``limit`` is not passed, or spells no number.
DEFAULT_LIMIT_PER_TIER = 10


@mcp.tool(surface_order=100, artifact_type="dead_code", presentation="dead_code", evidence_basis="inferred")
async def get_dead_code(
    repo: str | None = None,
    kind: str | None = None,
    min_confidence: float | str = RISK_CAP_CONFIDENCE,
    safe_only: bool = False,
    limit: int = DEFAULT_LIMIT_PER_TIER,
    tier: str | None = None,
    directory: str | None = None,
    owner: str | None = None,
    group_by: str | None = None,
    include_internals: bool = False,
    include_zombie_packages: bool = True,
    no_unreachable: bool = False,
    no_unused_exports: bool = False,
    finding_id: str | None = None,
    include_unverified: bool = False,
) -> dict:
    """Unused exports, unreachable files, zombie packages — tiered by confidence.

    For a cleanup sweep, not a targeted fix. Production code only; the
    summary counts the rest by origin. Unbound call sites are not counted;
    summary.call_resolution_basis names only languages with 10%+ guessed edges.

    Args:
        kind: unreachable_file | unused_export | unused_internal | unused_method |
            zombie_package.
        min_confidence: default 0.4 (0.7 = cleanup-ready), or a tier name.
        tier: "high" | "medium" | "low".
        safe_only: deletion-ready findings only.
        limit: max findings per tier (up to 25).
        directory, owner: path-prefix or primary-owner filter.
        group_by: "directory" | "owner".
        include_internals: also scan private symbols.
        include_zombie_packages, no_unreachable, no_unused_exports,
            include_unverified: switch finding kinds on or off.
        finding_id: one finding by its ``id``, any status, every field.
        repo: usually omitted.
    """
    # MCP transport rejects payloads above ~25k tokens. A single serialized
    # finding is ~400 chars, so 3 tiers x ~25 findings keeps us under budget
    # with headroom for summary/grouping fields.
    max_per_tier = 25
    # Validated before anything is fetched: an unrecognised kind or tier is
    # dropped rather than filtered on, so the answer is the unfiltered one plus
    # a note, not "No dead code found matching your filters" over 445 findings.
    ignored: list[dict[str, Any]] = []
    requested_limit, unread_limit = numeric_argument(limit, DEFAULT_LIMIT_PER_TIER)
    if unread_limit is not None:
        ignored.append(
            {"argument": "limit", "values": [unread_limit], "default": DEFAULT_LIMIT_PER_TIER}
        )
    limit = min(max(requested_limit, 1), max_per_tier)
    limit_clamped = requested_limit > max_per_tier
    kind = resolve_enum_argument(kind, _DEAD_CODE_KINDS, argument="kind", ignored=ignored)
    tier = resolve_enum_argument(tier, TIER_FLOORS, argument="tier", ignored=ignored)
    confidence_floor = _resolve_min_confidence(min_confidence, ignored)

    filters = FindingFilters(
        kind=kind,
        safe_only=safe_only,
        min_confidence=confidence_floor,
        directory=directory,
        owner=owner,
        excluded_kinds=excluded_kinds(
            no_unreachable=no_unreachable,
            no_unused_exports=no_unused_exports,
            include_internals=include_internals,
            include_zombie_packages=include_zombie_packages,
        ),
        # Naming a kind, or ``include_internals`` for ``unused_internal``, is the
        # explicit request a provisional kind needs; a hidden kind stays out.
        withheld_kinds=excluded_types(
            requested=[k for k in (kind, "unused_internal" if include_internals else None) if k],
            include_provisional=include_unverified,
        ),
        include_unverified=include_unverified,
    )

    def _maybe_limit_note(target: dict[str, Any]) -> None:
        if limit_clamped:
            target["limit_note"] = (
                f"Requested limit={requested_limit} exceeded the MCP transport budget "
                f"and was clamped to {max_per_tier}. Use tier/directory/owner filters "
                "or paginate to see more findings."
            )

    # --- repo="all": aggregate dead code across all repos ---
    if repo == "all":
        if finding_id:
            fed = Federation()
            probes = await fed.run(
                lambda ctx: get_dead_code(
                    repo=ctx.alias if _is_workspace_mode() else None,
                    min_confidence="low",
                    finding_id=finding_id,
                )
            )
            # Workspace order decides between two repos that both claim the id.
            for _, resolved in probes:
                if resolved.get("resolved"):
                    resolved["workspace"] = True
                    return fed.annotate(resolved)
            return fed.annotate(
                {
                    "mode": "finding",
                    "finding_id": finding_id,
                    "finding": None,
                    "resolved": False,
                    "workspace": True,
                    "_meta": _build_meta(),
                }
            )
        result_ws = await _get_dead_code_all_repos(filters, limit, tier, _maybe_limit_note)
        attach_ignored_arguments(result_ws, ignored)
        return result_ws

    # --- Single repo path ---
    ctx = await _resolve_repo_context(repo)
    if finding_id:
        return await _finding_by_id(ctx, finding_id, filters)
    # Findings beyond the per-tier limit are persisted, not silently dropped —
    # the response carries an expandable [repowise#<ref>] marker for them.
    collector = OmissionCollector("get_dead_code", repo_root=ctx.path)
    async with get_session(ctx.session_factory) as session:
        repository = await _get_repo(session)
        failed = await dead_code_failed(session, repository.id)

        # Fetch all open findings for summary computation. Withheld kinds are
        # read too, so the summary can count what it leaves out.
        every_finding = await get_dead_code_findings(session, repository.id, include_withheld=True)
        if directory and not await _knows_directory(session, repository.id, directory, every_finding):
            # Without this, a mistyped directory reads as a clean one.
            return error_reply(
                "not_found",
                {
                    "error": f"No indexed file is under directory {directory!r}.",
                    "hint": "Pass a repository-relative directory, such as 'packages/core'.",
                },
            )
        every_shown_kind, withheld = filters.split_withheld(every_finding)
        all_findings, gated = filters.split_gated(every_shown_kind)
        resolution_basis = await call_resolution_bases(
            session, repository.id, cache_key=index_state_key(repository)
        )
        origins = await finding_origins(session, repository.id, all_findings)
        languages = await production_languages(session, repository.id)

    served, outside = split_production(
        serve_findings(all_findings, **_cross_repo_cut(ctx.alias)), origins
    )
    filtered = apply_filters(served, filters)
    reference_repository = ctx.alias or repository.name
    serialized = [serialize_finding(f, repository=reference_repository) for f in filtered]

    def _keep_overflow(name: str, beyond: list[dict]) -> None:
        collector.add(
            f"{name}-tier findings beyond limit={limit} ({len(beyond)} dropped)",
            "\n".join(json.dumps(f, separators=(",", ":")) for f in beyond),
        )

    tiers = build_tiers(serialized, limit, tier, on_overflow=_keep_overflow)
    counts = summary_counts(served)
    summary = build_summary(counts, len(serialized), filters, withheld, gated, outside)
    _judged, not_judged = judged_split(languages)
    if not_judged:
        summary["not_judged"] = not_judged

    result: dict[str, Any] = {"summary": summary, "tiers": tiers}
    if group_by == "directory":
        result["by_directory"] = rollup_by_directory(serialized)
    elif group_by == "owner":
        result["by_owner"] = rollup_by_owner(serialized)
    result["impact"] = compute_impact(tiers)

    _maybe_limit_note(result)

    # How much of the call graph these findings rest on, per language. A
    # reachability finding is only as strong as the edges that reached.
    _attach_resolution_basis(summary, resolution_basis)
    _drop_empty_tier_descriptions(tiers)
    result = {"headline": _headline(summary, tiers, unfinished=failed), **result}
    # A list that holds every match can read as exhaustive; say what no pass judged.
    if _shows_every_match(tiers) and (
        line := coverage_line(
            languages,
            private_listed=_private_shown(include_internals, filters),
            private_opt_in=("include_internals=true" if _private_shown(True, filters) else None),
        )
    ):
        result = {"headline": result["headline"], "coverage": line, **result}

    result["_meta"] = _build_meta(repository=repository)
    _attach_preview(result)
    attach_ignored_arguments(result, ignored)
    collector.attach(result)
    return result


async def _finding_by_id(ctx: Any, finding_id: str, filters: FindingFilters) -> dict:
    """One finding by its ``id``, whatever its triage status, with every field.

    A finding resolved, dismissed or acknowledged since it was listed still
    answers, and says its ``status``. A gated finding answers too; a kind the
    registry withholds does not, as lists never showed it.
    """
    async with get_session(ctx.session_factory) as session:
        repository = await _get_repo(session)
        rows = await get_dead_code_findings(
            session, repository.id, status=None, include_withheld=True
        )
        rows, _withheld = filters.split_withheld(rows)
        reference_repository = ctx.alias or repository.name
        match = next(
            (
                row
                for row in serve_findings(rows, **_cross_repo_cut(ctx.alias))
                if finding_id in {row.id, dead_code_finding_id(row, reference_repository)}
            ),
            None,
        )
        git_meta_map = await _load_git_meta_map(session, repository.id, [match] if match else [])
    finding = None
    if match is not None:
        finding = serialize_finding(
            match, git_meta_map, repository=reference_repository, detail=True
        )
        finding["status"] = match.status
        if match.note:
            finding["note"] = match.note
    return {
        "mode": "finding",
        "finding_id": finding_id,
        "finding": finding,
        "resolved": match is not None,
        "_meta": _build_meta(
            repository=repository,
            targets=[match.file_path] if match else None,
        ),
    }


async def _knows_directory(
    session: Any, repository_id: Any, directory: str, findings: list[Any]
) -> bool:
    """Whether a finding or an indexed file sits under *directory*, as the filter
    matches it. An unreachable file can be a finding with no graph node."""
    prefix = directory.rstrip("/") + "/"
    if any(f.file_path.startswith(prefix) for f in findings):
        return True
    row = await session.execute(
        select(GraphNode.node_id)
        .where(
            GraphNode.repository_id == repository_id,
            GraphNode.node_type == "file",
            GraphNode.node_id.startswith(prefix, autoescape=True),
        )
        .limit(1)
    )
    return row.first() is not None


def _private_shown(include_internals: bool, filters: FindingFilters) -> bool:
    """Whether a call with *include_internals* lists ``unused_internal``: the
    registry withholds a hidden type even when asked for it."""
    return include_internals and is_shown(
        "unused_internal",
        requested=["unused_internal"],
        include_provisional=filters.include_unverified,
    )


def _shows_every_match(tiers: dict[str, Any]) -> bool:
    """Whether the tiers list every finding that matched, none cut by the limit."""
    return all(len(t["findings"]) == t["count"] for t in tiers.values())


#: Said when the last index run did not finish the pass: its zero is not a
#: clean result, and any rows are an earlier run's.
UNFINISHED = (
    "Dead-code analysis did not finish on the last index run{where}, so this is not a "
    "clean result. Run `repowise init` to rerun it."
)


def _headline(
    summary: dict[str, Any], tiers: dict[str, Any], *, unfinished: bool | list[str] = False
) -> str:
    """One line on what the call shows and what it left out, so an empty list
    beside withheld findings never reads as "no dead code".

    *unfinished* is True, or the workspace repos, when the last index run did
    not finish the pass."""
    shown = sum(len(t["findings"]) for t in tiers.values())
    matching = sum(t["count"] for t in tiers.values())
    line = f"{shown} shown" + (f" of {matching} matching" if matching > shown else "")
    withheld = summary.get("withheld_types") or {}
    held = sum(int(entry.get("count") or 0) for entry in withheld.values())
    if held:
        line += f", {held} withheld ({', '.join(sorted(withheld))}; see summary.withheld_types)"
    if outside := sum((summary.get("outside_production") or {}).values()):
        line += f", {outside} outside production code (see summary.outside_production)"
    if not_judged := not_judged_text(summary.get("not_judged") or {}, units=False):
        line += f"; not judged for {not_judged}"
    return line + "." + _unfinished_note(unfinished)


def _unfinished_note(unfinished: bool | list[str]) -> str:
    if not unfinished:
        return ""
    where = f" for {', '.join(unfinished)}" if isinstance(unfinished, list) else ""
    return " " + UNFINISHED.format(where=where)


#: A language whose call edges are at least this share guesses is listed in
#: ``summary.call_resolution_basis``. Measured over the per-language call
#: graphs of 40 local indexes: Python, Go, TypeScript and PHP sit at 0 to 0.09,
#: while the graphs where name matches carry real weight (C++ 0.11 to 0.49,
#: Java 0.24, some JavaScript 0.20 to 0.81, C# 0.60) all start at 0.1.
#: Compared on the share as reported, to two decimals.
MATERIAL_GUESSED_SHARE = 0.1


def _attach_resolution_basis(summary: dict[str, Any], bases: list[dict[str, Any]]) -> None:
    """Per-language call-graph basis, for the languages it should warn about.

    A finding rests on resolved edges only, and unbound call sites are never
    counted; the tool description says so once instead of every reply. A
    language with a material guessed share is still listed, so an agent is
    warned where a finding is weak.
    """
    material = [
        {
            k: v
            for k, v in entry.items()
            if k != "unresolved_call_sites" and (k, v) != ("note", RESOLVED_NOTE)
        }
        for entry in bases
        if entry.get("guessed_share") is None or entry["guessed_share"] >= MATERIAL_GUESSED_SHARE
    ]
    if material:
        summary["call_resolution_basis"] = material


def _drop_empty_tier_descriptions(tiers: dict[str, Any]) -> None:
    """An empty tier keeps its counts; its description only explains findings it has none of."""
    for block in tiers.values():
        if isinstance(block, dict) and not block.get("count"):
            block.pop("description", None)


def _attach_preview(result: dict[str, Any]) -> None:
    """``_meta.preview = {"dead_code": {language: note}}`` for the preview
    languages the tiers list a finding on; absent when none."""
    rows = (
        f
        for t in result.get("tiers", {}).values()
        if isinstance(t, dict)
        for f in t.get("findings", [])
        if isinstance(f, dict)
    )
    served = served_previews("dead_code", rows, kind="kind", get=lambda r, k: r.get(k))
    if served:
        result["_meta"]["preview"] = {"dead_code": served}
