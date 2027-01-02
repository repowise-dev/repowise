"""A repository's HTTP routes, stored with every index: the ``http_routes`` table.

Each row is one route a framework registers in the repo: method, path
template, framework, where it is registered, and the function that handles it.
The routes come from the HTTP contract extractor's provider pass (the same
dialects, mounts and ``code_origin`` rule as ``contracts.in_repo``), so this
adds no route recognition of its own. This reads HTTP providers only, matches
nothing and writes no ``contracts.json``.

The handler is the one the contract is bound to (:mod:`.route_handlers`): the
function the registration names (``ArticleFeed``, ``user.list``) or the one a
decorator or annotation sits on. An inline handler (``app.get('/', function
(req, res) {...})``) leaves it empty, and the row's file and line are where
that handler is.

:func:`refresh_route_table` is the one entry point the CLI and the hosted
indexer call, with their own session. On an update it re-reads only when a
changed path can hold a route, or when the stored rows were read by another
version of the extractors.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections import ChainMap
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from repowise.core.build_units.services import NO_SERVICES, RepoServices, load_repo_services

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract
    from repowise.core.workspace.extractors.http.file_reads import (
        CallReads,
        MapCallReads,
        MapRouteReads,
        RouteReads,
    )
    from repowise.core.workspace.repo_index import RepoIndex, StoredSymbols

_log = logging.getLogger("repowise.workspace.repo_routes")

#: Bumped when this module changes what a row holds; the contracts version
#: covers the extractors underneath (see :func:`routes_fingerprint`).
ROUTE_TABLE_VERSION = 1


@dataclass(frozen=True)
class Route:
    """One stored route.

    ``path`` is the normalized template the contract matcher compares
    (``/users/{param}``), with any mount prefix the extractor could stitch on.
    ``handler`` is the expression the registration names, as written;
    ``handler_symbol_id`` the ``wiki_symbols`` id it resolves to, or None when
    the handler is inline or cannot be resolved without guessing.
    """

    method: str
    path: str
    framework: str
    file_path: str
    line: int
    handler_symbol_id: str | None = None
    handler: str | None = None
    service: str | None = None

    @property
    def key(self) -> tuple[str, str, str, int]:
        return (self.method, self.path, self.file_path, self.line)


@dataclass(frozen=True)
class HeldRoutes:
    """The routes of one index run, read before they are stored."""

    routes: tuple[Route, ...]
    #: :func:`routes_fingerprint` of the read.
    fingerprint: str
    #: What the read leaves for the repo's contracts, saved with the rows.
    reads: RouteReads | None = None
    #: What each file mounts for its client calls, saved with *reads* for the repo's contracts:
    #: filled by whoever reads the calls of this run first. None when an earlier run left some.
    calls: CallReads | None = None
    #: False when an update found nothing that can move a route, and these are the stored rows.
    fresh: bool = True
    #: :meth:`RepoIndex.fingerprint` of the index a run read against.
    index_fingerprint: str = ""
    #: ``code_origin`` by path as that index judged it, for a second read to judge alike.
    origins: Mapping[str, str] | None = None
    #: False when the run's graph lacks edges the store keeps, which the Go mount check reads.
    graph_whole: bool = True


def routes_from_contracts(contracts: Iterable[Contract]) -> list[Route]:
    """The route rows of *contracts*' HTTP providers, with the handler each is bound to.

    One row per (method, path, file, line), in file and line order.
    """
    rows: dict[tuple[str, str, str, int], Route] = {}
    for c in contracts:
        if c.contract_type != "http" or c.role != "provider" or c.line is None:
            continue
        meta = c.meta or {}
        method, path = meta.get("method"), meta.get("path")
        if not method or not path:
            continue
        route = Route(
            method=str(method),
            path=str(path),
            framework=str(meta.get("framework") or ""),
            file_path=c.file_path,
            line=c.line,
            handler_symbol_id=c.symbol_id,
            handler=meta.get("handler"),
            service=c.service,
        )
        rows.setdefault(route.key, route)
    return sorted(rows.values(), key=lambda r: (r.file_path, r.line, r.method, r.path))


# ---------------------------------------------------------------------------
# Reading the repo and storing the table
# ---------------------------------------------------------------------------


def _route_config() -> Any:
    """HTTP only: the route table needs no gRPC, socket, topic or data reads."""
    from .config import ContractConfig

    return ContractConfig(
        detect_grpc=False,
        detect_socket=False,
        detect_topics=False,
        detect_data=False,
        detect_code_api=False,
    )


def routes_fingerprint(
    repo_path: Path, services: RepoServices = NO_SERVICES, graph: str | None = None
) -> str:
    """What the stored rows were read with: extractor versions, the analyzer's for its code
    origins, the repo's excludes and services, and the code that built the *graph* their
    handlers were found in (``graph_fingerprint()`` of it)."""
    from repowise.core.analysis.health.version import HEALTH_ANALYZER_VERSION

    from .contracts import CONTRACTS_VERSION
    from .repo_contracts import _repo_exclude_patterns

    raw = json.dumps(
        [
            ROUTE_TABLE_VERSION,
            CONTRACTS_VERSION,
            HEALTH_ANALYZER_VERSION,
            _repo_exclude_patterns(repo_path),
            services.fingerprint(),
            graph,
        ]
    ).encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def routes_relevant(paths: Iterable[str]) -> bool:
    """Whether any of *paths* can change the route table (a false yes costs one read).

    ``.gitattributes`` can: it marks folders vendored or generated.
    """
    from .repo_contracts import _Relevance

    relevant = _Relevance(_route_config())
    return any(PurePosixPath(p).name == ".gitattributes" or relevant(p) for p in paths)


async def read_routes(
    repo_path: Path,
    index: RepoIndex | None,
    held: Mapping[str, bytes | None] | None = None,
    services: RepoServices = NO_SERVICES,
    route_reads: RouteReads | None = None,
) -> list[Route]:
    """Every route *repo_path* registers, handlers resolved in *index*.

    *held* is every file an index just walked with its bytes, where it has
    them; None walks the repo. *services* names the service each route is in.
    *route_reads* takes each file's routes as read, for the contracts of the same
    index (see :mod:`.extractors.http.file_reads`).

    Raises on an extractor failure; nothing is written here.
    """
    from .code_api import CodeSurface
    from .contracts import _extract_one_repo, _RepoExtraction
    from .extractors.base import make_exclude_predicate
    from .extractors.masstransit import MessageTypeIndex
    from .repo_contracts import _repo_exclude_patterns, _with_repo_excludes
    from .repo_index import WorkspaceIndex

    repo_path = Path(repo_path).resolve()
    alias = repo_path.name
    config = _route_config()
    exclude = _with_repo_excludes(
        make_exclude_predicate(tuple(config.exclude_globs)), _repo_exclude_patterns(repo_path)
    )
    extraction = _RepoExtraction(
        contract_config=config,
        exclude=exclude,
        code_surface=CodeSurface(),
        message_types=MessageTypeIndex(),
        services_by_repo={alias: services},
        # Not closed here: the index belongs to the caller's session.
        workspace_index=WorkspaceIndex({alias: index} if index is not None else {}),
        routes_only=True,
        held=held,
        route_reads=route_reads,
    )
    contracts, _stats = await _extract_one_repo(extraction, alias, repo_path)
    return routes_from_contracts(contracts)


def _reads_for_contracts(repo_path: Path, *, reuse: bool) -> RouteReads | None:
    """Where this read leaves each file's routes, when the repo's contracts will read them next.
    With *reuse*, a file whose routes still stand is not read here either."""
    from .config import in_repo_contracts_on
    from .extractors.http.file_reads import RouteReads

    return (
        RouteReads(repo_path / ".repowise", reuse=reuse)
        if in_repo_contracts_on(repo_path)
        else None
    )


def _calls_for_contracts(repo_path: Path) -> CallReads | None:
    """Where a full index leaves what it reads of the client calls, when the repo's contracts
    will read them next and no earlier run left them more."""
    from .config import in_repo_contracts_on
    from .extractors.http.file_reads import CallReads

    cache_dir = repo_path / ".repowise"
    if not in_repo_contracts_on(repo_path) or (cache_dir / CallReads.filename).exists():
        return None
    return CallReads(cache_dir)


def map_reads(repo_path: Path, held: HeldRoutes | None) -> tuple[MapRouteReads, MapCallReads]:
    """Each file's routes and calls as the system map last read them.

    What a file mounts is taken from this run's read of it, or else the last one's, in a
    repo that keeps contracts."""
    from .config import in_repo_contracts_on
    from .extractors.http.file_reads import CallReads, MapCallReads, MapRouteReads, RouteReads

    cache_dir = repo_path / ".repowise"
    routes: RouteReads | None = None
    calls: CallReads | None = None
    if in_repo_contracts_on(repo_path):
        routes = (held and held.reads) or RouteReads(cache_dir)
        calls = (held and held.calls) or CallReads(cache_dir)
    return MapRouteReads(cache_dir, lender=routes), MapCallReads(cache_dir, lender=calls)


async def update_skips(
    session: Any, repo_id: str, fingerprint: str, changed_paths: Iterable[str]
) -> bool:
    """Whether the stored rows stand after an update of *changed_paths*."""
    from repowise.core.persistence.crud.http_routes import stored_routes_fingerprint

    stored = await stored_routes_fingerprint(session, repo_id)
    return stored == fingerprint and not routes_relevant(changed_paths)


async def _stored_services(session: Any, repo_id: str) -> RepoServices:
    """The stored index's services; its routes' own for one written before units were stored."""
    from repowise.core.persistence.crud.http_routes import list_http_routes

    services = await load_repo_services(session, repo_id)
    if services is None:
        stored_routes = await list_http_routes(session, repo_id)
        services = RepoServices.from_paths({r.service for r in stored_routes if r.service})
    return services


async def _load_index(session: Any, repo_id: str, repo_path: Path) -> RepoIndex:
    from .repo_index import RepoIndex

    index = RepoIndex(repo_path.name, repo_path.resolve(), session, None, repo_id=repo_id)
    await index._load(repo_id)
    return index


async def _judge_like(index: RepoIndex, origins: Mapping[str, str]) -> None:
    """Give the stored *index* the run's *origins*, newer than its own, and its own for a
    file the run did not parse."""
    from repowise.core.evidence.ingest import load_origins

    stored = await load_origins(index.session, index.repo_id, index.files())
    index._origins = ChainMap(origins, stored)  # type: ignore[arg-type]


async def _read_stored_index(
    session: Any,
    repo_id: str,
    repo_path: Path,
    services: RepoServices,
    fingerprint: str,
    changed_paths: Iterable[str] | None,
    held: Mapping[str, bytes | None] | None,
    index: RepoIndex | None = None,
) -> HeldRoutes | None:
    """Read the routes against the stored index (*index*, or loaded here); None when
    the update can skip it."""
    if changed_paths is not None and await update_skips(
        session, repo_id, fingerprint, changed_paths
    ):
        return None
    index = index or await _load_index(session, repo_id, repo_path)
    reads = _reads_for_contracts(repo_path, reuse=changed_paths is not None)
    routes = await read_routes(repo_path, index, held, services, reads)
    return HeldRoutes(tuple(routes), fingerprint, reads)


async def refresh_route_table(
    session: Any,
    repo_id: str,
    repo_path: Path | str,
    *,
    changed_paths: Iterable[str] | None = None,
    held: Mapping[str, bytes | None] | None = None,
    read: HeldRoutes | None = None,
    graph: str | None = None,
    symbols_sink: Callable[[StoredSymbols | None], None] | None = None,
) -> int | None:
    """Re-read *repo_path*'s routes into ``http_routes``; returns the rows written.

    *changed_paths* None (an init) always reads. Given (an update), it reads
    only when one of them can hold a route or the stored rows were read with
    another fingerprint (an empty list reads on a fingerprint change alone),
    and returns None when it skipped. A missing checkout reads nothing. A
    failed read is logged, keeps the stored rows and clears the stamp so the
    next update reads again (None too). The write is one savepoint: a database
    error leaves the rows as they were and is the caller's. *held* is
    :func:`read_routes`'s. *read* is what this run already read, from the files and
    symbols it stores: its rows are written with no second read, unless the services,
    excludes, symbols or edges they were read with are not the stored ones.
    *graph* names the code that built the graph, for a run that just stored one. A
    caller without one leaves it out: the store then says, so that rows read while a
    rebuild is still owed are read again after it. *symbols_sink* gets the symbols the
    check of *read* loaded, for a later step of the run to take over.
    """
    from repowise.core.persistence.crud.http_routes import (
        replace_http_routes,
        stamp_routes_fingerprint,
    )
    from repowise.core.pipeline.persist.graph import graph_code_in_store

    repo_path = Path(repo_path)
    if not repo_path.is_dir():
        return None
    try:
        services = await _stored_services(session, repo_id)
        fingerprint = routes_fingerprint(
            repo_path, services, graph or await graph_code_in_store(session, repo_id, repo_path)
        )
        index = None
        if read is not None:
            index = await _load_index(session, repo_id, repo_path)
            if symbols_sink is not None:
                symbols_sink(index.stored_symbols())
        if (
            read is None
            or read.fingerprint != fingerprint
            or not read.graph_whole
            or read.index_fingerprint != index.fingerprint()
        ):
            if read is not None and read.origins is not None:
                await _judge_like(index, read.origins)
            read = await _read_stored_index(
                session, repo_id, repo_path, services, fingerprint, changed_paths, held, index
            )
        if read is None:
            return None
        if read.reads is not None:
            await asyncio.to_thread(read.reads.save)
        if read.calls is not None:
            await asyncio.to_thread(read.calls.save)
    except Exception as exc:
        _log.warning("route table not refreshed: %r", exc)
        async with session.begin_nested():
            await stamp_routes_fingerprint(session, repo_id, None)
        return None
    try:
        async with session.begin_nested():
            await replace_http_routes(session, repo_id, read.routes, read.fingerprint)
    except Exception:
        # The savepoint put the old rows and their stamp back; clear the stamp
        # so the next update reads again rather than trusting them.
        async with session.begin_nested():
            await stamp_routes_fingerprint(session, repo_id, None)
        raise
    return len(read.routes)


__all__ = [
    "ROUTE_TABLE_VERSION",
    "HeldRoutes",
    "Route",
    "map_reads",
    "read_routes",
    "refresh_route_table",
    "routes_fingerprint",
    "routes_from_contracts",
    "routes_relevant",
    "update_skips",
]
