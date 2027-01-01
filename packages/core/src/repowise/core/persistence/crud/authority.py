"""Acceptance, candidate review, and id continuity.

The write side of the three-entity contract. ``decisions.py`` owns extraction's
accretion path and knows nothing about authority; everything that turns a
candidate into a decision, or moves one through review, is here.

One rule shapes the module: :func:`record_acceptance` is the only writer of
``decision_acceptances``, and it refuses anything the acceptance contract does
not cover. Every review action goes through it, so no caller can invent a
shortcut past the reason/scope/evidence/identity/kind requirement.

The six review verbs below default ``kind`` to ``person`` because that is what
they are: the verbs a human review surface calls. ``record_acceptance`` has no
default, so no caller reaches the log without naming one. The default is a
convention, not a check — what stops an agent signing as a person is that it
says ``--agent``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.decisions.lifecycle import (
    ACCEPTANCE_ACTIONS,
    ACCEPTER_SESSION_MAX,
    HISTORY_CURRENCIES,
    MARK_ACTIONS,
    NO_ACCEPTANCE_IDENTITY_BLOCKER,
    NO_SCOPE_BLOCKER,
    PIN_ENDING_ACTIONS,
    RETIRED_STATUSES,
    STORED_CURRENCIES,
    AcceptanceRequirement,
    acceptance_blockers,
    accepter_kind_blocker,
    effective_currency,
    is_governing,
    is_repo_wide,
    legacy_status_for_currency,
    machine_grant_blocker,
    named_scope,
    record_evidence,
    record_scope,
    requirement,
)
from repowise.core.analysis.decisions.lifecycle import (
    record_blockers as _record_blockers,
)
from repowise.core.analysis.decisions.scope import SCOPE_BASIS_STATED, binds_to_paths

from ..decision_graph import (
    set_record_scope,
    sync_links_from_record,
    upsert_decision_edge,
)
from ..models import (
    MERGED_REASON,
    SUPERSEDED_REASON,
    DecisionAcceptance,
    DecisionAlias,
    DecisionCandidateMeta,
    DecisionRecord,
    _now_utc,
)
from ..sql import LIKE_ESCAPE, escape_like
from .decision_private import servable_rows
from .host_authority import acceptances, regranted_fields

__all__ = [
    "ACCEPTED_SQL_PREDICATE",
    "SUPERSEDED_REASON",
    "AcceptanceRefusedError",
    "AcceptanceSignature",
    "AmbiguousDecisionIdError",
    "accept_decision",
    "accepted_decision_ids",
    "accepted_predicate",
    "candidate_predicate",
    "candidate_review_signals",
    "count_decisions_by_lane",
    "current_currency",
    "decision_currencies",
    "decision_fields",
    "decision_signatures",
    "deprecate_decision",
    "dismiss_candidate",
    "governing_decisions_by_file",
    "hold_decision",
    "is_accepted",
    "is_pinned",
    "latest_acceptance",
    "list_candidates",
    "merge_candidate",
    "names_a_scope",
    "pinned_decision_ids",
    "reaffirm_decision",
    "record_acceptance",
    "record_blockers",
    "request_split",
    "resolve_decision_id",
    "resolve_decision_id_prefix",
    "return_to_review",
    "set_pinned",
    "supersede_decision",
    "upsert_candidate_meta",
]


#: Retries for the read-then-write ``seq`` allocation. Two is enough for the
#: only contention this has: two acceptances of one decision landing together.
_SEQ_RETRIES = 3


class AcceptanceRefusedError(ValueError):
    """An acceptance was attempted without what acceptance requires.

    Carries the individual blockers so a caller can tell the user which of the
    four is missing rather than restating the whole contract.
    """

    def __init__(self, blockers: list[str]) -> None:
        self.blockers = blockers
        super().__init__("; ".join(blockers))


# ---------------------------------------------------------------------------
# Reading authority
# ---------------------------------------------------------------------------


def accepted_predicate() -> Any:
    """A ``WHERE`` clause restricting a ``DecisionRecord`` query to decisions.

    Every governance read adds this. Written once rather than per caller
    because the previous arrangement — each surface spelling out its own
    ``status == "active"`` — is how the same question came to have four
    different answers across the CLI, the MCP tools and two web surfaces.
    """
    a = acceptances()
    return select(a.id).where(a.decision_id == DecisionRecord.id).exists()


def candidate_predicate() -> Any:
    """A ``WHERE`` clause restricting a ``DecisionRecord`` query to candidates.

    Never accepted, and not retired. The second half is what keeps a
    dismissed candidate, or one a later commit superseded, out of a review
    queue while :func:`count_decisions_by_lane` keeps it out of the totals, so
    the two cannot report different backlogs off the same store.
    """
    return ~accepted_predicate() & _not_retired()


def _not_retired() -> Any:
    """``status`` is not one a retirement wrote (dismissed, deprecated, superseded)."""
    return DecisionRecord.status.notin_(sorted(RETIRED_STATUSES))


#: The same predicate for the hook path, which opens the store with stdlib
#: sqlite3 and cannot import the ORM. Correlated on ``decision_records.id``, so
#: it drops into an existing ``WHERE`` unchanged.
ACCEPTED_SQL_PREDICATE = (
    "EXISTS (SELECT 1 FROM decision_acceptances a "
    "WHERE a.decision_id = decision_records.id)"
)


async def latest_acceptance(
    session: AsyncSession, decision_id: str
) -> DecisionAcceptance | None:
    """The acceptance row that currently governs *decision_id*, if any.

    ``None`` means the record is a candidate. This is the one predicate that
    separates the two entities; every governance read is a join onto it.
    """
    a = acceptances()
    result = await session.execute(
        select(a)
        .where(a.decision_id == decision_id, _authority_row(a))
        .order_by(a.seq.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


def _authority_row(a: Any) -> Any:
    """A row of *a* that can be a decision's current authority: anything but a mark."""
    return a.action.notin_(sorted(MARK_ACTIONS))


async def accepted_evidence(session: AsyncSession, decision_id: str) -> list[str]:
    """The evidence the latest acceptance that named any rests on, or ``[]``.

    Evidence given at ``confirm`` is stored on its acceptance row, not on the
    record, so this is where a later action finds what the decision stands on.
    """
    a = acceptances()
    rows = await session.scalars(
        select(a.evidence_json).where(a.decision_id == decision_id).order_by(a.seq.desc())
    )
    for raw in rows:
        evidence = [item for item in json.loads(raw or "[]") if isinstance(item, str) and item]
        if evidence:
            return evidence
    return []


