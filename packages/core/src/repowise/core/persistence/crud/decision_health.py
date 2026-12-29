"""The decision health summary: lane counts, stale records, ungoverned hotspots."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Select, and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.decisions.lifecycle import (
    HISTORY_CURRENCIES,
    RULE_DRIFTED,
    status_rank,
)
from repowise.core.analysis.decisions.scope import binds_to_paths
from repowise.core.analysis.finding_registry import MAP_HELD_ORIGINS, stored_origin
from repowise.core.code_origin import unscored_origin

from ..models import DecisionRecord, GitMetadata, HealthFileMetric, Repository
from .decision_private import servable_rows
from .decision_staleness import is_stale


async def get_decision_health_summary(
    session: AsyncSession,
    repository_id: str,
) -> dict:
    """Return decision health: counts by lane, stale decisions, ungoverned hotspots.

    The five list fields are returned ranked worst-first: stale by staleness,
    proposed by confidence, ungoverned hotspots by temporal hotspot score,
    retired by lane (history before tombstone) and unscoped by confidence. A
    caller that shows only the first few shows the few that matter.
    Callers may truncate; they must not re-order.

    ``retired_decisions`` holds ``(lane, record)`` pairs: the lane is derived
    from the acceptance, which the ``status`` column may disagree with.

    Counts the acceptance, not the status column. The key names are the ones
    every caller already renders, and they keep their product meaning:
    ``active`` is what governs, ``proposed`` is what nobody has accepted. What
    changed is that a record reaches ``active`` here by having an acceptance,
    the same way it does on every other governance read. Counting the column
    made this the one surface still reporting a hundred governing decisions on
    a store whose acceptances were empty, and it fed ``ungoverned_hotspots``,
    so unaccepted records were also suppressing the files nothing governs.
    """
    result = await session.execute(
        select(DecisionRecord).where(
            DecisionRecord.repository_id == repository_id,
            await servable_rows(session),
        )
    )
    all_decisions = list(result.scalars().all())
    from .authority import decision_currencies

    currencies = await decision_currencies(session, repository_id, all_decisions)

    lanes = _Lanes()
    for d in all_decisions:
        lanes.add(d, currencies.get(d.id))
    ungoverned = await _ungoverned_hotspots(session, repository_id, lanes.governed_files)
    lanes.rank()
    conflicts = await _conflict_summaries(session, repository_id, all_decisions)
    lanes.counts["conflicts"] = len(conflicts)

    return {
        "summary": lanes.counts,
        "stale_decisions": lanes.stale,
        "proposed_awaiting_review": lanes.proposed,
        "ungoverned_hotspots": ungoverned,
        "conflicts": conflicts,
        "retired_decisions": lanes.retired,
        "unscoped_decisions": lanes.unscoped,
    }


@dataclass
class _Lanes:
    """Every record sorted into the lane its acceptance puts it in."""

    counts: dict[str, int] = field(
        default_factory=lambda: {
            "active": 0,
            "proposed": 0,
            "deprecated": 0,
            "superseded": 0,
            "dismissed": 0,
            "stale": 0,
            # Accepted records naming no file. They score 0.0 because the
            # staleness question cannot be asked of them, which renders
            # identically to a record whose code genuinely has not moved, so
            # they are counted separately rather than banked as fresh.
            "unscoped": 0,
            # Accepted records whose named files are all gone at HEAD.
            "historical": 0,
        }
    )
    stale: list[DecisionRecord] = field(default_factory=list)
    proposed: list[DecisionRecord] = field(default_factory=list)
    # Counted-only lanes. The record is in hand at the point that drops it, so
    # naming it costs no query. ``retired`` carries its lane because that lane
    # is derived from the acceptance where there is one, and a record's
    # ``status`` column may disagree with it.
    retired: list[tuple[str, DecisionRecord]] = field(default_factory=list)
    unscoped: list[DecisionRecord] = field(default_factory=list)
    # Files an *accepted* decision names. A candidate naming a hotspot does not
    # make it governed, and counting one did: it removed the file from
    # ``ungoverned_hotspots``, which is the list whose whole job is to say
    # where nobody has decided anything.
    governed_files: set[str] = field(default_factory=set)

    def add(self, d: DecisionRecord, currency: str | None) -> None:
        if currency is None:
            # No acceptance, so it does not govern. A retired one is not
            # awaiting review either: it keeps the status that retired it and
            # stays out of the queue, which is the one thing a tombstone must
            # never be counted as.
            if d.status in ("dismissed", "deprecated", "superseded"):
                self.counts[d.status] = self.counts.get(d.status, 0) + 1
                self.retired.append((d.status, d))
            else:
                self.counts["proposed"] += 1
                self.proposed.append(d)
            return
        if currency in HISTORY_CURRENCIES:
            lane = _history_lane(d, currency)
            # ``stale`` counts apart: that key already means needs_review here.
            self.counts["historical" if lane == "stale" else lane] += 1
            self.retired.append((lane, d))
            return
        self.counts["active"] += 1
        if is_stale(currency):
            self.counts["stale"] += 1
            self.stale.append(d)
        if currency == "uncheckable":
            self.counts["unscoped"] += 1
            self.unscoped.append(d)
        # ``governed_files`` is the denominator for "ungoverned hotspots",
        # so a footprint would suppress every file its commit touched.
        if binds_to_paths(d.scope_basis):
            self.governed_files.update(json.loads(d.affected_files_json))

    def rank(self) -> None:
        """Order every list worst-first, with an id tiebreak so runs agree.

        Callers truncate these lists and must not re-order them.
        """
        # A record whose rule drifted leads: that is a finding, churn a hint.
        self.stale.sort(
            key=lambda d: (d.rule_check != RULE_DRIFTED, -(d.staleness_score or 0.0), d.id)
        )
        self.proposed.sort(key=lambda d: (-(d.confidence or 0.0), d.id))
        # Retired by lane, history before tombstone. Not by ``updated_at``: it
        # moves on any write, so it does not say when a record was retired.
        # ``unscoped`` by confidence, the key ``proposed`` already uses.
        self.retired.sort(key=lambda pair: (status_rank(pair[0]), pair[1].id))
        self.unscoped.sort(key=lambda d: (-(d.confidence or 0.0), d.id))


def _history_lane(d: DecisionRecord, currency: str) -> str:
    """The retired lane for a history *currency*.

    A deprecation and a dismissal share the ``dismissed`` currency; the status
    each one writes is what still tells them apart.
    """
    return "deprecated" if currency == "dismissed" and d.status == "deprecated" else currency


#: Paths per ``IN`` clause, under SQLite's bound-parameter ceiling.
_PATH_CHUNK = 500


def _with_origin(stmt: Select[Any]) -> Select[Any]:
    """*stmt* over git rows, plus each file's stored origin columns (outer-joined)."""
    h = HealthFileMetric
    return stmt.add_columns(h.file_path, h.code_origin, h.is_test).outerjoin(
        h, and_(h.repository_id == GitMetadata.repository_id, h.file_path == GitMetadata.file_path)
    )


