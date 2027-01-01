"""Read views built at index or update time, kept only while their inputs hold.

A view the read path would otherwise rebuild in every new process (the Fix
first queue, the next-actions view) is written once, by the writer that last
touched its stores, under a key naming the code that built it (repowise
version and the view's model version).

Freshness is kept on the write side: a session that writes a store a view
reads deletes that view in the same transaction (:func:`_invalidate`), so a
stored row is current by construction and a missing one is built live. A kind
in :data:`SELF_KEYED_KINDS` is the exception: its key carries the index state
it was built from, so its reader checks freshness and the purge leaves it.
A write drops only its own repository's views. The rule fails closed: a table
it does not know is an input to every view (:data:`UNRELATED_TABLES` lists the
ones no view reads, :data:`NOT_READ_BY` the ones a single kind does not), a
write whose repository cannot be read drops every repository's views, and a
write in a savepoint that rolled back still invalidates. A reader writes only
through :func:`build_and_store`, which claims the missing row before it builds, so
an input write landing during the build drops the claim and the result is
not stored. The builders read only the stores; settings that shape them
(``.repowise/health-rules.json``, the exclude spec, scope) reach a view
through the store writes they cause.

Ceilings: SQLite serialises writers, so it is safe; on Postgres under READ
COMMITTED a writer building while another session commits an input write
can store one stale build, which the next input write drops. Writes that
bypass a ``Session`` (``engine.connect()`` / ``engine.begin()`` callers, today
only FTS and schema setup) and processes that never import
``persistence.database`` (an older repowise against the same store) do not
invalidate; the version in the key covers an upgrade, not a downgrade
followed by a return.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import Awaitable, Callable
from functools import cache
from typing import Any

from sqlalchemy import and_, delete, event, insert, not_, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.orm import Session
from sqlalchemy.sql import operators
from sqlalchemy.sql.elements import BinaryExpression, BindParameter, BooleanClauseList

from repowise.core import __version__

from .finding_status import overlaid_tables
from .models import DecisionEvidence, DecisionRecord, ReadSnapshot

logger = logging.getLogger(__name__)

#: Tables no stored view reads: writing them leaves the views current. Any
#: other table, including one added later, counts as an input. Person-level
#: answers (``action_states``, ``set_action_state``) are applied on every
#: read, so they are not inputs.
UNRELATED_TABLES = frozenset(
    {
        "action_states",
        "answer_cache",
        "chat_messages",
        "component_snapshots",
        "conversations",
        "doc_drift_references",
        "events",
        "external_systems",
        "generation_jobs",
        "git_commit_health_deltas",
        "git_commit_health_scans",
        "graph_node_membership",
        "health_snapshots",
        "kg_node_meta",
        "kg_project_meta",
        "knowledge_graph_layers",
        "knowledge_graph_tour_steps",
        "llm_costs",
        "page_version_archive",
        "performance_summaries",
        "pipeline_jobs",
        "read_snapshots",
        "refactoring_summaries",
        "reports",
        "repositories",
        "snapshot_runs",
        "symbol_lineage_events",
        "webhook_events",
        "wiki_page_versions",
        "wiki_pages",
        "wiki_symbols",
    }
)

#: Kinds whose key names the index state they were built from
#: (:func:`~repowise.core.persistence.index_cache.index_stamp`), so a reader
#: that compares keys never serves a stale one. The purge keeps them: a write
#: that does not move the index (a decision, a commit-health row) leaves them
#: valid. ``test_masks`` is ``analysis.test_reach.db.MASKS_SNAPSHOT_KIND``.
#: ``model_reads`` is kept for another reason: the writers of the findings it goes
#: with replace or drop it themselves (``crud.analysis.health.model_reads``).
MODEL_READS_KIND = "model_reads"
SELF_KEYED_KINDS = frozenset({"test_masks", MODEL_READS_KIND})

#: What a recorded decision or a drained commit-health row writes.
_DECISION_AND_COMMIT_HEALTH = frozenset(
    {
        "decision_acceptances",
        "decision_aliases",
        "decision_candidate_meta",
        "decision_edges",
        "decision_evidence",
        "decision_node_links",
        "decision_records",
        "git_commit_health_findings",
    }
)

#: Per kind, tables beyond :data:`UNRELATED_TABLES` its builder never reads, so
#: a write to them keeps it. A kind not listed reads every other table. The
#: Fix first queue reads findings, metrics, plans, blame and the graph; its
#: plans' decision notes are written to ``refactoring_suggestions`` at index
#: time. ``actions`` stays unlisted: it reads decisions and commit-health
#: findings, and quotes the stored ``fix_first`` row, so any write that drops
#: that row drops it too. Kind names are the ``SNAPSHOT_KIND`` / ``COUNTS_KIND`` /
#: ``ALL_SNAPSHOT_KIND`` of ``persistence.crud.analysis.fix_first``.
NOT_READ_BY: dict[str, frozenset[str]] = {
    "fix_first": _DECISION_AND_COMMIT_HEALTH,
    "fix_first_counts": _DECISION_AND_COMMIT_HEALTH,
    "fix_first_all": _DECISION_AND_COMMIT_HEALTH,
}

#: An input write: its table (``""`` when it could not be named) and its
#: repository (``None`` when it could not, which counts as every repository).
_Write = tuple[str, str | None]

#: ``session.info`` entry: the set of :data:`_Write` this transaction made.
_WRITTEN = "read_snapshots_written"

# Fail-safe: any text statement that is not a plain read counts as a write,
# and one whose target cannot be named counts as a write to an input.
_COMMENTS = re.compile(r"^(?:\s+|--[^\n]*\n?|/\*.*?\*/)+", re.DOTALL)
_TEXT_READ = re.compile(r"(?:select|pragma|explain)\b", re.IGNORECASE)
_TEXT_TARGET = re.compile(
    r"(?:insert(?:\s+or\s+\w+)?\s+into|replace\s+into|update(?:\s+or\s+\w+)?|delete\s+from)"
    r"\s+(?:[\"`\[]?\w+[\"`\]]?\.)?[\"`\[]?(\w+)",
    re.IGNORECASE,
)


def _written_table(statement: Any) -> str | None:
    """The table a write statement targets; ``""`` for a write whose table
    cannot be read (counted as an input); ``None`` for a read."""
    if getattr(statement, "is_dml", False):
        return getattr(getattr(statement, "table", None), "name", "")
    sql = getattr(statement, "text", None)
    if not isinstance(sql, str):
        return None
    sql = _COMMENTS.sub("", sql, count=1)
    if _TEXT_READ.match(sql):
        return None
    found = _TEXT_TARGET.match(sql)
    return found.group(1).lower() if found else ""


def _written_repositories(state: Any) -> set[str | None]:
    """The repositories a write statement names; ``None`` stands for a row or
    a condition that does not name one. Raw SQL and an update by primary key
    name theirs with the ``repository_id`` execution option."""
    if named := state.execution_options.get("repository_id"):
        return {named}
    if not getattr(state.statement, "is_dml", False):
        return {None}
    where = getattr(state.statement, "whereclause", None)
    if where is not None:
        return {_where_repository(where)}
    rows = state.parameters if isinstance(state.parameters, list) else [state.parameters or {}]
    return {row.get("repository_id") for row in rows}


def _where_repository(where: Any) -> str | None:
    """The value of a ``repository_id == value`` that *where* requires."""
    if isinstance(where, BooleanClauseList) and where.operator is operators.and_:
        return next(filter(None, map(_where_repository, where.clauses)), None)
    if (
        isinstance(where, BinaryExpression)
        and where.operator is operators.eq
        and getattr(where.left, "name", None) == "repository_id"
        and isinstance(where.right, BindParameter)
        and where.right.unique  # a named parameter's value comes with the execute
    ):
        return where.right.value
    return None


@event.listens_for(Session, "do_orm_execute")
def _note_statement(state: Any) -> None:
    table = _written_table(state.statement)
    if table is not None and table not in UNRELATED_TABLES:
        repositories = _written_repositories(state)
        state.session.info.setdefault(_WRITTEN, set()).update((table, r) for r in repositories)


def _pending_inputs(session: Session) -> set[_Write]:
    # ``dirty`` also lists a row whose attributes were set to the values they
    # had, which writes nothing. ``__dict__``: reading an expired attribute
    # would query, and this also runs outside a flush.
    changed = (obj for obj in session.dirty if session.is_modified(obj))
    writes = {
        (getattr(obj, "__tablename__", ""), obj.__dict__.get("repository_id"))
        for obj in (*session.new, *changed, *session.deleted)
    }
    return {write for write in writes if write[0] not in UNRELATED_TABLES}


def _evidence_repositories(session: Session) -> set[str | None]:
    """The repositories of the pending evidence rows, read from their decisions."""
    ids = {
        obj.__dict__.get("decision_id")
        for obj in (*session.new, *session.dirty, *session.deleted)
        if isinstance(obj, DecisionEvidence)
    }
    owners = select(DecisionRecord.id, DecisionRecord.repository_id).where(
        DecisionRecord.id.in_(ids - {None})
    )
    by_id = dict(session.execute(owners).tuples().all())
    return {by_id.get(i) for i in ids}


@event.listens_for(Session, "before_flush")
def _note_flush(session: Session, _context: Any, _instances: Any) -> None:
    pending = _pending_inputs(session)
    unnamed = (DecisionEvidence.__tablename__, None)
    if unnamed in pending:
        pending.remove(unnamed)
        pending |= {(unnamed[0], repo) for repo in _evidence_repositories(session)}
    if pending:
        session.info.setdefault(_WRITTEN, set()).update(pending)


def _dropped_by(written: set[_Write]) -> Any:
    """The condition matching every stored view *written* is an input to."""
    conditions = []
    for repo_id in {repo for _, repo in written}:
        tables = {table for table, repo in written if repo == repo_id}
        kept = SELF_KEYED_KINDS | {kind for kind, skip in NOT_READ_BY.items() if tables <= skip}
        dropped = ReadSnapshot.kind.not_in(kept)
        if repo_id is not None:
            dropped = and_(ReadSnapshot.repository_id == repo_id, dropped)
        conditions.append(dropped)
    return or_(*conditions)


# ``commit`` runs this before its own final flush, so it flushes first: the
# flush hook then notes the objects still pending.
@event.listens_for(Session, "before_commit")
def _invalidate(session: Session) -> None:
    """Drop the stored views in the transaction that changed their inputs."""
    if session.in_nested_transaction():
        return  # a savepoint release is not the commit; the outer one decides
    session.flush()
    written = session.info.get(_WRITTEN)
    if not written:
        return
    try:
        with session.begin_nested():
            session.execute(delete(ReadSnapshot).where(_dropped_by(written)))
    except Exception as exc:  # a store from before the table holds no views
        logger.debug("read snapshots not cleared: %s", exc)
    # Popped after the delete: the savepoint's autoflush can set it again.
    session.info.pop(_WRITTEN, None)


def _overlaid(kind: str | None) -> bool:
    """Whether a host's finding statuses (``finding_status.status_overlay``)
    or decision log (``crud.host_authority``) cover an input of *kind*: they
    count as a write to those tables, so the stored view is stale. A
    self-keyed kind survives a status write, so it survives the overlay too."""
    if kind in SELF_KEYED_KINDS:
        return False
    from .crud.host_authority import current_authority  # crud imports this module's store

    tables = overlaid_tables()
    if current_authority() is not None:
        tables = tables | {"decision_acceptances", "decision_records"}
    return bool(tables - NOT_READ_BY.get(kind or "", frozenset()))


def stale(session: Session, repo_id: str, kind: str) -> bool:
    """Whether this transaction wrote, or is about to write, an input of
    *repo_id*'s *kind* view, or a status overlay covers one."""
    written = session.info.get(_WRITTEN, set()) | _pending_inputs(session)
    tables = {table for table, repo in written if repo in (None, repo_id)}
    return bool(tables - NOT_READ_BY.get(kind, frozenset())) or _overlaid(kind)


