"""Retiring mined background records that give an agent nothing to act on.

Mining a PR body or a commit message writes one record per claim it reads, and
some of those claims carry nothing past their title: no decision text, a
decision that only repeats the title, or a commit subject line pasted in as
the decision. Others restate a record the same commit already holds. Left
alone they fill the background that ``discover`` and ``get_why`` read from.

This pass runs after every decision write and calls no model. It reads each
record's own fields and the write path's own restatement rule, and nothing
else, so it gives the same answer on every repository and every run.

What it may touch
-----------------
Only a background record a miner wrote: ``proposed``, never accepted, still
open for review, not flagged as bundling two decisions, not held for an
agent, from a source in :data:`MINED_SOURCES`. A record a person or an agent
wrote, an ADR, anything in force, pinned or reviewed is out of reach. So is
any record that says why: a rationale, a context, consequences or rejected
alternatives keep it, whatever its decision field looks like.

What it does
------------
A restatement of another record from the same lane and commit
(:class:`RewordingIndex`, the rule the write path folds re-mined rewordings
with) is folded into it through :func:`apply_dedupe` when that record is a
background record too, so its evidence and files move across. When that
record is in force, retired or reviewed, folding would change something this
pass may not touch, so the restatement is dismissed instead.

A record whose body says nothing past its title is dismissed. Dismissal is
the tombstone re-extraction already honours, so a re-index never proposes it
again, and it is signed by :data:`RETENTION_SIGNER` with the reason, so
``decision candidates --state dismissed`` and ``decision show`` say what this
pass retired and why.

Deliberately narrow. Sharing a commit alone is not a restatement: one PR body
states several decisions, and on a store of 1,000 mined records almost every
same-commit pair named two different choices. A changelog-style record that
does state a decision with its reason reads like a rule to any fixed test, so
it stays for the discovery pass to judge.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .crud.authority import accepted_decision_ids, dismiss_candidate
from .crud.decision_discovery import _held_by_agent
from .crud.decision_evidence import record_completeness
from .crud.decision_identity import can_fold_away, duplicate_commits, duplicate_text
from .crud.decision_lane_fold import RewordingIndex, _content, _words
from .decision_dedupe import DedupePlan, FoldPlan, _canonical_key, apply_dedupe
from .models import DecisionCandidateMeta, DecisionRecord

__all__ = [
    "MINED_SOURCES",
    "RETENTION_KIND",
    "RETENTION_SIGNER",
    "apply_retention",
    "retirement_reason",
]

logger = structlog.get_logger(__name__)

#: Sources a miner writes without anyone signing what it read. ``cli``,
#: ``agent``, ``adr``, ``inline_marker`` and ``pr_review`` are somebody's own
#: words, and ``conventions`` is counted from the code; none of them is judged.
MINED_SOURCES: frozenset[str] = frozenset({"pr", "commit", "git_archaeology", "comment", "session"})

#: Who a retention dismissal is signed by, and the kind it is signed as: a rule,
#: not a person, an agent or an imported file.
RETENTION_SIGNER = "repowise"
RETENTION_KIND = "rule"

#: A conventional-commit subject: ``perf(answer): raise the cap``.
_COMMIT_SUBJECT = re.compile(
    r"^\s*(feat|fix|perf|refactor|chore|docs|test|tests|build|ci|style|revert)"
    r"(\([^)]*\))?!?:\s",
    re.IGNORECASE,
)

_REASONS: dict[str, str] = {
    "empty": "Retired automatically: no decision text and nothing saying why.",
    "title_echo": "Retired automatically: the decision only repeats the title, "
    "and nothing says why.",
    "commit_subject": "Retired automatically: the decision is a commit subject line, "
    "and nothing says why.",
}


def retirement_reason(rec: Any) -> str | None:
    """Why *rec* says nothing past its title: a key of the reasons, or ``None``.

    Pure. Any body field besides the decision (rationale, context,
    consequences, alternatives) keeps the record, since then it says why.
    """
    decision = (rec.decision or "").strip()
    if record_completeness(rec) > (1 if decision else 0):
        return None
    if not decision:
        return "empty"
    if _COMMIT_SUBJECT.match(decision):
        return "commit_subject"
    if _content(_words(decision)) <= _content(_words(rec.title or "")):
        return "title_echo"
    return None


def _eligible(
    records: list[DecisionRecord],
    accepted: set[str],
    metas: dict[str, DecisionCandidateMeta],
) -> set[str]:
    """Ids this pass may retire. See the module docstring."""
    out = set()
    for rec in records:
        meta = metas.get(rec.id)
        if (
            rec.status == "proposed"
            and rec.source in MINED_SOURCES
            and rec.id not in accepted
            and (meta is None or (meta.review_state == "open" and not meta.needs_split))
            and not _held_by_agent(meta)
        ):
            out.add(rec.id)
    return out


def _restatements(
    records: list[DecisionRecord],
    accepted: set[str],
    eligible: set[str],
    metas: dict[str, DecisionCandidateMeta],
) -> dict[str, str]:
    """``{eligible id: id of the record it restates}``, one lane and commit apart.

    Keepers go into the index first: accepted, then any status a person set,
    then records this pass may not retire, then the most complete background
    record. A record this pass retired earlier keeps nobody, so a richer
    re-mine of the same claim is not dismissed for restating an empty one.
    """

    def indexable(rec: DecisionRecord) -> bool:
        meta = metas.get(rec.id)
        if meta is not None and meta.needs_split:
            return False
        return not (meta is not None and meta.dismissed_by_kind == RETENTION_KIND)

    ordered = sorted(
        sorted(records, key=_canonical_key, reverse=True),
        key=lambda r: (r.id not in accepted, can_fold_away(r, accepted), r.id in eligible),
    )
    index = RewordingIndex()
    found: dict[str, str] = {}
    for rec in ordered:
        if not indexable(rec):
            continue
        commits, text = duplicate_commits(rec), duplicate_text(rec)
        if rec.id in eligible:
            target = index.match(rec.source, commits, text, rec.title)
            if target is not None:
                found[rec.id] = target
                continue
        index.add(rec.id, rec.source, commits, text, rec.title)
    return found


async def apply_retention(session: AsyncSession, repository_id: str) -> dict[str, int]:
    """Fold or dismiss what the module docstring describes; count by reason.

    Idempotent: a second run finds nothing, since every record it acts on is
    folded away or dismissed. All or nothing, inside a savepoint, so a failure
    leaves the caller's transaction as it was. Folded records' vectors are
    noted for the run that owns the store to drop.
    """
    async with session.begin_nested():
        return await _apply(session, repository_id)


async def _apply(session: AsyncSession, repository_id: str) -> dict[str, int]:
    records = list(
        (
            await session.execute(
                select(DecisionRecord).where(DecisionRecord.repository_id == repository_id)
            )
        )
        .scalars()
        .all()
    )
    metas = {
        meta.decision_id: meta
        for meta in (
            await session.execute(
                select(DecisionCandidateMeta).where(
                    DecisionCandidateMeta.repository_id == repository_id
                )
            )
        )
        .scalars()
        .all()
    }
    accepted = await accepted_decision_ids(session, repository_id)
    eligible = _eligible(records, accepted, metas)
    counts: Counter[str] = Counter()
    if not eligible:
        return dict(counts)
    by_id = {rec.id: rec for rec in records}

    restates = _restatements(records, accepted, eligible, metas)
    folds: dict[str, list[str]] = defaultdict(list)
    for rec_id, target in restates.items():
        if target in eligible:
            folds[target].append(rec_id)
        else:
            reason = f"Retired automatically: restates {target[:8]} from the same commit."
            await _retire(session, by_id[rec_id], reason)
            counts["restates"] += 1
    if folds:
        plan = DedupePlan(
            clusters=[
                FoldPlan(
                    canonical_id=target,
                    canonical_title=by_id[target].title,
                    folded=[(i, by_id[i].title, 1.0) for i in folded],
                )
                for target, folded in sorted(folds.items())
            ]
        )
        applied = await apply_dedupe(session, repository_id, vector_store=None, plan=plan)
        counts["folded"] += applied.folded_count

    for rec_id in sorted(eligible - set(restates)):
        reason = retirement_reason(by_id[rec_id])
        if reason is not None:
            await _retire(session, by_id[rec_id], _REASONS[reason])
            counts[reason] += 1
    if counts:
        logger.info("decision_retention", repository_id=repository_id, **counts)
    return dict(counts)


async def _retire(session: AsyncSession, rec: DecisionRecord, reason: str) -> None:
    await dismiss_candidate(
        session, rec, reason=reason, accepter=RETENTION_SIGNER, kind=RETENTION_KIND
    )
