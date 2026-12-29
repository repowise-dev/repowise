"""The records an agent's discovery pass checks, and the agreements it can move.

The selections return plain dicts, which ``repowise.core.agent_prompts.decisions``
renders; :func:`decision_prompt_for` is that pair over this store, the one call
``repowise decision discover`` and the server route both make.
"""

from __future__ import annotations

import json
import posixpath
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, TypeVar

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.agent_prompts.decisions import (
    AGREEMENTS_LIMIT,
    DISCOVERY_LIMIT,
    DecisionPrompt,
    decision_prompt,
)
from repowise.core.analysis.decisions.lifecycle import AGREEMENT_KIND, RETIRED_STATUSES
from repowise.core.analysis.decisions.provenance import rank_for_source
from repowise.core.analysis.decisions.scope import binds_to_paths
from repowise.core.analysis.finding_registry import stored_origin
from repowise.core.code_origin import unscored_origin

from ..models import (
    DecisionCandidateMeta,
    DecisionEvidence,
    DecisionRecord,
    GitMetadata,
    HealthFileMetric,
    Repository,
)
from .authority import accepted_predicate, candidate_predicate
from .decision_private import servable_rows

#: Paths per ``IN`` clause, under SQLite's bound-parameter ceiling.
_PATH_CHUNK = 500

#: Independent pieces of evidence past which more no longer moves a record up:
#: two already say the rule held beyond one change, so heat orders the rest.
_EVIDENCE_CAP = 2

#: Records from one directory in the first pass, so one busy module cannot fill it.
_PER_DIRECTORY = 2

#: An agent's own record waits for its commit to merge; it is not background.
_PENDING_SOURCES = ("agent",)

#: ``(hotspot, hotspot score, churn percentile)`` of a production file.
Heat = tuple[bool, float, float]

_T = TypeVar("_T")


def _json_strings(raw: str | None) -> list[str]:
    """The non-empty strings of a JSON array column; anything unparsable reads as none."""
    try:
        values = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [v for v in values if isinstance(v, str) and v] if isinstance(values, list) else []


def _named_files(record: DecisionRecord) -> list[str]:
    return _json_strings(record.affected_files_json)


def _held_by_agent(meta: DecisionCandidateMeta | None) -> bool:
    """Whether an agent confirmed the record and it waits for its commit to land.

    :func:`~repowise.core.persistence.crud.authority.hold_decision` notes the
    agent in the review row; the record keeps its source, so the row is the
    only place that says so.
    """
    try:
        grounding = json.loads(meta.grounding_json or "{}") if meta is not None else {}
    except (TypeError, ValueError):
        return False
    return isinstance(grounding, dict) and bool(grounding.get("agent"))


async def _production_heat(
    session: AsyncSession, repository_id: str, paths: list[str]
) -> dict[str, tuple[bool, float, float]]:
    """``(is_hotspot, score, churn)`` for each of *paths* that is production code with history.

    Origin is the stored ``code_origin``, and the path and head decide for a
    file with no health row. A file git holds no history for is absent:
    nothing says it is busy.
    """
    repo = await session.get(Repository, repository_id)
    root = getattr(repo, "local_path", None)
    heat: dict[str, tuple[bool, float, float]] = {}
    for start in range(0, len(paths), _PATH_CHUNK):
        chunk = paths[start : start + _PATH_CHUNK]
        rows = await session.execute(
            select(
                GitMetadata.file_path,
                GitMetadata.is_hotspot,
                GitMetadata.temporal_hotspot_score,
                GitMetadata.churn_percentile,
                HealthFileMetric.file_path,
                HealthFileMetric.code_origin,
                HealthFileMetric.is_test,
            )
            .outerjoin(
                HealthFileMetric,
                and_(
                    HealthFileMetric.repository_id == GitMetadata.repository_id,
                    HealthFileMetric.file_path == GitMetadata.file_path,
                ),
            )
            .where(GitMetadata.repository_id == repository_id, GitMetadata.file_path.in_(chunk))
        )
        for path, hot, score, churn, health_path, origin, is_test in rows.all():
            found = stored_origin(origin, is_test) if health_path else unscored_origin(path, root)
            if found == "production":
                heat[path] = (bool(hot), float(score or 0.0), float(churn or 0.0))
    return heat


