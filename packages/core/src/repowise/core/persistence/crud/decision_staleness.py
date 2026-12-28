"""Staleness scoring for decisions, from the git history of the files they name."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..decision_graph import sync_links_from_record
from ..models import DecisionEvidence, DecisionRecord, GitMetadata, _now_utc
from .host_authority import acceptances

if TYPE_CHECKING:
    from repowise.core.analysis.decisions.rule_check import RuleCheck

logger = structlog.get_logger(__name__)


async def _fill_git_meta_gaps(
    session: AsyncSession,
    repository_id: str,
    git_meta_map: dict[str, dict],
    wanted: set[str],
) -> dict[str, dict]:
    """``git_meta_map`` widened with persisted rows for the *wanted* paths.

    The caller's map is one run's git metadata, and on an incremental update
    that is only the files that changed in it. Staleness scoring reads a path
    with no entry as a file that is gone and scores it 1.00, so every decision
    over an untouched file went maximally stale for not having been touched.
    The persisted rows cover every file the index has seen, which is the set
    that answers "is this file still here"; a path missing from those too is
    genuinely untracked and still scores 1.00. The run's own entries win —
    they are this run's fresher numbers for the files it re-read.
    """
    missing = wanted - git_meta_map.keys()
    if not missing:
        return git_meta_map

    filled: dict[str, dict] = {}
    # Chunked so the IN clause stays under SQLite's bind-parameter ceiling.
    batch = sorted(missing)
    for start in range(0, len(batch), 500):
        rows = await session.execute(
            select(GitMetadata).where(
                GitMetadata.repository_id == repository_id,
                GitMetadata.file_path.in_(batch[start : start + 500]),
            )
        )
        for row in rows.scalars().all():
            filled[row.file_path] = {
                col.name: getattr(row, col.name)
                for col in row.__table__.columns
                if col.name not in ("id", "repository_id")
            }
    filled.update(git_meta_map)
    return filled


async def recompute_decision_staleness(
    session: AsyncSession,
    repository_id: str,
    git_meta_map: dict[str, dict],
    repo_path: Path | str | None = None,
) -> int:
    """Recompute staleness_score for all active decisions. Returns update count.

    With *repo_path*, each record is scored from when its own evidence commits
    landed, when that is after its birth; without it, from its birth alone.
    A later reviewed grant (see :func:`latest_grant_times`) moves the anchor
    to it either way.

    Also fills ``last_code_change`` from the same per-file dates the score is
    counted from, and re-derives ``affected_modules_json`` from the files each
    record names.
    The two belong in one pass because they are one repair: a record's module
    linkage used to be the first path segment, which in a ``packages/`` layout
    made almost every record claim ``packages`` or ``tests``, and the rows that
    predate the fix carry it. Deriving here rather than in a data migration
    keeps the single-repair-path rule — the one this repo already learned when
    an alembic migration and a runtime repair disagreed about confidence.
    """
    result = await session.execute(
        select(DecisionRecord).where(
            DecisionRecord.repository_id == repository_id,
            DecisionRecord.status.in_(["active", "proposed"]),
        )
    )
    decisions = list(result.scalars().all())

    affected_by_id: dict[str, list[str]] = {}
    for dec in decisions:
        affected = json.loads(dec.affected_files_json)
        if affected:
            affected_by_id[dec.id] = affected

    remodelled = _backfill_module_nodes(decisions, affected_by_id)
    modules_updated = len(remodelled)
    # This repair runs after ``backfill_decision_node_links`` on both index
    # paths, so a module array it rewrites here would otherwise keep the link
    # the backfill had already judged correct.
    for dec in remodelled:
        await sync_links_from_record(session, dec)
    if not affected_by_id:
        if modules_updated:
            await session.flush()
        return 0

    git_meta_map = await _fill_git_meta_gaps(
        session,
        repository_id,
        git_meta_map,
        {fp for paths in affected_by_id.values() for fp in paths},
    )

    landings = _evidence_landings(repo_path, decisions, affected_by_id)
    grants = await latest_grant_times(session, repository_id)
    rule_files = await _rule_scopes(session, repository_id, affected_by_id)
    now = _now_utc()
    updated = 0
    dated = 0
    for dec in decisions:
        affected = affected_by_id.get(dec.id)
        if not affected:
            continue

        # Before the conventions skip below: a date is a fact about the code,
        # not a score, so it is filled for every scoped record.
        if _refresh_last_code_change(dec, affected, git_meta_map, now):
            dated += 1

        # The source writes its own conformance share, and a git-diff score
        # would overwrite it. Only the score is skipped; the repairs above
        # still apply.
        if dec.source == "conventions":
            continue

        if _rescore_staleness(
            dec, rule_files[dec.id], git_meta_map, now, landings, grants.get(dec.id)
        ):
            updated += 1

    checked = 0
    if repo_path is not None:
        checked = await _recheck_rules(
            session, repository_id, decisions, rule_files, landings, grants, Path(repo_path), now
        )
    if updated or modules_updated or dated or checked:
        await session.flush()
    # Deliberately the staleness count alone. The callers print this as
    # "N decisions rescored"; folding the module repair or the date fill into
    # it would report a rescore that did not happen.
    return updated


def _refresh_last_code_change(
    dec: DecisionRecord, affected: list[str], git_meta_map: dict[str, dict], now: datetime
) -> bool:
    """Fill ``last_code_change`` from the files' git dates; True when it moved."""
    # Function-local, like every other analysis import here: the persistence
    # layer cannot depend on analysis at module scope.
    from repowise.core.analysis.decisions.extractor import DecisionExtractor, _as_aware_utc

    last_change = DecisionExtractor.last_code_change(affected, git_meta_map)
    stored = dec.last_code_change
    # SQLite drops tzinfo, so an aware value would differ from the naive
    # one it just wrote and rewrite ``updated_at`` on every run.
    if last_change == (_as_aware_utc(stored) if stored else None):
        return False
    dec.last_code_change = last_change
    dec.updated_at = now
    return True


