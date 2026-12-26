"""Route table and statement-site refresh on an update, see
:mod:`repowise.core.workspace.repo_routes` and :mod:`repowise.core.workspace.statement_sites`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import structlog

from ._common import LogFn, _noop_log

log = structlog.get_logger(__name__)


def moved_paths(file_diffs: list | None) -> list[str]:
    """Every path of an update's diff, a rename's old path included: a route file
    that left must drop its rows."""
    return [p for fd in file_diffs or [] for p in (fd.path, getattr(fd, "old_path", None)) if p]


async def refresh_routes(
    session: Any,
    repo_id: str,
    repo_path: Any,
    file_diffs: list | None,
    *,
    log: LogFn | None = None,
    held: dict[str, bytes | None] | None = None,
    graph_builder: Any = None,
    graph: str | None = None,
) -> int | None:
    """Store the routes *graph_builder* holds (:mod:`..held_routes`), else re-read
    the repo's when this update's diff can move one.

    *held* is :mod:`..held_files`'s, for an update that just walked the repo, and
    *graph* the code of the graph it stored (``PersistRun.graph_code``).
    Returns the rows written, or None when the read was skipped or failed.
    """
    from repowise.core.workspace.repo_routes import refresh_route_table

    from ..held_routes import routes_to_store

    read = routes_to_store(graph_builder)
    written = await refresh_route_table(
        session,
        repo_id,
        repo_path,
        changed_paths=moved_paths(file_diffs),
        held=held,
        read=read,
        graph=graph,
    )
    if written is not None:
        if read is not None:
            graph_builder.origins_read_by["http_routes"] = read.origins
        (log or _noop_log)(f"Routes refreshed: [cyan]{written}[/cyan]")
    return written


async def refresh_sites(
    session: Any,
    repo_id: str,
    repo_path: Any,
    file_diffs: list | None,
    *,
    log: LogFn | None = None,
    held: dict[str, bytes | None] | None = None,
    graph_builder: Any = None,
    graph: str | None = None,
) -> int | None:
    """Re-read the repo's statement sites when this update's diff can move one
    (see :mod:`repowise.core.workspace.statement_sites`). *held*, *graph_builder*
    and *graph* as in :func:`refresh_routes`."""
    from repowise.core.workspace.statement_sites import refresh_statement_sites

    origins = _moved_origins(graph_builder)
    written = await refresh_statement_sites(
        session,
        repo_id,
        repo_path,
        changed_paths=moved_paths(file_diffs),
        held=held,
        graph=graph,
        origins=origins,
        ahead=getattr(graph_builder, "sites_ahead", None),
    )
    if written is not None:
        if origins is not None:
            graph_builder.origins_read_by["statement_sites"] = origins
        (log or _noop_log)(f"Statement sites refreshed: [cyan]{written}[/cyan]")
    return written


def _moved_origins(graph_builder: Any) -> dict[str, str] | None:
    """The code origins of a run that has yet to store them, or None."""
    from ..held_routes import routes_to_store

    # Only an update that re-scores every file can move an origin (``fresh_communities``
    # marks it), and judging every file is too slow for each commit.
    routes = routes_to_store(graph_builder)
    return routes.origins if routes is not None and graph_builder.fresh_communities else None


async def begin_sites(
    repo_path: Any, file_diffs: list | None, graph_builder: Any, source_map: Any
) -> None:
    """Start the read :func:`refresh_sites` will need in a process beside the run, when
    it is worth one. Best effort: that step reads what this did not.

    The caller ends it with :func:`end_sites`, however the run goes.
    """
    from repowise.core.ingestion.graph_fingerprint import graph_fingerprint
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_repository_by_path
    from repowise.core.persistence.database import resolve_db_url
    from repowise.core.workspace.statement_sites import read_ahead

    from ..held_files import held_by_build
    from .loaders import _has_store

    held = held_by_build(graph_builder, source_map)
    if held is None or not _has_store(repo_path):
        return
    calls = (
        (source, target, data.get("confidence", 1.0), json.dumps(data.get("call_lines", [])))
        for source, target, data in graph_builder.graph().edges(data=True)
        if data.get("edge_type") == "calls"
    )
    engine = create_engine(resolve_db_url(repo_path))
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            if repo is not None:
                graph_builder.sites_ahead = await read_ahead(
                    session,
                    repo.id,
                    Path(repo_path),
                    changed_paths=moved_paths(file_diffs),
                    held=held,
                    calls=calls,
                    graph=graph_fingerprint(),
                    origins=_moved_origins(graph_builder),
                )
    except Exception as exc:
        log.debug("sites_not_read_ahead", error=str(exc))
    finally:
        await engine.dispose()


def end_sites(graph_builder: Any) -> None:
    """End the process of :func:`begin_sites`, if one still runs."""
    ahead = getattr(graph_builder, "sites_ahead", None)
    if ahead is not None:
        graph_builder.sites_ahead = None
        ahead.stop()
