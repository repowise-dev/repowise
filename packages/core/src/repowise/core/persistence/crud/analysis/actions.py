"""Read the stores into :class:`RepoFacts`, and keep the per-person action state.

Every store is read in its own savepoint and may fail on its own: an index
built before a detector shipped, or an older schema, costs that store's rules
(reported as unavailable, with the reason) rather than the whole list.

The reads here only narrow; the row-to-fact rule is the pure builder in
``repowise.core.analysis.actions.build``.

Index and update store the rules' output as a read snapshot
(:func:`write_actions_snapshot`), kept only until a store the facts come from
is written (``persistence.read_snapshots``); a read that finds it ranks the
stored actions and skips the facts and the rules. A read that finds none
builds it and stores it for the next one.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.actions import (
    ACTIONS_MODEL_VERSION,
    Action,
    ActionStateRecord,
    RepoFacts,
    find_action,
    rank_actions,
    rule_actions,
)
from repowise.core.analysis.actions.build import (
    ABSENT,
    AUTHORED_BASES,
    QUARTER,
    SERIOUS,
    WEEK,
    build_authors,
    build_coverage,
    build_dead,
    build_decisions,
    build_drift,
    build_files,
    build_recent,
    build_runtime,
    build_secrets,
    lead_paths,
    reach_paths,
    with_leads,
    with_test_reach,
)
from repowise.core.analysis.actions.facts import CANNOT_TELL_VIA, MOCKED_ONLY_VIA, FileFacts
from repowise.core.analysis.actions.rules.code import FIX_FIRST_ACTIONS
from repowise.core.analysis.actions.rules.hygiene import PUBLIC_ENV_KIND, SECRET_KINDS
from repowise.core.analysis.actions.setup import SetupFacts
from repowise.core.analysis.dead_code.risk_factors import REVIEW_ONLY_KINDS
from repowise.core.analysis.dead_code.serving import (
    CrossRepoLookup,
    is_safe,
    serve_findings,
    split_production,
)
from repowise.core.analysis.finding_registry import excluded_types
from repowise.core.analysis.health.perf.actionability import MEASURED_HOTSPOT
from repowise.core.analysis.test_reachability import (
    any_tests_reaching,
    cached_test_masks,
    write_test_masks_snapshot,
)
from repowise.core.setup_state import record_setup

from ...models import (
    ActionState,
    CoverageFile,
    CoverageIngest,
    DeadCodeFinding,
    DocDriftFinding,
    FixEvent,
    GitCommit,
    GitCommitFile,
    GitCommitHealthFinding,
    GitMetadata,
    GraphMetric,
    HealthFileMetric,
    HealthFinding,
    PerformanceOpportunity,
    SecurityFinding,
)
from ...read_snapshots import (
    build_and_store,
    mark_current,
    read_snapshot,
    refresh_snapshot,
    snapshot_key,
)
from ._notes import KEEP, next_note
from .dead_code import finding_origins
from .fix_first import COUNTS_KIND, load_fix_first, write_fix_first_snapshot
from .index_presence import on_indexed_file

logger = logging.getLogger(__name__)

_HEALTH_FINDING_COLUMNS = (
    HealthFinding.file_path,
    HealthFinding.biomarker_type,
    HealthFinding.severity,
    HealthFinding.function_name,
    HealthFinding.line_start,
    HealthFinding.reason,
    HealthFinding.health_impact,
)
#: A lead's function is measured from its details (``health.worth.measure``).
_LEAD_FINDING_COLUMNS = (
    *_HEALTH_FINDING_COLUMNS,
    HealthFinding.line_end,
    HealthFinding.details_json,
)


async def _anchor(session: AsyncSession, repo_id: str) -> tuple[datetime | None, str | None]:
    row = (
        await session.execute(
            select(GitCommit.committed_at, GitCommit.sha)
            .where(GitCommit.repository_id == repo_id, GitCommit.committed_at.is_not(None))
            .order_by(GitCommit.committed_at.desc())
            .limit(1)
        )
    ).first()
    return (row.committed_at, row.sha) if row else (None, None)


async def _files(session: AsyncSession, repo_id: str, since: datetime | None) -> dict[str, Any]:
    rows = (
        await session.execute(
            select(
                GitMetadata.file_path,
                GitMetadata.commit_count_90d,
                GitMetadata.last_commit_at,
                GitMetadata.bug_magnet,
                GitMetadata.bus_factor,
                GitMetadata.primary_owner_name,
                GitMetadata.primary_owner_email,
                GitMetadata.primary_owner_commit_pct,
                HealthFileMetric.is_test,
                HealthFileMetric.score,
                HealthFileMetric.max_ccn,
                HealthFileMetric.nloc,
                HealthFileMetric.line_coverage_pct,
                HealthFileMetric.code_origin,
            )
            .outerjoin(
                HealthFileMetric,
                (HealthFileMetric.repository_id == GitMetadata.repository_id)
                & (HealthFileMetric.file_path == GitMetadata.file_path),
            )
            .where(GitMetadata.repository_id == repo_id)
        )
    ).all()
    dependents = dict(
        (
            await session.execute(
                select(GraphMetric.node_id, GraphMetric.in_degree).where(
                    GraphMetric.repository_id == repo_id
                )
            )
        ).all()
    )
    fix_events: list[Any] = []
    if since is not None:
        fix_events = (
            await session.execute(
                select(
                    FixEvent.file_path,
                    FixEvent.fix_sha,
                    FixEvent.committed_at,
                    FixEvent.shape_kind,
                    FixEvent.attribution,
                ).where(
                    FixEvent.repository_id == repo_id,
                    FixEvent.committed_at >= since,
                    FixEvent.shape_kind == "code_fix",
                    FixEvent.attribution != "none",
                )
            )
        ).all()
    out = build_files(rows, since=since, fix_events=fix_events, dependents=dependents)
    # The lead lookup stays keyed to the few files that get one.
    paths = lead_paths(out["files"])
    if paths:
        findings = (
            await session.execute(
                select(*_LEAD_FINDING_COLUMNS).where(
                    HealthFinding.repository_id == repo_id,
                    HealthFinding.status == "open",
                    HealthFinding.file_path.in_(paths),
                    HealthFinding.biomarker_type.not_in(excluded_types()),
                )
            )
        ).all()
        out["files"] = with_leads(out["files"], findings)
    return out


async def _authors(session: AsyncSession, repo_id: str, since: datetime | None) -> dict[str, Any]:
    rows = (
        await session.execute(
            select(
                GitCommit.author_name,
                GitCommit.author_email,
                func.max(GitCommit.committed_at).label("committed_at"),
            )
            .where(GitCommit.repository_id == repo_id)
            .group_by(GitCommit.author_name, GitCommit.author_email)
        )
    ).all()
    return build_authors(rows, since=since)


async def _recent(
    session: AsyncSession, repo_id: str, since: datetime | None, files: dict[str, FileFacts]
) -> dict[str, Any]:
    if since is None:
        return {}
    rows = (
        await session.execute(
            select(
                GitCommitHealthFinding.sha,
                GitCommitHealthFinding.file_path,
                GitCommitHealthFinding.symbol,
                GitCommitHealthFinding.biomarker_type,
                GitCommitHealthFinding.severity,
                GitCommitHealthFinding.change_kind,
                GitCommitHealthFinding.line_start,
                GitCommitHealthFinding.reason,
                GitCommitHealthFinding.attribution_basis,
                GitCommitHealthFinding.dimension,
                GitCommit.subject,
                GitCommit.committed_at,
            )
            .join(
                GitCommit,
                (GitCommit.repository_id == GitCommitHealthFinding.repository_id)
                & (GitCommit.sha == GitCommitHealthFinding.sha),
            )
            .where(
                GitCommitHealthFinding.repository_id == repo_id,
                GitCommit.committed_at >= since,
                GitCommitHealthFinding.change_kind.in_(("introduced", "worsened")),
                or_(
                    GitCommitHealthFinding.severity.in_(SERIOUS),
                    GitCommitHealthFinding.dimension == "performance",
                ),
                GitCommitHealthFinding.attribution_basis.in_(AUTHORED_BASES),
            )
        )
    ).all()
    open_findings: list[Any] = []
    performance: list[Any] = []
    if rows:
        open_findings = (
            await session.execute(
                select(*_HEALTH_FINDING_COLUMNS).where(
                    HealthFinding.repository_id == repo_id,
                    HealthFinding.status == "open",
                    HealthFinding.severity.in_(SERIOUS),
                    HealthFinding.file_path.in_({r.file_path for r in rows}),
                )
            )
        ).all()
        perf_paths = {r.file_path for r in rows if r.dimension == "performance"}
        if perf_paths:
            performance = await _proven_performance(session, repo_id, perf_paths)
    return build_recent(
        rows, week=since, open_findings=open_findings, files=files, performance=performance
    )


async def _proven_performance(session: AsyncSession, repo_id: str, paths: set[str]) -> list[Any]:
    """The queue's open causes in ``paths``, with what ``perf_confident_verdict``
    reads; none when the store cannot be read, which costs only the
    performance regressions, not the week's rest."""
    p = PerformanceOpportunity
    try:
        async with session.begin_nested():
            return (
                await session.execute(
                    select(
                        p.file_path,
                        p.biomarker_type,
                        p.status,
                        p.queue_eligible,
                        p.execution_context,
                        p.actionability_state,
                        p.execution_role,
                        p.details_json,
                    ).where(
                        p.repository_id == repo_id,
                        p.status == "open",
                        p.queue_eligible.is_(True),
                        p.file_path.in_(paths),
                        # A regression is a static finding: only a static cause vouches.
                        p.biomarker_type != MEASURED_HOTSPOT,
                    )
                )
            ).all()
    except Exception as exc:  # an index from before the performance store
        logger.warning("actions: performance causes unavailable: %s", exc)
        return []