def _evidence_landings(
    repo_path: Path | str | None,
    decisions: list[DecisionRecord],
    affected_by_id: dict[str, list[str]],
) -> dict:
    """Landings of every scoped record's evidence commits, in one git read."""
    if repo_path is None:
        return {}
    from repowise.core.analysis.decisions.landing import evidence_landings

    return evidence_landings(
        repo_path,
        (
            sha
            for dec in decisions
            if dec.id in affected_by_id
            for sha in json.loads(dec.evidence_commits_json or "[]")
        ),
    )


#: Origins whose files never carry a decision's rule: a test edit or a docs
#: rewrite is not the governed code moving.
_NOT_RULE_ORIGINS = frozenset({"test", "docs_example", "data"})


async def _rule_scopes(
    session: AsyncSession, repository_id: str, affected_by_id: dict[str, list[str]]
) -> dict[str, list[str]]:
    """Each record's files less its test and docs files, by id.

    Churn and the rule check both read this list. The origin is the stored
    ``code_origin``, and ``path_origin`` only for a file the store has not scored.
    """
    from repowise.core.analysis.test_reach.db import stored_origins
    from repowise.core.code_origin import path_origin

    paths = sorted({p for ps in affected_by_id.values() for p in ps})
    stored = await stored_origins(session, repository_id, paths)
    keep = {p for p in paths if (stored.get(p) or path_origin(p)) not in _NOT_RULE_ORIGINS}
    return {rid: [p for p in ps if p in keep] for rid, ps in affected_by_id.items()}


def _moved_in_force(
    decisions: list[DecisionRecord], rule_files: dict[str, list[str]]
) -> tuple[list[DecisionRecord], list[DecisionRecord]]:
    """In-force records whose rule files moved since their anchor, and the rest with a verdict.

    A verdict on a record that no longer qualifies (its files back to unmoved
    after a grant, or a scope left with only test files) no longer describes it.
    """
    moved, settled = [], []
    for d in decisions:
        if d.status != "active" or d.source == "conventions":
            continue
        if rule_files.get(d.id) and (d.staleness_score or 0.0) > 0.0:
            moved.append(d)
        elif d.rule_check is not None:
            settled.append(d)
    return moved, settled