async def mark_current(session: AsyncSession, repo_id: str, kinds: frozenset[str]) -> None:
    """*repo_id*'s views of *kinds*, just written, reflect every write this
    transaction made. Any other view those writes are an input to goes now, as
    the commit would have dropped it: a view only readers store
    (``fix_first_all``) is not rebuilt here and must not survive the writes it never saw."""
    await session.flush()
    written = session.info.get(_WRITTEN)
    if written:
        current = and_(ReadSnapshot.repository_id == repo_id, ReadSnapshot.kind.in_(kinds))
        try:
            async with session.begin_nested():
                await session.execute(
                    delete(ReadSnapshot).where(_dropped_by(written), not_(current))
                )
        except Exception as exc:
            # Left marked: the commit then drops every view, these included.
            logger.debug("read snapshots not cleared: %s", exc)
            return
    session.info.pop(_WRITTEN, None)


def snapshot_key(*parts: Any) -> str:
    """The stored form of a key: the repowise version first, then ``parts``.

    Ceiling: a development checkout keeps one version across commits, so a
    builder change there is served stale until a store write or an update
    drops the row; a release changes the version.
    """
    return json.dumps([__version__, *parts], default=str)


async def read_snapshot(session: AsyncSession, repo_id: str, kind: str, key: str) -> Any | None:
    """The stored payload for ``kind`` when it was built under ``key``.

    Any failure is a miss and the caller builds live: a store from before
    this table, a row another build wrote, a payload that does not parse.
    The savepoint keeps that failure off the caller's session. Under a status
    overlay that covers the view's inputs it is a miss too.
    """
    if _overlaid(kind):
        return None
    try:
        async with session.begin_nested():
            row = (
                await session.execute(
                    select(ReadSnapshot.key, ReadSnapshot.payload_json).where(
                        ReadSnapshot.repository_id == repo_id, ReadSnapshot.kind == kind
                    )
                )
            ).first()
        if row is None or row.key != key:
            return None
        return json.loads(row.payload_json)
    except Exception as exc:  # build live instead
        logger.debug("read_snapshot %s unavailable: %s", kind, exc)
        return None