async def _history(session: AsyncSession, repo_id: str) -> dict[str, Any]:
    count = select(func.count()).select_from(GitCommit).where(GitCommit.repository_id == repo_id)
    commits = (await session.execute(count)).scalar_one()
    if not commits:
        # No commit rows and no per-file history: git was never indexed, which
        # is unknown, not a short history.
        indexed = select(GitMetadata.file_path).where(GitMetadata.repository_id == repo_id)
        if (await session.execute(indexed.limit(1))).first() is None:
            return {"history_commits": None}
    return {"history_commits": commits}


#: The :func:`with_test_reach` rows of the states that name no test.
_NO_TEST_NAMED = {
    "mocked_only": {"total": 0, "via": MOCKED_ONLY_VIA},
    "cannot_tell": {"total": None, "via": CANNOT_TELL_VIA},
}


async def _test_map(session: AsyncSession, repo_id: str, files: dict[str, FileFacts]) -> dict:
    """Only a file no test reaches may be told to add tests, so only those few are walked."""
    paths = reach_paths(files)
    if not paths:
        return {}
    rows = await any_tests_reaching(session, repo_id, paths)
    reaching = {path: row.reached or _NO_TEST_NAMED[row.state] for path, row in rows.items()}
    return {"files": with_test_reach(files, reaching)}