def _due(moved: list[DecisionRecord], repo_path: Path) -> list[DecisionRecord]:
    """The records changed since their last verdict: never checked, or a named file
    committed after the commit that verdict was read at."""
    from repowise.core.analysis.decisions.extractor import _as_aware_utc
    from repowise.core.analysis.decisions.rule_check import commit_times

    checked_at = commit_times(repo_path, {d.rule_checked_commit for d in moved} - {None})
    return [
        d
        for d in moved
        if d.rule_check is None
        or d.rule_checked_commit not in checked_at
        or (
            d.last_code_change is not None
            and _as_aware_utc(d.last_code_change) > checked_at[d.rule_checked_commit]
        )
    ]


async def _code_quotes(session: AsyncSession, ids: list[str]) -> dict[str, list[tuple[str, str]]]:
    """``(file, quote)`` of each record's evidence written in a code file, by id."""
    from repowise.core.analysis.decisions.rule_check import CODE_QUOTE_SOURCES

    quotes: dict[str, list[tuple[str, str]]] = {}
    ev = DecisionEvidence
    for start in range(0, len(ids), 500):  # one read per 500 ids, under the bind ceiling
        rows = await session.execute(
            select(ev.decision_id, ev.evidence_file, ev.source_quote).where(
                ev.decision_id.in_(ids[start : start + 500]),
                ev.source.in_(sorted(CODE_QUOTE_SOURCES)),
            )
        )
        for did, path, quote in rows.all():
            if path and quote:
                quotes.setdefault(did, []).append((path, quote))
    return quotes


async def _recheck_rules(
    session: AsyncSession,
    repository_id: str,
    decisions: list[DecisionRecord],
    rule_files: dict[str, list[str]],
    landings: dict,
    grants: dict[str, datetime],
    repo_path: Path,
    now: datetime,
) -> int:
    """Re-read whether each in-force record's rule still holds; the count of rows written.

    Two readings: whether a change to the record's files took away what its
    rule rests on (records whose files moved), and whether the code it
    describes is in the repository at all (every in-force record with files).
    Best-effort: a git failure or timeout leaves every verdict as it was and
    the churn pass that ran before it stands.
    """
    moved, settled = _moved_in_force(decisions, rule_files)
    # A verdict on a record that no longer qualifies is cleared, unless a
    # reading below gives it a new one. A ``not_in_code`` reading on a record
    # with files is left to that reading, so a failed git read keeps it.
    found: dict[str, RuleCheck | None] = {
        d.id: None for d in settled if not (rule_files.get(d.id) and _read_unbuilt(d))
    }
    try:
        found.update(await _churn_verdicts(session, moved, rule_files, landings, grants, repo_path))
        found.update(
            await _unbuilt_verdicts(session, repository_id, decisions, rule_files, found, repo_path)
        )
    except Exception as exc:  # git missing, a timeout: the churn verdict stands
        logger.warning("decision_rule_check_skipped", error=str(exc))
    by_id = {d.id: d for d in decisions}
    for rid, verdict in found.items():
        _store_verdict(by_id[rid], verdict, now)
    return len(found)


def _store_verdict(dec: DecisionRecord, found: RuleCheck | None, now: datetime) -> None:
    """Write *found* on *dec*; ``updated_at`` moves only when the verdict does.

    An unbuilt reading is taken again at every HEAD, so the commit it was read
    at is kept until the reading changes: restamping it would rewrite the row
    on every index.
    """
    verdict = (found.verdict, found.basis) if found else (None, None)
    if (dec.rule_check, dec.rule_check_basis) == verdict and _read_unbuilt(dec):
        return
    if (dec.rule_check, dec.rule_check_basis) != verdict:
        dec.rule_check, dec.rule_check_basis = verdict
        if found is not None:
            dec.updated_at = now
    dec.rule_checked_commit = found.commit if found else None


