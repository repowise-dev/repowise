"""/api/repos/{repo_id}/files/{path} — canonical file-detail aggregate.

One call returning everything the file entity page renders: wiki page ref,
health metric + findings + score breakdown, git metadata (significant
commits, commit categories, agent share, co-change partners), coverage
summary + covered lines, owners, graph metrics (pagerank percentile,
in/out degree, dependents/dependencies), per-function blame, governing
decisions, and dead-code findings for the file.
"""

from __future__ import annotations

import bisect
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.dead_code.serving import is_safe, serve_findings
from repowise.core.analysis.finding_registry import excluded_types, split_gated
from repowise.core.analysis.health.aggregation import NLOC_NULL_REASON
from repowise.core.analysis.health.signals import file_signals
from repowise.core.analysis.health.trends import file_trend
from repowise.core.analysis.patch_coverage import file_on_disk_freshness
from repowise.core.attribution import attribution_enabled
from repowise.core.exclusion import build_exclude_spec, node_is_excluded
from repowise.core.ids import is_external
from repowise.core.ingestion.models import FILE_DEPENDENCY_EDGE_TYPES
from repowise.core.persistence import crud
from repowise.core.persistence.crud.analysis.shown import ungated
from repowise.core.persistence.decision_graph import get_governing_decisions
from repowise.core.persistence.models import (
    DeadCodeFinding,
    GitFunctionBlame,
    Page,
    WikiSymbol,
)
from repowise.server.deps import cross_repo_cut_inputs, get_db_session, verify_api_key
from repowise.server.mcp_server._graph_utils import parse_community_meta
from repowise.server.routers.code_health import (
    _file_signals_to_dict,
    _file_trend_to_dict,
    _finding_to_dict,
    _metric_to_dict,
    _primary_and_magnitude,
    _score_breakdown_from_findings,
)
from repowise.server.routers.git import _hotspot_from_row
from repowise.server.schemas.files import PinDocResponse
from repowise.server.schemas.git import file_attribution_fields
from repowise.server.services.document_symbols import DOCUMENT_SYMBOL_LIMIT, load_document_symbols

router = APIRouter(
    prefix="/api/repos",
    tags=["files"],
    dependencies=[Depends(verify_api_key)],
)


def _partner_path(partner: Any) -> str | None:
    """The file path a co-change partner record names, if it names one.

    Records carry ``file_path`` (``path`` on older rows); a bare string is a
    path already. ``None`` when the entry names no file, so the caller keeps
    a record it cannot judge rather than dropping data on a shape guess.
    """
    if isinstance(partner, str):
        return partner
    if isinstance(partner, dict):
        path = partner.get("file_path") or partner.get("path")
        return path if isinstance(path, str) else None
    return None


def _json_or(raw: str | None, default: Any) -> Any:
    try:
        parsed = json.loads(raw) if raw else default
    except Exception:
        return default
    return parsed if isinstance(parsed, type(default)) else default


def _blame_to_dict(b: Any) -> dict:
    return {
        "symbol_id": b.symbol_id,
        "function_name": b.function_name,
        "start_line": b.start_line,
        "end_line": b.end_line,
        "line_count": b.line_count,
        "mod_count": b.mod_count,
        "recent_mod_count": b.recent_mod_count,
        "median_author_time": b.median_author_time,
        "owner_name": b.owner_name,
        "owner_email": b.owner_email,
        "owner_line_pct": b.owner_line_pct,
    }


def _finding_dict(finding: Any, *, slim: bool) -> dict:
    """One health finding, with ``details`` emptied under ``fields=slim``.

    ``details_json`` is an open per-biomarker map and the only unbounded part
    of a finding; everything else is a scalar the summary rows read.
    """
    out = _finding_to_dict(finding)
    if slim:
        out["details"] = {}
    return out


#: The nine of ``wiki_symbols``' seventeen columns the page renders. Selected
#: by name so the other eight — the doc strings and the decorator/parameter
#: JSON among them — are never read off the table, rather than hydrating whole
#: entities and discarding two thirds of each in :func:`_symbol_slim`.
_SYMBOL_COLUMNS = (
    WikiSymbol.symbol_id,
    WikiSymbol.name,
    WikiSymbol.kind,
    WikiSymbol.signature,
    WikiSymbol.start_line,
    WikiSymbol.end_line,
    WikiSymbol.visibility,
    WikiSymbol.complexity_estimate,
    WikiSymbol.is_async,
)


