"""The HTTP routes of one index run, read once: before pages are planned, not when stored.

The read sees what the run is about to store (its symbols, graph, services and
code origins), so its rows are the ones a read of the stored index gives, and
the route table writes them as they are (``refresh_route_table(read=...)``).
They stay on ``GraphBuilder.held_routes`` and never leave the run.

Where the store keeps rows the run does not have (a file that stopped parsing, a
build file whose reader failed, an edit the update does not cover), the route table
step sees the difference and reads the routes again.

Nothing is held on a resumed or test run, without build units, or when the read
failed. ``GraphBuilder.routes_not_held`` says why, the route table is read from
the store, and pages are planned without routes.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

if TYPE_CHECKING:
    from repowise.core.build_units.services import RepoServices
    from repowise.core.workspace.repo_index import RepoIndex
    from repowise.core.workspace.repo_routes import HeldRoutes

    from .held_files import HeldFiles

logger = structlog.get_logger(__name__)


class RunOrigins(Mapping[str, str]):
    """``code_origin`` of the files a run parsed, as its health pass stores it.

    A run over a graph read back from the store holds no texts: they are read
    from the disk its files were parsed from.
    """

    def __init__(
        self,
        repo_path: Path,
        parsed_files: Iterable[Any],
        source_map: Mapping[str, bytes],
        generated: Iterable[str] = (),
    ) -> None:
        from repowise.core.git_refs import project_name

        self._root = repo_path
        self._project = project_name(repo_path)
        self._files = {pf.file_info.path: pf.file_info for pf in parsed_files}
        self._sources = source_map
        self._read: dict[str, str] = dict.fromkeys(generated, "generated")

    def __getitem__(self, path: str) -> str:
        from repowise.core.code_origin import code_origin
        from repowise.core.copied_code import read_head

        if path not in self._read:
            text = self._sources.get(path)
            self._read[path] = code_origin(
                path,
                read_head(str(self._root / path)) if text is None else text,
                is_test=bool(self._files[path].is_test),
                project=self._project,
                repo_root=self._root,
            )
        return self._read[path]

    def __iter__(self) -> Iterator[str]:
        return iter({**self._files, **self._read})

    def __len__(self) -> int:
        return len({**self._files, **self._read})


def _run_index(
    repo_path: Path,
    graph: Any,
    parsed_files: list[Any],
    source_map: Mapping[str, bytes],
    generated: Iterable[str],
) -> RepoIndex:
    """The index :meth:`RepoIndex._load` will read once the run is stored."""
    from repowise.core.ingestion.symbol_identity import id_holders
    from repowise.core.workspace.repo_index import (
        EXTERNAL_PREFIX,
        ExternalImport,
        IndexedSymbol,
        RepoIndex,
    )

    file_of = {id(sym): pf.file_info.path for pf in parsed_files for sym in pf.symbols}
    symbols = [
        IndexedSymbol(
            symbol_id=sym.id,
            name=sym.name,
            qualified_name=sym.qualified_name,
            kind=sym.kind,
            signature=sym.signature,
            file_path=getattr(sym, "file_path", None) or file_of[id(sym)],
            start_line=sym.start_line,
            end_line=sym.end_line,
            visibility=sym.visibility,
            language=sym.language or "",
        )
        for sym in id_holders(sym for pf in parsed_files for sym in pf.symbols)
    ]
    externals = [
        ExternalImport(
            source,
            target[len(EXTERNAL_PREFIX) :],
            tuple(n for n in data.get("imported_names", ()) if isinstance(n, str)),
        )
        for source, target, data in graph.edges(data=True)
        if data.get("edge_type", "imports") == "imports" and target.startswith(EXTERNAL_PREFIX)
    ]
    return RepoIndex.from_symbols(
        repo_path.name,
        symbols,
        repo_id="",
        origins=RunOrigins(repo_path, parsed_files, source_map, generated),
        externals=externals,
        graph=graph,
    )


async def _read(
    repo_path: Path,
    graph_builder: Any,
    parsed_files: list[Any],
    source_map: Mapping[str, bytes],
    held: HeldFiles | None,
    traversal_stats: Any,
    services: RepoServices,
    *,
    reuse: bool,
) -> HeldRoutes:
    from repowise.core.workspace.repo_routes import (
        HeldRoutes,
        _reads_for_contracts,
        read_routes,
        routes_fingerprint,
    )

    if getattr(graph_builder, "build_units", None) is None:
        raise ValueError("no build units were read")
    index = _run_index(
        repo_path,
        graph_builder.graph(),
        parsed_files,
        source_map,
        getattr(traversal_stats, "generated_files", None) or (),
    )
    reads = _reads_for_contracts(repo_path, reuse=reuse)
    # Taken first, so a config edited during the read is caught when the rows are stored.
    fingerprint = routes_fingerprint(repo_path, services)
    routes = await read_routes(repo_path, index, held, services, reads)
    return HeldRoutes(
        tuple(routes),
        fingerprint,
        reads,
        index_fingerprint=index.fingerprint(),
        origins=index.origins,
        graph_whole=_graph_whole(graph_builder, parsed_files),
    )


def _graph_whole(graph_builder: Any, parsed_files: list[Any]) -> bool:
    """Whether the graph has the Go edges the store will hold, which the mount check reads."""
    from .persist.graph import _graph_is_complete

    has_go = any(pf.file_info.path.endswith(".go") for pf in parsed_files)
    return not has_go or _graph_is_complete(graph_builder, parsed_files)


def _hold_none(graph_builder: Any, reason: str) -> None:
    graph_builder.routes_not_held = reason
    logger.warning("routes_not_held", reason=reason)


async def hold_routes_of_run(run: Any) -> None:
    """Read the routes of a full index (:class:`~._run.state.PipelineRun`) once it is analysed."""
    builder = run.graph_builder
    if run.skip_index and builder.held_routes is not None:
        return  # the stored ones, read back with the graph
    if run.skip_index or run.test_run:
        return _hold_none(builder, "resumed run" if run.skip_index else "test run")
    from repowise.core.build_units.services import services_of_build

    from .held_files import held_by_run

    try:
        builder.held_routes = await _read(
            Path(run.repo_path),
            builder,
            run.parsed_files,
            run.source_map,
            held_by_run(run),
            run.traversal_stats,
            services_of_build(builder),
            reuse=False,
        )
    except Exception as exc:
        _hold_none(builder, repr(exc))


async def hold_routes_of_update(
    repo_path: Any,
    file_diffs: list[Any],
    graph_builder: Any,
    parsed_files: list[Any],
    source_map: Mapping[str, bytes],
) -> None:
    """Read the routes of an update once its graph is built.

    An update that can move no route holds the stored rows, and the route table
    step then skips as it would have.
    """
    from repowise.core.build_units.services import services_of_build

    from .held_files import held_by_build
    from .incremental.routes import moved_paths

    try:
        repo_path = Path(repo_path)
        services = services_of_build(graph_builder)
        stored = await _stored_if_unmoved(repo_path, services, moved_paths(file_diffs))
        graph_builder.held_routes = stored or await _read(
            repo_path,
            graph_builder,
            parsed_files,
            source_map,
            held_by_build(graph_builder, source_map),
            graph_builder.traversal_stats,
            services,
            reuse=True,
        )
    except Exception as exc:
        _hold_none(graph_builder, repr(exc))


async def _stored_if_unmoved(
    repo_path: Path, services: RepoServices, changed_paths: list[str]
) -> HeldRoutes | None:
    """The stored routes, when no changed path can move one; None to read them."""
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_repository_by_path
    from repowise.core.persistence.crud.http_routes import list_http_routes
    from repowise.core.persistence.database import has_db_store, resolve_db_url
    from repowise.core.workspace.repo_routes import (
        HeldRoutes,
        routes_fingerprint,
        routes_relevant,
        update_skips,
    )

    if routes_relevant(changed_paths) or not has_db_store(repo_path):
        return None
    engine = create_engine(resolve_db_url(repo_path))
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            if repo is None:
                return None
            fingerprint = routes_fingerprint(repo_path, services)
            if not await update_skips(session, repo.id, fingerprint, changed_paths):
                return None
            routes = await list_http_routes(session, repo.id)
            return HeldRoutes(tuple(routes), fingerprint, fresh=False)
    finally:
        await engine.dispose()


async def hold_stored_routes(session: Any, repo_id: str, graph_builder: Any) -> None:
    """Hold the stored routes on a builder read back from the store, so pages are
    planned from them as the run that stored them planned.

    An index that never read routes holds none.
    """
    from repowise.core.persistence.crud.build_units import load_build_units
    from repowise.core.persistence.crud.http_routes import (
        list_http_routes,
        stored_routes_fingerprint,
    )
    from repowise.core.workspace.repo_routes import HeldRoutes

    try:
        fingerprint = await stored_routes_fingerprint(session, repo_id)
        if fingerprint is None:
            return
        if getattr(graph_builder, "build_units", None) is None:
            graph_builder.build_units = await load_build_units(session, repo_id)
        routes = await list_http_routes(session, repo_id)
    except Exception as exc:
        return _hold_none(graph_builder, repr(exc))
    graph_builder.held_routes = HeldRoutes(tuple(routes), fingerprint, fresh=False)


def origins_of_build(graph_builder: Any, parsed_files: Iterable[Any]) -> Mapping[str, str]:
    """The origins the run judged its routes by, else those of *parsed_files*."""
    held = getattr(graph_builder, "held_routes", None)
    if held is not None and held.origins is not None:
        return held.origins
    root = getattr(graph_builder, "_repo_path", None)
    if root is None:
        return {}
    return RunOrigins(Path(root), parsed_files, getattr(graph_builder, "_source_map", None) or {})


def routes_to_store(graph_builder: Any) -> HeldRoutes | None:
    """The routes this run read and has yet to store, or None."""
    held = getattr(graph_builder, "held_routes", None)
    return held if held is not None and held.fresh else None