async def _churn_verdicts(
    session: AsyncSession,
    moved: list[DecisionRecord],
    rule_files: dict[str, list[str]],
    landings: dict,
    grants: dict[str, datetime],
    repo_path: Path,
) -> dict[str, RuleCheck]:
    """:func:`check_rules` over the moved records changed since their last verdict."""
    from repowise.core.analysis.decisions.landing import record_landing
    from repowise.core.analysis.decisions.rule_check import RuleClaim, check_rules
    from repowise.core.analysis.decisions.staleness import _anchor

    due = _due(moved, repo_path) if moved else []
    if not due:
        return {}
    quotes = await _code_quotes(session, [d.id for d in due])
    claims = {}
    for dec in due:
        evidence = json.loads(dec.evidence_commits_json or "[]")
        landing = record_landing(evidence, landings, dec.created_at)
        anchor = _anchor(dec.created_at, landing.at if landing else None, grants.get(dec.id))
        # No birth to anchor at: before any history, so the check reads it
        # as unread and stamps it rather than leaving it due every run.
        claims[dec.id] = RuleClaim(
            texts=(dec.title or "", dec.decision or ""),
            quotes=tuple(quotes.get(dec.id, ())),
            scope=tuple(rule_files[dec.id]),
            anchor=anchor or datetime.fromtimestamp(0, UTC),
        )
    return check_rules(repo_path, claims)


async def _unbuilt_verdicts(
    session: AsyncSession,
    repository_id: str,
    decisions: list[DecisionRecord],
    rule_files: dict[str, list[str]],
    found: dict[str, RuleCheck | None],
    repo_path: Path,
) -> dict[str, RuleCheck | None]:
    """``drifted`` for in-force records whose code is not in the repository at HEAD.

    Only a record somebody put in force describes code that should exist: a
    proposed one is a plan. A record mined from a code comment is in the code
    by construction. A verdict that already says what went away stands; a
    stored ``not_in_code`` the check no longer finds is cleared, so a record
    whose files moved is read for churn again on the next run.
    """
    from repowise.core.analysis.decisions.rule_check import RuleClaim, unbuilt_rules

    read = [d for d in decisions if rule_files.get(d.id) and _describes_code(d, found)]
    if not read:
        return {}
    claims = {
        d.id: RuleClaim(
            texts=(d.title or "", d.decision or ""),
            quotes=(),
            scope=tuple(rule_files[d.id]),
            anchor=datetime.fromtimestamp(0, UTC),
            set_aside=tuple(json.loads(d.alternatives_json or "[]")),
        )
        for d in read
    }
    unbuilt = unbuilt_rules(repo_path, claims, await _origin_reader(session, repository_id))
    if unbuilt is None:  # git could not answer: every stored reading stands
        return {}
    # A stored reading the check no longer makes, and no other verdict replaced.
    kept = unbuilt.keys() | found.keys()
    cleared = {d.id: None for d in read if d.id not in kept and _read_unbuilt(d)}
    return {**cleared, **unbuilt}


def _read_unbuilt(dec: DecisionRecord) -> bool:
    """Whether *dec*'s stored verdict is the reading that its code is not there."""
    from repowise.core.analysis.decisions.lifecycle import RULE_NOT_IN_CODE

    return (dec.rule_check_basis or "").startswith(RULE_NOT_IN_CODE)


def _describes_code(dec: DecisionRecord, found: dict[str, RuleCheck | None]) -> bool:
    """Whether *dec* is in force, describes code it was not read from, and has no
    verdict yet naming something its code lost."""
    from repowise.core.analysis.decisions.rule_check import CODE_QUOTE_SOURCES, NOT_IN_CODE

    return (
        dec.status == "active"
        and dec.source not in CODE_QUOTE_SOURCES
        and dec.source != "conventions"
        and not _drifted_elsewhere(dec, found, NOT_IN_CODE)
    )


def _drifted_elsewhere(
    dec: DecisionRecord, found: dict[str, RuleCheck | None], unbuilt: str
) -> bool:
    """Whether *dec* already reads ``drifted`` for something its code lost."""
    from repowise.core.analysis.decisions.lifecycle import RULE_DRIFTED

    if dec.id in found:
        now = found[dec.id]
        verdict, basis = (now.verdict, now.basis) if now else (None, None)
    else:
        verdict, basis = dec.rule_check, dec.rule_check_basis
    return verdict == RULE_DRIFTED and not (basis or "").startswith(unbuilt)


