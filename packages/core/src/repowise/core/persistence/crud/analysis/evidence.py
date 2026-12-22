"""CRUD operations for the runtime evidence store (``evidence_*`` tables).

One ingest writes one ``evidence_runs`` row and that run's rows of its kind,
in bulk. Pruning deletes whole runs by id, one statement per table.

``symbol_hotness`` and ``workload_hotness`` are replaced whole per
repository (one delete, bulk inserts) by ``repowise.core.evidence.hotness``;
:func:`hotness_for_symbols` (per function) and :func:`ranked_by_workload`
(per workload) are the readers every surface goes through.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from itertools import zip_longest
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import Table, and_, delete, false, func, insert, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import with_expression

from ....evidence.kinds import STORE_TABLES, evidence_kinds
from ....utc import as_utc
from ...models import (
    Base,
    EvidenceBenchmarkResult,
    EvidenceErrorGroup,
    EvidenceRouteLatency,
    EvidenceRun,
    EvidenceStatementStats,
    EvidenceSymbolCost,
    SymbolHotness,
    WorkloadHotness,
    _new_uuid,
    _now_utc,
)
from .._shared import _BATCH_SIZE

if TYPE_CHECKING:
    from ....evidence.hotness import CostFacts, RunFacts
    from ....evidence.measured_fold import RouteRun, StatementRun


def evidence_row_table(kind: str) -> Table | None:
    """The table that holds a run's rows, by the run's evidence kind (``evidence.kinds``)."""
    spec = evidence_kinds.get(kind)
    return None if spec is None else Base.metadata.tables[spec.table]


#: :func:`evidence_row_table` of every kind registered at import (the built-in ones).
EVIDENCE_ROW_TABLES: dict[str, Table] = {
    name: Base.metadata.tables[spec.table] for name, spec in evidence_kinds.items()
}


@dataclass(frozen=True)
class EvidenceWrite:
    """What :func:`save_evidence_run` did."""

    run_id: str
    #: The same content was already stored at this commit; only its time moved.
    restamped: bool
    rows_written: int
    runs_pruned: int


def _restamp(
    same: EvidenceRun, run: Mapping[str, Any], inferred_measured_at: datetime | None
) -> None:
    """What a run ingested again corrects on the stored one."""
    # A sender that says when the run was measured corrects the time (a source re-fetch).
    if run.get("measured_at") is not None:
        same.measured_at = run["measured_at"]
    elif same.measured_at is None and inferred_measured_at is not None:
        same.measured_at = inferred_measured_at
    # So does a window (``evidence add --window`` on a file that states none).
    if run.get("window_start") is not None:
        same.window_start, same.window_end = run["window_start"], run.get("window_end")
    # A run stored before the fold existed gets it from the same file.
    if same.timing_summary_json is None and run.get("timing_summary_json"):
        same.timing_summary_json = run["timing_summary_json"]


async def save_evidence_run(
    session: AsyncSession,
    repository_id: str,
    run: Mapping[str, Any],
    rows: Iterable[Mapping[str, Any]],
    *,
    history_runs: int,
    max_runs: int,
    inferred_measured_at: datetime | None = None,
) -> EvidenceWrite:
    """Store one run and its rows, then prune the history of its kind.

    *run* holds ``EvidenceRun`` columns (``kind`` and ``run_key`` required);
    *rows* hold the columns of the kind's table, without ``run_id`` and
    ``repository_id``, one row per key: a writer folds repeats (reruns, a
    benchmark reported per count) before calling, and a repeat raises before
    anything is written. A run whose ``run_key`` and commit match a stored
    run is one measurement ingested twice: the stored run is restamped and
    nothing else is written, like ``coverage._record_ingest``, so ``run_key``
    must cover everything the run row records. A run with no commit (a
    production window whose deployed commit is unknown) matches only a stored
    run with no commit, by ``run_key`` alone: the same file added again, by a
    nightly job, is one measurement. *inferred_measured_at* is a measurement
    time no sender said (read from the file): it stands in for ``measured_at``
    when the run has none, and on a restamp fills only a stored run that has
    none, so a time a sender gave is never replaced. Pruning keeps
    *history_runs* per workload and *max_runs* per kind, never dropping a
    workload's newest run (:func:`prune_evidence_runs`).
    """
    kind = run["kind"]
    table = evidence_row_table(kind)
    if table is None:
        raise ValueError(f"unknown evidence kind {kind!r}")
    if history_runs < 1 or max_runs < 1:
        raise ValueError("history_runs and max_runs must keep at least the new run")
    run_id = _new_uuid()
    filled = [
        _full_row(table, {**row, "run_id": run_id, "repository_id": repository_id}) for row in rows
    ]
    _refuse_repeated_keys(table, filled)
    at = run.get("ingested_at") or _now_utc()
    commit = run.get("commit_sha")
    same = (
        await session.execute(
            select(EvidenceRun)
            .where(
                EvidenceRun.repository_id == repository_id,
                EvidenceRun.run_key == run["run_key"],
                EvidenceRun.commit_sha.is_(None)
                if commit is None
                else EvidenceRun.commit_sha == commit,
            )
            .order_by(EvidenceRun.ingested_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if same is not None:
        same.ingested_at = at
        _restamp(same, run, inferred_measured_at)
        await session.flush()
        return EvidenceWrite(same.id, restamped=True, rows_written=0, runs_pruned=0)

    # One savepoint, so a failed row batch leaves no run without its rows.
    async with session.begin_nested():
        await session.execute(
            insert(EvidenceRun.__table__),
            [
                _full_row(
                    EvidenceRun.__table__,
                    {
                        **run,
                        "id": run_id,
                        "ingested_at": at,
                        "repository_id": repository_id,
                        "measured_at": run.get("measured_at") or inferred_measured_at,
                    },
                )
            ],
        )
        # On the table, not the mapper: the ORM bulk path splits a batch
        # wherever a column flips between NULL and a value.
        for i in range(0, len(filled), _BATCH_SIZE):
            await session.execute(insert(table), filled[i : i + _BATCH_SIZE])
    pruned = await prune_evidence_runs(
        session, repository_id, kind, per_workload=history_runs, per_kind=max_runs
    )
    return EvidenceWrite(run_id, restamped=False, rows_written=len(filled), runs_pruned=pruned)


async def list_evidence_runs(session: AsyncSession, repository_id: str) -> list[EvidenceRun]:
    """Every stored run of the repository, newest first (bounded by the prune caps)."""
    result = await session.execute(
        select(EvidenceRun)
        .where(EvidenceRun.repository_id == repository_id)
        .order_by(EvidenceRun.ingested_at.desc(), EvidenceRun.id.desc())
    )
    return list(result.scalars())


async def newest_evidence_run(
    session: AsyncSession, repository_id: str, *, prefer_commit: str | None = None
) -> tuple[int, Any]:
    """How many runs are stored, and the newest one's ``commit_sha`` and
    ``ingested_at`` (``None`` with no run). Two keyed reads, no row bodies.

    With *prefer_commit*, a run at that commit wins over a newer ingest of
    another: re-adding an old profile restamps its ingest time, and must not
    make current evidence read stale.
    """
    count = (
        await session.execute(
            select(func.count(EvidenceRun.id)).where(EvidenceRun.repository_id == repository_id)
        )
    ).scalar_one()
    if not count:
        return 0, None
    preferred = (EvidenceRun.commit_sha == prefer_commit,) if prefer_commit else ()
    newest = (
        await session.execute(
            select(EvidenceRun.commit_sha, EvidenceRun.ingested_at)
            .where(EvidenceRun.repository_id == repository_id)
            .order_by(
                *(c.desc() for c in preferred),
                EvidenceRun.ingested_at.desc(),
                EvidenceRun.id.desc(),
            )
            .limit(1)
        )
    ).one()
    return count, newest


async def stores_lead_run(session: AsyncSession, repository_id: str) -> bool:
    """Whether a run that may lead a speed answer is stored, at any commit: one of
    :data:`~repowise.core.evidence.hotness.LEAD_CLASSES`. One keyed read."""
    from ....evidence.hotness import LEAD_CLASSES

    found = select(EvidenceRun.id).where(
        EvidenceRun.repository_id == repository_id,
        EvidenceRun.workload_class.in_(sorted(LEAD_CLASSES)),
    )
    return (await session.execute(found.limit(1))).first() is not None


async def profile_workloads(session: AsyncSession, repository_id: str) -> dict[str, set[str]]:
    """The commands stored under each workload name of a profile run that may
    rank (not a benchmark), whether it ranks anything or not: what a question
    can name. One read."""
    from ....evidence.hotness import BENCHMARK_CLASS

    rows = select(EvidenceRun.workload_name, EvidenceRun.workload_command).where(
        EvidenceRun.repository_id == repository_id,
        EvidenceRun.kind == "profile",
        EvidenceRun.workload_class != BENCHMARK_CLASS,
    )
    out: dict[str, set[str]] = {}
    for name, command in (await session.execute(rows.distinct())).all():
        if name:
            out.setdefault(name, set()).update([command] if command else [])
    return out


async def prune_evidence_runs(
    session: AsyncSession,
    repository_id: str,
    kind: str,
    *,
    per_workload: int,
    per_kind: int,
) -> int:
    """Drop runs of *kind*, oldest first, past the newest *per_workload* of
    their workload (name and environment), then past *per_kind* overall.

    The newest run of every workload always stays, so one busy workload
    cannot evict another's history. The kind so holds at most
    ``max(per_kind, number of workloads)`` runs: past *per_kind* workloads,
    each keeps only its newest. Returns how many runs were dropped."""
    runs = (
        await session.execute(
            select(EvidenceRun.id, EvidenceRun.workload_name, EvidenceRun.environment)
            .where(EvidenceRun.repository_id == repository_id, EvidenceRun.kind == kind)
            .order_by(EvidenceRun.ingested_at.desc(), EvidenceRun.id.desc())
        )
    ).all()
    seen: dict[tuple[str, str], int] = {}
    newest: list[str] = []
    older: list[str] = []
    stale: list[str] = []
    for run_id, workload, environment in runs:
        series = (workload, environment)
        seen[series] = seen.get(series, 0) + 1
        if seen[series] == 1:
            newest.append(run_id)
        elif seen[series] <= per_workload:
            older.append(run_id)
        else:
            stale.append(run_id)
    # ``older`` is newest first, so the cap keeps the most recent of them.
    stale.extend(older[max(per_kind - len(newest), 0) :])
    await delete_evidence_runs(session, stale)
    return len(stale)


async def delete_evidence_runs(session: AsyncSession, run_ids: list[str]) -> None:
    """Delete *run_ids* and their rows: one statement per table and chunk.

    The rows are deleted explicitly rather than left to ``ON DELETE CASCADE``,
    so a connection opened without SQLite's foreign-key pragma leaves no
    orphans either.
    """
    for i in range(0, len(run_ids), _BATCH_SIZE):
        chunk = run_ids[i : i + _BATCH_SIZE]
        for table in (Base.metadata.tables[name] for name in STORE_TABLES):
            await session.execute(delete(table).where(table.c.run_id.in_(chunk)))
        await session.execute(delete(EvidenceRun).where(EvidenceRun.id.in_(chunk)))


async def benchmark_results(
    session: AsyncSession, run_ids: list[str]
) -> list[EvidenceBenchmarkResult]:
    """The benchmark rows of *run_ids*, one statement per chunk."""
    out: list[EvidenceBenchmarkResult] = []
    for i in range(0, len(run_ids), _BATCH_SIZE):
        result = await session.execute(
            select(EvidenceBenchmarkResult).where(
                EvidenceBenchmarkResult.run_id.in_(run_ids[i : i + _BATCH_SIZE])
            )
        )
        out.extend(result.scalars())
    return out


async def benchmark_runs(session: AsyncSession, repository_id: str) -> list[EvidenceRun]:
    """The repository's ``benchmark`` kind runs (results, not profiles)."""
    result = await session.execute(
        select(EvidenceRun).where(
            EvidenceRun.repository_id == repository_id, EvidenceRun.kind == "benchmark"
        )
    )
    return list(result.scalars())