async def accepted_scope(session: AsyncSession, decision_id: str) -> list[str]:
    """The scope the latest acceptance that named any rests on, or ``[]``.

    A record's own file list is pruned when those files stop being indexed, so
    an accepted decision can end up naming nothing. What it was accepted over
    is still on its acceptance rows, which is where a later action has to look
    before it decides the decision can no longer be retired.
    """
    a = acceptances()
    rows = await session.scalars(
        select(a.scope_json).where(a.decision_id == decision_id).order_by(a.seq.desc())
    )
    for raw in rows:
        scope = [item for item in json.loads(raw or "[]") if isinstance(item, str) and item]
        if scope:
            return scope
    return []


async def is_accepted(session: AsyncSession, decision_id: str) -> bool:
    """Whether *decision_id* has ever been accepted."""
    return await latest_acceptance(session, decision_id) is not None


async def accepted_decision_ids(
    session: AsyncSession,
    repository_id: str,
    *,
    governing_only: bool = False,
) -> set[str]:
    """Ids of every accepted decision in *repository_id*.

    With *governing_only*, drops the ones in the history lane (withdrawn, or
    naming only files gone at HEAD) so the caller is left with what still binds.
    The subquery picks the highest ``seq`` per decision, which is the append-only
    log's way of saying "current".
    """
    a = acceptances()
    if not governing_only:
        q = select(a.decision_id).join(*_latest_acceptance_join(a, repository_id))
        return set((await session.execute(q)).scalars().all())
    q = (
        select(a.decision_id, a.currency, *_CURRENCY_COLUMNS)
        .join(*_latest_acceptance_join(a, repository_id))
        .join(DecisionRecord, DecisionRecord.id == a.decision_id)
    )
    return {
        did
        for did, stored, *cols in (await session.execute(q)).all()
        if _row_currency(stored, *_regranted(did, cols)) not in HISTORY_CURRENCIES
    }


#: The record columns :func:`effective_currency` reads, for queries that skip the ORM row.
_CURRENCY_COLUMNS = (
    DecisionRecord.affected_files_json,
    DecisionRecord.affected_modules_json,
    DecisionRecord.staleness_score,
    DecisionRecord.kind,
    DecisionRecord.artifacts_gone,
    DecisionRecord.rule_check,
)


def _row_currency(
    stored: str,
    files_json: Any,
    modules_json: Any,
    staleness: Any,
    kind: Any,
    gone: Any,
    rule_check: Any,
) -> str:
    """:func:`effective_currency` over the :data:`_CURRENCY_COLUMNS` of one record."""
    fields = {"affected_files": files_json, "affected_modules": modules_json, "kind": kind}
    return effective_currency(
        stored,
        has_scope=bool(record_scope(fields)),
        staleness=staleness or 0.0,
        repo_wide=is_repo_wide(fields),
        artifacts_gone=bool(gone),
        rule_check=rule_check,
    )


async def decision_currencies(
    session: AsyncSession,
    repository_id: str,
    records: Iterable[DecisionRecord],
) -> dict[str, str]:
    """Effective currency per decision id. A candidate is absent from the map.

    The batched form of :func:`current_currency`, and the primitive every read
    surface splits its lanes with. One query for the repository's current
    acceptances, then :func:`effective_currency` per record, because the
    ``needs_review`` and ``uncheckable`` derivations need the record's scope and
    staleness and the acceptance row does not carry them.

    Absent means candidate, which is the only test that separates the two
    entities. Reading ``status == "active"`` instead is the same question with a
    different answer: the column is a projection every writer keeps in step, so
    it agrees right up until something writes it without an acceptance.
    """
    a = acceptances()
    q = select(a.decision_id, a.currency).join(*_latest_acceptance_join(a, repository_id))
    stored = {did: currency for did, currency in (await session.execute(q)).all()}

    out: dict[str, str] = {}
    for record in records:
        currency = stored.get(record.id)
        if currency is None:
            continue
        out[record.id] = _record_currency(currency, record)
    return out


async def governing_decisions_by_file(
    session: AsyncSession, repository_id: str
) -> dict[str, list[tuple[str, str]]]:
    """``(id, title)`` of the governing decisions naming each file, by id.

    The bulk form of "what governs this path": accepted, at a governing
    currency (``needs_review`` included: a decision whose code moved still
    binds until someone re-reads it), with a scope basis that binds to paths.
    Files are matched as named. A record's module list is derived from those
    files, so reading it would let a decision about two files govern their
    whole directory.
    """
    records = [
        record
        for record in (
            await session.execute(
                select(DecisionRecord)
                .where(DecisionRecord.repository_id == repository_id, await servable_rows(session))
                .order_by(DecisionRecord.id)
            )
        ).scalars()
        if binds_to_paths(record.scope_basis)
    ]
    currencies = await decision_currencies(session, repository_id, records)
    out: dict[str, list[tuple[str, str]]] = {}
    for record in records:
        if record.id in currencies and is_governing(currencies[record.id]):
            for path in dict.fromkeys(_named_files(record.affected_files_json)):
                out.setdefault(path, []).append((record.id, record.title))
    return out


def _named_files(raw: Any) -> list[str]:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [item for item in value if isinstance(item, str) and item] if isinstance(value, list) else []


def _regranted(decision_id: str, cols: Iterable[Any]) -> list[Any]:
    """*cols* (:data:`_CURRENCY_COLUMNS` of one record) with what a host grant rewrote.

    An ORM record gets the same values when it loads; a column read does not load one.
    """
    named = dict(zip((c.key for c in _CURRENCY_COLUMNS), cols, strict=True))
    named.update((k, v) for k, v in regranted_fields(decision_id).items() if k in named)
    return list(named.values())


def _record_currency(stored: str, record: DecisionRecord) -> str:
    """:func:`effective_currency` for an ORM *record* stored at *stored*."""
    return _row_currency(stored, *(getattr(record, c.key) for c in _CURRENCY_COLUMNS))


def _latest_acceptance_join(a: Any, repository_id: str) -> tuple[Any, Any]:
    """Target and ON clause restricting a query on *a* to each decision's current row."""
    latest_seq = (
        select(a.decision_id.label("did"), func.max(a.seq).label("seq"))
        .where(a.repository_id == repository_id, _authority_row(a))
        .group_by(a.decision_id)
        .subquery()
    )
    return latest_seq, ((a.decision_id == latest_seq.c.did) & (a.seq == latest_seq.c.seq))


