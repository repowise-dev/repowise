"""The file pages at either end of a link an update adds or drops: each names the other file."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from repowise.core.ingestion.models import NON_CODE_EDGE_TYPES

from ._common import logger
from .changes import (
    SHORT_GRAPH,
    FileLink,
    GraphDelta,
    files_with_moved_links,
    files_with_unstored_links,
)
from .loaders import _has_store


async def files_of_moved_links(
    repo_path: Any, graph_builder: Any, parsed_files: Collection[Any]
) -> set[str] | None:
    """The indexed files at either end of a link that moved; ``None`` when nothing tells.

    Ask before the graph is stored: without a comparison of its own, the build's links
    are held against the store's.
    """
    delta = getattr(graph_builder, "graph_delta", None)
    if isinstance(delta, GraphDelta):
        moved = files_with_moved_links(delta)
    elif getattr(delta, "reason", None) == SHORT_GRAPH:
        return None  # The links the graph lacks would look dropped.
    elif (stored := await _stored_file_links(repo_path)) is not None:
        moved = files_with_unstored_links(graph_builder.graph(), stored)
    else:
        return None
    return moved & {pf.file_info.path for pf in parsed_files}


async def leave_moved_links_stale(
    repo_path: Any,
    graph_builder: Any,
    parsed_files: Collection[Any],
    *,
    rendered: Collection[str] = (),
) -> None:
    """Mark the file pages whose links moved stale, but for those this run renders."""
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_repository_by_path
    from repowise.core.persistence.database import resolve_db_url
    from repowise.core.pipeline.persist import mark_stale_pages

    moved = await files_of_moved_links(repo_path, graph_builder, parsed_files)
    if not moved or not (left := moved.difference(rendered)):
        return
    engine = create_engine(resolve_db_url(repo_path))
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            if repo is not None:
                await mark_stale_pages(session, repo.id, sorted(left))
    finally:
        await engine.dispose()


async def _stored_file_links(repo_path: Any) -> set[FileLink] | None:
    """The store's file-to-file code edges; ``None`` unread, or when the store holds no graph."""
    from sqlalchemy import select

    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_repository_by_path
    from repowise.core.persistence.database import resolve_db_url
    from repowise.core.persistence.models import GraphEdge

    engine = None
    try:
        if not _has_store(repo_path):
            return None
        engine = create_engine(resolve_db_url(repo_path))
        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            if repo is None:
                return None
            rows = await session.execute(
                select(
                    GraphEdge.source_node_id,
                    GraphEdge.target_node_id,
                    GraphEdge.edge_type,
                    GraphEdge.hint_source,
                ).where(
                    GraphEdge.repository_id == repo.id,
                    GraphEdge.edge_type.not_in(sorted(NON_CODE_EDGE_TYPES)),
                    GraphEdge.source_node_id.not_like("%::%"),
                    GraphEdge.target_node_id.not_like("%::%"),
                )
            )
            links = {tuple(row) for row in rows}
            if not links and await _edges_lost(session, repo.id):
                return None  # Every link of the build would look new.
            return links
    except Exception as exc:
        logger.debug("stored_links_unread", error=str(exc))
        return None
    finally:
        if engine is not None:
            await engine.dispose()


async def _edges_lost(session: Any, repo_id: str) -> bool:
    """Whether the store holds no edge though it should: a symbol has one from its file.

    Ceiling: in a repository without a symbol nothing tells the two apart. It reads as
    never linked, so a lost graph marks its pages stale rather than miss a first import.
    """
    from sqlalchemy import select

    from repowise.core.persistence.models import GraphEdge, GraphNode

    edge = select(GraphEdge.id).where(GraphEdge.repository_id == repo_id).limit(1)
    if await session.scalar(edge) is not None:
        return False
    kinds = select(GraphNode.node_type).where(GraphNode.repository_id == repo_id).distinct()
    return set(await session.scalars(kinds)) != {"file"}
