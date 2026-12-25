"""Persist the analyzer's health output to the repo's wiki.db.

Coverage is *read* here (to fold into scoring) but never written: the
``coverage`` command group owns ingestion of both per-file coverage and the
per-test map. A ``repowise health`` run must not overwrite that data.
"""

from __future__ import annotations

import contextlib
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from repowise.cli.helpers import console, run_async


def _load_persisted_coverage_map(repo_path: object, *, borrowed: bool = False) -> dict[str, dict]:
    """Build the analyzer ``coverage_map`` from persisted per-file coverage.

    Reads whatever ``repowise coverage add`` (or index-time ingest) stored in
    ``coverage_files`` so ``repowise health`` reflects it without a flag.
    Best-effort: no store / no repo row / no rows / any DB error yields an
    empty map. A missing store is not created, and a ``borrowed`` one (the
    main checkout's, read from a linked worktree) is not changed either.
    """
    from repowise.cli.helpers import repo_index_session
    from repowise.core.persistence.crud import load_coverage_map

    async def _do() -> dict[str, dict]:
        async with repo_index_session(Path(str(repo_path)), reconcile=not borrowed) as opened:
            if opened is None:
                return {}
            session, repo_id = opened
            return await load_coverage_map(session, repo_id)

    try:
        return run_async(_do())
    except Exception:
        return {}


def _load_fix_first(repo_path: object, *, limit: int) -> tuple[Any, Any] | None:
    """The head of the stored Fix-first queue (its due items, never the
    backlog) and the items' stored counts, or ``None`` when the store cannot
    answer.

    Best-effort like the coverage read: a missing repo row or an older store
    leaves the report without the section; the report itself still prints.
    """
    from repowise.cli.helpers import repo_index_session
    from repowise.core.persistence.crud.analysis.fix_first import load_fix_first
    from repowise.core.persistence.crud.analysis.queue_counts import unit_counts

    async def _do() -> Any:
        async with repo_index_session(Path(str(repo_path))) as opened:
            if opened is None:
                return None
            session, repo_id = opened
            queue = await load_fix_first(session, repo_id, limit=limit, part="queue")
            counts = await unit_counts(session, repo_id, "items", shown=len(queue.items))
            return queue, counts

    try:
        return run_async(_do())
    except Exception:
        return None


def _load_perf_causes(repo_path: object, covered_nloc: int) -> Any | None:
    """The stored performance headline (``crud.performance_headline``), or
    ``None`` when the store cannot answer."""
    from repowise.cli.helpers import repo_index_session
    from repowise.core.persistence.crud import performance_headline

    async def _do() -> Any:
        async with repo_index_session(Path(str(repo_path))) as opened:
            if opened is None:
                return None
            session, repo_id = opened
            return await performance_headline(session, repo_id, covered_nloc=covered_nloc)

    try:
        return run_async(_do())
    except Exception:
        return None


def _load_queue_counts(repo_path: object) -> dict[str, Any] | None:
    """Every queue unit's stored counts, by noun; ``None`` when the store cannot answer."""
    from repowise.cli.helpers import repo_index_session
    from repowise.core.persistence.crud.analysis.queue_counts import all_unit_counts

    async def _do() -> Any:
        async with repo_index_session(Path(str(repo_path))) as opened:
            if opened is None:
                return None
            session, repo_id = opened
            return await all_unit_counts(session, repo_id)

    try:
        return run_async(_do())
    except Exception:
        return None


def _read_beside_score(repo_path: object, read: Any, empty: Any) -> Any:
    """``read(session, repo_id)`` off the index; *empty* when the store cannot answer."""
    from sqlalchemy.exc import SQLAlchemyError

    from repowise.cli.helpers import repo_index_session

    async def _do() -> Any:
        async with repo_index_session(Path(str(repo_path))) as opened:
            if opened is None:
                return empty
            return await read(*opened)

    try:
        return run_async(_do())
    except (SQLAlchemyError, OSError):
        # A marker beside the score, never a reason to fail the report.
        return empty


def _load_agent_hidden_count(repo_path: object) -> int:
    """Open measured hotspots with no next step (``crud.agent_hidden``): counted
    here, left out of ``get_health``; 0 when the store cannot answer."""
    from repowise.core.persistence.crud.analysis.performance import measured_hotspot_ids

    async def _read(session: Any, repo_id: str) -> int:
        return len(await measured_hotspot_ids(session, repo_id, without_step=True))

    return _read_beside_score(repo_path, _read, 0)


def _load_short_history(repo_path: object) -> set[str]:
    """Files whose recorded history is too thin to count; empty when the store cannot answer."""
    from repowise.core.persistence.crud import get_short_history_paths

    return _read_beside_score(repo_path, get_short_history_paths, set())