@dataclass(frozen=True, slots=True)
class AcceptanceSignature:
    """Who signed a decision's current authority record, and what they were.

    Empty ``kind`` means the row predates the columns, which is not a claim
    that a person signed. See :data:`~...decisions.lifecycle.ACCEPTER_KINDS`.
    """

    kind: str
    accepter: str
    artifact: str
    session: str


async def decision_signatures(
    session: AsyncSession,
    repository_id: str,
    records: Iterable[DecisionRecord],
) -> dict[str, AcceptanceSignature]:
    """Current signature per decision id. A candidate is absent from the map.

    The companion of :func:`decision_currencies`: that says what a decision's
    authority amounts to, this says who signed it. Both read the same
    highest-``seq`` row, so no surface needs a second opinion about which one
    is current. The row may record a withdrawal, so a caller wording this must
    read ``action`` rather than assume an acceptance.
    """
    a = acceptances()
    q = select(
        a.decision_id, a.accepter_kind, a.accepter, a.artifact, a.accepter_session
    ).join(*_latest_acceptance_join(a, repository_id))
    rows = {
        did: AcceptanceSignature(kind=kind, accepter=who, artifact=art, session=sess)
        for did, kind, who, art, sess in (await session.execute(q)).all()
    }
    return {r.id: rows[r.id] for r in records if r.id in rows}


async def count_decisions_by_lane(
    session: AsyncSession, repository_id: str
) -> dict[str, int]:
    """Records per review lane, as counts a surface can put on a tab.

    ``candidates`` plus the four currencies (``active``, ``needs_review``,
    ``uncheckable``, ``history``) partition the repository, so the five sum to
    ``total`` and no record is counted twice. Two roll-ups are reported
    alongside rather than as peer lanes, since a tab row of overlapping
    datasets is a tab row a reader cannot add up: ``governing`` is the two
    currencies that still bind at a path, and ``in_force`` is every accepted
    record outside history (``active`` + ``needs_review`` + ``uncheckable``).

    ``in_force`` is the one count of decisions in force: the MCP server
    banner, ``get_why``'s dashboard and seed hint, ``decision status`` and the
    web lede all quote it, so one store never reads as several different
    totals. ``accepted_decision_ids(governing_only=True)`` is the same set by
    id, for a surface that needs the records (the generated agent file).

    Loads the id, scope and staleness of every record rather than grouping in
    SQL: two of the currencies are derived from the record's scope and
    staleness by :func:`effective_currency`, so no ``GROUP BY`` over the
    acceptance table can produce them. Three columns per row, which is less
    than ``get_decision_health_summary`` already pays for whole rows.
    """
    rows = (
        await session.execute(
            select(DecisionRecord.id, *_CURRENCY_COLUMNS).where(
                DecisionRecord.repository_id == repository_id,
                # Retired candidates are excluded; a decision that was
                # accepted and then withdrawn is not, because it is history
                # the History lane promises. Both carry the same statuses, so
                # the acceptance row is what tells them apart.
                or_(_not_retired(), accepted_predicate()),
                await servable_rows(session),
            )
        )
    ).all()

    a = acceptances()
    stored = dict(
        (
            await session.execute(
                select(a.decision_id, a.currency).join(*_latest_acceptance_join(a, repository_id))
            )
        ).all()
    )

    counts = {
        "candidates": 0,
        "active": 0,
        "needs_review": 0,
        "uncheckable": 0,
        "history": 0,
        "governing": 0,
        "in_force": 0,
        "total": len(rows),
    }
    for did, *cols in rows:
        acceptance = stored.get(did)
        if acceptance is None:
            counts["candidates"] += 1
            continue
        currency = _row_currency(acceptance, *_regranted(did, cols))
        counts["history" if currency in HISTORY_CURRENCIES else currency] += 1
        if is_governing(currency):
            counts["governing"] += 1
        if currency not in HISTORY_CURRENCIES:
            counts["in_force"] += 1
    return counts


async def current_currency(session: AsyncSession, record: DecisionRecord) -> str | None:
    """Effective currency for *record*, or ``None`` if it is a candidate."""
    acceptance = await latest_acceptance(session, record.id)
    if acceptance is None:
        return None
    return _record_currency(acceptance.currency, record)


class AmbiguousDecisionIdError(ValueError):
    """A decision id prefix matches multiple live records or aliases."""

    def __init__(self, prefix: str, candidates: list[str]) -> None:
        self.prefix = prefix
        self.candidates = candidates
        super().__init__(f"Decision id prefix {prefix!r} is ambiguous; use more characters.")


async def _match_prefix(
    session: AsyncSession,
    selected: Any,
    matched: Any,
    prefix: str,
    *,
    extra_filter: Any = None,
) -> str | None:
    """*selected* from the one row whose *matched* column starts with *prefix*."""
    if not prefix:
        return None
    stmt = select(selected, matched).where(
        matched.like(f"{escape_like(prefix)}%", escape=LIKE_ESCAPE)
    )
    if extra_filter is not None:
        stmt = stmt.where(extra_filter)
    result = await session.execute(stmt.limit(10))
    rows = result.all()
    # Two aliases of one decision can share a prefix; that is one answer.
    if len({row[0] for row in rows}) > 1:
        candidates = sorted({row[1] for row in rows})
        raise AmbiguousDecisionIdError(prefix, candidates)
    return rows[0][0] if rows else None


async def resolve_decision_id(session: AsyncSession, decision_id: str) -> str | None:
    """Resolve an id that may be a retired alias to the live record's id.

    Merging and re-keying retire ids that are already in circulation — in a
    committed manifest, in an agent's notes. Every id-taking entry point routes
    through here so those keep resolving instead of reading as deleted.
    """
    alias = await session.get(DecisionAlias, decision_id)
    if alias is not None and alias.reason == SUPERSEDED_REASON:
        # A pre-fix supersede pointer names the successor, not this id's record.
        alias = None
    if alias is not None and alias.reason == MERGED_REASON:
        # A merged candidate's row survives, because its evidence is worth
        # keeping, so the record still resolves by id. Following the alias is
        # what stops the same constraint being accepted a second time under the
        # id that was folded away. A superseded decision keeps resolving to
        # itself: it is still a decision, and its history is what you asked for.
        return alias.decision_id
    if await session.get(DecisionRecord, decision_id) is not None:
        return decision_id
    return alias.decision_id if alias is not None else None