async def _fix_first(session: AsyncSession, repo_id: str) -> dict[str, Any]:
    # An action names the item and links to its full read; it carries no tests.
    # The queue's due items only: a backlog item never takes a head slot.
    queue = await load_fix_first(
        session, repo_id, limit=FIX_FIRST_ACTIONS, verify=False, part="queue"
    )
    return {"fix_first": queue.items}


async def _secrets(session: AsyncSession, repo_id: str, files: dict[str, FileFacts]) -> dict:
    rows = (
        await session.execute(
            select(
                SecurityFinding.file_path,
                SecurityFinding.kind,
                SecurityFinding.line_number,
                SecurityFinding.snippet,
                SecurityFinding.severity,
                SecurityFinding.commit_sha,
            ).where(
                SecurityFinding.repository_id == repo_id,
                SecurityFinding.commit_sha == "",
                SecurityFinding.severity == "high",
                SecurityFinding.kind.in_((*SECRET_KINDS, PUBLIC_ENV_KIND)),
            )
        )
    ).all()
    return build_secrets(rows, files)


async def _drift(session: AsyncSession, repo_id: str) -> dict[str, Any]:
    rows = (
        await session.execute(
            select(
                DocDriftFinding.file_path,
                DocDriftFinding.kind,
                DocDriftFinding.target,
                DocDriftFinding.raw,
                DocDriftFinding.line_number,
                DocDriftFinding.reason,
                DocDriftFinding.confidence,
            ).where(DocDriftFinding.repository_id == repo_id)
        )
    ).all()
    path_targets = {r.target for r in rows if r.kind == "path" and r.target}
    known: set[str] = set()
    if path_targets:
        known = set(
            (
                await session.execute(
                    select(GitCommitFile.file_path)
                    .where(
                        GitCommitFile.repository_id == repo_id,
                        GitCommitFile.file_path.in_(path_targets),
                    )
                    .distinct()
                )
            )
            .scalars()
            .all()
        )
        known |= set(
            (
                await session.execute(
                    select(GitMetadata.original_path).where(
                        GitMetadata.repository_id == repo_id,
                        GitMetadata.original_path.in_(path_targets),
                    )
                )
            )
            .scalars()
            .all()
        )
    return build_drift(rows, known)