def _symbol_slim(s: Any) -> dict:
    return {
        "symbol_id": s.symbol_id,
        "name": s.name,
        "kind": s.kind,
        "signature": s.signature,
        "start_line": s.start_line,
        "end_line": s.end_line,
        "visibility": s.visibility,
        "complexity_estimate": s.complexity_estimate,
        "is_async": s.is_async,
    }


def _percentile_map(values: dict[str, float]) -> dict[str, float]:
    """Map each key to the percentile rank (0-100) of its value within the set.

    Ties share the same rank. Returns an empty map for an empty input. O(n log n)
    via a single sort — never the O(n²) of per-row `percentile_rank` scans.
    """
    if not values:
        return {}
    ordered = sorted(values.values())
    n = len(ordered)
    if n == 1:
        return {k: 100.0 for k in values}
    # For each distinct value, the share of entries strictly below it.
    out: dict[str, float] = {}
    for key, v in values.items():
        below = bisect.bisect_left(ordered, v)
        out[key] = round(below / (n - 1) * 100.0, 1)
    return out


@router.get("/{repo_id}/files")
async def files_index(
    repo_id: str,
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Slim per-file rows for the browsable Files index + treemap.

    One row per indexed file node, joined in-memory from four batch reads
    (graph nodes, materialized degree metrics, health metrics, git metadata).
    Third-party and framework nodes are excluded — they share the table with
    real files but have no path to open. Percentiles for pagerank and churn are
    computed once over the full set so the client can rank without refetching.
    """
    repo = await crud.get_repository(session, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")

    # Third-party and framework nodes live in the same table as real files, and
    # they are not files: `external:react` has no path, no LOC, no health and no
    # page behind it, so its row rendered as a wall of em-dashes linking to a
    # 404. Dropped before the percentile is taken, so ranking a file against a
    # node the reader can never open cannot skew where it lands.
    # Files the repo rules exclude are stale rows the same way: the file was
    # tracked, then added to `.gitignore` (or `exclude_patterns`), and the
    # index was never rebuilt. Dropped with the external/framework nodes, so
    # neither the rows, `total`, `languages` nor the percentile sees them.
    exclude_spec = build_exclude_spec(repo.local_path)
    all_nodes = await crud.get_all_file_metrics(session, repo_id)
    nodes = [
        n
        for n in all_nodes
        if not is_external(n.node_id) and not node_is_excluded(n.node_id, exclude_spec)
    ]
    degrees = await crud.get_graph_metrics(session, repo_id, exclude_spec=exclude_spec)
    metrics_by_path = {m.file_path: m for m in await crud.get_health_metrics(session, repo_id)}
    git_by_path = await crud.get_all_git_metadata(session, repo_id)
    # The stored report, not the copy the health pass took of it.
    coverage_by_path = {
        c.file_path: c.line_coverage_pct
        for c in await crud.load_coverage_for_repo(session, repo_id, include_covered_lines=False)
    }

    pagerank_pct = _percentile_map({n.node_id: (n.pagerank or 0.0) for n in nodes})

    files: list[dict] = []
    lang_counts: dict[str, int] = {}
    for n in nodes:
        path = n.node_id
        metric = metrics_by_path.get(path)
        git = git_by_path.get(path)
        deg = degrees.get(path)
        lang = n.language or ""
        if lang:
            lang_counts[lang] = lang_counts.get(lang, 0) + 1
        # `score` is the overall surfaced number (== defect); prefer the explicit
        # `defect_score` when the three-signal split populated it.
        defect = None
        if metric is not None:
            defect = metric.defect_score if metric.defect_score is not None else metric.score
        files.append(
            {
                "file_path": path,
                "language": lang,
                "loc": metric.nloc if metric else None,
                "symbol_count": n.symbol_count,
                "pagerank_pct": pagerank_pct.get(path, 0.0),
                "in_degree": deg["in_degree"] if deg else 0,
                "out_degree": deg["out_degree"] if deg else 0,
                "defect_score": defect,
                "maintainability_score": metric.maintainability_score if metric else None,
                "performance_score": metric.performance_score if metric else None,
                "churn_pct": round((git.churn_percentile or 0.0) * 100.0, 1) if git else None,
                "commit_count": git.commit_count_total if git else None,
                "last_commit_at": (
                    git.last_commit_at.isoformat() if git and git.last_commit_at else None
                ),
                "line_coverage_pct": coverage_by_path.get(path),
                # Deprecated alias of ``line_coverage_pct``, kept for older clients.
                "coverage_pct": coverage_by_path.get(path),
                "is_test": n.is_test,
                "is_entry_point": n.is_entry_point,
                "community_id": n.community_id,
            }
        )

    languages = [
        {"language": lang, "count": count}
        for lang, count in sorted(lang_counts.items(), key=lambda kv: -kv[1])
    ]
    return {
        "files": files,
        "total": len(files),
        "languages": languages,
        "loc_unit": "nloc",
        "loc_null_reason": NLOC_NULL_REASON,
    }


def _file_exists(repo: Any, file_path: str) -> bool:
    """True when *file_path* is a file inside *repo*'s checkout.

    Resolved and then checked against the checkout root, so a ``..`` segment
    cannot walk out of the repository. The path arrives from a URL, and the row
    this endpoint writes is a claim that a real file needs a doc.

    A repository whose ``local_path`` is not a directory (moved checkout,
    remote-only entry) cannot answer the question, so it is not treated as a
    missing file: the pin proceeds and the generation phase decides, which keeps
    this from turning a storage change into a 404 on a previously working call.
    """
    from pathlib import Path

    root = getattr(repo, "local_path", None)
    if not root:
        return True
    root_path = Path(root)
    if not root_path.is_dir():
        return True
    try:
        target = (root_path / file_path).resolve()
        target.relative_to(root_path.resolve())
    except (ValueError, OSError):
        return False
    return target.is_file()


@router.post("/{repo_id}/files/{file_path:path}/pin-doc", response_model=PinDocResponse)
async def pin_file_doc(
    repo_id: str,
    file_path: str,
    session: AsyncSession = Depends(get_db_session),
) -> PinDocResponse:
    """Pin a file's doc so every reindex regenerates it (issue #812).

    Called from the Doc tab's "Generate doc" action. A file with no page
    yet gets a lightweight template row marked pinned, so the next
    generation phase knows to produce (and keep) its doc. Returns the
    pinned state for the UI to render.
    """
    from datetime import UTC, datetime

    repo = await crud.get_repository(session, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")

    # The file has to be one this repository actually has. Without this the
    # endpoint pins a row for any string a caller sends: an empty path, a
    # traversal, or a typo all produce a pinned page that no reindex will ever
    # fill, and the UI renders it as a doc the user asked for.
    if not _file_exists(repo, file_path):
        raise HTTPException(status_code=404, detail=f"File not found: {file_path}")

    page_id = f"file_page:{file_path}"
    page = await crud.get_page(session, page_id)
    if page is not None and page.repository_id != repo_id:
        # ``Page.id`` is ``"{page_type}:{target_path}"`` and therefore global, so
        # two repositories holding the same path share one id. The doc tab
        # already refuses to read the other repository's row
        # (``file_detail``); pinning it was still possible, which let one
        # repository's Doc tab mark another repository's page as pinned.
        raise HTTPException(
            status_code=409,
            detail=(
                f"A page for {file_path} already belongs to a different "
                "repository; refusing to pin it"
            ),
        )
    if page is None:
        # Lightweight "wanted" row: template provenance means it reads as
        # unwritten (so the heuristics know there is nothing yet), and the
        # pin is what makes selection always include it.
        page = await crud.upsert_page(
            session,
            page_id=page_id,
            repository_id=repo_id,
            page_type="file_page",
            title=file_path.rsplit("/", 1)[-1],
            content="",
            summary="",
            target_path=file_path,
            source_hash="",
            model_name="template",
            provider_name="template",
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
    elif page.freshness_status == "tombstone":
        # Generation never loads a tombstoned row, so a pin on one would be
        # recorded and never acted on. The file exists again (checked above),
        # so the old doc is revived as stale: selection picks it up and
        # regenerates it.
        page.freshness_status = "stale"
    page = await crud.set_page_pinned(session, page_id, True)
    if page is None:
        raise HTTPException(status_code=404, detail="Page not found")
    await session.commit()
    return PinDocResponse(file_path=file_path, pinned=page.pinned)


@router.get("/{repo_id}/files/{file_path:path}")
async def file_detail(
    repo_id: str,
    file_path: str,
    request: Request,
    fields: str = Query(
        "full",
        description="How much of each block to return. 'full' (the default) is "
        "everything. 'slim' drops the four unbounded payloads — the wiki page "
        "body, the coverage line array, per-function blame, and each finding's "
        "'details' map — for a caller that renders the summary numbers only. "
        "'coverage.covered_line_count' and 'function_blame_count' are present "
        "in both modes, so a caller can still tell an empty block from a "
        "dropped one.",
    ),
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Aggregate join over every per-file data source we persist."""
    if fields not in ("full", "slim"):
        raise HTTPException(
            status_code=400,
            detail=f"Unknown fields '{fields}'. Valid: full, slim.",
        )
    slim = fields == "slim"
    repo = await crud.get_repository(session, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")

    # Edges with an end in a file the repo rules exclude are left out of the
    # degree and the neighbour lists alike, before the per-direction cap.
    exclude_spec = build_exclude_spec(repo.local_path)
    node = await crud.get_graph_node(session, repo_id, file_path)
    git_meta = await crud.get_git_metadata(session, repo_id, file_path)
    metrics = await crud.get_health_metrics(session, repo_id, file_paths=[file_path])
    metric = metrics[0] if metrics else None
    # Degree is read once (graph node only) and shared by the health-signals
    # block below and the graph-context block further down. Scoped to file
    # dependencies because both places state it as one: the signals panel
    # renders it as "N files depend on this", and the graph panel as
    # "Dependents (N)" above the dependents list.
    degrees = (
        await crud.get_node_degree_counts(
            session,
            repo_id,
            file_path,
            edge_types=sorted(FILE_DEPENDENCY_EDGE_TYPES),
            exclude_spec=exclude_spec,
        )
        if node is not None
        else None
    )

    if node is None and git_meta is None and metric is None:
        raise HTTPException(status_code=404, detail=f"File not indexed: {file_path}")

    # --- Wiki page ref ----------------------------------------------------
    # A primary-key get, not a three-column filter: ``Page.id`` *is*
    # ``"{page_type}:{target_path}"`` (see the model docstring), so the row this
    # predicate described was always reachable by key. The repo check stays
    # because one database can hold several repositories while the page id is
    # unique across the table.
    page_row = await session.get(Page, f"file_page:{file_path}")
    if page_row is not None and page_row.repository_id != repo_id:
        page_row = None
    wiki_page = (
        {
            "id": page_row.id,
            "title": page_row.title,
            "summary": page_row.summary,
            "content": "" if slim else page_row.content,
            "freshness_status": page_row.freshness_status,
            "confidence": page_row.confidence,
            "human_notes": page_row.human_notes,
            "pinned": page_row.pinned,
            "updated_at": page_row.updated_at.isoformat() if page_row.updated_at else None,
        }
        if page_row
        else None
    )

    # --- Health -----------------------------------------------------------
    findings = await crud.get_health_findings(
        session, repo_id, file_path=file_path, include_unverified=True
    )
    # The score counts every finding; one a gate or file hold keeps back is left
    # out of the list and breakdown, and ``gated`` says how many and why.
    # History markers are held from the list only: the breakdown and the lead
    # sum what the score counted.
    held_files = {metric.file_path: metric} if metric is not None else None
    scored, _ = split_gated(
        "health", findings, kind="biomarker_type", files=held_files, hold_history=False
    )
    findings, gated = split_gated("health", findings, kind="biomarker_type", files=held_files)
    snapshots = await crud.list_health_snapshots(
        session, repo_id, limit=crud.FILE_TREND_SNAPSHOT_WINDOW
    )
    health = {
        "metric": _metric_to_dict(metric, _primary_and_magnitude(scored)) if metric else None,
        # None for a file with no score: rebuilt from findings it would read 10.0.
        "breakdown": (
            _score_breakdown_from_findings(scored)
            if scored and not (metric is not None and metric.score is None)
            else None
        ),
        "findings": [_finding_dict(f, slim=slim) for f in findings],
        "gated": gated,
        "trend": _file_trend_to_dict(file_trend(snapshots, file_path)),
        "signals": _file_signals_to_dict(file_signals(git_meta, degrees)),
    }

    # --- Git history ------------------------------------------------------
    git: dict | None = None
    if git_meta is not None:
        git = _hotspot_from_row(git_meta).model_dump(mode="json")
        git["significant_commits"] = _json_or(git_meta.significant_commits_json, [])
        git["top_authors"] = _json_or(git_meta.top_authors_json, [])
        # Partners in files the repo rules exclude are stale rows, like the
        # excluded nodes the index drops: the partner was recorded before the
        # file was excluded. Filtered with the same spec the dependents list
        # above uses, so the two halves of the git block agree.
        git["co_change_partners"] = [
            partner
            for partner in _json_or(git_meta.co_change_partners_json, [])
            if not node_is_excluded(_partner_path(partner), exclude_spec)
        ]
        # symbol_id -> counted fixes that landed in it. Joined here rather than
        # onto HotspotResponse so the hotspots list does not carry a per-symbol
        # map on every row; only this page has symbols to spend it on.
        git["fix_symbol_counts"] = _json_or(git_meta.fix_symbol_counts_json, {})
        # The blame owner's share of current lines, next to their commit share.
        git["primary_owner_line_pct"] = git_meta.primary_owner_line_pct
        # None when attribution is off for the repository. This view has always
        # named the tier map ``tier_counts``.
        agent = file_attribution_fields(git_meta, attribution_enabled(repo.local_path))
        if agent:
            agent["tier_counts"] = agent.pop("agent_tier_counts")
        git["agent"] = agent or None
        git["first_commit_at"] = (
            git_meta.first_commit_at.isoformat() if git_meta.first_commit_at else None
        )

    # --- Coverage (incl. line-level set for the heatmap) --------------------
    # ``covered_line_count`` is sent in both modes so "N of M lines hit" never
    # has to count the array client-side, which is what forced it to travel.
    coverage_rows = await crud.load_coverage_for_repo(
        session, repo_id, file_paths=[file_path], include_covered_lines=not slim
    )
    coverage: dict | None = None
    if coverage_rows:
        coverage = crud.coverage_row_dict(coverage_rows[0], include_covered_lines=not slim)
        coverage.setdefault("covered_lines", [])
        # The file page shows the source on disk; covered line numbers from
        # another version of it would tint the wrong lines.
        coverage["freshness"] = await file_on_disk_freshness(
            repo.local_path, coverage["ingested_commit_sha"], file_path
        )

    # --- Graph context ------------------------------------------------------
    graph: dict | None = None
    if node is not None:
        assert degrees is not None  # node is not None here, so degrees was loaded
        meta = parse_community_meta(node)
        # Dependencies only. Unfiltered, this served the file's own `defines`
        # edges as "dependencies", so a file depended on its own functions —
        # and since the limit is per direction, a file with more symbols than
        # the limit could return containment rows and none of its real
        # imports. The type filter is what fixed that; the ranked cut inside
        # ``get_graph_edges_for_node`` is what keeps the rows it returns —
        # 40 per direction, so up to 80 — from being an arbitrary window.
        # Both halves are then shown 20 at a time in that order. Most of what
        # the ranking buys *here* is determinism rather than importance: 97.5%
        # of the edge types this filter admits carry confidence 1.0, so on the
        # 2,271 over-cap nodes in the corpus where the kept set moves, only
        # 23% move because of confidence and the rest because of the path
        # tiebreak.
        edges = await crud.get_graph_edges_for_node(
            session,
            repo_id,
            file_path,
            direction="both",
            edge_types=sorted(FILE_DEPENDENCY_EDGE_TYPES),
            limit=40,
            exclude_spec=exclude_spec,
        )
        neighbor_ids = {
            e.source_node_id if e.source_node_id != file_path else e.target_node_id for e in edges
        }
        node_map = await crud.get_graph_nodes_by_ids(session, repo_id, list(neighbor_ids))
        dependents: list[dict] = []
        dependencies: list[dict] = []
        for e in edges:
            inbound = e.target_node_id == file_path
            other_id = e.source_node_id if inbound else e.target_node_id
            other = node_map.get(other_id)
            entry = {
                "node_id": other_id,
                "node_type": other.node_type if other else "file",
                "language": other.language if other else None,
                "edge_type": e.edge_type,
                "imported_names": _json_or(e.imported_names_json, []),
            }
            (dependents if inbound else dependencies).append(entry)
        graph = {
            "language": node.language,
            "is_entry_point": node.is_entry_point,
            "is_test": node.is_test,
            "symbol_count": node.symbol_count,
            "pagerank": round(node.pagerank or 0.0, 6),
            # Counted in SQL. This used to load every file node in the repo
            # through ``get_all_file_metrics`` — a projection-free ``SELECT *``
            # with no limit — and scan the hydrated list in Python, to produce
            # this one integer.
            "pagerank_percentile": await crud.get_pagerank_percentile(
                session, repo_id, node.pagerank or 0.0
            ),
            "in_degree": degrees["in_degree"],
            "out_degree": degrees["out_degree"],
            "community_id": node.community_id,
            "community_label": meta.get("label") or None,
            "dependents": dependents[:20],
            "dependencies": dependencies[:20],
        }

    # --- Symbols + per-function blame ---------------------------------------
    symbol_rows = (
        await session.execute(
            select(*_SYMBOL_COLUMNS)
            .where(WikiSymbol.repository_id == repo_id, WikiSymbol.file_path == file_path)
            .order_by(WikiSymbol.start_line)
        )
    ).all()
    # Skipped outright under ``fields=slim`` — a query the caller cannot read.
    # The *count* still goes on the wire, for the same reason
    # ``covered_line_count`` does: a caller deciding whether the Health tab is
    # worth a round trip cannot tell an empty table from a dropped one, and
    # guessing either way is wrong for some file. One indexed COUNT against
    # ``(repository_id, file_path)``.
    blame_rows: list[Any] = []
    blame_count = 0
    if slim:
        blame_count = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(GitFunctionBlame)
                    .where(
                        GitFunctionBlame.repository_id == repo_id,
                        GitFunctionBlame.file_path == file_path,
                    )
                )
            ).scalar_one()
        )
    else:
        blame_rows = list(await crud.get_git_function_blames(session, repo_id, file_path=file_path))
        blame_count = len(blame_rows)

    # --- Governing decisions + dead code -------------------------------------
    governing = [
        {"id": d.id, "title": d.title, "status": d.status}
        for d in await get_governing_decisions(session, repo_id, file_path)
    ]
    dead_rows = (
        (
            await session.execute(
                select(DeadCodeFinding).where(
                    DeadCodeFinding.repository_id == repo_id,
                    DeadCodeFinding.file_path == file_path,
                    DeadCodeFinding.status == "open",
                    DeadCodeFinding.kind.not_in(excluded_types()),
                    ungated("dead_code", DeadCodeFinding.file_path, DeadCodeFinding.kind),
                )
            )
        )
        .scalars()
        .all()
    )
    dead_code = [
        {
            "id": f.id,
            "kind": f.kind,
            "symbol_name": f.symbol_name,
            "confidence": f.confidence,
            "reason": f.reason,
            "lines": f.lines,
            "safe_to_delete": is_safe(f),
        }
        for f in serve_findings(dead_rows, **cross_repo_cut_inputs(request, repo_id))
    ]

    document_symbols = await load_document_symbols(session, repo_id, repo.local_path, file_path)
    return {
        "file_path": file_path,
        "wiki_page": wiki_page,
        "document_symbols": document_symbols[:DOCUMENT_SYMBOL_LIMIT],
        "document_symbol_count": len(document_symbols),
        "health": health,
        "git": git,
        "coverage": coverage,
        "graph": graph,
        "symbols": [_symbol_slim(s) for s in symbol_rows],
        "function_blame": [_blame_to_dict(b) for b in blame_rows],
        "function_blame_count": blame_count,
        "governing_decisions": governing,
        "dead_code": dead_code,
    }
