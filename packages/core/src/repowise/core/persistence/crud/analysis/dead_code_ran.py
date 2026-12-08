"""Withhold stored dead-code findings whose code stored runtime evidence saw run.

The rule is :mod:`repowise.core.analysis.dead_code.ran_veto`. It is applied to
the stored rows, so every surface reading them (CLI, MCP, REST, the web, the
reports) shows the same finding. Two moments can bring a finding and a
sighting together, and both re-apply it: a dead-code write
(:func:`~.dead_code.save_dead_code_findings`, ``replace_dead_code_findings``)
and a store of evidence that can prove execution (the ``symbol_hotness``
rebuild after a profile or an index, and an ``error_event`` run). With no such
evidence stored, nothing is read past two indexed lookups and no row changes.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.dead_code.ran_veto import RanIndex, enclosing_ids, ran_line, withheld

from ...models import DeadCodeFinding, EvidenceErrorGroup, EvidenceRun, GraphNode, SymbolHotness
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
        as_utc(row.window_start), as_utc(row.window_end), row.commit_sha, row.base_commit_sha
    )
    return ran_line(where, f"{row.exc_type} on its stack in '{row.workload_name}'")


def _frame_ids(frames_json: str | None) -> list[str]:
    try:
        frames = json.loads(frames_json or "[]")
    except (TypeError, ValueError):
        return []
    return [f["symbol_id"] for f in frames if isinstance(f, dict) and f.get("symbol_id")]


async def _error_sightings(session: AsyncSession, repository_id: str) -> dict[str, str]:
    """Functions on a stored production error's stack: raised in, then every joined frame."""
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

    Ceiling: ``symbol_hotness`` keeps one basis row per function, and a
    unit-test run that ranks a function can be that basis over a leading run
    that only measured it, so such a function is missed here. Reading every
    leading run's costs through the lineage map is the upgrade if that shows up.
    """
    from repowise.core.evidence.hotness import LEAD_CLASSES

    rows = await session.execute(
        select(
            SymbolHotness.symbol_id,
            SymbolHotness.workload_name,
            SymbolHotness.workload_class,
            SymbolHotness.measured_at,
            EvidenceRun.ingested_at,
            EvidenceRun.window_start,
            EvidenceRun.window_end,
            EvidenceRun.commit_sha,
            EvidenceRun.base_commit_sha,
        )
        .join(EvidenceRun, EvidenceRun.id == SymbolHotness.run_id)
        .where(
            SymbolHotness.repository_id == repository_id,
            SymbolHotness.workload_class.in_(LEAD_CLASSES),
            # A stale row measured another body: it says nothing about this one.
            SymbolHotness.freshness.is_distinct_from("stale"),
        )
        .order_by(SymbolHotness.symbol_id)
    )
    return {row.symbol_id: _profile_line(row) for row in rows}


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


async def withhold_ran_findings(session: AsyncSession, repository_id: str) -> int:
    """Withhold every open finding stored evidence saw run; returns how many changed."""
    # Production errors first: they name the deployed window a profile may not.
    sightings = await _error_sightings(session, repository_id)
    for symbol_id, line in (await _profile_sightings(session, repository_id)).items():
        sightings.setdefault(symbol_id, line)
    if not sightings:
        return 0
    index = RanIndex.build(sightings, await _nodes(session, repository_id, sightings))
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