async def _stored_safe_dead(session: AsyncSession, repo_id: str) -> list[Any]:
    """Open findings stored deletion-ready: a superset, since the cut only withdraws."""
    return list(
        (
            await session.execute(
                select(
                    DeadCodeFinding.id,
                    DeadCodeFinding.file_path,
                    DeadCodeFinding.symbol_name,
                    DeadCodeFinding.lines,
                    DeadCodeFinding.kind,
                    DeadCodeFinding.confidence,
                    DeadCodeFinding.safe_to_delete,
                    DeadCodeFinding.status,
                ).where(
                    DeadCodeFinding.repository_id == repo_id,
                    DeadCodeFinding.status == "open",
                    DeadCodeFinding.safe_to_delete.is_(True),
                    DeadCodeFinding.kind.not_in(excluded_types() | REVIEW_ONLY_KINDS),
                )
            )
        ).all()
    )


async def _dead(
    session: AsyncSession,
    repo_id: str,
    files: dict[str, FileFacts],
    lookup: CrossRepoLookup | None,
    alias: str | None,
) -> dict:
    served = serve_findings(await _stored_safe_dead(session, repo_id), lookup, alias)
    # Production code only, as the Dead code page lists it.
    production, _outside = split_production(served, await finding_origins(session, repo_id, served))
    return build_dead(production, files)


async def _stored_dead_overstated(
    session: AsyncSession, repo_id: str, lookup: CrossRepoLookup | None, alias: str | None
) -> bool:
    """Whether a finding stored deletion-ready reads not safe as served.

    A snapshot may count it: the snapshot is written without the workspace's
    cut, and one built before ``build_dead`` re-derived readiness took the
    stored flag.
    """
    rows = await _stored_safe_dead(session, repo_id)
    return not all(is_safe(f) for f in serve_findings(rows, lookup, alias))


async def _decisions(session: AsyncSession, repo_id: str) -> dict[str, Any]:
    from ..authority import count_decisions_by_lane
    from ..decision_health import get_decision_health_summary
    from ..decision_staleness import changed_scope_files

    stale = (await get_decision_health_summary(session, repo_id))["stale_decisions"]
    return build_decisions(
        {
            "summary": await count_decisions_by_lane(session, repo_id),
            "stale_decisions": stale,
            "changed_files": await changed_scope_files(session, repo_id, stale),
        }
    )


async def _coverage(session: AsyncSession, repo_id: str, head_sha: str | None) -> dict:
    count, latest_at, latest_sha = (
        await session.execute(
            select(
                func.count(CoverageFile.id),
                func.max(CoverageFile.ingested_at),
                func.max(CoverageFile.ingested_commit_sha),
            ).where(CoverageFile.repository_id == repo_id, on_indexed_file(CoverageFile))
        )
    ).one()
    partial = False
    if count:
        # The ingest record is authoritative for when, at which commit, and
        # whether the report's paths all mapped. Indexes that predate it carry
        # the same commit on every row, because one ingest replaces them all.
        try:
            async with session.begin_nested():
                ingest = (
                    await session.execute(
                        select(
                            CoverageIngest.ingested_at,
                            CoverageIngest.ingested_commit_sha,
                            CoverageIngest.mapping_partial,
                        )
                        .where(CoverageIngest.repository_id == repo_id)
                        .order_by(CoverageIngest.ingested_at.desc())
                        .limit(1)
                    )
                ).first()
            if ingest is not None:
                latest_at, latest_sha, partial = (
                    ingest.ingested_at,
                    ingest.ingested_commit_sha,
                    bool(ingest.mapping_partial),
                )
        except Exception:  # an index from before ingests were recorded
            pass
    return build_coverage(
        {
            "files_measured": count,
            "ingested_at": latest_at,
            "ingested_commit_sha": latest_sha,
            "partial": partial,
        },
        head_sha,
    )