async def benchmark_callees(
    session: AsyncSession, repository_id: str, benchmarks: Iterable[str | None]
) -> dict[str, list[str]]:
    """The production functions each of *benchmarks* calls directly, by
    benchmark symbol id: graph ``calls`` edges whose target sits in a file
    whose ``code_origin`` is ``production``. One statement per chunk."""
    from ....evidence.ingest import load_origins
    from ....ingestion.symbol_identity import file_of_symbol
    from ...models import GraphEdge

    wanted = sorted({b for b in benchmarks if b})
    out: dict[str, list[str]] = {}
    for i in range(0, len(wanted), _BATCH_SIZE):
        result = await session.execute(
            select(GraphEdge.source_node_id, GraphEdge.target_node_id)
            .where(
                GraphEdge.repository_id == repository_id,
                GraphEdge.source_node_id.in_(wanted[i : i + _BATCH_SIZE]),
                GraphEdge.edge_type == "calls",
            )
            .order_by(GraphEdge.source_node_id, GraphEdge.target_node_id)
        )
        for source, target in result:
            out.setdefault(source, []).append(target)
    origins = await load_origins(
        session, repository_id, {file_of_symbol(t) for found in out.values() for t in found}
    )
    return {
        source: kept
        for source, found in out.items()
        if (kept := [t for t in found if origins.get(file_of_symbol(t)) == "production"])
    }


async def hotness_inputs(
    session: AsyncSession, repository_id: str
) -> tuple[list[RunFacts], dict[str, list[CostFacts]]] | None:
    """The profile runs a hotness rebuild reads, and their cost rows by run id.

    ``None`` when the repository stores no profile run, after one indexed
    lookup: the caller then has nothing to rebuild. Mostly unmapped runs are
    stored but are no basis, so they are left out. A run orders by when it
    was measured, else when it was ingested; only a measured time is stored
    as its ``measured_at``.
    """
    from ....evidence.hotness import CostFacts, RunFacts

    is_profile = (EvidenceRun.repository_id == repository_id, EvidenceRun.kind == "profile")
    if (await session.execute(select(EvidenceRun.id).where(*is_profile).limit(1))).first() is None:
        return None
    runs = [
        RunFacts(
            id=run.id,
            workload_name=run.workload_name,
            workload_class=run.workload_class,
            value_kind=run.value_kind,
            unit=run.unit,
            commit_sha=run.commit_sha,
            measured_at=run.measured_at,
            ingested_at=run.ingested_at,
            total_value=run.total_value,
            explained_value=run.explained_value,
            total_samples=run.total_samples,
            unlisted_symbols=run.unlisted_symbols,
            repo_self_value=run.repo_self_value,
            wait_value=run.wait_value,
            library_value=run.library_value,
            environment=run.environment,
            dirty=run.dirty,
            truncated=run.units_truncated,
            workload_command=run.workload_command,
        )
        for run in (
            await session.execute(
                select(EvidenceRun).where(*is_profile, EvidenceRun.mapping_partial.is_(False))
            )
        ).scalars()
    ]
    costs: dict[str, list[CostFacts]] = {run.id: [] for run in runs}
    cost = EvidenceSymbolCost
    ids = list(costs)
    for i in range(0, len(ids), _BATCH_SIZE):
        result = await session.execute(
            select(
                cost.run_id,
                cost.symbol_id,
                cost.lineage_id,
                cost.body_digest,
                cost.total_value,
                cost.self_value,
                cost.total_samples,
                cost.call_count,
                cost.self_samples,
                cost.inside_json,
                cost.drivers_json,
            ).where(cost.run_id.in_(ids[i : i + _BATCH_SIZE]))
        )
        for row in result:
            costs[row.run_id].append(CostFacts(*row[1:]))
    return runs, costs


async def replace_symbol_hotness(
    session: AsyncSession, repository_id: str, rows: Iterable[Mapping[str, Any]]
) -> int:
    """Replace the repository's ``symbol_hotness`` with *rows*: one delete, bulk inserts.

    *rows* hold the table's columns without ``repository_id`` and
    ``built_at``, one per symbol id. Returns the rows written.
    """
    at = _now_utc()
    return await _replace(
        session, SymbolHotness, repository_id, [{**r, "built_at": at} for r in rows]
    )


async def replace_workload_hotness(
    session: AsyncSession, repository_id: str, rows: Iterable[Mapping[str, Any]]
) -> int:
    """Replace the repository's ``workload_hotness`` with *rows*: one delete, bulk inserts.

    *rows* hold the table's columns without ``repository_id``, one per (run,
    symbol). Returns the rows written.
    """
    return await _replace(session, WorkloadHotness, repository_id, rows)


async def _replace(
    session: AsyncSession, model: Any, repository_id: str, rows: Iterable[Mapping[str, Any]]
) -> int:
    table = cast(Table, model.__table__)
    filled = [_full_row(table, {**row, "repository_id": repository_id}) for row in rows]
    _refuse_repeated_keys(table, filled)
    await session.execute(delete(model).where(model.repository_id == repository_id))
    for i in range(0, len(filled), _BATCH_SIZE):
        await session.execute(insert(table), filled[i : i + _BATCH_SIZE])
    return len(filled)


async def hotness_for_symbols(
    session: AsyncSession,
    repository_id: str,
    symbol_ids: Iterable[str],
    *,
    files: Iterable[str] = (),
) -> dict[str, SymbolHotness]:
    """The row of each of *symbol_ids*, and of every symbol in *files*, that has one.

    A symbol missing from the result has no runtime evidence: unknown, never
    cold. A file is read as its key range. Each statement takes one chunk of
    ids and one chunk of ranges (``key_range_chunks``), under SQLite's bound
    variable limit, so a few symbols and files cost one keyed statement.
    """
    from .function_facts import key_range_chunks

    wanted = sorted(set(symbol_ids))
    sid = SymbolHotness.symbol_id
    id_chunks = [wanted[i : i + _BATCH_SIZE] for i in range(0, len(wanted), _BATCH_SIZE)]
    range_chunks = list(key_range_chunks(sid, files))
    out: dict[str, SymbolHotness] = {}
    for ids, ranges in zip_longest(id_chunks, range_chunks, fillvalue=[]):
        clauses: list[Any] = [sid.in_(ids)] if ids else []
        clauses += ranges
        result = await session.execute(
            select(SymbolHotness)
            .outerjoin(
                WorkloadHotness,
                and_(
                    WorkloadHotness.repository_id == SymbolHotness.repository_id,
                    WorkloadHotness.run_id == SymbolHotness.run_id,
                    WorkloadHotness.symbol_id == sid,
                ),
            )
            .options(with_expression(SymbolHotness.own_wait_share, WorkloadHotness.wait_share))
            # A rebuild can change the rank basis within this session.
            .execution_options(populate_existing=True)
            .where(SymbolHotness.repository_id == repository_id, or_(*clauses))
        )
        out.update({row.symbol_id: row for row in result.scalars()})
    return out


async def production_window_claims(
    session: AsyncSession, repository_id: str, run_ids: Iterable[str]
) -> dict[str, str]:
    """``{run id: claim}`` for each of *run_ids* that is a stored production
    run: what its rows claim in words (``evidence.status.window_claim``).

    One keyed statement per chunk of ids, and none when *run_ids* is empty,
    so a caller that passes only its production rows' runs costs every other
    read nothing.
    """
    from ....evidence.status import production_window

    wanted = sorted(set(run_ids))
    out: dict[str, str] = {}
    for i in range(0, len(wanted), _BATCH_SIZE):
        runs = await session.execute(
            select(EvidenceRun).where(
                EvidenceRun.repository_id == repository_id,
                EvidenceRun.id.in_(wanted[i : i + _BATCH_SIZE]),
            )
        )
        for run in runs.scalars():
            window = production_window(run)
            if window is not None:
                out[run.id] = window["claim"]
    return out


async def measured_callers(
    session: AsyncSession,
    repository_id: str,
    rows: Iterable[SymbolHotness],
    constructs: dict[str, set[str]] | None = None,
) -> dict[str, list[str]]:
    """Each row's production callers that its run measured calling it
    (``drivers``), best first by the call graph: the *callers* that
    :func:`~repowise.core.evidence.action_row.action_row` weighs by share.

    A caller counts when the call graph lists it as a caller and its file is
    production code (``code_origin``), as on the measured rows. The graph read
    is ``_callers_of``'s (every caller edge of each function); only the callers
    a run measured have their files judged. A row with no such caller is left
    out; rows that stored no ``drivers`` cost no read. *constructs*, when
    given, gets the callers that reach a Python ``__init__`` by constructing
    its class (``_callers_of``).
    """
    from ....evidence.ingest import load_origins
    from ....evidence.payloads import json_list
    from ....ingestion.symbol_identity import file_of_symbol
    from .performance import _callers_of

    measured: dict[str, set[str]] = {}
    for row in rows:
        named = {
            d["symbol"]
            for d in json_list(getattr(row, "drivers_json", None)) or ()
            if isinstance(d, dict) and isinstance(d.get("symbol"), str)
        }
        if named:
            measured[row.symbol_id] = named
    if not measured:
        return {}
    sources = await _callers_of(session, repository_id, sorted(measured), constructs)
    graph = {
        sid: [s for s in sources.get(sid, ()) if s in named] for sid, named in measured.items()
    }
    origins = await load_origins(
        session, repository_id, {file_of_symbol(s) for found in graph.values() for s in found}
    )
    out = {
        sid: [s for s in found if origins.get(file_of_symbol(s)) == "production"]
        for sid, found in graph.items()
    }
    return {sid: found for sid, found in out.items() if found}