async def resolve_decision_id_prefix(
    session: AsyncSession,
    decision_id: str,
    *,
    min_length: int = 1,
) -> str | None:
    """Expand a (possibly truncated) decision id to the full stored id.

    ``decision list`` prints 8-char prefixes, so every id-taking entry point
    accepts a unique prefix. Returns None when nothing matches; raises
    AmbiguousDecisionIdError on an ambiguous prefix.
    """
    if not decision_id or len(decision_id) < min_length:
        return None
    full_id = await _match_prefix(session, DecisionRecord.id, DecisionRecord.id, decision_id)
    if full_id is not None:
        return full_id
    # Merging and superseding retire ids that are already written down
    # somewhere. Resolving through the alias keeps those working instead of
    # reporting the decision as gone. Superseded aliases are excluded: they
    # point to the successor, but queries for the retired id want the historical
    # record, not its replacement.
    alias_target = await _match_prefix(
        session,
        DecisionAlias.decision_id,
        DecisionAlias.alias_id,
        decision_id,
        extra_filter=DecisionAlias.reason != SUPERSEDED_REASON,
    )
    if alias_target is not None:
        return await resolve_decision_id(session, alias_target) or alias_target
    return None


# ---------------------------------------------------------------------------
# Writing authority
# ---------------------------------------------------------------------------


def decision_fields(record: DecisionRecord) -> dict[str, Any]:
    """*record* as the plain mapping the lifecycle readers take."""
    return {
        "affected_files": record.affected_files_json,
        "affected_modules": record.affected_modules_json,
        "kind": record.kind,
        "rationale": record.rationale,
        "context": record.context,
        "decision": record.decision,
        "source": record.source,
        "evidence_commits": record.evidence_commits_json,
        "evidence_file": record.evidence_file,
    }


def names_a_scope(record: DecisionRecord) -> list[str]:
    """The files or modules *record* names, for a caller asking what a
    re-statement would clear."""
    return named_scope(decision_fields(record))


def _record_scope(record: DecisionRecord) -> list[str]:
    return record_scope(decision_fields(record))


def _is_repo_wide(record: DecisionRecord) -> bool:
    return is_repo_wide(decision_fields(record))


def _record_evidence(record: DecisionRecord) -> list[str]:
    return record_evidence(decision_fields(record))


def record_blockers(record: DecisionRecord) -> list[str]:
    """Why the contract would refuse *record* as it stands, empty if it would not."""
    return _record_blockers(decision_fields(record))


def candidate_review_signals(record: DecisionRecord) -> tuple[float, bool]:
    """Review ordering and the scope flag for *record*, both from the contract.

    Priority is the contract's verdict and nothing else, so the queue leads
    with candidates a reviewer can act on and leaves confidence and recency to
    break ties.
    """
    blockers = record_blockers(record)
    return (0.0 if blockers else 1.0), NO_SCOPE_BLOCKER in blockers


async def record_acceptance(
    session: AsyncSession,
    record: DecisionRecord,
    *,
    action: str,
    currency: str,
    kind: str,
    reason: str = "",
    scope: list[str] | None = None,
    evidence: list[str] | None = None,
    accepter: str = "",
    artifact: str = "",
    accepter_session: str = "",
    agent_acceptance: bool = False,
    note: str = "",
    force: bool = False,
) -> DecisionAcceptance:
    """Append one acceptance row for *record*, or refuse.

    The only writer of ``decision_acceptances``. *reason*, *scope* and
    *evidence* default to what the record already carries, so an accept of a
    well-formed candidate needs no arguments beyond the accepter; a record
    missing any of them is refused with the specific gap named rather than
    accepted with a blank.

    *kind* has no default: the one value nobody should fall into is the one a
    reader takes for a human signature. *agent_acceptance* is the repository's
    policy switch, passed only by a caller that resolved it; without it an
    agent may withdraw authority but not grant it.

    A pinned decision is withdrawn only by a person who passes *force*: an
    agent is refused and told to ask. See :func:`set_pinned`.
    """
    if action not in ACCEPTANCE_ACTIONS:
        raise ValueError(f"Unknown acceptance action {action!r}.")
    if action in MARK_ACTIONS:
        raise ValueError(f"{action!r} marks a decision; write it with set_pinned.")
    if currency not in STORED_CURRENCIES:
        raise ValueError(f"Unknown stored currency {currency!r}.")
    if evidence is None and not _record_evidence(record):
        # What an earlier acceptance was given still stands behind the record.
        evidence = await accepted_evidence(session, record.id) or None

    if scope is None and not _record_scope(record):
        # A scope whose files are no longer indexed is pruned to [], and a
        # decision naming nothing could never be reaffirmed or retired again.
        scope = await accepted_scope(session, record.id) or None
    req = requirement(
        decision_fields(record),
        reason=reason,
        scope=scope,
        evidence=evidence,
        accepter=accepter,
        artifact=artifact,
        # An import carries a signature given elsewhere; refusing it here would
        # demote a decision someone already accepted.
        grant=action == "accepted" and kind != "import",
    )
    blockers = acceptance_blockers(req)
    unforced = kind != "person" or not force
    if action in PIN_ENDING_ACTIONS and unforced and await is_pinned(session, record.id):
        blockers.append(_pinned_blocker(record.id, kind))
    for check in (
        accepter_kind_blocker(kind),
        machine_grant_blocker(kind, action, granted=agent_acceptance),
        # SQLite ignores the column width and Postgres truncates; both are
        # worse than a refusal.
        f"accepter session is longer than {ACCEPTER_SESSION_MAX} characters"
        if len(accepter_session) > ACCEPTER_SESSION_MAX
        else None,
    ):
        if check:
            blockers.append(check)
    if blockers:
        raise AcceptanceRefusedError(blockers)

    acceptance = await _append_acceptance(
        session,
        record,
        action=action,
        currency=currency,
        req=req,
        accepter=accepter,
        artifact=artifact,
        kind=kind,
        accepter_session=accepter_session,
        note=note,
    )
    # A grant is a review of the code as it stands, so staleness counts from
    # now rather than waiting for the next index.
    from repowise.core.analysis.decisions.lifecycle import GRANTING_ACTIONS

    from .decision_staleness import rescore_decision_staleness

    if action in GRANTING_ACTIONS:
        await rescore_decision_staleness(session, record)

    # The legacy column is a projection of the acceptance, never its source.
    # Keeping it in step is what lets readers that predate the split stay
    # correct instead of merely stale.
    record.status = legacy_status_for_currency(currency)
    record.updated_at = _now_utc()
    await session.flush()
    # Retirement decides what the graph holds, so a status write moves the
    # links with it. Leaving them to the next index is what made the
    # withdrawal visible in one surface and not another.
    await sync_links_from_record(session, record)
    return acceptance