async def refresh_snapshot(
    session: AsyncSession,
    repo_id: str,
    kind: str,
    key: str,
    build: Callable[[], Awaitable[Any]],
    *,
    force: bool = False,
) -> bool:
    """Store ``await build()`` (JSON-ready) as the ``kind`` row under ``key``,
    unless the row already holds that key and this transaction has written
    no input (such a row would be dropped at commit). ``force`` builds
    anyway, for a builder that also writes what the stores lack. Returns
    whether it wrote.

    Two writers racing on one row (two updates of one store) can fail on the
    primary key; the caller treats any failure as "no snapshot", which a
    reader answers by building live.
    """
    row = await session.get(ReadSnapshot, (repo_id, kind))
    if (
        row is not None
        and row.key == key
        and not force
        and not stale(session.sync_session, repo_id, kind)
    ):
        return False
    text = json.dumps(await build(), ensure_ascii=False)
    if row is None:
        session.add(ReadSnapshot(repository_id=repo_id, kind=kind, key=key, payload_json=text))
    else:
        row.key, row.payload_json = key, text
    await session.flush()
    return True


#: Key prefix of a row a reader holds while it builds; never a real key, so
#: other readers see a miss.
_CLAIM_PREFIX = "claim:"


def _write_back_engine(session: AsyncSession) -> AsyncEngine | None:
    """A no-wait engine on the session's store, or ``None`` where a reader
    does not store what it built.

    Ceiling: SQLite files only. An in-memory store cannot be reopened, and on
    Postgres the claim could wait on a writer's row locks.
    """
    bind = session.bind
    if not isinstance(bind, AsyncEngine) or bind.dialect.name != "sqlite":
        return None
    if bind.url.database in (None, "", ":memory:"):
        return None
    from .database import create_engine  # database imports this module

    return create_engine(bind.url.render_as_string(hide_password=False), busy_timeout_ms=0)


