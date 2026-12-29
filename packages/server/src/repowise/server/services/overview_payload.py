"""Section builders for ``/api/repos/{repo_id}/overview-summary``.

Each function reads and shapes one block of the Overview payload. The router
assembles them in its fixed key order; a private consumer mirrors that
payload field for field, so a builder's keys and their order are its contract.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.health.aggregation import (
    severity_breakdown as health_severity_breakdown,
)
from repowise.core.analysis.health.grading import headline_band
from repowise.core.analysis.health.scoring import hotspot_health
from repowise.core.analysis.health.trends import latest_per_day
from repowise.core.entries.model import KINDS, PROGRAM, EntryList
from repowise.core.entries.store import load_entries
from repowise.core.persistence import crud
from repowise.core.persistence.crud.analysis.dead_code import shown_production_findings
from repowise.core.persistence.crud.analysis.health.snapshots import HEALTH_SNAPSHOT_RETENTION
from repowise.core.persistence.crud.analysis.queue_counts import unit_counts
from repowise.core.persistence.crud.tombstoned_pages import live_page
from repowise.core.persistence.models import (
    GenerationJob,
    GitMetadata,
    GraphNode,
    Page,
)
from repowise.core.stats_highlights import file_mix
from repowise.core.utc import as_utc
from repowise.server.services.attention import build_attention
from repowise.server.services.hotspots import count_hotspots
from repowise.server.services.knowledge_map import (
    compute_knowledge_silos,
    compute_onboarding_targets,
)
from repowise.server.services.module_health import top_level_module


async def _count(session: AsyncSession, stmt: Any) -> int:
    return await session.scalar(stmt) or 0


async def docs_split(session: AsyncSession, repo_id: str) -> dict:
    """Page counts, model-written share, coverage and freshness.

    Every figure is over the pages the wiki holds (:func:`live_page`): the
    Docs tree lists those, so a tombstone kept for stale-path tracking must
    not add to the page count or dilute the share of fresh pages.
    """
    live = (Page.repository_id == repo_id, live_page())
    avg_confidence = float(
        await session.scalar(select(func.avg(Page.confidence)).where(*live)) or 0.0
    )
    doc_coverage_pct = avg_confidence * 100
    total_pages = await _count(session, select(func.count(Page.id)).where(*live))
    # Pages a model actually wrote, as opposed to the ones assembled from the
    # index alone. The discriminator is the provider: "template" is the stub
    # writer, so anything else means a real generation call produced the prose.
    #
    # Deliberately NOT additionally scoped to MODEL_WRITTEN_PAGE_TYPES: file and
    # symbol pages do get generated with a real provider on some runs, so
    # scoping by type puts model-written pages in the "assembled from the index"
    # bucket. Asking "did a model write this page" needs no page-type carve-out.
    #
    # A stubbed page (a provider call that failed and fell back) counts as
    # not-prose, which is correct: it has no prose.
    prose_pages = await _count(
        session,
        select(func.count(Page.id)).where(
            *live,
            Page.provider_name.is_not(None),
            Page.provider_name != "template",
        ),
    )
    fresh_pages = await _count(
        session,
        select(func.count(Page.id)).where(*live, Page.freshness_status == "fresh"),
    )
    return {
        "doc_page_count": total_pages,
        "doc_prose_page_count": prose_pages,
        "doc_coverage_pct": doc_coverage_pct,
        "freshness_score": (
            (fresh_pages / total_pages * 100) if total_pages > 0 else doc_coverage_pct
        ),
    }


async def stat_strip(session: AsyncSession, repo_id: str, cut: dict | None = None) -> dict:
    """Graph, docs, dead-export and hotspot counts, in payload order; *cut* as in
    :func:`attention_block`."""
    file_count = await crud.count_files(session, repo_id)
    symbol_count = await crud.count_symbols(session, repo_id)
    entry_point_count = await _count(
        session,
        select(func.count(GraphNode.id)).where(
            GraphNode.repository_id == repo_id,
            GraphNode.is_entry_point.is_(True),
        ),
    )
    docs = await docs_split(session, repo_id)
    # The Dead code page's count: open findings in production code.
    unused_exports, _outside = await shown_production_findings(
        session, repo_id, kinds=("unused_export",), **(cut or {})
    )
    dead_export_count = len(unused_exports)
    # The hotspot list's own count, so "All N hotspots" opens N rows.
    hotspot_count = await count_hotspots(session, repo_id)
    return {
        "file_count": file_count,
        "symbol_count": symbol_count,
        "entry_point_count": entry_point_count,
        **docs,
        "dead_export_count": dead_export_count,
        "hotspot_count": hotspot_count,
    }


def count_silos(rows: Any) -> int:
    """Top-level modules where one owner holds over 80% of the files.

    Mirrors the ``/ownership?granularity=module`` aggregation the page used to
    fetch. ``rows`` are ``(file_path, primary_owner_name)`` pairs.
    """
    module_owner_files: dict[str, dict[str, int]] = {}
    module_file_totals: dict[str, int] = {}
    for fp, owner in rows:
        module = top_level_module(fp)
        module_file_totals[module] = module_file_totals.get(module, 0) + 1
        if owner:
            bucket = module_owner_files.setdefault(module, {})
            bucket[owner] = bucket.get(owner, 0) + 1
    silo_count = 0
    for module, owners in module_owner_files.items():
        top = max(owners.values(), default=0)
        if module_file_totals.get(module) and top / module_file_totals[module] > 0.8:
            silo_count += 1
    return silo_count


async def module_silo_count(session: AsyncSession, repo_id: str) -> int:
    owner_rows = await session.execute(
        select(GitMetadata.file_path, GitMetadata.primary_owner_name).where(
            crud.code_file_rows(repo_id)
        )
    )
    return count_silos(owner_rows)


async def language_mix(session: AsyncSession, repo_id: str) -> dict:
    """Languages and module count, from the one rule Stats uses.

    So the two pages cannot disagree on either number. One narrow row per file
    node, not a GROUP BY: module_count needs paths. Fine to ~100k files; past
    that, count languages in SQL and fetch only code paths.
    """
    node_rows = await session.execute(
        select(GraphNode.node_id, GraphNode.language).where(
            GraphNode.repository_id == repo_id, GraphNode.node_type == "file"
        )
    )
    return file_mix(row._mapping for row in node_rows)


async def snapshot_deltas(session: AsyncSession, repo_id: str, snapshot: Any) -> dict:
    """Stat-strip deltas between the two newest recorded snapshots.

    Snapshot-derived on purpose: there is no live value for "the run before
    this one", so a delta means "since the last recorded snapshot".
    """
    deltas: dict[str, float | None] = {
        "average_health": None,
        "hotspot_health": None,
        "file_count": None,
    }
    if len(snapshot.recent) >= 2:
        prev, cur = snapshot.recent[-2], snapshot.recent[-1]
        deltas["average_health"] = round(cur.average_health - prev.average_health, 2)
        if cur.hotspot_health is not None and prev.hotspot_health is not None:
            deltas["hotspot_health"] = round(cur.hotspot_health - prev.hotspot_health, 2)
        file_counts = await crud.get_health_snapshot_file_counts(session, repo_id, limit=2)
        if len(file_counts) == 2 and all(file_counts):
            deltas["file_count"] = file_counts[1] - file_counts[0]
    return deltas


def defect_accuracy(health_metrics: list[Any], findings: list[Any]) -> dict | None:
    """Backtested precision of the defect ranking ("can you trust this score?").

    Sourced here rather than from the stats payload: this is a health number,
    and reaching into another page's payload for it is what broke when that
    payload changed.

    ``prior_defect`` rows only, each carrying its parsed ``details``. The stat
    reads no other biomarker, and it reads the fix count and the window out of
    ``details``; without them every flagged file reported ``recent_fixes: 1``
    and ``window_days`` echoed the default, so this card disagreed with the
    health dashboard on the same figure. Parsed per row: one malformed blob
    must not cost the whole panel.
    """
    prior_defect_rows: list[dict] = []
    for f in findings:
        if f.biomarker_type != "prior_defect":
            continue
        details: Any = {}
        with contextlib.suppress(Exception):
            details = json.loads(f.details_json) if f.details_json else {}
        prior_defect_rows.append(
            {
                "file_path": f.file_path,
                "biomarker_type": f.biomarker_type,
                "details": details,
            }
        )
    try:
        from repowise.core.analysis.health.defect_accuracy import compute_defect_accuracy
        from repowise.core.analysis.health.ranking import deduction_by_path

        return compute_defect_accuracy(
            [
                {
                    "file_path": m.file_path,
                    "score": m.score,
                    "nloc": m.nloc,
                    "has_test_file": m.has_test_file,
                    "module": m.module,
                }
                for m in health_metrics
            ],
            prior_defect_rows,
            deductions=deduction_by_path(findings),
        )
    except Exception:
        # Best-effort: the card omits the panel rather than failing the page.
        return None


#: How many days the health card's trend line plots, one point per day.
HEALTH_HISTORY_POINTS = 12
#: Snapshot rows the overview reads for it: every retained row (scalars only,
#: one query), so same-day runs push older days off the window only once the
#: store's retention has dropped those days' rows.
HEALTH_HISTORY_READ = HEALTH_SNAPSHOT_RETENTION


def snapshot_history(snapshot: Any) -> list[dict]:
    return [
        {
            "taken_at": s.taken_at.isoformat() if s.taken_at else None,
            "average_health": round(s.average_health, 2),
            "hotspot_health": (round(s.hotspot_health, 2) if s.hotspot_health is not None else None),
            # Which scoring wrote the point, so a move across a scoring change is not read as news.
            "analyzer_version": s.analyzer_version,
        }
        for s in latest_per_day(snapshot.recent)[-HEALTH_HISTORY_POINTS:]
    ]


def _headline_analyzer(repo: Any) -> int | None:
    from pathlib import Path

    from repowise.server.job_state import stored_health_analyzer

    path = getattr(repo, "local_path", None)
    return stored_health_analyzer(Path(path)) if path else None


async def health_block(
    session: AsyncSession, repo_id: str, health_metrics: list[Any], snapshot: Any, repo: Any
) -> dict:
    """Health KPIs, the defect-accuracy stat and the snapshot trend.

    ``health_metrics`` is loaded once by the caller and shared: the KPI rollup
    and the defect-accuracy stat both want every per-file row, and letting each
    fetch its own pulled the whole table twice per page load.

    The headline is the *current* number, so it comes from the metrics rather
    than the newest snapshot: ``repowise update`` re-scores health without
    writing a snapshot, so the stored value can lag the rows every other figure
    on this page is built from. ``history`` stays snapshot-derived: it is a
    series of recorded runs.
    """
    # Every figure here is a KPI the scores counted, so the file-held rows stay
    # in; ``gated`` says what the finding lists leave out.
    findings = await crud.get_health_findings(session, repo_id, file_holds=False)
    summary = await crud.get_health_summary(
        session, repo_id, metrics=health_metrics, findings=findings
    )
    hotspot_paths = await crud.get_hotspot_file_paths(session, repo_id)
    indexed_at = crud.index_synced_at(repo)
    return {
        "average_health": summary.get("average_health"),
        # Files in a language health has no dialect for: in no figure here.
        "unanalysed_file_count": summary.get("unanalysed_file_count", 0),
        "analysed_share": summary.get("analysed_share"),
        # ``None`` when too few code files were analysed to grade the repo.
        "band": headline_band(summary.get("average_health"), summary.get("analysed_share")),
        "hotspot_health": hotspot_health(health_metrics, hotspot_paths),
        "worst_performer_path": summary.get("worst_performer_path"),
        "worst_performer_score": summary.get("worst_performer_score"),
        "open_findings": summary.get("open_findings", 0),
        # The findings' count vocabulary, which the Code Health page and the
        # agent surfaces report too; ``open_findings`` stays for older readers.
        "finding_counts": (await unit_counts(session, repo_id, "findings")).as_dict(),
        # Why the finding lists hold some of those back, by language or file hold.
        "gated": await crud.gated_health_counts(session, repo_id),
        # The two co-equal pillars surfaced alongside the defect headline.
        "maintainability_average": summary.get("maintainability_average"),
        "performance_average": summary.get("performance_average"),
        # Open causes: worth fixing now, in production code, overall.
        "performance_causes": summary.get("performance_causes"),
        "worst_performance_path": summary.get("worst_performance_path"),
        "worst_performance_score": summary.get("worst_performance_score"),
        "severity_breakdown": health_severity_breakdown(findings),
        "defect_accuracy": defect_accuracy(health_metrics, findings),
        "last_indexed_at": indexed_at.isoformat() if indexed_at else None,
        # The true total, not the length of the windowed read.
        "snapshot_count": snapshot.snapshot_count,
        "history": snapshot_history(snapshot),
        # The scoring that wrote the rows behind the headline scores above (not
        # this process's: an upgraded server has not rescored them yet), to
        # compare with each history point's. None when the index did not record it.
        "analyzer_version": _headline_analyzer(repo),
    }


async def attention_block(session: AsyncSession, repo_id: str, cut: dict | None = None) -> dict:
    """``attention``, ``attention_summary`` and ``onboarding_targets``; *cut* is
    the dead-code cross-repo cut's inputs (``deps.cross_repo_cut_inputs``)."""
    decision_health = await crud.get_decision_health_summary(session, repo_id)
    # Silos only. The full knowledge map also computes top owners and
    # onboarding targets, and paying for those here meant loading the content
    # of every generated page to count its words for a list this page does not
    # render.
    knowledge_silos = await compute_knowledge_silos(session, repo_id)
    # Read by the first-index experience. Its own call rather than the full
    # knowledge map, which would also aggregate owners this payload never uses.
    onboarding_targets = await compute_onboarding_targets(session, repo_id)
    # Every finding store, merged and ranked worst-first; see
    # `core/analysis/attention` for the ranking.
    result = await build_attention(
        session,
        repo_id,
        decision_health=decision_health,
        knowledge_silos=knowledge_silos,
        **(cut or {}),
    )
    return {
        "attention": result["items"],
        # Counts for everything the sources hold, beside the capped list. The
        # page shows five rows out of these, and "5 open" would be a lie that
        # gets worse the more findings a repository has.
        "attention_summary": {
            "total": result["total"],
            "by_source": result["by_source"],
            "areas": result["areas"],
        },
        "onboarding_targets": onboarding_targets,
    }


