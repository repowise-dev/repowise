"""Headline figures and index freshness for the multi-repo dashboard.

Backs ``GET /api/repos/summary``: grouped per-repository aggregates read in a
fixed number of queries, plus the indexed-commit versus live-HEAD comparison.
"""

from __future__ import annotations

import contextlib
import functools
from collections.abc import Callable
from typing import Any

from sqlalchemy import and_, case, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.persistence.crud import count_symbols_by_repo, indexed_file
from repowise.core.persistence.crud.analysis.dead_code import production_counts_by_repo
from repowise.core.persistence.crud.tombstoned_pages import live_page
from repowise.core.persistence.models import (
    GitMetadata,
    GraphNode,
    HealthFileMetric,
    HealthSnapshot,
    Page,
)
from repowise.server.mcp_server._meta import read_live_head, resolve_indexed_commit
from repowise.server.schemas import RepoResponse
from repowise.server.services.hotspots import DEFAULT_HELD, shown_hotspot, unscored_held_paths

# One grouped query's answer: ``(repository_id, figures)`` per row.
_Figures = list[tuple[str, dict[str, Any]]]

# ``lookup`` and ``alias`` of a repository's dead-code cross-repo cut, by its id.
_CutFor = Callable[[str], dict[str, Any]]


def _fresh_case(column: Any, value: Any) -> Any:
    """Portable conditional count: ``FILTER (WHERE ...)`` needs SQLite 3.30+."""
    return func.coalesce(func.sum(case((column == value, 1), else_=0)), 0)


async def _file_figures(session: AsyncSession) -> _Figures:
    # `graph_nodes` also holds symbol and import-target rows; `indexed_file` is
    # the population `crud.count_files` counts.
    result = await session.execute(
        select(
            GraphNode.repository_id,
            func.count(GraphNode.id),
            _fresh_case(GraphNode.is_entry_point, True),
        )
        .where(indexed_file())
        .group_by(GraphNode.repository_id)
    )
    return [
        (repo_id, {"file_count": int(files or 0), "entry_point_count": int(entries or 0)})
        for repo_id, files, entries in result.all()
    ]


async def _symbol_figures(session: AsyncSession) -> _Figures:
    counts = await count_symbols_by_repo(session)
    return [(repo_id, {"symbol_count": n}) for repo_id, n in counts.items()]


async def _page_figures(session: AsyncSession) -> _Figures:
    # Documentation pages and the fresh subset, over the pages the wiki holds
    # (the Docs tree's and Overview's population). Never selects `content`.
    result = await session.execute(
        select(
            Page.repository_id,
            func.count(Page.id),
            _fresh_case(Page.freshness_status, "fresh"),
        )
        .where(live_page())
        .group_by(Page.repository_id)
    )
    return [
        (repo_id, {"doc_page_count": int(pages or 0), "doc_fresh_page_count": int(fresh or 0)})
        for repo_id, pages, fresh in result.all()
    ]


async def _dead_export_figures(session: AsyncSession, cut_for: _CutFor | None = None) -> _Figures:
    # Open unused exports in production code: the one dead-code figure the
    # dashboard quotes, counted as the Dead code page counts it.
    counts = await production_counts_by_repo(session, ("unused_export",), cut_for=cut_for)
    return [(repo_id, {"dead_export_count": n}) for repo_id, n in counts.items()]


async def _hotspot_figures(session: AsyncSession) -> _Figures:
    # Hotspots in the Code Health list's scope (services.hotspots.count_hotspots),
    # and the tracked-file denominator they are meaningful against.
    g, h = GitMetadata, HealthFileMetric
    result = await session.execute(
        select(g.repository_id, func.count(g.id), _fresh_case(shown_hotspot(), True))
        .outerjoin(h, and_(h.repository_id == g.repository_id, h.file_path == g.file_path))
        .group_by(g.repository_id)
    )
    # The grouped count reads a file with no health row as production; take off
    # each repository's no-row hotspots whose path reads as a held origin.
    skipped = await unscored_held_paths(session, DEFAULT_HELD)
    return [
        (
            repo_id,
            {
                "tracked_file_count": int(tracked or 0),
                "hotspot_count": int(hotspots or 0) - len(skipped.get(repo_id, ())),
            },
        )
        for repo_id, tracked, hotspots in result.all()
    ]


def _rounded(score: Any) -> float | None:
    return round(float(score), 2) if score is not None else None


async def _health_figures(session: AsyncSession) -> _Figures:
    # Latest snapshot per repo, scalar columns only: a row's per-file JSON is
    # large. Reduced in Python because retention keeps tens of rows per repo and
    # window syntax differs across the two backends.
    result = await session.execute(
        select(
            HealthSnapshot.repository_id,
            HealthSnapshot.taken_at,
            HealthSnapshot.average_health,
            HealthSnapshot.hotspot_health,
        ).order_by(HealthSnapshot.taken_at.asc(), HealthSnapshot.id.asc())
    )
    # Ascending order means the last write per repo wins.
    return [
        (
            repo_id,
            {
                "average_health": _rounded(average),
                "hotspot_health": _rounded(hotspot),
                "health_taken_at": taken_at,
            },
        )
        for repo_id, taken_at, average, hotspot in result.all()
    ]


_SECTIONS = (
    _file_figures,
    _symbol_figures,
    _page_figures,
    _hotspot_figures,
    _health_figures,
)


async def _summary_rows_for(
    session: AsyncSession, cut_for: _CutFor | None = None
) -> dict[str, dict[str, Any]]:
    """Headline figures for every repo in one database: one grouped query per section.

    A missing table (never analysed, older store) zeroes that section instead of
    failing the dashboard, the same contract as ``routers/stats.py``.
    """
    out: dict[str, dict[str, Any]] = {}
    for section in (*_SECTIONS, functools.partial(_dead_export_figures, cut_for=cut_for)):
        with contextlib.suppress(SQLAlchemyError):
            for repo_id, figures in await section(session):
                out.setdefault(repo_id, {}).update(figures)
    return out


def _short(sha: str | None) -> str | None:
    return sha[:12] if sha else None


def index_freshness(
    local_path: str | None, head_commit: str | None = None
) -> tuple[str | None, str | None, bool | None]:
    """(indexed commit, live HEAD, is the index behind) for one checkout.

    Plain file reads, no git subprocess, so it is cheap per repo. ``index_behind``
    is ``None`` when either side is unknown, so "current" and "could not tell"
    stay distinct. The dashboard and the workspace overview both read it, so
    one repository is never current on one and behind on the other.
    """
    if not local_path:
        return None, None, None
    indexed = resolve_indexed_commit(head_commit, local_path)
    live = read_live_head(local_path)
    behind = indexed != live if indexed and live else None
    return _short(indexed), _short(live), behind


def _freshness_for(repo: RepoResponse) -> tuple[str | None, str | None, bool | None]:
    """:func:`index_freshness` for one registered repository row."""
    return index_freshness(repo.local_path, repo.head_commit)