async def _claim(engine: AsyncEngine, repo_id: str, kind: str, claim: str) -> bool:
    """Replace the ``kind`` row with a claim, committed before the build reads."""
    where = (ReadSnapshot.repository_id == repo_id, ReadSnapshot.kind == kind)
    try:
        async with engine.begin() as conn:
            await conn.execute(delete(ReadSnapshot).where(*where))
            await conn.execute(
                insert(ReadSnapshot).values(
                    repository_id=repo_id, kind=kind, key=claim, payload_json="null"
                )
            )
        return True
    except SQLAlchemyError as exc:  # locked, read-only, or a store without the table
        logger.debug("read snapshot %s not claimed: %s", kind, exc)
        return False


async def _fill(
    engine: AsyncEngine, repo_id: str, kind: str, claim: str, key: str, value: Any
) -> bool:
    """Store ``value`` only while the claim still stands: an input write
    since the claim deleted it, and a later reader's claim replaced it."""
    try:
        payload = json.dumps(value, ensure_ascii=False)
        async with engine.begin() as conn:
            result = await conn.execute(
                update(ReadSnapshot)
                .where(
                    ReadSnapshot.repository_id == repo_id,
                    ReadSnapshot.kind == kind,
                    ReadSnapshot.key == claim,
                )
                .values(key=key, payload_json=payload)
            )
        return result.rowcount == 1
    except (SQLAlchemyError, TypeError, ValueError) as exc:  # the build is served anyway
        logger.debug("read snapshot %s not stored: %s", kind, exc)
        return False