def decision_slim(d: Any) -> dict:
    return {
        "id": d.id,
        "title": d.title,
        "status": d.status,
        "source": d.source,
        "created_at": d.created_at.isoformat() if d.created_at else None,
        "staleness_score": round(float(d.staleness_score or 0.0), 3),
    }


async def how_it_works(session: AsyncSession, repo_id: str) -> dict | None:
    """The How It Works page and what starts the code; None without that page.

    ``starts`` is None when this index holds no entry list, or an empty one:
    neither says that nothing starts the code.
    """
    # Importing the page generator is slow; the web app starts without it.
    from repowise.core.generation.models import compute_page_id
    from repowise.core.generation.onboarding.slots import SLOT_HOW_IT_WORKS, target_path

    page_id = compute_page_id("onboarding", target_path(SLOT_HOW_IT_WORKS))
    found = await session.scalar(
        select(Page.id).where(Page.repository_id == repo_id, Page.id == page_id, live_page())
    )
    if found is None:
        return None
    return {"page_id": page_id, "starts": first_starts(await load_entries(session, repo_id))}


# With more programs than this their names say little: numbers do.
_NAMED_PROGRAMS = 3


def first_starts(listed: EntryList | None) -> dict | None:
    """The names of up to three programs, and the two largest kinds of entry with their numbers."""
    counts = {k: listed.counts[k] for k in KINDS if listed and listed.counts.get(k)}
    if listed is None or not counts:
        return None
    names = {e.name: None for e in listed.entries if e.kind == PROGRAM}
    # Two programs of one name are not told apart by it.
    named = len(names) == counts.get(PROGRAM, 0) <= _NAMED_PROGRAMS
    largest = sorted(counts, key=lambda k: -counts[k])[:2]
    return {
        "programs": list(names) if named else [],
        "kinds": [{"kind": k, "count": n} for k, n in counts.items() if k in largest],
    }