async def _append_acceptance(
    session: AsyncSession,
    record: DecisionRecord,
    *,
    action: str,
    currency: str,
    req: AcceptanceRequirement,
    accepter: str,
    artifact: str,
    kind: str,
    accepter_session: str,
    note: str,
) -> DecisionAcceptance:
    """Insert the next log row, retrying the sequence on a concurrent append.

    ``seq`` is allocated read-then-write, so two acceptances of one decision
    landing together both read the same maximum and one loses the unique
    constraint. Retrying is the whole fix: the loser re-reads and takes the
    next number, which is what serializing them would have produced anyway.
    """
    for attempt in range(_SEQ_RETRIES):
        next_seq = (
            await session.execute(
                select(func.coalesce(func.max(DecisionAcceptance.seq), 0)).where(
                    DecisionAcceptance.decision_id == record.id
                )
            )
        ).scalar_one() + 1
        acceptance = DecisionAcceptance(
            repository_id=record.repository_id,
            decision_id=record.id,
            seq=next_seq,
            action=action,
            currency=currency,
            reason=req.reason,
            scope_json=json.dumps(list(req.scope)),
            evidence_json=json.dumps(list(req.evidence)),
            accepter=accepter,
            artifact=artifact,
            accepter_kind=kind,
            accepter_session=accepter_session,
            note=note,
        )
        try:
            # Savepoint-scoped: a root rollback would discard every earlier
            # acceptance in the session, not just this attempt.
            async with session.begin_nested():
                session.add(acceptance)
                await session.flush()
        except IntegrityError:
            if attempt == _SEQ_RETRIES - 1:
                raise
            continue
        return acceptance
    raise RuntimeError("unreachable")  # pragma: no cover


async def accept_decision(
    session: AsyncSession,
    record: DecisionRecord,
    *,
    accepter: str = "",
    artifact: str = "",
    kind: str = "person",
    accepter_session: str = "",
    agent_acceptance: bool = False,
    reason: str = "",
    scope: list[str] | None = None,
    evidence: list[str] | None = None,
    decision: str = "",
    note: str = "",
) -> DecisionAcceptance:
    """Accept a candidate, optionally editing its reason, scope and decision text.

    The edit is applied to the record too: accepting a claim with a corrected
    scope must not leave the record describing the uncorrected one. *evidence*
    supplies what a candidate that cites nothing is missing, and is recorded on
    the acceptance rather than rewritten onto the record: it is what the
    accepter went on, not something extraction found.
    """
    await _apply_accept_edits(session, record, reason=reason, scope=scope, decision=decision)
    acceptance = await record_acceptance(
        session,
        record,
        action="accepted",
        currency="active",
        reason=reason,
        scope=scope,
        evidence=evidence,
        accepter=accepter,
        artifact=artifact,
        kind=kind,
        accepter_session=accepter_session,
        agent_acceptance=agent_acceptance,
        note=note,
    )
    await _set_review_state(session, record, "accepted")
    return acceptance


async def _apply_accept_edits(
    session: AsyncSession,
    record: DecisionRecord,
    *,
    reason: str,
    scope: list[str] | None,
    decision: str,
) -> None:
    """Write what an accepter corrected onto *record*; a folded candidate is refused."""
    meta = await session.get(DecisionCandidateMeta, record.id)
    if meta is not None and meta.review_state == "merged":
        raise AcceptanceRefusedError(
            [f"already merged into {meta.merged_into or 'another decision'}"]
        )
    if reason:
        record.rationale = reason
    if decision.strip():
        record.decision = decision
    if scope is not None:
        # The accepter chose these files, so the record binds to them rather
        # than keeping the basis it was mined with.
        await set_record_scope(session, record, scope, basis=SCOPE_BASIS_STATED)


async def hold_decision(
    session: AsyncSession,
    record: DecisionRecord,
    *,
    agent: str,
    agent_session: str = "",
    reason: str = "",
    scope: list[str] | None = None,
    commits: list[str] | None = None,
    decision: str = "",
) -> None:
    """Take an agent's acceptance of *record* without granting it yet.

    For a record whose commits have not reached the default branch: the edits
    are applied and checked against the contract now, so the agent learns of a
    gap while it can still fix it, and *commits* join the record's evidence.
    No acceptance row is written; the record stays a candidate, noted as the
    agent's, until the landing pass accepts it.
    """
    await _apply_accept_edits(session, record, reason=reason, scope=scope, decision=decision)
    if commits:
        stored = json.loads(record.evidence_commits_json or "[]")
        record.evidence_commits_json = json.dumps(list(dict.fromkeys([*stored, *commits])))
    blockers = acceptance_blockers(
        requirement(decision_fields(record), reason=reason, accepter=agent, grant=True)
    )
    if blockers:
        raise AcceptanceRefusedError(blockers)
    meta = await session.get(DecisionCandidateMeta, record.id)
    grounding = json.loads(meta.grounding_json or "{}") if meta is not None else {}
    grounding = grounding if isinstance(grounding, dict) else {}
    await upsert_candidate_meta(
        session, record, grounding={**grounding, "agent": agent, "session": agent_session}
    )
    record.updated_at = _now_utc()
    await session.flush()


async def reaffirm_decision(
    session: AsyncSession,
    record: DecisionRecord,
    *,
    accepter: str = "",
    artifact: str = "",
    kind: str = "person",
    accepter_session: str = "",
    agent_acceptance: bool = False,
    reason: str = "",
    evidence: list[str] | None = None,
    note: str = "",
) -> DecisionAcceptance:
    """Re-accept a decision after review, clearing a ``needs_review`` state.

    Only a governing decision can be reaffirmed. A candidate was never
    accepted, and a withdrawn one needs a fresh acceptance: both are refused,
    naming ``confirm``.
    """
    currency = await current_currency(session, record)
    if currency is None:
        raise AcceptanceRefusedError(
            ["a candidate, never accepted: accept it with `repowise decision confirm`"]
        )
    if currency in HISTORY_CURRENCIES:
        raise AcceptanceRefusedError(
            [f"withdrawn ({currency}): accept it again with `repowise decision confirm`"]
        )
    return await record_acceptance(
        session,
        record,
        action="reaffirmed",
        currency="active",
        reason=reason,
        evidence=evidence,
        accepter=accepter,
        artifact=artifact,
        kind=kind,
        accepter_session=accepter_session,
        agent_acceptance=agent_acceptance,
        note=note,
    )