async def _runtime(session: AsyncSession, repo_id: str, head_sha: str | None) -> dict:
    from .evidence import newest_evidence_run, stores_lead_run

    runs, newest = await newest_evidence_run(session, repo_id, prefer_commit=head_sha)
    leads = newest is not None and await stores_lead_run(session, repo_id)
    # A repository with no run that may lead is asked what it could run, so
    # the evidence step stays open while an entry point waits to be profiled.
    targets = () if leads else await _runtime_targets(session, repo_id, head_sha)
    if newest is None:
        return build_runtime({"runs": 0, "targets": targets}, head_sha)
    return build_runtime(
        {
            "runs": runs,
            "commit_sha": newest.commit_sha,
            "ingested_at": newest.ingested_at,
            "targets": targets,
            "leads": leads,
        },
        head_sha,
    )


async def _runtime_targets(
    session: AsyncSession, repo_id: str, head_sha: str | None
) -> tuple[str, ...]:
    """What ``evidence setup`` offers for the checkout, else the index's guess."""
    from repowise.core.evidence.runtime_setup import stored_target_classes
    from repowise.core.evidence.setup import load_runtime_offer, offered_classes

    from .refactoring_recommendations import repository_checkout

    checkout = await repository_checkout(session, repo_id)
    try:
        offer = await load_runtime_offer(session, repo_id, checkout, head_sha)
    except Exception as exc:  # a checkout that cannot be read costs only the precision
        logger.warning("actions: runtime offer unavailable: %s", exc)
        offer = None
    if offer is not None:
        return offered_classes(offer)
    return await stored_target_classes(session, repo_id)


_Reader = Callable[[], Awaitable[dict[str, Any]]]


async def load_repo_facts(
    session: AsyncSession,
    repo_id: str,
    *,
    lookup: CrossRepoLookup | None = None,
    alias: str | None = None,
) -> RepoFacts:
    """Every store's facts; in a workspace, *lookup* and *alias* apply the
    dead-code cross-repo cut (:func:`serve_findings`)."""
    anchor, head_sha = await _anchor(session, repo_id)
    since = (anchor - QUARTER) if anchor else None
    week = (anchor - WEEK) if anchor else None
    values: dict[str, Any] = {"anchor": anchor}
    unavailable: dict[str, str] = {}

    async def read(store: str, reader: _Reader) -> None:
        try:
            async with session.begin_nested():
                values.update(await reader())
        except Exception as exc:  # one store must not cost the list
            logger.warning("actions: %s unavailable: %s", store, exc)
            unavailable[store] = ABSENT

    await read("history", lambda: _history(session, repo_id))
    await read("files", lambda: _files(session, repo_id, since))
    if "files" in values:
        await read("test_map", lambda: _test_map(session, repo_id, values["files"]))
    files: dict[str, FileFacts] = values.get("files") or {}
    await read("authors", lambda: _authors(session, repo_id, since))
    await read("commit_health", lambda: _recent(session, repo_id, week, files))
    await read("fix_first", lambda: _fix_first(session, repo_id))
    await read("security", lambda: _secrets(session, repo_id, files))
    await read("doc_drift", lambda: _drift(session, repo_id))
    await read("dead_code", lambda: _dead(session, repo_id, files, lookup, alias))
    await read("decisions", lambda: _decisions(session, repo_id))
    await read("coverage", lambda: _coverage(session, repo_id, head_sha))
    await read("runtime", lambda: _runtime(session, repo_id, head_sha))
    values["unavailable"] = unavailable
    return RepoFacts(**values)


async def get_action_states(session: AsyncSession, repo_id: str) -> dict[str, ActionStateRecord]:
    rows = (
        (await session.execute(select(ActionState).where(ActionState.repository_id == repo_id)))
        .scalars()
        .all()
    )
    return {r.action_id: ActionStateRecord(r.state, r.fingerprint, r.until, r.note) for r in rows}