def _load_stored_analyzer_version(repo_path: object) -> int | None:
    """The analyzer version the stored scores were snapshotted under; ``None`` if unrecorded."""
    from repowise.core.persistence.crud import get_latest_snapshot_analyzer_version

    return _read_beside_score(repo_path, get_latest_snapshot_analyzer_version, None)


def _load_measured_costs(repo_path: object) -> dict[str, Any] | None:
    """The measured-cost view (``crud.measured_costs``). When runtime evidence
    is stored but ranks nothing, why, as ``get_health`` says it
    (``crud.unranked_status``: ``status``, ``command``, ``note``). ``None``
    without runtime evidence or when the store cannot answer.

    Best effort like the performance headline: the view sits beside the
    report and never fails it.
    """
    from repowise.cli.helpers import repo_index_session
    from repowise.core.persistence.crud import measured_costs, unranked_status

    async def _do() -> Any:
        async with repo_index_session(Path(str(repo_path))) as opened:
            if opened is None:
                return None
            view = await measured_costs(*opened)
            if view is not None:
                return view
            unranked = await unranked_status(*opened)
            # No evidence at all: the connect line says so, as before.
            return None if unranked["status"] == "no_runtime_data" else unranked

    try:
        return run_async(_do())
    except Exception:
        return None


def _cite_linked_issues(repo_path: object, rows: list[dict[str, Any]]) -> None:
    """Quote the tracker issues behind each ``prior_defect`` row, in place.

    Best effort like the views beside it: a store that cannot answer leaves
    the rows as they were.
    """
    from repowise.cli.helpers import repo_index_session
    from repowise.core.persistence.crud.issue_links import cite_prior_defect_issues

    async def _do() -> None:
        async with repo_index_session(Path(str(repo_path))) as opened:
            if opened is not None:
                await cite_prior_defect_issues(*opened, rows)

    with contextlib.suppress(Exception):
        run_async(_do())


def _load_evidence_freshness(repo_path: object) -> dict[str, Any] | None:
    """The stored evidence freshness block; ``None`` when the store cannot answer.
    Best effort, like the measured-cost view beside it."""
    from repowise.cli.commands._evidence_freshness import stored_freshness

    try:
        return stored_freshness(Path(str(repo_path)))
    except Exception:
        return None


def _load_stored_report(repo_path: object) -> tuple[Any, set[str], dict[str, str]] | None:
    """The health analysis the last ``init``/``update`` stored, read without writing.

    ``(report, hotspot paths, language by path)``, where the report carries the
    stored metrics and open findings and the KPIs computed over them as the
    indexer computes its snapshot. ``None`` when no store opens; a store an
    older repowise wrote raises ``StaleIndexError`` from the session.

    An index with no metric rows is read two ways. When it holds no file health
    scores (a repository of docs and config), the answer is an empty report, as
    ``--recompute`` gives: the indexer writes nothing for a pass that scored
    nothing. When it does hold such files, the analysis is missing, which is an
    error that names the command that stores it.

    Not ``crud.get_health_summary``: that is the API's summary (open-finding
    counts, perf coverage) and carries no hotspot, production or worst-test
    figure, while the report renders ``compute_kpis``'s, the figures the trend
    snapshot stores. The rows are read once and serve both the KPIs and the
    defect-accuracy line.
    """
    from repowise.cli.errors import reasoned_error
    from repowise.cli.helpers import repo_index_session
    from repowise.core.analysis.health.ranking import deduction_by_path
    from repowise.core.analysis.health.scope import scores_language
    from repowise.core.analysis.health.scoring import compute_kpis
    from repowise.core.persistence.crud import (
        get_file_language_map,
        get_health_findings,
        get_health_metrics,
        get_hotspot_file_paths,
    )

    async def _do() -> tuple[Any, set[str], dict[str, str]] | None:
        async with repo_index_session(Path(str(repo_path))) as opened:
            if opened is None:
                return None
            session, repo_id = opened
            metrics = await get_health_metrics(session, repo_id)
            if not metrics:
                languages = await get_file_language_map(session, repo_id)
                if any(scores_language(lang) for lang in languages.values()):
                    raise reasoned_error(
                        "This index holds no health analysis. Run `repowise health "
                        "--recompute` to analyze the working tree; a table run also "
                        "stores the result for later reads.",
                        reason="no_health_analysis",
                    )
                empty = compute_kpis([], set(), deductions={})
                return SimpleNamespace(metrics=[], findings=[], kpis=empty), set(), languages
            # Every row the scores counted, withheld types included.
            findings = await get_health_findings(session, repo_id, include_withheld=True)
            hotspots = await get_hotspot_file_paths(session, repo_id)
            languages = await get_file_language_map(session, repo_id)
        kpis = compute_kpis(metrics, hotspots, deductions=deduction_by_path(findings))
        return SimpleNamespace(metrics=metrics, findings=findings, kpis=kpis), hotspots, languages

    return _read_store(_do())