async def _evidence_strength(
    session: AsyncSession, records: list[DecisionRecord]
) -> dict[str, tuple[int, int, int]]:
    """``(anchors, sources, authority)`` for each record, from its evidence rows.

    *anchors* counts independent pieces of evidence (distinct commits, or files
    for a row with no commit), capped at :data:`_EVIDENCE_CAP`; *sources* the
    distinct sources that attest it; *authority* the best source rank, the
    record's own source standing in when it has no evidence row.
    """
    rows: dict[str, list[tuple[str, int, str | None]]] = {}
    ids = [rec.id for rec in records]
    for start in range(0, len(ids), _PATH_CHUNK):
        found = await session.execute(
            select(
                DecisionEvidence.decision_id,
                DecisionEvidence.source,
                DecisionEvidence.source_rank,
                func.coalesce(DecisionEvidence.evidence_commit, DecisionEvidence.evidence_file),
            ).where(DecisionEvidence.decision_id.in_(ids[start : start + _PATH_CHUNK]))
        )
        for decision_id, source, rank, anchor in found.all():
            rows.setdefault(decision_id, []).append((source, rank, anchor))
    return {
        rec.id: evidence_strength(
            rows.get(rec.id, []), _json_strings(rec.evidence_commits_json), rec.source
        )
        for rec in records
    }


def evidence_strength(
    evidence: Iterable[tuple[str | None, int | None, str | None]],
    commits: Iterable[str],
    source: str | None,
) -> tuple[int, int, int]:
    """``(anchors, sources, authority)`` of one record, from plain values.

    *evidence* holds its evidence rows as ``(source, source_rank, anchor)``,
    the anchor being the row's commit, else its file. *commits* are the commits
    the record itself names and *source* its own source, which stands in for
    the authority when it has no evidence row.
    """
    own = [(src, rank or 0, anchor) for src, rank, anchor in evidence]
    # A record written before its evidence rows still names its commits.
    cited = {anchor for *_, anchor in own if anchor} | {c for c in commits if c}
    return (
        min(len(cited), _EVIDENCE_CAP),
        len({src for src, *_ in own}),
        max((rank for _, rank, _ in own), default=rank_for_source(source)),
    )


def file_heat_key(path: str, heat: Mapping[str, Heat]) -> tuple[bool, float, float, str]:
    """Sort key putting the busiest production file first: hotspot, score, churn, then path."""
    hot, score, churn = heat[path]
    return (not hot, -score, -churn, path)


def discovery_order_key(
    *,
    record_id: str,
    rationale: str | None,
    confidence: float | None,
    strength: tuple[int, int, int],
    busiest: str,
    heat: Mapping[str, Heat],
) -> tuple:
    """Sort key of one background record, as :func:`background_records` orders them.

    *strength* is its :func:`evidence_strength`, *busiest* its busiest
    production file and *heat* the :data:`Heat` of production files.
    """
    anchors, sources, authority = strength
    return (
        not (rationale or "").strip(),
        -anchors,
        -sources,
        -authority,
        file_heat_key(busiest, heat),
        -(confidence or 0.0),
        record_id,
    )


def spread_by_directory(
    ranked: Sequence[_T],
    busiest: Callable[[_T], str],
    limit: int,
    per_directory: int = _PER_DIRECTORY,
) -> list[_T]:
    """The first *limit* of *ranked*, at most *per_directory* per directory while others remain.

    The directory is that of each item's *busiest* file. Items held back fill
    any room left, and the result keeps the ranked order.
    """
    chosen: set[int] = set()
    seen: Counter[str] = Counter()
    for i, item in enumerate(ranked):
        if len(chosen) >= limit:
            break
        place = posixpath.dirname(busiest(item))
        if seen[place] < per_directory:
            seen[place] += 1
            chosen.add(i)
    room = max(limit - len(chosen), 0)
    chosen.update([i for i in range(len(ranked)) if i not in chosen][:room])
    # Back in rank order, so an item the spread held back keeps its place.
    return [item for i, item in enumerate(ranked) if i in chosen]


