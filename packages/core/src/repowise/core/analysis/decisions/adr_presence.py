"""Keep each ADR record in step with its file at HEAD: followed, removed or back.

An ADR record states its decision in a tracked file. When git reports that file
renamed, the record follows it to the new path and keeps its identity. When the
file is gone at HEAD, the record is deprecated, the retirement that leaves
nothing in its place, with the commit and date that removed it as the reason:
it reads as background history, never as a rule in force. When a file this
pass removed comes back, so does the record's prior standing.

Judged against the tree at HEAD, not the update's diff, so ``init`` and
``update`` give the same answer, and an ADR deleted across several commits,
or by an update that failed, is still caught on the next run. Shallow clones
are skipped, as :mod:`.head_artifacts` skips them: a rename below the clone's
window would look like a deletion.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import structlog

from repowise.core.analysis.decisions.head_artifacts import HeadTree, _head_tree
from repowise.core.analysis.decisions.reverts import _git_out
from repowise.core.git_refs import is_shallow

logger = structlog.get_logger(__name__)

__all__ = ["REMOVED_FROM_TREE", "apply_adr_presence", "removed_label"]

#: How the reason of a retirement written here starts. Readers key on it.
REMOVED_FROM_TREE = "removed from the tree"


def removed_label(repo_path: Path | str, path: str) -> str:
    """``removed from the tree in <sha> on <date>``, from the commit that deleted *path*."""
    out = _git_out(repo_path, "log", "-1", "--diff-filter=D", "--format=%H %cs", "HEAD", "--", path)
    sha, _, day = (out or "").strip().partition(" ")
    return f"{REMOVED_FROM_TREE} in {sha[:12]} on {day}" if sha and day else REMOVED_FROM_TREE


async def apply_adr_presence(
    session: Any, repository_id: str, repo_path: Path | str | None
) -> dict[str, int]:
    """Follow renamed ADRs, retire deleted ones, restore ones that came back. Idempotent."""
    from repowise.core.persistence.crud.authority import deprecation_notes

    result = {"moved": 0, "removed": 0, "restored": 0}
    if not repo_path or not Path(repo_path).exists():
        return result
    records = await _adr_records(session, repository_id)
    # Git is asked nothing on a store without ADR records.
    tree = _tree_for(Path(repo_path), records) if records else None
    if tree is None:
        return result
    notes = await deprecation_notes(session, [r.id for r in records if r.status == "deprecated"])

    for rec in records:
        outcome = await _judge(session, rec, tree, notes.get(rec.id, ""), repo_path)
        if outcome:
            result[outcome] += 1

    if any(result.values()):
        await session.flush()
        logger.info("decisions.adr_presence", **result)
    return result


def _tree_for(root: Path, records: list[Any]) -> HeadTree | None:
    """HEAD's tree for *records*, or None on a shallow clone or a git failure."""
    if is_shallow(str(root)):
        return None
    # Only a live record's missing file pays for the rename walk: a retired one
    # whose file is still gone would otherwise pay it on every run.
    return _head_tree(root, [[r.evidence_file] for r in records if r.status != "deprecated"])


async def _adr_records(session: Any, repository_id: str) -> list[Any]:
    """ADR records this pass may move, retire or restore: not dismissed or superseded."""
    from sqlalchemy import select

    from repowise.core.persistence.models import DecisionRecord

    query = select(DecisionRecord).where(
        DecisionRecord.repository_id == repository_id,
        DecisionRecord.source == "adr",
        DecisionRecord.evidence_file.is_not(None),
        DecisionRecord.status.not_in(("dismissed", "superseded")),
    )
    return list((await session.execute(query)).scalars().all())


async def _judge(
    session: Any, rec: Any, tree: HeadTree, note: str, repo_path: Path | str
) -> str | None:
    """What happened to *rec*'s file: ``moved``, ``removed``, ``restored`` or None."""
    if rec.status != "deprecated":
        return await _follow_or_retire(session, rec, tree, repo_path)
    # A deprecation somebody else wrote is theirs to undo.
    back = tree.current(rec.evidence_file)
    if back is None or not note.startswith(REMOVED_FROM_TREE):
        return None
    return "restored" if await _restore(session, rec, back) else None


async def _follow_or_retire(
    session: Any, rec: Any, tree: HeadTree, repo_path: Path | str
) -> str | None:
    """``moved`` or ``removed`` when *rec*'s ADR file moved or left HEAD, else None."""
    from repowise.core.persistence.crud.authority import (
        AcceptanceRefusedError,
        deprecate_decision,
    )

    old = rec.evidence_file
    new = tree.current(old)
    if new == old:
        return None
    if new is not None:
        return "moved" if await _move_evidence(session, rec, old, new) else None
    try:
        await deprecate_decision(
            session,
            rec,
            reason=removed_label(repo_path, old),
            artifact=old,
            kind="import",
        )
    except AcceptanceRefusedError:
        # Pinned: a person holds it as law, and only a person retires it.
        return None
    return "removed"


async def _move_evidence(session: Any, rec: Any, old: str, new: str) -> bool:
    """Point *rec* and its ADR evidence rows at *new*; the id is untouched.

    False, moving nothing, when a record of the same title already reads
    *new*: the two would collide on the record key. Ceiling: the duplicate is
    left for review rather than merged here.
    """
    from sqlalchemy import select

    from repowise.core.persistence.models import DecisionEvidence, DecisionRecord

    clash = await session.execute(
        select(DecisionRecord.id).where(
            DecisionRecord.repository_id == rec.repository_id,
            DecisionRecord.title == rec.title,
            DecisionRecord.source == rec.source,
            DecisionRecord.evidence_file == new,
        )
    )
    if clash.first() is not None:
        return False

    rows = (
        (
            await session.execute(
                select(DecisionEvidence).where(DecisionEvidence.decision_id == rec.id)
            )
        )
        .scalars()
        .all()
    )
    taken = {(r.source, r.evidence_commit) for r in rows if r.evidence_file == new}
    for row in rows:
        if row.evidence_file != old:
            continue
        if (row.source, row.evidence_commit) in taken:
            await session.delete(row)  # the new path already carries this evidence
        else:
            row.evidence_file = new
    rec.evidence_file = new
    return True


async def _restore(session: Any, rec: Any, path: str) -> bool:
    """Undo this pass's retirement of *rec*, whose file is back at *path*.

    False when it could not: the path is taken, or the log refused the grant.
    """
    from repowise.core.persistence.crud.authority import (
        AcceptanceRefusedError,
        is_accepted,
        record_acceptance,
    )
    from repowise.core.persistence.decision_graph import sync_links_from_record
    from repowise.core.persistence.models import DecisionCandidateMeta

    if rec.evidence_file != path and not await _move_evidence(
        session, rec, rec.evidence_file, path
    ):
        return False
    if await is_accepted(session, rec.id):
        # The tracked file granted it once and is back to grant it again.
        try:
            await record_acceptance(
                session,
                rec,
                action="accepted",
                currency="active",
                artifact=path,
                kind="import",
                note="accepted by a tracked decision record back in the tree",
            )
        except AcceptanceRefusedError:
            return False
        return True
    meta = await session.get(DecisionCandidateMeta, rec.id)
    if meta is not None:
        meta.dismissed_reason = ""
        meta.dismissed_by = meta.dismissed_by_kind = None
    # ``proposed``, as a reverted revert restores: one confirm away from active.
    rec.status = "proposed"
    await sync_links_from_record(session, rec)
    return True