async def _origin_reader(session: AsyncSession, repository_id: str) -> Callable[[str], str]:
    """Each path's stored ``code_origin`` (``path_origin`` for a file the store has
    not scored), with a prose document read as ``docs_example``."""
    from repowise.core.analysis.test_reach.db import stored_origins
    from repowise.core.code_origin import path_origin
    from repowise.core.support_paths import DOC_EXTENSIONS, classification_token

    stored = await stored_origins(session, repository_id, None)
    # ``.txt`` is prose and build input alike (``CMakeLists.txt``, ``requirements.txt``).
    prose = DOC_EXTENSIONS - {".txt"}

    def origin_of(path: str) -> str:
        if classification_token(path) in prose:
            return "docs_example"
        return stored.get(path) or path_origin(path)

    return origin_of


def _rescore_staleness(
    dec: DecisionRecord,
    affected: list[str],
    git_meta_map: dict[str, dict],
    now: datetime,
    landings: dict,
    accepted_at: datetime | None = None,
) -> bool:
    """Recompute the git-diff staleness score; True when it moved by more than 0.01."""
    from repowise.core.analysis.decisions.extractor import DecisionExtractor
    from repowise.core.analysis.decisions.landing import record_landing

    landing = record_landing(
        json.loads(dec.evidence_commits_json or "[]"), landings, dec.created_at
    )
    new_score = DecisionExtractor.compute_staleness(
        dec.created_at,
        affected,
        git_meta_map,
        landed_at=landing.at if landing else None,
        accepted_at=accepted_at,
    )
    if abs(new_score - dec.staleness_score) > 0.01:
        dec.staleness_score = round(new_score, 3)
        dec.updated_at = now
        return True
    return False


def _backfill_module_nodes(
    decisions: list[DecisionRecord],
    affected_by_id: dict[str, list[str]],
) -> list[DecisionRecord]:
    """Re-derive each record's module linkage from its files.

    Returns the records whose array moved, because the caller has to relink
    each one: this rewrites half a record's scope and the graph holds the
    other half.

    Records naming no file are left alone: there is nothing to derive from, and
    an invented scope is worse than an absent one.
    """
    from repowise.core.analysis.decisions.scope import resolve_module_nodes

    moved = []
    for dec in decisions:
        affected = affected_by_id.get(dec.id)
        if not affected:
            continue
        derived = resolve_module_nodes(affected)
        if derived != json.loads(dec.affected_modules_json or "[]"):
            dec.affected_modules_json = json.dumps(derived)
            moved.append(dec)
    return moved


#: Signers whose grant means someone read the code as it stood. An ``import``
#: row is stamped when a manifest, migration or tracked ADR is applied on this
#: machine, which says nothing about when the code was last reviewed.
_REVIEWING_KINDS = ("person", "agent")


async def latest_grant_times(
    session: AsyncSession,
    repository_id: str,
    decision_ids: Iterable[str] | None = None,
) -> dict[str, datetime]:
    """When each decision was last accepted, reaffirmed or merged into, by id.

    Reviewed grants only (see :data:`_REVIEWING_KINDS`). Staleness counts
    from here when it is later than the record's birth and landing.
    """
    from repowise.core.analysis.decisions.lifecycle import GRANTING_ACTIONS

    a = acceptances()
    q = (
        select(a.decision_id, func.max(a.created_at))
        .where(
            a.repository_id == repository_id,
            a.action.in_(sorted(GRANTING_ACTIONS)),
            a.accepter_kind.in_(_REVIEWING_KINDS),
        )
        .group_by(a.decision_id)
    )
    if decision_ids is not None:
        q = q.where(a.decision_id.in_(sorted(set(decision_ids))))
    return dict((await session.execute(q)).all())


async def regranted_score(
    session: AsyncSession, record: DecisionRecord, accepted_at: datetime
) -> float | None:
    """*record*'s staleness counted from a grant at *accepted_at*, when that lowers it.

    A later anchor only lowers the score. A rise means a file this store has
    no metadata for yet, such as one added since the last index, which the
    next index scores with the full picture, so it reads as ``None``.
    """
    from repowise.core.analysis.decisions.staleness import compute_staleness

    affected = json.loads(record.affected_files_json or "[]")
    scope = (await _rule_scopes(session, record.repository_id, {record.id: affected}))[record.id]
    git_meta = await _fill_git_meta_gaps(session, record.repository_id, {}, set(scope))
    score = compute_staleness(record.created_at, scope, git_meta, accepted_at=accepted_at)
    return score if score < (record.staleness_score or 0.0) else None