async def return_to_review(
    session: AsyncSession,
    record: DecisionRecord,
    *,
    accepter: str = "",
    artifact: str = "",
    kind: str = "person",
    accepter_session: str = "",
    note: str = "",
) -> DecisionAcceptance:
    """Send an accepted decision back to review without erasing its history.

    Appends rather than deletes, so the record keeps the acceptance that made it
    govern in the first place. It remains a decision, not a candidate: it was
    accepted once, and pretending otherwise would lose that.
    """
    return await record_acceptance(
        session,
        record,
        action="returned_to_review",
        currency="needs_review",
        accepter=accepter,
        artifact=artifact,
        kind=kind,
        accepter_session=accepter_session,
        note=note,
    )


async def supersede_decision(
    session: AsyncSession,
    record: DecisionRecord,
    *,
    successor_id: str,
    accepter: str = "",
    artifact: str = "",
    kind: str = "person",
    accepter_session: str = "",
    note: str = "",
    force: bool = False,
) -> DecisionAcceptance:
    """Retire *record* in favour of *successor_id*, with an explicit edge.

    Similarity never reaches here: an edge is written because someone named the
    successor. No alias: the retired id still names this record, wherever the
    id migration later moves it, and ``superseded_by`` plus the edge are where
    the successor is read from.
    """
    successor = await session.get(DecisionRecord, successor_id)
    if successor is None:
        raise ValueError(f"Unknown successor decision {successor_id!r}.")
    if successor.id == record.id:
        raise ValueError("A decision cannot supersede itself.")

    acceptance = await record_acceptance(
        session,
        record,
        action="superseded",
        currency="superseded",
        accepter=accepter,
        artifact=artifact,
        kind=kind,
        accepter_session=accepter_session,
        note=note,
        force=force,
    )
    record.superseded_by = successor.id
    await upsert_decision_edge(
        session,
        repository_id=record.repository_id,
        src_decision_id=successor.id,
        dst_decision_id=record.id,
        kind="supersedes",
        confidence=1.0,
        evidence=f"superseded by {accepter or artifact}",
    )
    return acceptance


async def merge_candidate(
    session: AsyncSession,
    candidate: DecisionRecord,
    *,
    into_id: str,
    accepter: str = "",
    artifact: str = "",
    kind: str = "person",
    accepter_session: str = "",
    agent_acceptance: bool = False,
    note: str = "",
) -> DecisionAcceptance:
    """Fold *candidate* into an existing decision instead of accepting it twice.

    The target must be a decision in force: merging into a candidate would create
    authority out of two things that have none, and merging into a withdrawn
    one would restore it. The candidate's evidence stays
    on its own row and its id becomes an alias of the target.
    """
    target = await session.get(DecisionRecord, into_id)
    if target is None:
        raise ValueError(f"Unknown merge target {into_id!r}.")
    if target.id == candidate.id:
        raise ValueError("A candidate cannot be merged into itself.")
    target_acceptance = await latest_acceptance(session, target.id)
    if target_acceptance is None:
        raise ValueError(
            f"Merge target {into_id[:8]} is a candidate, not a decision. Accept it first "
            f"with `repowise decision confirm {into_id[:8]}`, or merge the other way."
        )
    if not is_governing(target_acceptance.currency):
        # Folding in writes an acceptance onto the target, which would put a
        # retired decision back in force without anyone accepting it again.
        raise ValueError(
            f"Merge target {into_id[:8]} is {target_acceptance.currency}, not in force. "
            "Merge into the decision in force instead, or accept this one again "
            f"with `repowise decision confirm {into_id[:8]}`."
        )
    if await is_accepted(session, candidate.id):
        raise ValueError(
            f"{candidate.id} is an accepted decision, not a candidate. "
            "Supersede it instead, so the retirement is recorded."
        )

    acceptance = await record_acceptance(
        session,
        target,
        action="merged",
        currency="active",
        # ``None``, not ``[]``, when neither record carries evidence: the target
        # stands on what it was confirmed with, which lives on its acceptance row.
        evidence=(_record_evidence(target) + _record_evidence(candidate)) or None,
        accepter=accepter,
        artifact=artifact,
        kind=kind,
        accepter_session=accepter_session,
        agent_acceptance=agent_acceptance,
        note=note or f"merged candidate {candidate.id}",
    )
    await _set_review_state(session, candidate, "merged", merged_into=target.id)
    await _add_alias(session, candidate.id, target.id)
    return acceptance


# ---------------------------------------------------------------------------
# Pins
# ---------------------------------------------------------------------------


def _pinned_blocker(decision_id: str, kind: str) -> str:
    """Why a withdrawal of a pinned decision was refused, and what to do instead."""
    unpin = f"`repowise decision unpin {decision_id[:8]}`"
    if kind == "person":
        return f"pinned: replace it anyway with --force, or unpin it first with {unpin}"
    return (
        "pinned: a person marked this decision as law. Ask them before replacing it; "
        f"they can replace it themselves, or unpin it with {unpin}"
    )


def _pin_state(actions: Iterable[str]) -> bool:
    """Whether a decision whose log reads *actions*, oldest first, is pinned now."""
    pinned = False
    for action in actions:
        if action == "pinned":
            pinned = True
        elif action in PIN_ENDING_ACTIONS:
            pinned = False
    return pinned


#: The log rows that start or end a pin; nothing else moves it.
_PIN_ACTIONS = sorted({"pinned", *PIN_ENDING_ACTIONS})


async def is_pinned(session: AsyncSession, decision_id: str) -> bool:
    """Whether *decision_id* is pinned: pinned, and no unpin or withdrawal since.

    Read from the log alone, so a pinned decision whose files are all gone
    still refuses an agent's withdrawal: the person's pin stands until a person
    lifts it. :func:`pinned_decision_ids` is the in-force view a surface lists.
    """
    a = acceptances()
    actions = await session.scalars(
        select(a.action)
        .where(a.decision_id == decision_id, a.action.in_(_PIN_ACTIONS))
        .order_by(a.seq)
    )
    return _pin_state(actions)