async def _repo_root(session: AsyncSession, repository_id: str) -> str | None:
    repo = await session.get(Repository, repository_id)
    return getattr(repo, "local_path", None)


def _shown(path: str, row: tuple[Any, Any, Any], root: str | None) -> bool:
    """A hotspot the Code Health list shows by default: its origin is not held.

    *row* is ``_with_origin``'s columns. A file health stored no row for is
    judged from its path and head (:func:`unscored_origin`).
    """
    health_path, code_origin, is_test = row
    origin = stored_origin(code_origin, is_test) if health_path else unscored_origin(path, root)
    return origin not in MAP_HELD_ORIGINS


async def decision_hotspot_files(
    session: AsyncSession, repository_id: str, decisions: list[DecisionRecord]
) -> dict[str, list[str]]:
    """The files each of *decisions* names that are churn hotspots, in its own order.

    Files of a held origin are left out, as in ``_ungoverned_hotspots``: churn in
    a test is not a reason to review a design choice sooner. A decision naming no hotspot
    is absent from the result.

    Only records whose scope binds to its paths are read. A commit footprint
    lists what one commit touched as provenance, so a footprint record sharing
    a commit with a hotspot does not name that hotspot.
    """
    named = {
        d.id: json.loads(d.affected_files_json or "[]")
        for d in decisions
        if binds_to_paths(d.scope_basis)
    }
    wanted = sorted({f for files in named.values() for f in files})
    hot: set[str] = set()
    root = await _repo_root(session, repository_id)
    for start in range(0, len(wanted), _PATH_CHUNK):
        result = await session.execute(
            _with_origin(select(GitMetadata.file_path)).where(
                GitMetadata.repository_id == repository_id,
                GitMetadata.is_hotspot.is_(True),
                GitMetadata.file_path.in_(wanted[start : start + _PATH_CHUNK]),
            )
        )
        hot.update(path for path, *row in result.all() if _shown(path, row, root))
    out: dict[str, list[str]] = {}
    for decision_id, files in named.items():
        hits = [f for f in files if f in hot]
        if hits:
            out[decision_id] = hits
    return out


async def _ungoverned_hotspots(
    session: AsyncSession, repository_id: str, governed_files: set[str]
) -> list[str]:
    """Hotspot production files no accepted decision names, hottest first.

    Same key as ``routers/overview.py``: score descending with NULLs last, then churn.
    The hotspots are the ones the Code Health list shows by default: a file whose
    stored origin the list holds out (tests, build, generated, ...) is left out,
    as churn there is not a design choice to record. So this list is never longer
    than the hotspot count the overview quotes.
    """
    hotspot_result = await session.execute(
        _with_origin(
            select(
                GitMetadata.file_path,
                GitMetadata.temporal_hotspot_score,
                GitMetadata.churn_percentile,
            )
        ).where(
            GitMetadata.repository_id == repository_id,
            GitMetadata.is_hotspot == True,  # noqa: E712
        )
    )
    root = await _repo_root(session, repository_id)
    hotspot_rows = {
        path: (score, churn)
        for path, score, churn, *row in hotspot_result.all()
        if _shown(path, row, root)
    }

    def _hotspot_rank(file_path: str) -> tuple[bool, float, float, str]:
        score, churn = hotspot_rows[file_path]
        return (score is None, -(score or 0.0), -(churn or 0.0), file_path)

    return sorted(hotspot_rows.keys() - governed_files, key=_hotspot_rank)


async def _conflict_summaries(
    session: AsyncSession, repository_id: str, all_decisions: list[DecisionRecord]
) -> list[dict]:
    """Phase 3B: contradictory active decisions (``conflicts_with`` edges)."""
    from ..decision_graph import list_conflict_edges

    by_id = {d.id: d for d in all_decisions}
    conflicts: list[dict] = []
    for edge in await list_conflict_edges(session, repository_id):
        src = by_id.get(edge.src_decision_id)
        dst = by_id.get(edge.dst_decision_id)
        if src is None or dst is None:
            continue
        conflicts.append(
            {
                "src": {"id": src.id, "title": src.title, "status": src.status},
                "dst": {"id": dst.id, "title": dst.title, "status": dst.status},
                "confidence": edge.confidence,
                "evidence": edge.evidence,
            }
        )
    return conflicts