async def background_records(
    session: AsyncSession, repository_id: str
) -> list[tuple[DecisionRecord, DecisionCandidateMeta | None, list[str]]]:
    """Every background record on production code, best evidence first: ``(record, meta, files)``.

    Background: never put in force, not retired, nobody has dismissed, merged
    or split it, not an agreement, and not an agent's record, or one an agent
    confirmed, waiting for its commit to merge. A record must name a production
    file git has history for.

    Order: evidence first. A record that states its rationale leads, since a
    rule with no stated why is rarely one an agent could break unknowingly (on
    a judged sample, 1 in 10 of those were real against 4 in 10 with one).
    Then independent commits or files, distinct sources and the best source's
    rank (:func:`evidence_strength`): a rule stated more than once is likelier
    a rule than a one-off change. Then its busiest such file (hotspot first,
    then hotspot score, then churn), then confidence, then id, so the order is
    total and an offset pages it. *files* are those files, busiest first.
    """
    q = (
        select(DecisionRecord, DecisionCandidateMeta)
        .outerjoin(DecisionCandidateMeta, DecisionCandidateMeta.decision_id == DecisionRecord.id)
        .where(
            DecisionRecord.repository_id == repository_id,
            candidate_predicate(),
            or_(
                DecisionCandidateMeta.decision_id.is_(None),
                DecisionCandidateMeta.review_state == "open",
            ),
            DecisionRecord.source.notin_(_PENDING_SOURCES),
            await servable_rows(session),
            or_(DecisionRecord.kind.is_(None), DecisionRecord.kind != AGREEMENT_KIND),
        )
    )
    records = [
        (rec, meta, files)
        for rec, meta in (await session.execute(q)).all()
        if binds_to_paths(rec.scope_basis)
        and not _held_by_agent(meta)
        and (files := _named_files(rec))
    ]
    heat = await _production_heat(
        session, repository_id, sorted({f for *_, files in records for f in files})
    )

    ranked = []
    for rec, meta, files in records:
        busy = sorted(
            (f for f in dict.fromkeys(files) if f in heat), key=lambda f: file_heat_key(f, heat)
        )
        if busy:
            ranked.append((rec, meta, busy))
    strength = await _evidence_strength(session, [rec for rec, *_ in ranked])

    def record_key(item: tuple[DecisionRecord, Any, list[str]]) -> tuple:
        rec, _meta, busy = item
        return discovery_order_key(
            record_id=rec.id,
            rationale=rec.rationale,
            confidence=rec.confidence,
            strength=strength[rec.id],
            busiest=busy[0],
            heat=heat,
        )

    return sorted(ranked, key=record_key)


async def discovery_records(
    session: AsyncSession, repository_id: str, *, limit: int = DISCOVERY_LIMIT
) -> list[dict[str, Any]]:
    """The first *limit* :func:`background_records`, spread across the code.

    At most :data:`_PER_DIRECTORY` records whose busiest file shares a directory
    are taken while others remain, so one busy module does not fill the pass;
    the rest fill any room left, and the pass keeps the ranked order. Each names its files busiest first
    and its decision sentence, so the agent can see a non-decision before it
    opens the record.
    """
    rows = await background_records(session, repository_id)
    picked = spread_by_directory(rows, lambda row: row[2][0], limit)
    return [
        {
            "id": rec.id,
            "title": rec.title,
            "decision": rec.decision,
            "source": rec.source,
            "files": busy,
        }
        for rec, _meta, busy in picked
    ]


async def agreement_records(
    session: AsyncSession, repository_id: str, *, limit: int = AGREEMENTS_LIMIT
) -> list[dict[str, Any]]:
    """Working agreements still stored and not retired, in force ones first, then newest."""
    q = (
        select(DecisionRecord)
        .where(
            DecisionRecord.repository_id == repository_id,
            DecisionRecord.kind == AGREEMENT_KIND,
            await servable_rows(session),
            DecisionRecord.status.notin_(sorted(RETIRED_STATUSES)),
        )
        .order_by(accepted_predicate().desc(), DecisionRecord.created_at.desc())
        .limit(limit)
    )
    return [
        {"id": rec.id, "title": rec.title, "decision": rec.decision}
        for rec in (await session.execute(q)).scalars().all()
    ]


async def decision_prompt_for(session: AsyncSession, repository_id: str, kind: str) -> DecisionPrompt:
    """The decision prompt *kind* (``discover``, ``review_all``, ``add``, ``agreements``) over this store."""
    if kind == "review_all":
        # The queue ``repowise decision candidates --background`` pages through.
        rows = await background_records(session, repository_id)
        return decision_prompt(kind, [{"id": rec.id} for rec, _meta, _files in rows[:1]])
    if kind == "agreements":
        return decision_prompt(kind, await agreement_records(session, repository_id))
    if kind == "add":
        return decision_prompt(kind, [])
    return decision_prompt(kind, await discovery_records(session, repository_id))