async def pinned_decision_ids(session: AsyncSession, repository_id: str) -> set[str]:
    """Ids of every pinned decision in *repository_id*.

    Pinned means in force and held by a person as law: a pin that a later
    unpin or withdrawal ended is not one, and nor is a pinned decision whose
    files are all gone, which has left force on its own.
    """
    a = acceptances()
    rows = await session.execute(
        select(a.decision_id, a.action)
        .where(a.repository_id == repository_id, a.action.in_(_PIN_ACTIONS))
        .order_by(a.decision_id, a.seq)
    )
    by_decision: dict[str, list[str]] = {}
    for did, action in rows.all():
        by_decision.setdefault(did, []).append(action)
    pinned = {did for did, actions in by_decision.items() if _pin_state(actions)}
    if not pinned:
        return pinned
    return pinned & await accepted_decision_ids(session, repository_id, governing_only=True)


async def set_pinned(
    session: AsyncSession,
    record: DecisionRecord,
    pinned: bool,
    *,
    accepter: str,
    kind: str,
    accepter_session: str = "",
    reason: str = "",
) -> DecisionAcceptance:
    """Pin or unpin a decision in force, as a mark row in the acceptance log.

    The row restates the current authority's currency, scope and evidence, so
    the log's contract holds, and is signed by whoever pinned. It never becomes
    the decision's current authority (see ``MARK_ACTIONS``), so a pin changes
    neither who the decision reads as accepted by nor what it amounts to.
    Refused for a record not in force, and for a pin already in the state
    asked for, so a caller learns its request did nothing.
    """
    current = await latest_acceptance(session, record.id)
    if current is None:
        raise AcceptanceRefusedError(
            [
                "background, not in force: put it in force first with "
                f"`repowise decision confirm {record.id[:8]}`"
            ]
        )
    if _record_currency(current.currency, record) in HISTORY_CURRENCIES:
        raise AcceptanceRefusedError(["retired: only a decision in force can be pinned"])
    if await is_pinned(session, record.id) == pinned:
        raise AcceptanceRefusedError(["already pinned" if pinned else "not pinned"])
    blockers = [b for b in (accepter_kind_blocker(kind),) if b]
    if not accepter.strip():
        blockers.append(NO_ACCEPTANCE_IDENTITY_BLOCKER)
    if len(accepter_session) > ACCEPTER_SESSION_MAX:
        blockers.append(f"accepter session is longer than {ACCEPTER_SESSION_MAX} characters")
    if blockers:
        raise AcceptanceRefusedError(blockers)
    req = AcceptanceRequirement(
        reason=reason.strip() or current.reason,
        scope=json.loads(current.scope_json or "[]"),
        evidence=json.loads(current.evidence_json or "[]"),
        accepter=accepter,
        artifact="",
        self_authored=False,
        decision=None,
    )
    acceptance = await _append_acceptance(
        session,
        record,
        action="pinned" if pinned else "unpinned",
        currency=current.currency,
        req=req,
        accepter=accepter,
        artifact="",
        kind=kind,
        accepter_session=accepter_session,
        note=reason.strip(),
    )
    record.updated_at = _now_utc()
    await session.flush()
    return acceptance


# ---------------------------------------------------------------------------
# Candidate review
# ---------------------------------------------------------------------------


async def upsert_candidate_meta(
    session: AsyncSession,
    record: DecisionRecord,
    *,
    lane: str = "",
    grounding: dict[str, Any] | None = None,
    extractor_version: str = "",
    review_priority: float | None = None,
    needs_split: bool | None = None,
    scope_unresolved: bool | None = None,
) -> DecisionCandidateMeta:
    """Create or refresh the review row for a candidate.

    Never touches ``review_state``: a re-extraction refreshing grounding must
    not resurrect a dismissed candidate, which is the whole point of the
    tombstone. State moves only through the review actions below.
    """
    meta = await session.get(DecisionCandidateMeta, record.id)
    if meta is None:
        meta = DecisionCandidateMeta(
            decision_id=record.id,
            repository_id=record.repository_id,
            review_state="open",
        )
        session.add(meta)
    if lane:
        meta.lane = lane
    if grounding is not None:
        meta.grounding_json = json.dumps(grounding, sort_keys=True)
    if extractor_version:
        meta.extractor_version = extractor_version
    if review_priority is not None:
        meta.review_priority = review_priority
    if needs_split is not None:
        meta.needs_split = needs_split
    if scope_unresolved is not None:
        meta.scope_unresolved = scope_unresolved
    meta.last_seen = _now_utc()
    await session.flush()
    return meta


async def dismiss_candidate(
    session: AsyncSession,
    record: DecisionRecord,
    *,
    reason: str = "",
    accepter: str = "",
    kind: str = "person",
    accepter_session: str = "",
    force: bool = False,
) -> DecisionCandidateMeta:
    """Tombstone a candidate so re-extraction never proposes it again.

    On a record that *was* accepted this is a withdrawal, and a withdrawal is an
    authority change: it appends to the acceptance log rather than only flipping
    the status column. Without that row the manifest would keep exporting the
    decision as governing, and a colleague's import would undo the dismissal.
    """
    meta = await _set_review_state(session, record, "dismissed")
    meta.dismissed_reason = reason
    _sign_review(meta, accepter, kind, accepter_session)
    if await latest_acceptance(session, record.id) is not None:
        await record_acceptance(
            session,
            record,
            action="dismissed",
            currency="dismissed",
            accepter=accepter or "dismissed",
            kind=kind,
            accepter_session=accepter_session,
            note=reason,
            force=force,
        )
    record.status = "dismissed"
    record.updated_at = _now_utc()
    await session.flush()
    await sync_links_from_record(session, record)
    return meta


async def request_split(
    session: AsyncSession,
    record: DecisionRecord,
    *,
    reason: str = "",
    accepter: str = "",
    kind: str = "person",
    accepter_session: str = "",
) -> DecisionCandidateMeta:
    """Flag a candidate as bundling two choices. Never splits it by machine."""
    meta = await _set_review_state(session, record, "needs_split")
    meta.needs_split = True
    meta.dismissed_reason = reason
    _sign_review(meta, accepter, kind, accepter_session)
    await session.flush()
    return meta