async def set_action_state(
    session: AsyncSession,
    repo_id: str,
    action_id: str,
    *,
    state: str | None,
    fingerprint: str = "",
    until: datetime | None = None,
    note: Any = KEEP,
) -> None:
    """Record, replace, or (``state=None``) clear a person's answer to one action,
    with the *note* saying why (see :func:`._notes.next_note`).

    Not a stored view's input (``read_snapshots.UNRELATED_TABLES``): answers
    apply on every read, so writing one keeps the stored views.
    """
    row = (
        await session.execute(
            select(ActionState).where(
                ActionState.repository_id == repo_id, ActionState.action_id == action_id
            )
        )
    ).scalar_one_or_none()
    if state is None:
        if row is not None:
            await session.delete(row)
        return
    if row is None:
        session.add(
            ActionState(
                repository_id=repo_id,
                action_id=action_id,
                state=state,
                fingerprint=fingerprint,
                until=until,
                note=None if note is KEEP else note,
            )
        )
    else:
        row.note = next_note(row.state, state, row.note, note)
        row.state, row.fingerprint, row.until = state, fingerprint, until


#: The stored rules' output's ``read_snapshots.kind``.
SNAPSHOT_KIND = "actions"
_KEY = snapshot_key(SNAPSHOT_KIND, ACTIONS_MODEL_VERSION)


async def _ruled(
    session: AsyncSession,
    repo_id: str,
    lookup: CrossRepoLookup | None = None,
    alias: str | None = None,
) -> dict[str, Any]:
    """The rules' output from the facts as stored now, and what could not be read."""
    facts = await load_repo_facts(session, repo_id, lookup=lookup, alias=alias)
    return {**rule_actions(facts), "unavailable": dict(facts.unavailable)}


async def write_actions_snapshot(session: AsyncSession, repo_id: str) -> bool:
    """Store the rules' output for the next reader; ``False`` when the stored
    one is still current."""
    return await refresh_snapshot(
        session, repo_id, SNAPSHOT_KIND, _KEY, lambda: _ruled(session, repo_id)
    )


async def write_read_snapshots(
    session: AsyncSession, repo_id: str, held: Mapping[str, bytes | None] | None = None
) -> list[tuple[str, Exception]]:
    """Store the Fix first queue, then the actions view that quotes its head,
    then the test masks that view's build read, then the run's component
    snapshot (:mod:`repowise.core.events`).

    For a writer whose stores are final for this run, on the session that
    wrote them or a later one. Best-effort, each in its own savepoint: a view
    that fails to build is built live on read instead. Returns
    ``(snapshot, error)`` per snapshot not written, for a caller whose output
    the core log level hides. *held* is the files the run has in memory.
    """
    if held:
        # Every view below asks for the masks; this answer is the one they get.
        try:
            await cached_test_masks(session, repo_id, store=False, held=held)
        except Exception as exc:  # each view reads them itself, and reports its own failure
            logger.debug("test masks not read ahead: %s", exc)
    failed: list[tuple[str, Exception]] = []
    writers = (
        ("fix_first", write_fix_first_snapshot),
        (SNAPSHOT_KIND, write_actions_snapshot),
        ("test_masks", write_test_masks_snapshot),
    )
    for kind, write in writers:
        try:
            async with session.begin_nested():
                await write(session, repo_id)
        except Exception as exc:  # a reader builds live instead
            logger.warning("read snapshot %s not written: %s", kind, exc)
            failed.append((kind, exc))
    written = not failed
    # Built after this session's own writes, so its commit may keep them; a
    # kind that failed may have left an older row, which the commit drops.
    if written:
        # ``fix_first`` writes its counts row beside it.
        kinds = frozenset({kind for kind, _ in writers} | {COUNTS_KIND})
        await mark_current(session, repo_id, kinds)
    # The run's component snapshot and its events read the same final stores.
    try:
        from repowise.core.events.store import record_snapshot

        async with session.begin_nested():
            await record_snapshot(session, repo_id)
    except Exception as exc:  # history skips a run; the index is unaffected
        logger.warning("component snapshot not written: %s", exc)
        failed.append(("component", exc))
        try:  # so the next snapshot is a baseline, not a diff across the gap
            from repowise.core.events.store import record_gap

            async with session.begin_nested():
                await record_gap(session, repo_id, "failed")
        except Exception as gap_exc:
            logger.warning("component snapshot gap not recorded: %s", gap_exc)
    return failed