async def _eager_defaults(
    session: AsyncSession, repository_id: str, symbols: list[str]
) -> list[dict[str, Any]]:
    """The eager default facts of the *symbols* whose walk found one
    (:func:`~repowise.core.evidence.next_step.eager_default_fact`)."""
    from ....evidence.next_step import eager_default_fact
    from ...models import FunctionFact

    out: list[dict[str, Any]] = []
    for i in range(0, len(symbols), _BATCH_SIZE):
        result = await session.execute(
            select(FunctionFact.symbol_id, FunctionFact.eager_defaults_json).where(
                FunctionFact.repository_id == repository_id,
                FunctionFact.symbol_id.in_(symbols[i : i + _BATCH_SIZE]),
                FunctionFact.eager_defaults_json.is_not(None),
            )
        )
        out.extend(filter(None, (eager_default_fact(sid, raw) for sid, raw in result.all())))
    return sorted(out, key=lambda f: f["symbol"])


def _loop_owner(finding: dict[str, Any]) -> str | None:
    """The function an ``io_in_loop`` finding's loop sits in (its call path's head)."""
    path = finding.get("path") or []
    return str(path[0]) if path else finding.get("owner")


async def _loops_that_ran(
    session: AsyncSession,
    repository_id: str,
    rows: list[SymbolHotness],
    findings: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """*findings* without the ``io_in_loop`` ones whose loop owner has no profile
    row in every run the *rows* come from: a loop that never ran in the window
    repeats nothing there, so an N+1 step must not name it (F-L29-3), and one
    run never vouches for another. A finding with no owner is kept."""
    loops = {o for f in findings if f.get("kind") == "io_in_loop" and (o := _loop_owner(f))}
    runs = {r.run_id for r in rows if getattr(r, "run_id", None)}
    if not loops or not runs:
        return findings
    ran_in = await _runs_of(session, repository_id, sorted(loops), sorted(runs))
    ran = {symbol for symbol, seen in ran_in.items() if runs <= seen}
    return [
        f
        for f in findings
        if f.get("kind") != "io_in_loop" or _loop_owner(f) is None or _loop_owner(f) in ran
    ]


async def _runs_of(
    session: AsyncSession, repository_id: str, symbols: list[str], runs: list[str]
) -> dict[str, set[str]]:
    """``{symbol id: the runs of *runs* that hold a profile row of it}``, one
    statement per chunk of *symbols*."""
    from ...models import EvidenceSymbolCost

    out: dict[str, set[str]] = {}
    step = _BATCH_SIZE // 2
    for i in range(0, len(symbols), step):
        result = await session.execute(
            select(EvidenceSymbolCost.symbol_id, EvidenceSymbolCost.run_id).where(
                EvidenceSymbolCost.repository_id == repository_id,
                EvidenceSymbolCost.run_id.in_(runs),
                EvidenceSymbolCost.symbol_id.in_(symbols[i : i + step]),
            )
        )
        for symbol_id, run_id in result.all():
            out.setdefault(symbol_id, set()).add(run_id)
    return out


async def step_findings(
    session: AsyncSession, repository_id: str, rows: Iterable[SymbolHotness]
) -> list[dict[str, Any]]:
    """The open performance findings a next step reads for *rows*
    (``evidence.next_step``): those in the rows' files and their drivers' files,
    and those whose call path names a row or a driver, as
    :func:`~repowise.core.evidence.next_step.static_finding` dicts, then the
    eager ``setdefault`` defaults the rows and drivers build
    (:func:`~repowise.core.evidence.next_step.eager_default_fact`). Facts in
    files that are not production code (``code_origin``) are left out, so a loop
    in a test never reads as an N+1. An import row that loaded a library the
    run never ran adds that package's production call sites
    (:func:`_package_calls`); a Go row whose source builds a grouped read adds
    that fact (:func:`_grouped_reads`); a template line that counts a query's
    rows per item of its loop adds that one (:func:`_template_counts`). A row
    whose callers are driven, past them, mostly by one function adds that
    fact (:func:`_driven_above`) and the loop findings whose call path names
    that function."""
    import json

    from ....evidence.ingest import load_origins
    from ....evidence.next_step import static_finding
    from ....ingestion.symbol_identity import file_of_symbol
    from ...models import HealthFinding

    rows = list(rows)
    targets: set[str] = set()
    for row in rows:
        targets.add(row.symbol_id)
        try:
            drivers = json.loads(getattr(row, "drivers_json", None) or "[]")
        except ValueError:
            drivers = []
        for driver in drivers if isinstance(drivers, list) else ():
            if isinstance(driver, dict) and isinstance(driver.get("symbol"), str):
                targets.add(driver["symbol"])
    if not targets:
        return []
    files = sorted({file_of_symbol(t) for t in targets})
    named = sorted(targets)
    # Half a batch of each per statement keeps the bound variables under the limit.
    step = _BATCH_SIZE // 2
    found: dict[str, HealthFinding] = {}
    for i in range(0, max(len(files), len(named)), step):
        clauses: list[Any] = []
        if files[i : i + step]:
            clauses.append(HealthFinding.file_path.in_(files[i : i + step]))
        clauses += [
            HealthFinding.details_json.contains(json.dumps(t), autoescape=True)
            for t in named[i : i + step]
        ]
        result = await session.execute(
            select(HealthFinding).where(
                HealthFinding.repository_id == repository_id,
                HealthFinding.dimension == "performance",
                HealthFinding.status == "open",
                or_(*clauses),
            )
        )
        found.update({f.id: f for f in result.scalars()})
    above = await _driven_above(session, repository_id, rows)
    past = sorted({s for fact in above for s in fact["drivers"]} - targets)
    for i in range(0, len(past), _BATCH_SIZE):
        result = await session.execute(
            select(HealthFinding).where(
                HealthFinding.repository_id == repository_id,
                HealthFinding.dimension == "performance",
                HealthFinding.status == "open",
                HealthFinding.biomarker_type == "io_in_loop",
                or_(
                    *(
                        HealthFinding.details_json.contains(json.dumps(t), autoescape=True)
                        for t in past[i : i + _BATCH_SIZE]
                    )
                ),
            )
        )
        found.update({f.id: f for f in result.scalars()})
    eager = await _eager_defaults(session, repository_id, named)
    paths = {f.file_path for f in found.values()} | {f["file_path"] for f in eager}
    origins = await load_origins(session, repository_id, paths)
    out = [
        static_finding(
            f.file_path,
            f.function_name,
            f.biomarker_type,
            f.reason,
            json.loads(f.details_json or "{}"),
        )
        for f in sorted(found.values(), key=lambda f: (f.file_path, f.line_start or 0, f.id))
        if origins.get(f.file_path) == "production"
    ]
    out = await _loops_that_ran(session, repository_id, rows, out)
    return (
        out
        + above
        + [f for f in eager if origins.get(f["file_path"]) == "production"]
        + await _package_calls(session, repository_id, rows)
        + await _grouped_reads(session, repository_id, rows)
        + await _template_counts(session, repository_id, rows)
    )


async def _driven_above(
    session: AsyncSession, repository_id: str, rows: list[SymbolHotness]
) -> list[dict[str, Any]]:
    """A :data:`~repowise.core.evidence.next_step.DRIVEN_ABOVE` fact per row of
    *rows* whose measured callers are driven, in the row's own run, by a
    function past them holding ``DOMINANT`` of the row's time
    (:func:`~repowise.core.evidence.covering.driven_from_above`). One read of
    the rows' and their callers' stored costs; a row with no run or no
    stored callers costs nothing."""
    from ....evidence.covering import driven_from_above, drivers_through
    from ....evidence.next_step import DOMINANT, DRIVEN_ABOVE
    from .performance import _read_cost_rows

    pairs = {pair for row in rows for pair in _row_and_driver_pairs(row)}
    if not pairs:
        return []
    known: dict[tuple[str, str], Any] = {}
    await _read_cost_rows(session, repository_id, pairs, known)
    by_run: dict[str, dict[str, Any]] = {}
    for (run, sid), cost in known.items():
        by_run.setdefault(run, {})[sid] = cost
    found = {}
    for run, sid in sorted(
        {(r.run_id, r.symbol_id) for r in rows if (r.run_id, r.symbol_id) in known}
    ):
        held = driven_from_above(sid, by_run[run], DOMINANT)
        if held:
            found[(run, sid)] = held
    # Who drove each caller above: a loop must own most of the row's time through it.
    await _read_cost_rows(
        session, repository_id, {(run, s) for (run, _), held in found.items() for s in held}, known
    )
    for (run, s), cost in known.items():
        by_run.setdefault(run, {})[s] = cost
    out = []
    for (run, sid), held in found.items():
        by = {s: drivers_through(sid, s, share, by_run[run], DOMINANT) for s, share in held.items()}
        by = {s: owners for s, owners in by.items() if owners}
        if by:
            drivers = {s: held[s] for s in by}
            out.append(
                {
                    "kind": DRIVEN_ABOVE,
                    "symbol": sid,
                    "run_id": run,
                    "drivers": drivers,
                    "driven_by": by,
                }
            )
    return out


def _row_and_driver_pairs(row: SymbolHotness) -> set[tuple[str, str]]:
    """``(run id, symbol id)`` of *row* and each caller its run measured; none
    for a row with no run or no measured caller."""
    from ....evidence.payloads import json_list

    run = getattr(row, "run_id", None)
    drivers = json_list(getattr(row, "drivers_json", None)) or ()
    named = [
        d["symbol"] for d in drivers if isinstance(d, dict) and isinstance(d.get("symbol"), str)
    ]
    if not run or not named:
        return set()
    return {(run, row.symbol_id), *((run, sid) for sid in named)}


#: A Go file larger than this (generated code) is not read for grouped reads.
_GROUPED_READ_MAX_BYTES = 1_000_000


async def _grouped_reads(
    session: AsyncSession, repository_id: str, rows: Iterable[SymbolHotness]
) -> list[dict[str, Any]]:
    """The Go rows among *rows* whose body at the indexed commit builds a grouped
    or ``IN`` read (:func:`~repowise.core.evidence.next_step.grouped_read_fact`).

    The indexed spans are read from the checkout's git at the indexed commit,
    the code every row joined (a row from another commit joined only a body
    that reads the same there), so an edit or a checkout moved since never
    shifts them. With no indexed commit recorded the files on disk are read.
    An index built from uncommitted edits has spans of the disk text; one that
    no longer starts at ``func <name>`` at the commit reads nothing (the guard
    below). None without a checkout (hosted) or for a file
    git cannot read: the row then reads only what its run sampled."""
    import asyncio
    import subprocess
    from pathlib import Path

    from ....evidence.next_step import grouped_read_fact
    from ....ingestion.symbol_identity import file_of_symbol
    from ...models import Repository, WikiSymbol
    from .refactoring_recommendations import repository_checkout

    symbols = sorted({r.symbol_id for r in rows if file_of_symbol(r.symbol_id).endswith(".go")})
    if not symbols:
        return []
    checkout = await repository_checkout(session, repository_id)
    if not checkout:
        return []
    indexed_commit = await session.scalar(
        select(Repository.head_commit).where(Repository.id == repository_id)
    )
    spans: dict[str, tuple[int, int]] = {}
    for i in range(0, len(symbols), _BATCH_SIZE):
        result = await session.execute(
            select(WikiSymbol.symbol_id, WikiSymbol.start_line, WikiSymbol.end_line).where(
                WikiSymbol.repository_id == repository_id,
                WikiSymbol.symbol_id.in_(symbols[i : i + _BATCH_SIZE]),
            )
        )
        spans.update({sid: (start, end) for sid, start, end in result if start and end})

    root = Path(checkout).resolve()

    def lines_of(path: str) -> list[str] | None:
        try:
            file = (root / path).resolve()
            if not file.is_relative_to(root):
                return None
            raw = _indexed_bytes(root, path, indexed_commit)
            if raw is None or len(raw) > _GROUPED_READ_MAX_BYTES:
                return None
            # Go breaks lines only at \n (str.splitlines also splits at \f, \x85 ...).
            return raw.decode("utf-8").split("\n")
        except (OSError, UnicodeDecodeError, ValueError, subprocess.SubprocessError):
            return None

    def read() -> list[dict[str, Any]]:
        files: dict[str, list[str] | None] = {}
        out = []
        for sid, (start, end) in sorted(spans.items()):
            path = file_of_symbol(sid)
            if path not in files:
                files[path] = lines_of(path)
            body = (files[path] or [])[start - 1 : end]
            # A checkout edited since the index moves spans: read only the function's own.
            name = sid.rsplit("::", 1)[-1]
            if not body or not body[0].lstrip().startswith("func") or name not in body[0]:
                continue
            if any(line.startswith("func ") for line in body[1:]):
                continue  # a shortened function: the old span reaches the next one
            fact = grouped_read_fact(sid, "\n".join(body))
            if fact:
                out.append(fact)
        return out

    return await asyncio.to_thread(read)


async def _template_counts(
    session: AsyncSession,
    repository_id: str,
    rows: Iterable[SymbolHotness],
) -> list[dict[str, Any]]:
    """The template rows among *rows* whose line counts a query's rows per item
    of its loop (:func:`~repowise.core.evidence.template_loads.template_count_fact`),
    each line read from the checkout's git at its run's commit, the template
    the run measured. Only a row whose run measured a database read under
    Jinja's call frame is read (``next_step.template_query_line``), and each
    template once per commit. A row whose run names no commit, a template that
    is not production code or that git cannot read there, and a line two runs
    read differently add nothing; so does a repository without a checkout
    (hosted)."""
    import asyncio
    import subprocess
    from pathlib import Path

    from ....evidence.format_v1 import template_row_line
    from ....evidence.ingest import load_origins
    from ....evidence.next_step import template_query_line
    from ....evidence.payloads import json_list
    from ....evidence.template_loads import template_count_fact
    from ....ingestion.symbol_identity import file_of_symbol
    from .refactoring_recommendations import repository_checkout

    pairs = sorted(
        {
            (r.symbol_id, run)
            for r in rows
            if template_row_line(r.symbol_id) is not None
            and (run := getattr(r, "run_id", None))
            and template_query_line(json_list(getattr(r, "inside_json", None)))
        }
    )
    checkout = await repository_checkout(session, repository_id) if pairs else None
    if not checkout:
        return []
    origins = await load_origins(session, repository_id, {file_of_symbol(s) for s, _ in pairs})
    pairs = [(s, run) for s, run in pairs if origins.get(file_of_symbol(s)) == "production"]
    result = await session.execute(
        select(EvidenceRun.id, EvidenceRun.commit_sha).where(
            EvidenceRun.id.in_(sorted({run for _, run in pairs}))
        )
    )
    commits = {run: sha for run, sha in result.all()}
    root = Path(checkout).resolve()
    files: dict[tuple[str, str], list[str] | None] = {}

    def lines_of(path: str, commit: str) -> list[str] | None:
        if (path, commit) in files:
            return files[(path, commit)]
        lines = None
        try:
            if (root / path).resolve().is_relative_to(root):
                raw = _indexed_bytes(root, path, commit)
                if raw is not None and len(raw) <= _GROUPED_READ_MAX_BYTES:
                    lines = raw.decode("utf-8").split("\n")
        except (OSError, UnicodeDecodeError, ValueError, subprocess.SubprocessError):
            lines = None
        files[(path, commit)] = lines
        return lines

    def read() -> list[dict[str, Any]]:
        facts: dict[str, dict[str, Any] | None] = {}
        for symbol_id, run in pairs:
            commit = commits.get(run)
            lines = lines_of(file_of_symbol(symbol_id), commit) if commit else None
            fact = template_count_fact(symbol_id, lines) if lines else None
            # Every run of the line must read it the same.
            facts[symbol_id] = fact if facts.get(symbol_id, fact) == fact else None
        return [f for f in facts.values() if f]

    return await asyncio.to_thread(read)


def _indexed_bytes(root: Any, path: str, commit: str | None) -> bytes | None:
    """*path* under *root* as the index read it: at *commit* from the checkout's
    git, or the file on disk when no commit is recorded; None when git cannot
    read it there."""
    from ....analysis.git_cli import run_git

    if commit is None:
        return (root / path).read_bytes()
    proc = run_git(["show", f"{commit}:./{path}"], root, text=False)
    return proc.stdout if proc.returncode == 0 else None


async def _package_calls(
    session: AsyncSession, repository_id: str, rows: Iterable[SymbolHotness]
) -> list[dict[str, Any]]:
    """Per library an import row among *rows* loaded and its run never ran, the
    package's production call sites with each caller's symbol kind and the
    production files importing it at their top level
    (:func:`~repowise.core.evidence.next_step.package_calls`). None until the
    stored call sites are complete, and none for a package nothing calls.

    A call on a function's signature lines (a default value) runs when the
    module defines the function, so it reads as import time. So does a package
    an importer reads outside its functions (its checkout file, unreadable
    reads as yes) and one whose calling function import-time code reaches
    (:func:`_called_at_import`). No fact for a package when a calling function
    ran in the row's run, or the run is unknown or cut: a C extension's
    function runs without a frame of its own, so the run may have used it.
    """
    from ....evidence.format_v1 import is_import_row
    from ....evidence.ingest import load_origins
    from ....evidence.next_step import CALLED_KINDS, never_called, package_calls
    from ....evidence.payloads import json_list
    from ..external_call_sites import external_call_sites_complete
    from .refactoring_recommendations import repository_checkout

    runs_of: dict[str, set[str | None]] = {}
    for row in rows:
        if is_import_row(row.symbol_id):
            for package in never_called(json_list(getattr(row, "inside_json", None))):
                runs_of.setdefault(package, set()).add(getattr(row, "run_id", None))
    if not runs_of or not await external_call_sites_complete(session, repository_id):
        return []
    by_package = await _package_callers(session, repository_id, sorted(runs_of))
    importers = await _top_level_importers(session, repository_id, sorted(by_package))
    origins = await load_origins(
        session, repository_id, {p for found in importers.values() for p in found}
    )
    functions = {
        p: {sid for sid, kind in found if kind in CALLED_KINDS} for p, found in by_package.items()
    }
    ran = await _ran_in_runs(
        session,
        {run for p in by_package for run in runs_of[p] if run is not None},
        {sid for found in functions.values() for sid in found},
    )
    checkout = await repository_checkout(session, repository_id)
    out = []
    for p, found in sorted(by_package.items()):
        runs = runs_of[p]
        if any(run is None or run not in ran or ran[run] & functions[p] for run in runs):
            continue
        files = sorted(f for f in importers[p] if origins.get(f) == "production")
        read = await _read_at_import(checkout, files, p) or await _called_at_import(
            session, repository_id, functions[p]
        )
        out.append(package_calls(p, found, files, read_at_import=read))
    return out


async def _package_callers(
    session: AsyncSession, repository_id: str, packages: list[str]
) -> dict[str, list[tuple[str, str | None]]]:
    """Per package, its production call sites as ``(caller symbol, kind)``; a
    call on a function's signature lines reads as kind None (import time)."""
    from ....evidence.ingest import load_origins
    from ..external_call_sites import list_external_call_sites

    sites = []
    for i in range(0, len(packages), _BATCH_SIZE // 2):  # two bound values per package
        sites += await list_external_call_sites(
            session,
            repository_id,
            packages=[("pypi", p) for p in packages[i : i + _BATCH_SIZE // 2]],
        )
    origins = await load_origins(session, repository_id, {s.file_path for s in sites})
    sites = [s for s in sites if origins.get(s.file_path) == "production"]
    spans = await _caller_spans(session, repository_id, {s.caller_symbol_id for s in sites})
    by_package: dict[str, list[tuple[str, str | None]]] = {}
    for site in sites:
        kind, start, head_end = spans.get(site.caller_symbol_id, (None, 0, 0))
        if start <= site.line <= head_end:
            kind = None  # in the signature: runs when the function is defined
        by_package.setdefault(site.package, []).append((site.caller_symbol_id, kind))
    return by_package


async def _ran_in_runs(
    session: AsyncSession, runs: set[str], symbols: set[str]
) -> dict[str, set[str]]:
    """Per stored run among *runs* that kept every symbol it sampled, the
    *symbols* on its stacks. A run that is missing or was cut (``units_truncated``)
    is left out: what it did not keep is unknown."""
    if not runs:
        return {}
    result = await session.execute(
        select(EvidenceRun.id).where(
            EvidenceRun.id.in_(sorted(runs)),
            func.coalesce(EvidenceRun.units_truncated, 0) == 0,
        )
    )
    out: dict[str, set[str]] = {run: set() for run in result.scalars()}
    ordered = sorted(symbols)
    for i in range(0, len(ordered), _BATCH_SIZE):
        result = await session.execute(
            select(EvidenceSymbolCost.run_id, EvidenceSymbolCost.symbol_id).where(
                EvidenceSymbolCost.run_id.in_(sorted(out)),
                EvidenceSymbolCost.symbol_id.in_(ordered[i : i + _BATCH_SIZE]),
            )
        )
        for run, sid in result:
            out[run].add(sid)
    return out


async def _read_at_import(checkout: str | None, files: list[str], package: str) -> bool:
    """Whether any of *files* reads *package* outside its functions
    (:func:`~repowise.core.evidence.next_step.reads_at_import`); a file the
    checkout does not hold reads as yes."""
    import asyncio
    from pathlib import Path

    from ....evidence.next_step import reads_at_import

    if not files:
        return False
    if not checkout:
        return True

    def read() -> bool:
        for path in files:
            try:
                source = (Path(checkout) / path).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                return True
            if reads_at_import(source, package):
                return True
        return False

    return await asyncio.to_thread(read)


#: Symbols a walk up the call graph visits before it reads as reached.
_REACH_CAP = 500


async def _called_at_import(session: AsyncSession, repository_id: str, functions: set[str]) -> bool:
    """Whether production import-time code reaches any of *functions* through
    the repo's calls: a module's top level, a class body or an assignment calls
    it, or calls a function that does (``def setup(): dep.register()`` then
    ``setup()``). A method or nested function runs when its class or parent is
    called, so callers of those count too. A walk past :data:`_REACH_CAP`
    symbols reads as reached."""
    from ....evidence.ingest import load_origins
    from ....evidence.next_step import CALLED_KINDS
    from ....ingestion.symbol_identity import file_of_symbol
    from ...models import GraphEdge

    seen = set(functions)
    frontier = set(functions)
    while frontier:
        # ``a.py::App::run`` also runs when ``a.py::App`` is called.
        targets = sorted(frontier | {s.rsplit("::", 1)[0] for s in frontier if s.count("::") > 1})
        sources: set[str] = set()
        for i in range(0, len(targets), _BATCH_SIZE):
            result = await session.execute(
                select(GraphEdge.source_node_id).where(
                    GraphEdge.repository_id == repository_id,
                    GraphEdge.edge_type == "calls",
                    GraphEdge.target_node_id.in_(targets[i : i + _BATCH_SIZE]),
                )
            )
            sources.update(result.scalars())
        sources -= seen
        origins = await load_origins(session, repository_id, {file_of_symbol(s) for s in sources})
        sources = {s for s in sources if origins.get(file_of_symbol(s)) == "production"}
        if not sources:
            return False
        spans = await _caller_spans(session, repository_id, sources)
        if any(spans.get(s, (None,))[0] not in CALLED_KINDS for s in sources):
            return True
        seen |= sources
        if len(seen) > _REACH_CAP:
            return True
        frontier = sources
    return False


async def _caller_spans(
    session: AsyncSession, repository_id: str, callers: set[str]
) -> dict[str, tuple[str, int, int]]:
    """Per caller symbol: its kind, its first line and its signature's last line."""
    from ...models import WikiSymbol

    ordered = sorted(callers)
    spans: dict[str, tuple[str, int, int]] = {}
    for i in range(0, len(ordered), _BATCH_SIZE):
        result = await session.execute(
            select(
                WikiSymbol.symbol_id, WikiSymbol.kind, WikiSymbol.start_line, WikiSymbol.signature
            ).where(
                WikiSymbol.repository_id == repository_id,
                WikiSymbol.symbol_id.in_(ordered[i : i + _BATCH_SIZE]),
            )
        )
        for sid, kind, start, signature in result:
            head = (signature or "").count("\n") + 1
            spans[sid] = (kind, start or 0, (start or 0) + head - 1)
    return spans


async def _top_level_importers(
    session: AsyncSession, repository_id: str, packages: list[str]
) -> dict[str, set[str]]:
    """Per package, the files importing it (or a submodule) when they load,
    not inside a function and not for type checking only."""
    from ...models import GraphEdge

    if not packages:
        return {}
    # One statement: the few packages an import row names, each as its node or a submodule's.
    result = await session.execute(
        select(GraphEdge.source_node_id, GraphEdge.target_node_id).where(
            GraphEdge.repository_id == repository_id,
            GraphEdge.edge_type == "imports",
            or_(
                *(
                    clause
                    for package in packages
                    for clause in (
                        GraphEdge.target_node_id == f"external:{package}",
                        GraphEdge.target_node_id.startswith(
                            f"external:{package}.", autoescape=True
                        ),
                    )
                )
            ),
            GraphEdge.type_only.is_(False),
            GraphEdge.deferred.is_(False),
        )
    )
    out: dict[str, set[str]] = {package: set() for package in packages}
    for source, target in result:
        package = target.removeprefix("external:").split(".", 1)[0]
        if package in out:
            out[package].add(source)
    return out


async def ranked_by_workload(
    session: AsyncSession, repository_id: str
) -> list[tuple[EvidenceRun, list[WorkloadHotness]]]:
    """Each workload's newest run that ranks any function, with its ranked
    functions, best rank first (:func:`newer_unranked` names a newer run
    that ranks nothing).

    Runs come newest first. Two statements: the ranked rows, then their runs.
    Empty when nothing is ranked.
    """
    rows = list(
        (
            await session.execute(
                select(WorkloadHotness)
                .where(WorkloadHotness.repository_id == repository_id)
                .order_by(WorkloadHotness.run_id, WorkloadHotness.rank, WorkloadHotness.symbol_id)
            )
        ).scalars()
    )
    if not rows:
        return []
    by_run: dict[str, list[WorkloadHotness]] = {}
    for row in rows:
        by_run.setdefault(row.run_id, []).append(row)
    runs = (
        await session.execute(select(EvidenceRun).where(EvidenceRun.id.in_(sorted(by_run))))
    ).scalars()
    from ....evidence.hotness import run_age_key

    found = sorted(runs, key=run_age_key, reverse=True)
    return [(run, by_run[run.id]) for run in found]


async def statement_costs(session: AsyncSession, repository_id: str) -> list[StatementRun]:
    """Each production statement workload's newest run, newest first, with
    what each function that issues its statements cost in the window
    (``evidence.measured_fold.fold_statements``: only statements the join put
    on exactly one function count toward it; the rest are counted by label).

    Two statements: the ``statement_stats`` runs, then the rows of the ones
    that speak. Empty when no statement run is stored.
    """
    from ....evidence.measured_fold import fold_statements, query_runs_to_read

    runs = await _production_runs(session, repository_id, "statement_stats")
    keep = query_runs_to_read(runs)
    if not keep:
        return []
    points = await session.execute(
        select(
            EvidenceStatementStats.run_id,
            EvidenceStatementStats.symbol_id,
            EvidenceStatementStats.issuer,
            EvidenceStatementStats.calls,
            EvidenceStatementStats.total_ms,
        ).where(EvidenceStatementStats.run_id.in_(keep))
    )
    return fold_statements(runs, [tuple(p) for p in points])


async def statement_steps(
    session: AsyncSession,
    repository_id: str,
    rows: Iterable[Any],
    workloads: Mapping[str, tuple[str | None, str | None]],
) -> dict[tuple[str, str], Any]:
    """The next step (``evidence.statement_step``) of each statement row in
    *rows* (``StatementCost``: ``run_id``, ``symbol_id``) that has one, keyed by
    ``(run_id, symbol_id)``. *workloads* maps a run id to its workload name
    and class. Two reads: the rows' statements, then the open database loop
    findings in their files."""
    from ....evidence.statement_step import statement_step
    from ....ingestion.symbol_identity import file_of_symbol

    held = await _statement_facts(session, {(r.run_id, r.symbol_id) for r in rows})
    # A stored line speaks only while the current index still has a site of the
    # function on it: code edited since the window moves it, and a moved line
    # must never land in an unrelated loop.
    current = await _current_sites(session, repository_id, {s for _, s in held})
    held = {
        key: [f if _still_sent(key[1], f, current) else f._replace(site_line=None) for f in facts]
        for key, facts in held.items()
    }
    loops = await _database_loops(session, repository_id, {file_of_symbol(s) for _, s in held})
    out = {}
    for (run_id, symbol_id), statements in held.items():
        name, klass = workloads.get(run_id, (None, None))
        step = statement_step(statements, loops.get(file_of_symbol(symbol_id), ()), name, klass)
        if step is not None:
            out[(run_id, symbol_id)] = step
    return out


async def _statement_facts(
    session: AsyncSession, pairs: set[tuple[str, str]]
) -> dict[tuple[str, str], list[Any]]:
    """Each ``(run_id, symbol_id)`` pair's statements as ``StatementFacts``."""
    from ....evidence.statement_step import StatementFacts

    if not pairs:
        return {}
    stats = EvidenceStatementStats
    result = await session.execute(
        select(
            stats.run_id,
            stats.symbol_id,
            stats.calls,
            stats.total_ms,
            stats.query_text,
            stats.site_line,
            stats.batched,
        ).where(
            stats.run_id.in_(sorted({run for run, _ in pairs})),
            stats.issuer == "function",
            stats.symbol_id.in_(sorted({sid for _, sid in pairs})),
        )
    )
    held: dict[tuple[str, str], list[Any]] = {}
    for run_id, symbol_id, *facts in result:
        if (run_id, symbol_id) in pairs:
            held.setdefault((run_id, symbol_id), []).append(StatementFacts(*facts))
    return held


def _still_sent(symbol_id: str, facts: Any, current: Mapping[tuple[str, int], set]) -> bool:
    """Whether the index still holds, on the stored line, a site of the
    function with the statement's verb and table or function."""
    from ....evidence.statement_join import statement_shape

    shape = statement_shape(facts.query_text)
    sites = current.get((symbol_id, facts.site_line)) or set()
    return shape is not None and (shape.verb, shape.name) in sites


async def _current_sites(
    session: AsyncSession, repository_id: str, symbol_ids: set[str]
) -> dict[tuple[str, int], set[tuple[str | None, str | None]]]:
    """``(verb, name)`` of each statement site the index holds now, by
    ``(symbol_id, line)``, for *symbol_ids*."""
    from ...models import StatementSiteRow

    ordered = sorted(symbol_ids)
    out: dict[tuple[str, int], set[tuple[str | None, str | None]]] = {}
    for i in range(0, len(ordered), _BATCH_SIZE):
        result = await session.execute(
            select(
                StatementSiteRow.symbol_id,
                StatementSiteRow.line,
                StatementSiteRow.verb,
                StatementSiteRow.name,
            ).where(
                StatementSiteRow.repository_id == repository_id,
                StatementSiteRow.symbol_id.in_(ordered[i : i + _BATCH_SIZE]),
            )
        )
        for sid, line, verb, name in result:
            out.setdefault((sid, line), set()).add((verb, name))
    return out


#: Loop finding details that say the loop is no per-item one.
_NOT_PER_ITEM = ("chunked_iteration", "loop_not_batchable")


async def _database_loops(
    session: AsyncSession, repository_id: str, files: set[str]
) -> dict[str, list[dict[str, Any]]]:
    """The open loop findings with a database boundary in *files*, per file."""
    import json

    from ....evidence.statement_step import LOOP_KINDS
    from ...models import HealthFinding

    ordered = sorted(files)
    loops: dict[str, list[dict[str, Any]]] = {}
    for i in range(0, len(ordered), _BATCH_SIZE):
        found = await session.execute(
            select(
                HealthFinding.file_path,
                HealthFinding.biomarker_type,
                HealthFinding.line_start,
                HealthFinding.line_end,
                HealthFinding.details_json,
            ).where(
                HealthFinding.repository_id == repository_id,
                HealthFinding.dimension == "performance",
                HealthFinding.status == "open",
                HealthFinding.biomarker_type.in_(sorted(LOOP_KINDS)),
                HealthFinding.file_path.in_(ordered[i : i + _BATCH_SIZE]),
            )
        )
        for path, kind, start, end, details in found:
            facts = json.loads(details or "{}")
            # A loop the finding itself calls already chunked, or one with no
            # set of keys to send at once, is no N+1 (as its fix refuses).
            if facts.get("boundary_kind") != "db" or any(facts.get(k) for k in _NOT_PER_ITEM):
                continue
            loops.setdefault(path, []).append(
                {"kind": kind, "line_start": start, "line_end": end or start}
            )
    return loops


async def route_costs(session: AsyncSession, repository_id: str) -> list[RouteRun]:
    """Each production route workload's newest run, newest first, with what
    each handler's requests cost in the window
    (``evidence.measured_fold.fold_routes``: only routes the route join put on
    a handler when the run was stored count toward it; the rest are counted
    as unjoined).

    Two statements: the ``route_latency`` runs, then the rows of the ones
    that speak. Empty when no route run is stored.
    """
    from ....evidence.measured_fold import fold_routes, query_runs_to_read

    runs = await _production_runs(session, repository_id, "route_latency")
    keep = query_runs_to_read(runs)
    if not keep:
        return []
    points = await session.execute(
        select(
            EvidenceRouteLatency.run_id,
            EvidenceRouteLatency.handler_symbol_id,
            EvidenceRouteLatency.method,
            EvidenceRouteLatency.route,
            EvidenceRouteLatency.request_count,
            EvidenceRouteLatency.total_ms,
            EvidenceRouteLatency.p95_ms,
            EvidenceRouteLatency.error_count,
        ).where(EvidenceRouteLatency.run_id.in_(keep))
    )
    return fold_routes(runs, [tuple(p) for p in points])


async def route_join_status(
    session: AsyncSession, repository_id: str, keys: Collection[str]
) -> dict[str, str]:
    """Why each route of *keys* (``METHOD template``, ``route_join.route_template``
    form) is on no handler's row in the newest production route windows: the
    route join's reason against the routes the index holds now
    (``unknown_route``, ``ambiguous_route``, ``no_handler``), ``not_stored``
    when no window holds the route, ``not_joined`` when the index now joins
    it but its window was stored before. A route a window put on a handler is
    left out. Two reads, a third for the stored routes when one did not join."""
    from ....evidence.measured_fold import query_runs_to_read
    from ....evidence.route_join import match_route, route_index, route_template
    from ..http_routes import list_http_routes

    def key(method: str, route: str) -> str:
        return f"{method.upper()} {route_template(route)}"

    wanted = set(keys)
    keep = query_runs_to_read(await _production_runs(session, repository_id, "route_latency"))
    stored: dict[str, list[tuple[str, str, str | None]]] = {}
    if keep:
        rows = await session.execute(
            select(
                EvidenceRouteLatency.method,
                EvidenceRouteLatency.route,
                EvidenceRouteLatency.handler_symbol_id,
            ).where(EvidenceRouteLatency.run_id.in_(keep))
        )
        for method, route, handler in rows:
            if key(method, route) in wanted:
                stored.setdefault(key(method, route), []).append((method, route, handler))
    out = {k: "not_stored" for k in wanted if k not in stored}
    unjoined = {k: v for k, v in stored.items() if not any(h for _, _, h in v)}
    if unjoined:
        index = route_index(await list_http_routes(session, repository_id))
        for k, found in unjoined.items():
            method, route, _ = found[0]
            out[k] = match_route(method, route, index).reason or "not_joined"
    return out


async def _production_runs(
    session: AsyncSession, repository_id: str, kind: str
) -> list[EvidenceRun]:
    """Every stored run of production-only *kind* (none of its rows)."""
    result = await session.execute(
        select(EvidenceRun).where(
            EvidenceRun.repository_id == repository_id,
            EvidenceRun.kind == kind,
        )
    )
    return list(result.scalars())


async def _statement_names_a_function(session: AsyncSession, repository_id: str) -> bool:
    """A production statement workload's newest run puts a statement on a
    function or a relationship: what :func:`statement_costs` would list,
    without folding it."""
    from ....evidence.measured_fold import NAMED_ISSUERS, query_runs_to_read

    keep = query_runs_to_read(await _production_runs(session, repository_id, "statement_stats"))
    if not keep:
        return False
    named = select(EvidenceStatementStats.run_id).where(
        EvidenceStatementStats.run_id.in_(keep),
        EvidenceStatementStats.issuer.in_(NAMED_ISSUERS),
        EvidenceStatementStats.symbol_id.is_not(None),
    )
    return (await session.execute(named.limit(1))).first() is not None


async def _route_names_a_function(session: AsyncSession, repository_id: str) -> bool:
    """A production route workload's newest run puts a route on a handler:
    what :func:`route_costs` would list, without folding it."""
    from ....evidence.measured_fold import query_runs_to_read

    keep = query_runs_to_read(await _production_runs(session, repository_id, "route_latency"))
    if not keep:
        return False
    named = select(EvidenceRouteLatency.run_id).where(
        EvidenceRouteLatency.run_id.in_(keep),
        EvidenceRouteLatency.handler_symbol_id.is_not(None),
    )
    return (await session.execute(named.limit(1))).first() is not None


async def unranked_reason(session: AsyncSession, repository_id: str) -> str:
    """Why :func:`ranked_by_workload` has no row, as one token.

    ``no_runtime_data``: no profile run is stored outside the ``benchmark``
    class and no production statement or route run either (one that names
    no function reads ``not_ranked``). ``ahead_of_index``: every
    function the stored runs mapped is stale, and a workload's newest run was
    added after the newest run at the indexed commit
    (``evidence.hotness.commit_position``): it ranks once the index reaches
    its commit. ``stale``: every function the stored runs mapped is stale
    otherwise (measured at another commit, body changed since).
    ``needs_update``: a workload's newest run is the basis of ranked
    functions in the per-function view but the per-workload view holds
    nothing (a store from before it existed, until the next update or ingest
    rebuilds both). ``not_ranked``: current evidence that ranks nothing (too
    few samples in production code, or no production frame).

    Per class: when a profile run of a class that may lead a speed answer
    (``evidence.hotness.LEAD_CLASSES``) is stored, only those runs' functions
    and runs decide, so stale unit-test rows never read as ``stale`` over a
    current run of the program. Ceiling: a function is judged by its basis
    run's class (``symbol_hotness.run_id``), so a leading run's stale
    row under a fresh unit-test basis is not seen; such a repository reads
    ``not_ranked``, as before this rule.
    """
    from ....evidence.hotness import LEAD_CLASSES

    has_profile = select(EvidenceRun.id).where(
        EvidenceRun.repository_id == repository_id,
        or_(
            # A benchmark profile never ranks (``evidence.hotness``).
            (EvidenceRun.kind == "profile") & (EvidenceRun.workload_class != "benchmark"),
            EvidenceRun.kind.in_(("statement_stats", "route_latency")),
        ),
    )
    if (await session.execute(has_profile.limit(1))).first() is None:
        return "no_runtime_data"
    has_lead = select(EvidenceRun.id).where(
        EvidenceRun.repository_id == repository_id,
        EvidenceRun.kind == "profile",
        EvidenceRun.workload_class.in_(sorted(LEAD_CLASSES)),
        # A partly mapped run never ranks by design: it decides nothing.
        EvidenceRun.mapping_partial.is_not(True),
    )
    lead = (await session.execute(has_lead.limit(1))).first() is not None
    classes = LEAD_CLASSES if lead else None
    mapped = _basis_of(
        select(SymbolHotness.symbol_id).where(SymbolHotness.repository_id == repository_id),
        repository_id,
        classes,
    )
    fresh = mapped.where(SymbolHotness.freshness != "stale")
    if (await session.execute(fresh.limit(1))).first() is not None:
        if await _workload_view_missing(session, repository_id, classes):
            return "needs_update"
        return "not_ranked"
    if (await session.execute(mapped.limit(1))).first() is not None:
        positions = await _newest_positions(session, repository_id, classes)
        if "ahead" in positions:
            return "ahead_of_index"
        # A workload's newest run at the indexed commit mapped no function its
        # older, stale rows hold: current evidence that ranks nothing.
        return "not_ranked" if "indexed" in positions else "stale"
    return "not_ranked"


async def newer_unranked(
    session: AsyncSession, repository_id: str, listed: Iterable[Any]
) -> dict[str, dict[str, Any]]:
    """For each of *listed* (runs :func:`ranked_by_workload` returned) that is
    not its workload's newest complete run, that newest run, which ranks
    nothing, and why, by the listed run's id.

    ``reason`` is ``ahead_of_index`` when the newer run was added after
    the newest run at the indexed commit (``evidence.hotness.commit_position``:
    it ranks once the index reaches its commit), ``not_ranked`` when it is at
    the indexed commit (too few samples in production code, or no production
    frame), else ``stale`` (another commit whose bodies changed since).
    Ceiling: a newer run at another commit is judged by its commit alone; one
    whose rows still match the index but are too thin to rank reads as ahead
    or stale. A ``not_ranked`` run that says why (:func:`unranked_notes`: most
    of its time outside repo code, or too few samples) carries that as
    ``note``, so a reader of the older rows learns why the newer run ranks
    nothing. Two statements, none of a run's rows; three more only when a
    ``not_ranked`` run is named.
    """
    from ....evidence.hotness import commit_position, run_age_key

    listed = list(listed)
    if not listed:
        return {}
    runs, head = await _run_marks(session, repository_id)
    out: dict[str, dict[str, Any]] = {}
    for run in listed:
        same = (run.kind, run.workload_name, run.environment)
        newer = [
            r
            for r in runs
            if (r.kind, r.workload_name, r.environment) == same
            and not r.mapping_partial
            and run_age_key(r) > run_age_key(run)
        ]
        if not newer:
            continue
        top = max(newer, key=run_age_key)
        position = commit_position(top, runs, head)
        out[run.id] = {
            "run_id": top.id,
            "commit": top.commit_sha,
            # Null when the run stored no measurement time: its ingest time is not when it ran.
            "measured_at": _utc_iso(top.measured_at),
            "reason": _SKIPPED_REASON.get(position, "stale"),
        }
    await _note_not_ranked(session, repository_id, out.values())
    return out


async def _note_not_ranked(
    session: AsyncSession, repository_id: str, named: Iterable[dict[str, Any]]
) -> None:
    """Add ``note`` (:func:`unranked_notes`, against the repository's
    ``evidence.rank_min_samples``) to each of *named* (:func:`newer_unranked`'s
    values) whose ``reason`` is ``not_ranked`` and whose run says why. One
    statement for the runs and one for the repository, then
    :func:`unranked_notes`'s two; none when no run is ``not_ranked``."""
    from ....evidence.hotness import rank_floor
    from ...models import Repository

    named = [n for n in named if n["reason"] == "not_ranked"]
    if not named:
        return
    ids = sorted({n["run_id"] for n in named})
    runs = (await session.execute(select(EvidenceRun).where(EvidenceRun.id.in_(ids)))).scalars()
    repository = await session.get(Repository, repository_id)
    floor = rank_floor(getattr(repository, "local_path", None) or None)
    notes = await unranked_notes(session, repository_id, list(runs), min_samples=floor)
    for n in named:
        if n["run_id"] in notes:
            n["note"] = notes[n["run_id"]]


#: Why a workload's newer run ranks nothing, by where its commit sits.
_SKIPPED_REASON = {"ahead": "ahead_of_index", "indexed": "not_ranked"}


def _utc_iso(at: Any) -> str | None:
    at = as_utc(at)
    return at.isoformat() if at else None


async def _run_marks(session: AsyncSession, repository_id: str) -> tuple[list[Any], str | None]:
    """Every stored run's kind, workload, environment, commit and times (none
    of its rows), and the indexed commit: what ``commit_position`` reads."""
    from ...models import Repository

    head = (
        await session.execute(select(Repository.head_commit).where(Repository.id == repository_id))
    ).scalar_one_or_none()
    result = await session.execute(
        select(
            EvidenceRun.id,
            EvidenceRun.kind,
            EvidenceRun.workload_name,
            EvidenceRun.workload_class,
            EvidenceRun.environment,
            EvidenceRun.commit_sha,
            EvidenceRun.measured_at,
            EvidenceRun.ingested_at,
            EvidenceRun.mapping_partial,
        ).where(EvidenceRun.repository_id == repository_id)
    )
    return list(result), head


async def _newest_ahead_of_index(session: AsyncSession, repository_id: str) -> bool:
    """A profile workload's newest complete run is ahead of the index (a
    benchmark profile never ranks, so it is not one)."""
    return "ahead" in await _newest_positions(session, repository_id)


async def _newest_positions(
    session: AsyncSession, repository_id: str, classes: frozenset[str] | None = None
) -> set[str]:
    """Where each profile workload's newest complete run sits against the
    indexed commit (``evidence.hotness.commit_position``: ``ahead``,
    ``indexed`` or another); a benchmark profile never ranks, so it is not
    one, and with *classes* only workloads of one of them count."""
    from ....evidence.hotness import BENCHMARK_CLASS, commit_position, newest_runs

    runs, head = await _run_marks(session, repository_id)
    newest = newest_runs(
        r
        for r in runs
        if r.kind == "profile"
        and r.workload_class != BENCHMARK_CLASS
        and (classes is None or r.workload_class in classes)
        and not r.mapping_partial
    )
    return {commit_position(r, runs, head) for r in runs if r.id in newest}


async def measured_status(session: AsyncSession, repository_id: str) -> str:
    """``measured`` when a workload's run ranks a function (what
    :func:`ranked_by_workload` lists) or a production statement workload's
    newest run puts a statement on a function (:func:`statement_costs`) or a
    production route workload's newest run puts a route on a handler
    (:func:`route_costs`), else :func:`unranked_reason`'s token. One indexed
    lookup when a profile ranks anything; two more per production kind (its
    runs, one row) otherwise."""
    ranked = select(WorkloadHotness.run_id).where(WorkloadHotness.repository_id == repository_id)
    if (await session.execute(ranked.limit(1))).first() is not None:
        return "measured"
    if await _statement_names_a_function(session, repository_id):
        return "measured"
    if await _route_names_a_function(session, repository_id):
        return "measured"
    return await unranked_reason(session, repository_id)


async def unranked_notes(
    session: AsyncSession, repository_id: str, runs: Iterable[Any], *, min_samples: int
) -> dict[str, str]:
    """``{run id: note}`` for each of *runs* (stored ``EvidenceRun`` rows) that is a
    profile outside the ``benchmark`` class, ranks no function and says why
    (``evidence.status.unranked_note``: most of its time outside repo code, or
    too few samples for *min_samples*). Two statements, none when no run qualifies.
    """
    from ....evidence.hotness import BENCHMARK_CLASS
    from ....evidence.status import unranked_note

    # A partly mapped run never ranks by design: its ``(partial)`` mark says why.
    asked = {
        r.id: r
        for r in runs
        if r.kind == "profile" and r.workload_class != BENCHMARK_CLASS and not r.mapping_partial
    }
    if not asked:
        return {}
    ranked = set(
        (
            await session.execute(
                select(WorkloadHotness.run_id)
                .where(
                    WorkloadHotness.repository_id == repository_id,
                    WorkloadHotness.run_id.in_(sorted(asked)),
                )
                .distinct()
            )
        ).scalars()
    )
    unranked = {i: r for i, r in asked.items() if i not in ranked}
    top = await _top_samples(session, unranked) if unranked else {}
    out: dict[str, str] = {}
    for run_id, run in unranked.items():
        note = unranked_note(run, top_samples=top.get(run_id), min_samples=min_samples)
        if note is not None:
            out[run_id] = note
    return out


async def _top_samples(session: AsyncSession, runs: Mapping[str, Any]) -> dict[str, int]:
    """The most self samples any function holds in each of *runs* (by id), as
    the ranking counts them (``evidence.hotness._samples``: counted, or the self
    value when the unit is samples); a run with neither is left out."""
    from sqlalchemy import case

    out: dict[str, int] = {}
    uncounted = case(
        (EvidenceSymbolCost.self_samples.is_(None), EvidenceSymbolCost.self_value), else_=None
    )
    result = await session.execute(
        select(
            EvidenceSymbolCost.run_id,
            func.max(EvidenceSymbolCost.self_samples),
            func.max(uncounted),
        )
        .where(EvidenceSymbolCost.run_id.in_(sorted(runs)))
        .group_by(EvidenceSymbolCost.run_id)
    )
    for run_id, counted, value in result:
        # Per row, as ranking reads it: a row without a count reads its value.
        found = [counted] if counted is not None else []
        if runs[run_id].unit == "samples" and value is not None:
            found.append(round(value))
        if found:
            out[run_id] = max(found)
    return out


async def newest_unranked_note(
    session: AsyncSession,
    repository_id: str,
    *,
    lead_only: bool = False,
    workloads: Collection[str] = (),
) -> str | None:
    """Why the newest profile run that may rank (not a benchmark, not partly
    mapped) ranks nothing, prefixed with its workload (:func:`unranked_notes`,
    against the repository's ``evidence.rank_min_samples``); ``None`` when it
    ranks something or no reason holds. Read where nothing is ranked
    (``not_ranked``), so a reader says why instead of nothing. *lead_only*
    reads only runs of a class that may lead a speed answer
    (``evidence.hotness.LEAD_CLASSES``): a newer unit-test run does not speak
    for the program's runs. Without it, the newest run of such a class is
    read when one is stored, and the newest of any class only when none is,
    as :func:`unranked_reason` decides. *workloads* reads only those
    workloads' runs, of any class but ``benchmark``: the ones a question names."""
    from ....evidence.hotness import BENCHMARK_CLASS, LEAD_CLASSES, rank_floor, run_age_key
    from ...models import Repository

    which = (
        EvidenceRun.workload_class.in_(sorted(LEAD_CLASSES))
        if lead_only
        else EvidenceRun.workload_class != BENCHMARK_CLASS
    )
    if workloads:
        which = (EvidenceRun.workload_class != BENCHMARK_CLASS) & EvidenceRun.workload_name.in_(
            sorted(workloads)
        )
    runs = (
        await session.execute(
            select(EvidenceRun).where(
                EvidenceRun.repository_id == repository_id,
                EvidenceRun.kind == "profile",
                which,
                EvidenceRun.mapping_partial.is_not(True),
            )
        )
    ).scalars()
    runs = list(runs)
    lead = [r for r in runs if r.workload_class in LEAD_CLASSES]
    newest = max(lead or runs, key=run_age_key, default=None)
    if newest is None:
        return None
    repository = await session.get(Repository, repository_id)
    floor = rank_floor(getattr(repository, "local_path", None) or None)
    note = (await unranked_notes(session, repository_id, [newest], min_samples=floor)).get(
        newest.id
    )
    return f"{newest.workload_name}: {note}" if note else None


def unranked_command(status: str) -> str | None:
    """The command that moves an :func:`unranked_reason` token on: ``repowise
    update`` builds a per-workload view that was never built, or brings the
    index to the commit that evidence ahead of it measured; evidence setup
    connects evidence when none is stored or all of it is stale. ``None`` for
    ``not_ranked`` and ``measured``: no command ranks thin evidence."""
    if status in ("needs_update", "ahead_of_index"):
        return "repowise update"
    if status in ("no_runtime_data", "stale"):
        from ....evidence.setup import SETUP_COMMAND

        return SETUP_COMMAND
    return None


async def unranked_status(session: AsyncSession, repository_id: str) -> dict[str, str]:
    """Why nothing is ranked: ``status`` (:func:`unranked_reason`), the
    ``command`` that moves it on (:func:`unranked_command`) and, for
    ``not_ranked``, the ``note`` of the newest run (:func:`newest_unranked_note`).
    Keys without a value are left out. Read where :func:`measured_costs` is
    ``None``, by ``get_health`` and ``repowise health`` alike."""
    status = await unranked_reason(session, repository_id)
    out = {"status": status}
    command = unranked_command(status)
    if command:
        out["command"] = command
    if status == "not_ranked":
        note = await newest_unranked_note(session, repository_id)
        if note:
            out["note"] = note
    return out


async def _workload_view_missing(
    session: AsyncSession, repository_id: str, classes: frozenset[str] | None = None
) -> bool:
    """A run (with *classes*, one of them) is the basis of a fresh ranked
    function, yet ``workload_hotness`` is empty: the per-workload view was
    never built.

    Built, it lists each workload's newest run that ranks any function, so a
    run that ranked one would have rows there whatever runs came after it.
    """
    built = select(WorkloadHotness.run_id).where(WorkloadHotness.repository_id == repository_id)
    if (await session.execute(built.limit(1))).first() is not None:
        return False
    ranked = select(SymbolHotness.symbol_id).where(
        SymbolHotness.repository_id == repository_id,
        SymbolHotness.tier.in_(("ranked", "lead_candidate")),
        SymbolHotness.freshness != "stale",
    )
    ranked = _basis_of(ranked, repository_id, classes)
    return (await session.execute(ranked.limit(1))).first() is not None


def _basis_of(query: Any, repository_id: str, classes: frozenset[str] | None) -> Any:
    """*query* over ``symbol_hotness`` kept to functions whose basis run is of
    one of *classes*, or names no run (a row that cannot say is kept, as
    before the rule); *query* itself when *classes* is ``None``."""
    if classes is None:
        return query
    runs = select(EvidenceRun.id).where(
        EvidenceRun.repository_id == repository_id,
        EvidenceRun.kind == "profile",
        EvidenceRun.workload_class.in_(sorted(classes)),
    )
    return query.where(or_(SymbolHotness.run_id.is_(None), SymbolHotness.run_id.in_(runs)))


async def error_group_tally(
    session: AsyncSession, run_ids: Collection[str]
) -> dict[str, dict[str | None, int]]:
    """Error groups of each run in *run_ids*, by ``raised_reason`` (None: placed
    on the function it was raised in). One grouped read."""
    out: dict[str, dict[str | None, int]] = {}
    if not run_ids:
        return out
    result = await session.execute(
        select(EvidenceErrorGroup.run_id, EvidenceErrorGroup.raised_reason, func.count())
        .where(EvidenceErrorGroup.run_id.in_(list(run_ids)))
        .group_by(EvidenceErrorGroup.run_id, EvidenceErrorGroup.raised_reason)
    )
    for run_id, reason, n in result:
        out.setdefault(run_id, {})[reason] = n
    return out


async def error_groups(
    session: AsyncSession,
    repository_id: str,
    *,
    symbols: Collection[str] | None = None,
    files: Collection[str] | None = None,
    limit: int | None = None,
) -> dict[str, Any] | None:
    """Each error workload's newest run and its groups: the one reader every
    errors surface (REST, ``get_answer``, ``get_context``, ``get_health``)
    goes through. None when no ``error_event`` run is stored, so a caller
    adds nothing.

    ``runs`` are the newest run per workload and environment
    (``hotness.newest_runs``), newest first, each with its group counts
    (``evidence.error_payload.error_run``). ``groups`` are their rows
    (``error_payload.error_group``), at most *limit* per run (default: every
    stored one, ``error_groups.MAX_GROUPS_PER_RUN``), most users then most
    events first. With *symbols* or *files* (either given, even empty), only
    groups raised in one of them or whose route's handler is one (a file
    holds the functions whose ids start with it); ``groups`` may then be
    empty while ``runs`` are not.
    Reads: the runs, their tally, then one keyed statement per run.
    """
    from ....evidence.error_groups import MAX_GROUPS_PER_RUN
    from ....evidence.error_payload import error_group, error_run
    from ....evidence.hotness import newest_runs, run_age_key

    runs = await _production_runs(session, repository_id, "error_event")
    newest = newest_runs(runs)
    kept = sorted((r for r in runs if r.id in newest), key=run_age_key, reverse=True)
    if not kept:
        return None
    tally = await error_group_tally(session, [r.id for r in kept])
    where = _error_group_filter(symbols, files)
    groups: list[dict[str, Any]] = []
    # One keyed statement per run, so each run's cut is its own most-users
    # first; ``evidence.errors.max_workloads`` (20) bounds the runs.
    for run in kept:
        query = select(EvidenceErrorGroup).where(EvidenceErrorGroup.run_id == run.id)
        if where is not None:
            query = query.where(where)
        result = await session.execute(
            query.order_by(
                EvidenceErrorGroup.users.is_(None),
                EvidenceErrorGroup.users.desc(),
                EvidenceErrorGroup.count.desc(),
                EvidenceErrorGroup.group_key,
            ).limit(MAX_GROUPS_PER_RUN if limit is None else max(limit, 0))
        )
        groups.extend(error_group(row) for row in result.scalars())
    return {"runs": [error_run(r, tally.get(r.id, {})) for r in kept], "groups": groups}


async def new_error_groups(
    session: AsyncSession, repository_id: str, **rule: Any
) -> dict[str, Any] | None:
    """The error groups new since their workload's earlier runs
    (``error_groups.new_groups``, *rule* its keyword arguments), as
    :func:`error_groups` shapes them: each workload and environment's newest
    run, then its new groups, most users first. None when no ``error_event``
    run is stored.

    A series' earlier runs are every stored run of it but the newest, so a
    group is remembered only as far back as retention keeps runs
    (``evidence.history_runs``): a group that recurs less often than that
    reads as new unless its provider says it was first seen before the oldest
    one still stored. Reads: the runs, the earlier runs' keys, the newest
    runs' groups where an earlier run exists, then their tally.
    """
    from ....evidence.error_groups import new_groups
    from ....evidence.error_payload import error_group, error_run, most_users
    from ....evidence.hotness import newest_runs, run_age_key

    runs = await _production_runs(session, repository_id, "error_event")
    if not runs:
        return None
    newest = newest_runs(runs)
    kept = sorted((r for r in runs if r.id in newest), key=run_age_key, reverse=True)
    earlier, bounds = await _earlier_error_keys(session, [r for r in runs if r.id not in newest])
    # A first run is the baseline: nothing in it is new, so it is not read.
    series_of = {r.id: (r.workload_name, r.environment) for r in kept}
    compared = [run_id for run_id, series in series_of.items() if series in earlier]
    by_run: dict[str, list[dict[str, Any]]] = {run_id: [] for run_id in compared}
    if compared:
        rows = await session.execute(
            select(EvidenceErrorGroup).where(EvidenceErrorGroup.run_id.in_(compared))
        )
        for row in rows.scalars():
            by_run[row.run_id].append(error_group(row))
    groups: list[dict[str, Any]] = []
    for run_id, found in by_run.items():
        series = series_of[run_id]
        fresh = new_groups(found, earlier[series], **bounds[series], **rule)
        groups.extend(cast("list[dict[str, Any]]", fresh))
    tally = await error_group_tally(session, [r.id for r in kept])
    return {
        "runs": [error_run(r, tally.get(r.id, {})) for r in kept],
        "groups": sorted(groups, key=most_users),
    }


async def _earlier_error_keys(
    session: AsyncSession, runs: list[EvidenceRun]
) -> tuple[dict[tuple[str, str], set[str]], dict[tuple[str, str], dict[str, datetime | None]]]:
    """The group keys of *runs* per (workload, environment), and per series
    the bounds ``error_groups.new_groups`` reads: where its oldest run starts
    (``remembered_since``) and, when one of its runs dropped groups at a cap,
    where the newest such run starts (``cut_since``). A series with an empty
    run still has an entry, so its groups are compared."""
    from ....evidence.hotness import run_age_key

    series_of = {r.id: (r.workload_name, r.environment) for r in runs}
    keys: dict[tuple[str, str], set[str]] = {s: set() for s in series_of.values()}
    bounds: dict[tuple[str, str], dict[str, datetime | None]] = {}
    # Oldest first: the first run of a series sets where memory starts; the
    # latest start of a cut run is where its keys may be incomplete (windows
    # may overlap, so the latest start, not the last run's).
    for run in sorted(runs, key=run_age_key):
        start = as_utc(run.window_start or run.measured_at or run.ingested_at)
        found = bounds.setdefault(series_of[run.id], {"remembered_since": start, "cut_since": None})
        cut = found["cut_since"]
        if _cut_groups(run) and start is not None and (cut is None or start > cut):
            found["cut_since"] = start
    ids = list(series_of)
    for i in range(0, len(ids), _BATCH_SIZE):
        result = await session.execute(
            select(EvidenceErrorGroup.run_id, EvidenceErrorGroup.group_key).where(
                EvidenceErrorGroup.run_id.in_(ids[i : i + _BATCH_SIZE])
            )
        )
        for run_id, key in result:
            keys[series_of[run_id]].add(key)
    return keys, bounds


def _cut_groups(run: EvidenceRun) -> bool:
    """*run* stored fewer groups than its source held: cut at ingest
    (``units_truncated``) or by the converter (``groups_truncated``)."""
    if run.units_truncated:
        return True
    try:
        skipped = json.loads(run.skipped_json or "{}")
    except ValueError:
        return False
    return isinstance(skipped, dict) and bool(skipped.get("groups_truncated"))


def _error_group_filter(symbols: Collection[str] | None, files: Collection[str] | None) -> Any:
    """Groups raised in or handled by one of *symbols*, or by a function of
    one of *files*; None (every group) when neither is given, and no group
    when both are empty."""
    if symbols is None and files is None:
        return None
    columns = (EvidenceErrorGroup.raised_symbol_id, EvidenceErrorGroup.handler_symbol_id)
    clauses: list[Any] = []
    if symbols:
        clauses.extend(c.in_(sorted(set(symbols))) for c in columns)
    for path in sorted(set(files or ())):
        # ``_`` and ``%`` are common in paths: escaped so a file matches only itself.
        escaped = path.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        clauses.extend(c.like(f"{escaped}::%", escape="\\") for c in columns)
    return or_(*clauses) if clauses else false()


def _refuse_repeated_keys(table: Table, rows: list[dict[str, Any]]) -> None:
    key = [column.name for column in table.primary_key.columns]
    seen: set[tuple[Any, ...]] = set()
    for row in rows:
        values = tuple(row[name] for name in key)
        if values in seen:
            raise ValueError(f"{table.name} rows repeat the key {values[1:]!r}")
        seen.add(values)


def _full_row(table: Table, row: Mapping[str, Any]) -> dict[str, Any]:
    """*row* with every column of *table* present, NULL where it says nothing.

    One bulk insert needs one key set across its rows; a name that is not a
    column is a writer bug, so it raises rather than being dropped.
    """
    names = [column.name for column in table.c]
    unknown = set(row) - set(names)
    if unknown:
        raise ValueError(f"not columns of {table.name}: {sorted(unknown)}")
    full = {name: row.get(name) for name in names}
    for column in table.c:
        default = column.default
        if full[column.name] is None and default is not None and not column.nullable:
            full[column.name] = default.arg(None) if callable(default.arg) else default.arg
    return full


__all__ = [
    "EVIDENCE_ROW_TABLES",
    "EvidenceWrite",
    "benchmark_callees",
    "benchmark_results",
    "benchmark_runs",
    "delete_evidence_runs",
    "error_group_tally",
    "error_groups",
    "evidence_row_table",
    "hotness_for_symbols",
    "hotness_inputs",
    "list_evidence_runs",
    "measured_status",
    "new_error_groups",
    "newer_unranked",
    "newest_unranked_note",
    "production_window_claims",
    "profile_workloads",
    "prune_evidence_runs",
    "ranked_by_workload",
    "replace_symbol_hotness",
    "replace_workload_hotness",
    "route_costs",
    "save_evidence_run",
    "statement_costs",
    "statement_steps",
    "unranked_command",
    "unranked_notes",
    "unranked_reason",
]