async def recent_decisions(session: AsyncSession, repo_id: str) -> list[dict]:
    return [decision_slim(d) for d in await crud.list_decisions(session, repo_id, limit=8)]


async def savings_block(repo_local_path: str | None) -> dict:
    """Savings headline, from the one core report service.

    Headline figures only: no breakdowns and no transcript scan, which reads
    agent transcripts and is far too slow for an overview payload. Every field
    comes from the same report the savings endpoint and ``repowise saved``
    read, so the three cannot drift. They previously did, in four separate
    ways, because each aggregated and priced the ledger for itself.

    The measured/inferred and priced/unpriced splits travel beside the total on
    purpose. A lone headline reads as one confident number, and the evidence
    behind it is not uniform.
    """
    if not repo_local_path:
        return {"available": False}

    from repowise.core.savings.service import load_report

    # The ledger is its own SQLite file, read with blocking calls that take
    # seconds on a busy ledger; a worker thread keeps them off the event loop,
    # so the index reads beside it and every other request keep running.
    report = await asyncio.to_thread(load_report, repo_local_path)
    if report is None:
        return {"available": False}
    return {
        "available": True,
        "saved_input_tokens": report.saved_input_tokens,
        "measured_saved_input_tokens": report.measured_saved_input_tokens,
        "inferred_saved_input_tokens": report.inferred_saved_input_tokens,
        "priced_saved_input_tokens": report.priced_saved_input_tokens,
        "unpriced_saved_input_tokens": report.unpriced_saved_input_tokens,
        "estimated_usd_saved": report.priced_input_savings_usd,
        "mcp_queries_answered": report.mcp_queries_answered,
        "last_event_at": report.last_event_at,
    }