async def build_and_store(
    session: AsyncSession,
    repo_id: str,
    kind: str,
    key: str,
    build: Callable[[AsyncSession], Awaitable[Any]],
) -> Any:
    """``await build(...)`` (JSON-ready), stored as the ``kind`` row under
    ``key`` for the next process, for a reader that found the row missing.

    The claim commits first and the build then runs on a fresh session, whose
    reads all follow the claim: an input write that lands before the store
    has deleted the claim, so a stale build is never stored. A store that is
    locked or read-only skips the write and still returns the build; so does
    a store this cannot reopen, and a session holding its own input writes,
    which build on ``session``.
    """
    if stale(session.sync_session, repo_id, kind):
        return await build(session)
    engine = _write_back_engine(session)
    if engine is None:
        return await build(session)
    try:
        claim = f"{_CLAIM_PREFIX}{uuid.uuid4().hex}"
        if not await _claim(engine, repo_id, kind, claim):
            return await build(session)
        async with AsyncSession(session.bind, expire_on_commit=False) as fresh:
            value = await build(fresh)
        await _fill(engine, repo_id, kind, claim, key, value)
        return value
    finally:
        await engine.dispose()


@cache
def _adapter(tp: type) -> Any:
    # pydantic ships with repowise; imported here so opening a store stays cheap.
    from pydantic import TypeAdapter

    return TypeAdapter(tp)


def decode_or_none(tp: type, value: Any) -> Any | None:
    """``value`` (``dataclasses.asdict`` through JSON) back as a ``tp``, or
    ``None`` for a payload that does not fit (an older or newer build's)."""
    from pydantic import ValidationError

    try:
        return _adapter(tp).validate_python(value)
    except (ValidationError, TypeError, ValueError) as exc:
        logger.info("stored %s no longer fits the model: %s", getattr(tp, "__name__", tp), exc)
        return None


__all__ = [
    "MODEL_READS_KIND",
    "NOT_READ_BY",
    "SELF_KEYED_KINDS",
    "UNRELATED_TABLES",
    "build_and_store",
    "decode_or_none",
    "mark_current",
    "read_snapshot",
    "refresh_snapshot",
    "snapshot_key",
    "stale",
]
