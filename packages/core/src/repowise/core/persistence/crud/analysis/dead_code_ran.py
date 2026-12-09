"""Withhold stored dead-code findings whose code stored runtime evidence saw run.

The rule is :mod:`repowise.core.analysis.dead_code.ran_veto`. It is applied to
the stored rows, so every surface reading them (CLI, MCP, REST, the web, the
reports) shows the same finding. It runs once the evidence it reads describes
the code just indexed: after every ``symbol_hotness`` rebuild (profile ingest,
and the health step of an index or update, which writes ``function_facts``
first), after the dead-code write of a full ``update`` (whose health step runs
before it) and after an ``error_event`` run is stored. With no such evidence
stored, nothing is read past two indexed lookups and no row changes.

Ceiling: an index or update that runs no health step does not re-check the
findings it writes, since the function bodies the check compares are written
by that step; the next evidence store or health run does.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.dead_code.ran_veto import RanIndex, enclosing_ids, ran_line, withheld

from ...models import (
    DeadCodeFinding,
    EvidenceErrorGroup,
    EvidenceRun,
    EvidenceSymbolCost,
    FunctionFact,
    GraphNode,
)
from .._shared import _BATCH_SIZE


def _profile_line(row: Any) -> str:
    from repowise.core.evidence.status import window_claim
    from repowise.core.utc import as_utc

    if row.workload_class == "production":
        where = window_claim(
            as_utc(row.window_start), as_utc(row.window_end), row.commit_sha, row.base_commit_sha
        )
        return ran_line(where, f"profile of '{row.workload_name}'")
    when = as_utc(row.measured_at or row.ingested_at)
    return ran_line(
        f"in the {row.workload_class} workload '{row.workload_name}'",
        f"profile measured {when:%Y-%m-%d}",
    )


def _error_line(row: Any) -> str:
    from repowise.core.evidence.status import window_claim
    from repowise.core.utc import as_utc

    where = window_claim(
        as_utc(row.window_start),
        as_utc(row.window_end),
        row.commit_sha,
        row.base_commit_sha,
        per_sample=True,
    )
    return ran_line(where, f"{row.exc_type} on its stack in '{row.workload_name}'")


def _frame_ids(frames_json: str | None) -> list[str]:
    try:
        frames = json.loads(frames_json or "[]")
    except (TypeError, ValueError):
        return []
    return [f["symbol_id"] for f in frames if isinstance(f, dict) and f.get("symbol_id")]


async def _error_sightings(session: AsyncSession, repository_id: str) -> dict[str, str]:
    """Functions on a stored production error's stack: raised in, then every joined frame.

    A frame joined only where the file was unchanged between the sample's
    commit and the index it was stored against, and the id must still be in
    the graph. Ceiling: no body digest is stored per frame, so a function
    edited in place since keeps its sighting (withheld, never made safe);
    storing the digest at the join is the upgrade.
    """
    rows = await session.execute(
        select(
            EvidenceErrorGroup.raised_symbol_id,
            EvidenceErrorGroup.frames_json,
            EvidenceErrorGroup.exc_type,
            EvidenceRun.workload_name,
            EvidenceRun.window_start,
            EvidenceRun.window_end,
            EvidenceRun.commit_sha,
            EvidenceRun.base_commit_sha,
        )
        .join(EvidenceRun, EvidenceRun.id == EvidenceErrorGroup.run_id)
        .where(
            EvidenceErrorGroup.repository_id == repository_id,
            EvidenceRun.workload_class == "production",
        )
        # Newest window first, then the most frequent group: the line a
        # finding gets is the latest and broadest sighting.
        .order_by(
            EvidenceRun.window_end.desc().nulls_last(),
            EvidenceErrorGroup.count.desc(),
            EvidenceErrorGroup.group_key,
        )
    )
    out: dict[str, str] = {}
    for row in rows:
        ids = [row.raised_symbol_id] if row.raised_symbol_id else []
        ids += _frame_ids(row.frames_json)
        if not ids:
            continue
        line = _error_line(row)
        for symbol_id in ids:
            out.setdefault(symbol_id, line)
    return out


async def _profile_sightings(session: AsyncSession, repository_id: str) -> dict[str, str]:
    """Functions a production, entry-point or load-test profile measured at their current body.

    Read from every such run's costs, not from ``symbol_hotness``: hotness keeps
    one basis row per function (a unit-test run can be it) and follows lineage
    to a renamed function's new id. Here the measured id must be the current id
    and the body digest stored at ingest must equal the indexed one, so an
    edited, renamed or moved function is never matched.
    """
    from repowise.core.evidence.hotness import LEAD_CLASSES

    rows = await session.execute(
        select(
            EvidenceSymbolCost.symbol_id,
            EvidenceRun.workload_name,
            EvidenceRun.workload_class,
            EvidenceRun.measured_at,
            EvidenceRun.ingested_at,
            EvidenceRun.window_start,
            EvidenceRun.window_end,
            EvidenceRun.commit_sha,
            EvidenceRun.base_commit_sha,
        )
        .join(EvidenceRun, EvidenceRun.id == EvidenceSymbolCost.run_id)
        .join(
            FunctionFact,
            (FunctionFact.repository_id == EvidenceSymbolCost.repository_id)
            & (FunctionFact.symbol_id == EvidenceSymbolCost.symbol_id)
            & (FunctionFact.body_digest == EvidenceSymbolCost.body_digest),
        )
        .where(
            EvidenceSymbolCost.repository_id == repository_id,
            EvidenceRun.kind == "profile",
            EvidenceRun.workload_class.in_(LEAD_CLASSES),
        )
        # Production first, then the newest run: the line a finding gets.
        .order_by(
            (EvidenceRun.workload_class != "production"),
            EvidenceRun.measured_at.desc().nulls_last(),
            EvidenceRun.id,
        )
    )
    out: dict[str, str] = {}
    for row in rows:
        if row.symbol_id not in out:
            out[row.symbol_id] = _profile_line(row)
    return out


async def _nodes(
    session: AsyncSession, repository_id: str, symbol_ids: Iterable[str]
) -> dict[str, tuple[str, str | None, int | None]]:
    """``{id: (file, name, start line)}`` for each id the stored graph still holds."""
    wanted = sorted({e for symbol_id in symbol_ids for e in enclosing_ids(symbol_id)})
    out: dict[str, tuple[str, str | None, int | None]] = {}
    for i in range(0, len(wanted), _BATCH_SIZE):
        rows = await session.execute(
            select(
                GraphNode.node_id, GraphNode.file_path, GraphNode.name, GraphNode.start_line
            ).where(
                GraphNode.repository_id == repository_id,
                GraphNode.node_id.in_(wanted[i : i + _BATCH_SIZE]),
                GraphNode.node_type == "symbol",
            )
        )
        for node_id, path, name, start in rows:
            if path:
                out[node_id] = (path, name, start)
    return out


async def _shared_keys(
    session: AsyncSession, repository_id: str, paths: Iterable[str]
) -> set[tuple[str, str, int]]:
    """``(file, name, start line)`` keys two symbol nodes of *paths* share (overloads on one line)."""
    wanted = sorted(set(paths))
    out: set[tuple[str, str, int]] = set()
    for i in range(0, len(wanted), _BATCH_SIZE):
        rows = await session.execute(
            select(GraphNode.file_path, GraphNode.name, GraphNode.start_line)
            .where(
                GraphNode.repository_id == repository_id,
                GraphNode.file_path.in_(wanted[i : i + _BATCH_SIZE]),
                GraphNode.node_type == "symbol",
            )
            .group_by(GraphNode.file_path, GraphNode.name, GraphNode.start_line)
            .having(func.count() > 1)
        )
        out.update((path, name, start) for path, name, start in rows)
    return out


async def withhold_ran_findings(session: AsyncSession, repository_id: str) -> int:
    """Withhold every open finding stored evidence saw run; returns how many changed."""
    # Production errors first: they name the deployed window a profile may not.
    sightings = await _error_sightings(session, repository_id)
    for symbol_id, line in (await _profile_sightings(session, repository_id)).items():
        sightings.setdefault(symbol_id, line)
    if not sightings:
        return 0
    nodes = await _nodes(session, repository_id, sightings)
    shared = await _shared_keys(session, repository_id, {node[0] for node in nodes.values()})
    index = RanIndex.build(sightings, nodes, shared)
    if not index.by_file:
        return 0
    rows = await session.execute(
        select(DeadCodeFinding).where(
            DeadCodeFinding.repository_id == repository_id,
            DeadCodeFinding.status == "open",
        )
    )
    changed = 0
    for row in rows.scalars():
        line = index.line_for(row.kind, row.file_path, row.symbol_name, row.start_line)
        if line is None:
            continue
        cut = withheld(row.confidence, json.loads(row.evidence_json or "[]"), line)
        if cut is None:
            continue
        row.confidence, evidence = cut
        row.evidence_json = json.dumps(evidence)
        row.safe_to_delete = False
        changed += 1
    if changed:
        await session.flush()
    return changed


async def refresh_ran_findings(session: AsyncSession, repository_id: str) -> None:
    """:func:`withhold_ran_findings` in its own savepoint, best effort: a failure
    keeps the stored rows as they were and never fails the write that called it."""
    import structlog

    try:
        async with session.begin_nested():
            await withhold_ran_findings(session, repository_id)
    except Exception as exc:
        structlog.get_logger(__name__).warning("dead_code_ran_skipped", error=str(exc))


__all__ = ["refresh_ran_findings", "withhold_ran_findings"]