def _job_mode(job: Any) -> str | None:
    try:
        return json.loads(job.config_json or "{}").get("mode")
    except Exception:
        return None


def _scan_jobs(job_rows: list[Any]) -> tuple[Any, Any, str | None]:
    """Newest completed sync job, newest completed full re-index, active job id."""
    sync_job = resync_job = None
    active_job_id: str | None = None
    for j in job_rows:
        if j.status in ("pending", "running") and active_job_id is None:
            active_job_id = j.id
        if j.status != "completed" or not j.finished_at:
            continue
        if _job_mode(j) == "full_resync":
            resync_job = resync_job or j
        else:
            sync_job = sync_job or j
    return sync_job, resync_job, active_job_id


def sync_times(job_rows: list[Any], repo_updated_at: Any) -> dict:
    """Last sync, last full re-index, its model and any active job id.

    ``job_rows`` are newest first. ``repo_updated_at`` is the repository's
    sync stamp (:func:`crud.index_synced_at`), which CLI and git-hook syncs
    move without writing a GenerationJob row; the later of it and the newest
    completed sync job is the last sync.
    """
    sync_job, resync_job, active_job_id = _scan_jobs(job_rows)
    job_times = [as_utc(j.finished_at) for j in (sync_job, resync_job) if j is not None]
    # A job stamps the row before it finishes, so the stamp wins only for a
    # sync made outside the server, and only when newer than the last full
    # re-index so a re-index is not relabelled as a sync. That sync's model
    # is unknown, so the job's model is not carried over to it.
    stamp = as_utc(repo_updated_at)
    if stamp is not None and all(stamp > t for t in job_times):
        last_sync_at, last_sync_model = repo_updated_at.isoformat(), None
    elif sync_job is not None:
        last_sync_at, last_sync_model = sync_job.finished_at.isoformat(), sync_job.model_name or None
    else:
        last_sync_at, last_sync_model = None, None
    return {
        "last_sync_at": last_sync_at,
        "last_resync_at": resync_job.finished_at.isoformat() if resync_job else None,
        "last_sync_model": last_sync_model,
        "active_job_id": active_job_id,
    }


async def sync_block(session: AsyncSession, repo_id: str, repo: Any, page_count: int) -> dict:
    """Sync status from the last 30 jobs, plus the page count."""
    job_rows = (
        (
            await session.execute(
                select(GenerationJob)
                .where(GenerationJob.repository_id == repo_id)
                .order_by(GenerationJob.created_at.desc())
                .limit(30)
            )
        )
        .scalars()
        .all()
    )
    return {**sync_times(job_rows, repo.updated_at), "page_count": page_count}