async def deprecate_decision(
    session: AsyncSession,
    record: DecisionRecord,
    *,
    reason: str = "",
    accepter: str = "",
    artifact: str = "",
    kind: str = "person",
    accepter_session: str = "",
    force: bool = False,
) -> None:
    """Retire *record* with nothing named in its place.

    On a decision this withdraws authority and logs it as ``deprecated``, so
    the log tells a retirement from a dismissal. A candidate has no authority
    to withdraw: its status moves and its review row is signed. *artifact*
    signs for a tracked file instead of a person, as it does on an acceptance.
    """
    if await is_accepted(session, record.id):
        # Sets the status to ``deprecated`` and moves the links.
        await record_acceptance(
            session,
            record,
            action="deprecated",
            currency="dismissed",
            accepter=accepter or ("" if artifact else "unrecorded"),
            artifact=artifact,
            kind=kind,
            accepter_session=accepter_session,
            note=reason,
            force=force,
        )
        return
    meta = await _review_meta(session, record)
    meta.dismissed_reason = reason
    _sign_review(meta, accepter or artifact, kind, accepter_session)
    record.status = "deprecated"
    record.updated_at = _now_utc()
    await session.flush()
    await sync_links_from_record(session, record)


async def deprecation_notes(
    session: AsyncSession, decision_ids: Iterable[str]
) -> dict[str, tuple[str, str]]:
    """``(reason, signer kind)`` of the deprecation each id last had.

    A decision's is its latest ``deprecated`` log row, a candidate's its review
    row; the log wins when both exist, since only a decision has one. The
    latest row counts even when its reason is empty: a later deprecation
    without a reason still replaces the earlier one's.
    """
    ids = list(dict.fromkeys(decision_ids))
    if not ids:
        return {}
    meta = await session.execute(
        select(
            DecisionCandidateMeta.decision_id,
            DecisionCandidateMeta.dismissed_reason,
            DecisionCandidateMeta.dismissed_by_kind,
        ).where(DecisionCandidateMeta.decision_id.in_(ids))
    )
    notes = {did: (reason or "", kind or "") for did, reason, kind in meta.all()}
    a = acceptances()
    logged = await session.execute(
        select(a.decision_id, a.note, a.accepter_kind)
        .where(a.decision_id.in_(ids), a.action == "deprecated")
        .order_by(a.seq)
    )
    # Ascending, so each id ends on its latest deprecation.
    notes.update({did: (note, kind) for did, note, kind in logged.all()})
    return notes


async def recent_authority(
    session: AsyncSession, decision_id: str, limit: int = 2
) -> list[DecisionAcceptance]:
    """*decision_id*'s latest authority rows, newest first; marks are skipped."""
    a = acceptances()
    result = await session.execute(
        select(a)
        .where(a.decision_id == decision_id, _authority_row(a))
        .order_by(a.seq.desc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def list_candidates(
    session: AsyncSession,
    repository_id: str,
    *,
    review_state: str | None = "open",
    lane: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[tuple[DecisionRecord, DecisionCandidateMeta | None]]:
    """Records with no acceptance, newest and highest-priority first.

    The left join keeps candidates that predate the review table visible; the
    ``NOT IN`` is what makes this a candidate read rather than a status read.
    """
    a = acceptances()
    accepted = select(a.decision_id).where(
        a.repository_id == repository_id
    )
    q = (
        select(DecisionRecord, DecisionCandidateMeta)
        .outerjoin(
            DecisionCandidateMeta,
            DecisionCandidateMeta.decision_id == DecisionRecord.id,
        )
        .where(
            DecisionRecord.repository_id == repository_id,
            DecisionRecord.id.notin_(accepted),
            await servable_rows(session),
        )
    )
    if review_state is not None:
        # A candidate with no meta row has never been reviewed, which is
        # exactly what ``open`` means. A retired one is not open, whatever its
        # row says: a later commit can supersede a candidate nobody reviewed.
        if review_state == "open":
            q = q.where(
                (DecisionCandidateMeta.review_state == "open")
                | (DecisionCandidateMeta.decision_id.is_(None)),
                _not_retired(),
            )
        else:
            q = q.where(DecisionCandidateMeta.review_state == review_state)
    if lane is not None:
        q = q.where(DecisionCandidateMeta.lane == lane)
    q = q.order_by(
        # A candidate with no review row yet is unjudged, not lowest: it ranks
        # with the ones the contract refused and confidence orders within.
        func.coalesce(DecisionCandidateMeta.review_priority, 0.0).desc(),
        DecisionRecord.confidence.desc(),
        DecisionRecord.created_at.desc(),
        # Last, so the order is total and an offset pages it without skipping a record.
        DecisionRecord.id,
    ).limit(limit).offset(offset)
    return [(rec, meta) for rec, meta in (await session.execute(q)).all()]


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------


async def _set_review_state(
    session: AsyncSession,
    record: DecisionRecord,
    state: str,
    *,
    merged_into: str | None = None,
) -> DecisionCandidateMeta:
    meta = await _review_meta(session, record)
    meta.review_state = state
    if merged_into is not None:
        meta.merged_into = merged_into
    meta.last_seen = _now_utc()
    await session.flush()
    return meta


async def _review_meta(session: AsyncSession, record: DecisionRecord) -> DecisionCandidateMeta:
    """*record*'s review row, created when it has none."""
    meta = await session.get(DecisionCandidateMeta, record.id)
    if meta is None:
        meta = DecisionCandidateMeta(
            decision_id=record.id, repository_id=record.repository_id, review_state="open"
        )
        session.add(meta)
    return meta


def _sign_review(meta: DecisionCandidateMeta, accepter: str, kind: str, session_id: str) -> None:
    """Stamp who set ``dismissed_reason``, as an acceptance row would be signed."""
    meta.dismissed_by = accepter or None
    meta.dismissed_by_kind = kind or None
    meta.dismissed_session = session_id or None


async def _add_alias(session: AsyncSession, alias_id: str, decision_id: str) -> None:
    # Every caller is a merge: superseding writes no alias, and the id migration
    # writes its own rows through ``_write_alias``.
    #
    # An alias chain would leave a two-hop lookup nobody performs, so anything
    # already pointing at the retired id is repointed at the record it merged
    # into first — for the update branch as much as the insert one, or A -> B
    # followed by B -> C strands A at an id that no longer resolves.
    stale = (
        (
            await session.execute(
                select(DecisionAlias).where(DecisionAlias.decision_id == alias_id)
            )
        )
        .scalars()
        .all()
    )
    for row in stale:
        row.decision_id = decision_id

    existing = await session.get(DecisionAlias, alias_id)
    if existing is not None:
        existing.decision_id = decision_id
        existing.reason = MERGED_REASON
        await session.flush()
        return
    record = await session.get(DecisionRecord, decision_id)
    session.add(
        DecisionAlias(
            alias_id=alias_id,
            repository_id=record.repository_id if record else "",
            decision_id=decision_id,
            reason=MERGED_REASON,
        )
    )
    await session.flush()