def _read_store(read: Any) -> Any:
    """``run_async(read)``, with a store that cannot answer as one line naming the repair.

    Locked, damaged or missing a table: not the same answer as "nothing
    stored", and a raw SQLAlchemy traceback says neither what failed nor what
    to run.
    """
    from sqlalchemy.exc import SQLAlchemyError

    from repowise.cli.errors import reasoned_error

    try:
        return run_async(read)
    except SQLAlchemyError as exc:
        cause = getattr(exc, "orig", None) or type(exc).__name__
        raise reasoned_error(
            f"Could not read the stored health analysis ({cause}). Run `repowise update` "
            "to repair the index, or pass --recompute to analyze without it.",
            reason="store_unreadable",
        ) from exc


def _load_recommendations(
    repo_path: Path,
    suggestions: Sequence[Any],
    metrics: Sequence[Any],
    findings: Sequence[Any] | None = None,
) -> list[dict[str, Any]]:
    """Canonical CLI recommendations, enriched from the local store in bulk.

    Without a store they are built from the report alone; a missing store is
    not created.
    """
    from repowise.cli.helpers import repo_index_session
    from repowise.core.analysis.health.refactoring.recommendations import (
        build_recommendations,
        serialize_recommendations,
    )
    from repowise.core.persistence.crud.analysis.refactoring_recommendations import (
        hydrate_recommendations,
    )

    async def _do() -> list[dict[str, Any]]:
        async with repo_index_session(Path(str(repo_path))) as opened:
            if opened is None:
                return []
            session, repo_id = opened
            recommendations = await hydrate_recommendations(
                session,
                repo_id,
                suggestions,
                metric_rows=metrics,
                findings=findings,
                checkout=str(repo_path),
            )
            return serialize_recommendations(recommendations)

    try:
        hydrated = run_async(_do())
        if hydrated:
            return hydrated
    except Exception:
        pass
    return serialize_recommendations(
        build_recommendations(
            suggestions,
            metric_by_path={getattr(metric, "file_path", ""): metric for metric in metrics},
            findings=findings,
        )
    )


def _persist_health(repo_path: object, *, report: object) -> None:
    """Write the analyzer's health output to the repo's wiki.db.

    Mirrors what ``pipeline/persist.py`` does for ``repowise init``:
    overwrite the health tables for this repo with the freshly computed
    values. Coverage tables are left untouched (owned by ``coverage add``).
    Best-effort — a missing repo row or a DB error logs to stderr and
    returns; the CLI does not crash.
    """
    from repowise.cli.helpers import get_db_url_for_repo, reconcile_schema_best_effort
    from repowise.core.analysis.health.trends import snapshot_fields
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
    )
    from repowise.core.persistence.crud import (
        get_repository_by_path,
        save_health_findings,
        save_health_metrics,
        save_health_snapshot,
    )
    from repowise.core.workspace.update import get_head_commit

    async def _do() -> None:
        url = get_db_url_for_repo(repo_path)
        await reconcile_schema_best_effort(url)
        engine = create_engine(url)
        sf = create_session_factory(engine)
        async with get_session(sf) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            if repo is None:
                console.print(
                    "[yellow]No repository row yet. Run `repowise init` once "
                    "before persisting health updates.[/yellow]"
                )
                return
            repo_id = repo.id

            await save_health_metrics(
                session,
                repo_id,
                list(getattr(report, "metrics", []) or []),
                analyzed_commit=get_head_commit(repo_path),
            )
            findings = list(getattr(report, "findings", []) or [])
            if findings:
                await save_health_findings(session, repo_id, findings)
            from repowise.core.pipeline.persist import persist_skipped_generated_placeholders

            await persist_skipped_generated_placeholders(
                session,
                repo_id,
                repo_path=repo_path,
                analyzed_commit=get_head_commit(repo_path),
            )

            kpis = getattr(report, "kpis", {}) or {}
            metrics = getattr(report, "metrics", []) or []
            try:
                fields = snapshot_fields(kpis, metrics, findings)
                if fields is not None:
                    await save_health_snapshot(session, repo_id, **fields)
            except Exception as exc:
                console.print(f"[yellow]Snapshot write skipped: {exc}[/yellow]")

            await session.commit()

    try:
        run_async(_do())
    except Exception as exc:
        console.print(f"[red]Could not persist health to DB: {exc}[/red]")