async def rescore_decision_staleness(session: AsyncSession, record: DecisionRecord) -> None:
    """Rescore one record from persisted git metadata, anchored at its latest grant.

    Called right after a grant so ``needs_review`` clears without waiting for
    the next index. No evidence landing is read, since a grant just written is
    later than any landing, so a record with no reviewed grant is left to
    :func:`recompute_decision_staleness`, which reads landings.
    """
    affected = json.loads(record.affected_files_json or "[]")
    # Conventions write their own conformance share; see the batch path.
    if not affected or record.source == "conventions":
        return
    grants = await latest_grant_times(session, record.repository_id, [record.id])
    if record.id not in grants:
        return
    score = await regranted_score(session, record, grants[record.id])
    if score is not None:
        record.staleness_score = score
        record.updated_at = _now_utc()
    # The grant is a reading of the rule against the code as it stands, so an
    # earlier verdict no longer applies. Cleared rather than set to ``holds``:
    # the re-anchored score above already reads ``active``, and a ``holds``
    # would outlive a later move of the files on an index with no checkout to
    # check against. The next index with one checks it from the grant onward.
    record.rule_check = record.rule_check_basis = record.rule_checked_commit = None


def is_stale(currency: str | None) -> bool:
    """The one meaning of a stale decision: accepted, at effective ``needs_review``.

    *currency* is from ``decision_currencies``, where a candidate is ``None``.
    A candidate's staleness score is a fact about its files, not a decision
    going stale, so it never counts.
    """
    return currency == "needs_review"


async def changed_scope_files(
    session: AsyncSession, repository_id: str, records: Iterable[DecisionRecord]
) -> dict[str, list[str]]:
    """The governed files each of *records* counts as changed, latest change first.

    Read back from the stored score (:func:`compute_staleness`: the share of
    the scope committed to after one moment), so the names match it and no git
    is read: that many files, those the index no longer tracks (last in the
    list) and then the most recently committed. The scope can be edited after
    it was scored, so a file with no commit since the record was made or last
    accepted is never named. A record scored another way (``conventions``) or
    at zero names none.
    """
    from repowise.core.analysis.decisions.staleness import _anchor, _as_aware_utc

    records = list(records)
    scored = {
        r.id: (json.loads(r.affected_files_json or "[]"), r.staleness_score or 0.0)
        for r in records
        if r.source != "conventions" and (r.staleness_score or 0.0) > 0.0
    }
    scopes = await _rule_scopes(session, repository_id, {i: f for i, (f, _) in scored.items()})
    paths = sorted({p for scope in scopes.values() for p in scope})
    grants = await latest_grant_times(session, repository_id) if paths else {}
    since = {r.id: _anchor(r.created_at, None, grants.get(r.id)) for r in records}
    committed: dict[str, datetime | None] = {}
    for start in range(0, len(paths), 500):  # under SQLite's bind ceiling
        rows = await session.execute(
            select(GitMetadata.file_path, GitMetadata.last_commit_at).where(
                GitMetadata.repository_id == repository_id,
                GitMetadata.file_path.in_(paths[start : start + 500]),
            )
        )
        committed.update((path, _as_aware_utc(at) if at else None) for path, at in rows.all())
    out: dict[str, list[str]] = {}
    for rid, scope in scopes.items():
        born = since[rid]
        dated = sorted(
            (p for p in scope if (at := committed.get(p)) and born and at > born),
            key=lambda p: committed[p],
            reverse=True,
        )
        gone = [p for p in scope if p not in committed]
        changed = round(scored[rid][1] * len(scope))
        named = [*dated[: max(changed - len(gone), 0)], *gone[:changed]]
        out[rid] = list(dict.fromkeys(named))
    return out


async def get_stale_decisions(
    session: AsyncSession,
    repository_id: str,
    records: Iterable[DecisionRecord] | None = None,
) -> list[DecisionRecord]:
    """The decisions in *records* (default: the repository's) that :func:`is_stale`."""
    from .authority import decision_currencies

    if records is None:
        records = await session.scalars(
            select(DecisionRecord).where(DecisionRecord.repository_id == repository_id)
        )
    records = list(records)
    currencies = await decision_currencies(session, repository_id, records)
    return [r for r in records if is_stale(currencies.get(r.id))]