def _view(
    ruled: dict[str, Any],
    states: dict[str, ActionStateRecord],
    now: datetime,
    setup: SetupFacts | None = None,
    keep_setup: bool = False,
) -> dict:
    view = rank_actions(ruled, states, now=now, setup=setup, keep_setup=keep_setup)
    view["unavailable"] = dict(ruled["unavailable"])
    return view


def _stored_view(
    ruled: dict[str, Any] | None,
    states: dict[str, ActionStateRecord],
    now: datetime,
    setup: SetupFacts | None = None,
    keep_setup: bool = False,
) -> dict[str, Any] | None:
    """The view from the stored rules' output; ``None`` when there is none or
    the ranking cannot read it. Fields the ranking does not read pass through
    as stored: a change to an action's shape bumps ``ACTIONS_MODEL_VERSION``,
    which is in the key."""
    if ruled is None:
        return None
    try:
        return _view(ruled, states, now, setup, keep_setup)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        logger.info("stored actions no longer fit the model: %s", exc)
        return None


async def load_actions_view(
    session: AsyncSession,
    repo_id: str,
    *,
    now: datetime | None = None,
    lookup: CrossRepoLookup | None = None,
    alias: str | None = None,
    setup: SetupFacts | None = None,
    record: bool = True,
    keep_setup: bool = False,
) -> dict[str, Any]:
    """The one entry point: the rules' output, the person's answers, and the ranked view.

    With *setup* (``setup_facts.load_setup_facts``) the live setup steps join
    the list, the view carries a ``setup`` block, and that block is stored in
    the checkout's ``.repowise/setup.json`` for the readers that cannot afford
    this read (``analysis.actions.setup``). ``record=False`` leaves that store
    to the caller, for a background read that must first check its answer is
    still current. ``keep_setup`` keeps every setup step in each horizon's
    list, past the cap (:func:`rank_actions`), for a reader that lists them all.

    The rules' output is the stored snapshot while it is current, else built
    from the facts here. While a finding stored deletion-ready reads not safe
    as served (in a workspace, *lookup* and *alias* apply the cross-repo cut),
    the view is built live instead. A missing snapshot is built and stored
    for the next process (:func:`build_and_store`). The stored build never
    carries the cut, as index and update write it, so a workspace read stores
    one too and the check above applies the cut to it.
    """
    try:
        async with session.begin_nested():
            states = await get_action_states(session, repo_id)
    except Exception:
        states = {}
    when = now or datetime.now(UTC)
    view = await _ranked_view(session, repo_id, states, when, lookup, alias, setup, keep_setup)
    if record and setup is not None and "setup" in view:
        record_setup(setup.root, view["setup"])
    return view


async def _ranked_view(
    session: AsyncSession,
    repo_id: str,
    states: dict[str, ActionStateRecord],
    when: datetime,
    lookup: CrossRepoLookup | None,
    alias: str | None,
    setup: SetupFacts | None,
    keep_setup: bool = False,
) -> dict[str, Any]:
    stored = await read_snapshot(session, repo_id, SNAPSHOT_KIND, _KEY)
    cut = lookup is not None or alias is not None
    if stored is None and not (
        cut and await _stored_dead_overstated(session, repo_id, lookup, alias)
    ):
        # Stored without the cut, as index and update store it. A workspace
        # read stores it too, rather than rebuilding it on every read until the
        # next update: the check that serves a stored row applies the cut.
        ruled = await build_and_store(
            session, repo_id, SNAPSHOT_KIND, _KEY, lambda s: _ruled(s, repo_id)
        )
        return _view(ruled, states, when, setup, keep_setup)
    if stored is not None and await _stored_dead_overstated(session, repo_id, lookup, alias):
        stored = None
    view = _stored_view(stored, states, when, setup, keep_setup)
    if view is None:
        view = _view(await _ruled(session, repo_id, lookup, alias), states, when, setup, keep_setup)
    return view


async def load_action(
    session: AsyncSession,
    repo_id: str,
    action_id: str,
    *,
    lookup: CrossRepoLookup | None = None,
    alias: str | None = None,
    setup: SetupFacts | None = None,
) -> Action | None:
    """One action by id: the same facts the list reads, without ranking the view."""
    facts = await load_repo_facts(session, repo_id, lookup=lookup, alias=alias)
    return find_action(facts, action_id, setup)
