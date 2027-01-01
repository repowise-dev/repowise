"""Route table and statement-site refresh on an update, see
:mod:`repowise.core.workspace.repo_routes` and :mod:`repowise.core.workspace.statement_sites`."""

from __future__ import annotations

from functools import partial
from typing import Any

from ._common import LogFn, _noop_log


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
        symbols_sink=None if read is None else partial(setattr, graph_builder, "stored_symbols"),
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

    from ..held_routes import routes_to_store

    # Only an update that re-scores every file can move an origin (``fresh_communities``
    # marks it), and judging every file is too slow for each commit.
    routes = routes_to_store(graph_builder)
    rescored = routes is not None and graph_builder.fresh_communities
    origins = routes.origins if rescored else None
    written = await refresh_statement_sites(
        session,
        repo_id,
        repo_path,
        changed_paths=moved_paths(file_diffs),
        held=held,
        graph=graph,
        origins=origins,
    )
    if written is not None:
        if origins is not None:
            graph_builder.origins_read_by["statement_sites"] = origins
        (log or _noop_log)(f"Statement sites refreshed: [cyan]{written}[/cyan]")
    return written
