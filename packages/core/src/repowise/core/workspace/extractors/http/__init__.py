"""HTTP route contract extraction.

Scans source files for route handler declarations (providers) and HTTP client
calls (consumers). Each framework / client library is an independent *dialect*
module registered in :data:`PROVIDER_DIALECTS` / :data:`CONSUMER_DIALECTS`; the
:class:`HttpExtractor` orchestrator owns only the file walk and dispatch. Adding
a framework means dropping one dialect module and appending it to a registry —
no orchestrator edits. HTTP keeps its own orchestrator rather than the shared
:class:`..dialect.DialectExtractor` because it runs two passes the others do
not: router mounts collected across files, and the index-backed routes and
client calls. Each dialect still runs through :func:`..dialect.run_dialect`,
the one gate and comment check every contract type shares.
"""

from __future__ import annotations

import logging
import os
from functools import cache, partial
from pathlib import Path
from typing import TYPE_CHECKING

from repowise.core.analysis.import_drift import import_resolver
from repowise.core.code_origin import NON_SERVING_ORIGINS, path_origin
from repowise.core.workspace.contracts import ROUTES_UNRESOLVED_STAT

from ..base import ScanContext, select_files
from ..dialect import ContractDialect, read_or_skip, run_dialect, union_extensions
from ..langs import JS_COMPONENTS, PYTHON
from .aiohttp_web import AiohttpWebDialect
from .apex_callouts import ApexCalloutsDialect
from .apex_rest import ApexRestDialect
from .aspnet import AspNetDialect
from .azure_functions import AzureFunctionsDialect
from .csharp_http import CSharpHttpDialect
from .django import DjangoDialect
from .drf import DrfDialect
from .express import ExpressDialect
from .fastapi import FastApiDialect
from .fastify import FastifyDialect
from .file_reads import CallReads, FileReads, MountsOnly, RouteReads, World
from .flask import FlaskDialect
from .go import GoDialect
from .go_clients import GoClientsDialect
from .grape import GrapeDialect
from .hapi import HapiDialect
from .java_clients import JavaClientsDialect, MicroProfileClientsDialect, SpringClientsDialect
from .javalin import JavalinDialect
from .jaxrs import JaxRsDialect
from .js_clients import JsClientsDialect
from .koa import KoaDialect
from .kotlin_clients import KotlinClientsDialect
from .ktor_server import KtorServerDialect
from .laravel import LaravelDialect
from .micronaut import MicronautDialect
from .mounts import merge_mount_maps
from .nestjs import NestDialect
from .next_app import NextAppDialect
from .paths import normalize_http_path
from .php_clients import PhpClientsDialect
from .python_clients import PythonClientsDialect
from .rails_routes import RailsRoutesDialect
from .refit import RefitDialect
from .remix import RemixDialect
from .ruby_clients import RubyClientsDialect
from .rust_axum import RustAxumDialect
from .rust_clients import RustClientsDialect
from .sinatra import SinatraDialect
from .slim import SlimDialect
from .spring import SpringDialect
from .symfony import SymfonyDialect

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from repowise.core.workspace.contracts import Contract
    from repowise.core.workspace.repo_index import IndexedSymbol, RepoIndex

    from ..base import SourceFile

_log = logging.getLogger(__name__)

# Route-declaration recognisers (one framework each).
PROVIDER_DIALECTS: tuple[ContractDialect, ...] = (
    ExpressDialect(),
    NestDialect(),
    FastApiDialect(),
    FlaskDialect(),
    SpringDialect(),
    LaravelDialect(),
    GoDialect(),
    AspNetDialect(),
    RustAxumDialect(),
    DjangoDialect(),
    DrfDialect(),
    AiohttpWebDialect(),
    JaxRsDialect(),
    MicronautDialect(),
    KtorServerDialect(),
    JavalinDialect(),
    NextAppDialect(),
    RemixDialect(),
    ApexRestDialect(),
    AzureFunctionsDialect(),
    FastifyDialect(),
    HapiDialect(),
    KoaDialect(),
    RailsRoutesDialect(),
    SinatraDialect(),
    GrapeDialect(),
    SymfonyDialect(),
    SlimDialect(),
)

# HTTP-client call recognisers (one client/language each).
CONSUMER_DIALECTS: tuple[ContractDialect, ...] = (
    JsClientsDialect(),
    PythonClientsDialect(),
    CSharpHttpDialect(),
    RustClientsDialect(),
    GoClientsDialect(),
    RubyClientsDialect(),
    JavaClientsDialect(),
    KotlinClientsDialect(),
    PhpClientsDialect(),
    ApexCalloutsDialect(),
    SpringClientsDialect(),
    MicroProfileClientsDialect(),
    RefitDialect(),
)


# Provider dialects the index path fully replaces for a file it has parsed.
# Only the Python route regex is superseded today; every other framework still
# runs its dialect, because nothing reads their decorators yet.
_INDEX_BACKED_DIALECTS = frozenset({"fastapi"})

# Consumer dialects whose duplicates the index pass removes. Unlike the
# provider side this supersedes per *contract id*, not per file: the index pass
# reads wrapper calls, while the dialect also reads shapes the index pass does
# not model (``axios.get``), so dropping the dialect wholesale for a file would
# subtract recall from a change made to add it.
_INDEX_BACKED_CONSUMER_DIALECTS = frozenset({"js-clients"})


def _described_symbols(ctx: ScanContext) -> list[IndexedSymbol]:
    """The index's symbols for *ctx*'s file, only when their spans can still
    describe its text; otherwise the dialects are left in charge."""
    from ..from_index import symbols_for_content

    return symbols_for_content(ctx, ctx.content.count("\n") + 1)


def _file_mounts(dialects: tuple[ContractDialect, ...], ctx: ScanContext) -> list[dict[str, str]]:
    """What *ctx*'s file adds to the repo-wide ``router-var -> mount-prefix`` map.

    Any dialect may expose ``collect_mounts(ctx)``: a router mount, where
    an app serves its routes, or a client instance another file imports.
    Results are merged across every file, dropping any key two files
    disagree on (see :func:`merge_mount_maps`).
    """
    out: list[dict[str, str]] = []
    for dialect in dialects:
        collect = getattr(dialect, "collect_mounts", None)
        if collect is None or ctx.suffix not in dialect.extensions:
            continue
        # A collector may gate its repo-wide pass apart from extraction.
        if ctx.has_any(getattr(dialect, "mount_requires", dialect.requires)):
            found = read_or_skip(dialect, collect, ctx)
            if found:
                out.append(found)
    return out


def _mounts_in(
    ctx: ScanContext,
    world: World,
    dialects: tuple[ContractDialect, ...],
    reads: FileReads | MountsOnly | None,
) -> list[dict[str, str]]:
    """*ctx*'s entries from *dialects*, out of *reads* while they stand."""
    collect = partial(_file_mounts, dialects)
    return collect(ctx) if reads is None else reads.mounts(ctx, world, collect)


def _is_component(rel_path: str) -> bool:
    """Whether *rel_path* is a component (``.vue``), which calls routes and serves none."""
    return os.path.splitext(rel_path)[1].lower() in JS_COMPONENTS


def _count(stats: dict[str, int], key: str, found: int) -> None:
    stats[key] = stats.get(key, 0) + found


class HttpExtractor:
    """Extract HTTP route contracts from source files via registered dialects."""

    provider_dialects: tuple[ContractDialect, ...] = PROVIDER_DIALECTS
    consumer_dialects: tuple[ContractDialect, ...] = CONSUMER_DIALECTS

    @classmethod
    def source_extensions(cls) -> frozenset[str]:
        """Every extension this extractor's dialects claim."""
        return union_extensions(cls.provider_dialects + cls.consumer_dialects)

    def extract(
        self,
        repo_path: Path,
        repo_alias: str = "",
        exclude: Callable[[str], bool] | None = None,
        files: Sequence[SourceFile] | None = None,
        repo_index: RepoIndex | None = None,
        stats: dict[str, int] | None = None,
        route_reads: RouteReads | MountsOnly | None = None,
        call_reads: CallReads | MountsOnly | None = None,
    ) -> list[Contract]:
        """Scan all source files in *repo_path* and return Contract instances.

        Files are read once into memory so a first pass can collect repo-wide
        router mounts (``include_router(prefix=...)`` / ``app.use('/x', router)``)
        before the extraction pass stitches them onto each provider route.

        *files* is an already-walked ``(rel_path, suffix, content)`` list from
        the orchestrator's single traversal; None walks the repo directly.
        *repo_index* is the repo's read-only symbol table. A file it has
        symbols for gets its Python routes from the declarations above those
        symbols rather than from the FastAPI text regex, which is what stops a
        route in a comment becoming a contract and an empty path being lost.

        *stats* is an optional out-dict of counters. ``http_consumer_unresolved``
        counts calls to a *confirmed* HTTP wrapper, or through a variable bound
        to an HTTP client instance, whose path argument could not be resolved
        statically — real endpoint calls that were located but cannot be named.
        They are counted rather than dropped, so a recall figure built from
        these contracts states its own denominator.

        :data:`..contracts.ROUTES_UNRESOLVED_STAT` counts the routes located in
        serving code whose full path the source does not settle.

        *route_reads* and *call_reads* hold each file's routes and calls from
        an earlier read; a file whose answers still stand is not read again.
        """
        scanned = select_files(repo_path, self.source_extensions(), exclude, files)
        root = Path(repo_path)
        resolver = cache(partial(import_resolver, root.resolve(), [f[0] for f in scanned]))
        world = World(root, repo_index, resolver)
        context = partial(ScanContext, repo_alias, repo_root=root, imports=world.imported_file)
        route_maps: list[dict[str, str]] = []
        per_file: list[dict[str, str]] = []
        for rel_path, suffix, content in scanned:
            ctx = context(rel_path, suffix, content)
            if not _is_component(rel_path):
                found = _mounts_in(ctx, world, self.provider_dialects, route_reads)
                route_maps += found
                per_file += found
            per_file += _mounts_in(ctx, world, self.consumer_dialects, call_reads)
        mounts = merge_mount_maps(per_file)
        world.set_mounts(mounts, merge_mount_maps(route_maps))

        contracts: list[Contract] = []
        for rel_path, suffix, content in scanned:
            ctx = context(rel_path, suffix, content, mounts, repo_index)
            from_parse, declared, unplaced = (
                ([], [], 0)
                if _is_component(rel_path)
                else self._file_routes(ctx)
                if route_reads is None
                else route_reads.rows(ctx, world, self._file_routes)
            )
            calls_from_parse, called, unresolved = (
                self._file_calls(ctx)
                if call_reads is None
                else call_reads.rows(ctx, world, self._file_calls)
            )
            if stats is not None:
                if unresolved:
                    _count(stats, "http_consumer_unresolved", unresolved)
                if unplaced and path_origin(rel_path) not in NON_SERVING_ORIGINS:
                    _count(stats, ROUTES_UNRESOLVED_STAT, unplaced)
            contracts += [*from_parse, *calls_from_parse, *declared, *called]
        return contracts

    def _file_routes(self, ctx: ScanContext) -> tuple[list[Contract], list[Contract], int]:
        """One file's routes: ``(read from the index, read by the dialects,
        located but left out)``."""
        from ..from_index import extract_http_providers

        symbols = _described_symbols(ctx) if ctx.suffix in PYTHON else []
        # Run the index pass first: it only supersedes the text dialect for
        # a file it actually produced routes for. A file that yielded no
        # decorated symbols (a grammar the parser stumbled on, a route
        # shape the queries do not capture) must not silently delete the
        # routes the regex can still see in the file's text.
        from_parse = (
            extract_http_providers(ctx, symbols, ctx.content.split("\n")) if symbols else []
        )
        declared: list[Contract] = []
        for dialect in self.provider_dialects:
            if from_parse and dialect.name in _INDEX_BACKED_DIALECTS:
                continue  # superseded by the index pass above
            declared.extend(run_dialect(dialect, ctx))
        # Before the client calls are read: they note their own on the same file.
        return from_parse, declared, ctx.unresolved_calls

    def _file_calls(self, ctx: ScanContext) -> tuple[list[Contract], list[Contract], int]:
        """One file's client calls: ``(read from the index, read by the dialects,
        located but unresolved)``."""
        from ..from_index import CONSUMER_INDEX_SUFFIXES
        from .index_clients import extract_consumers

        if not self.consumer_dialects:
            return [], [], 0
        symbols = _described_symbols(ctx) if ctx.suffix in CONSUMER_INDEX_SUFFIXES else []
        # Under the same per-file supersede rule: calls at the
        # sites of wrappers confirmed to reach an HTTP sink.
        from_parse: list[Contract] = []
        unresolved = 0
        if symbols:
            try:
                from_parse, unresolved = extract_consumers(ctx, symbols)
            except Exception:
                _log.warning(
                    "Reading the calls of %s from the index failed", ctx.rel_path, exc_info=True
                )
                ctx.note_failure()
        index_ids = {c.contract_id for c in from_parse}
        called: list[Contract] = []
        for dialect in self.consumer_dialects:
            found = run_dialect(dialect, ctx)
            if index_ids and dialect.name in _INDEX_BACKED_CONSUMER_DIALECTS:
                # Supersede per *contract*, not per file. Dropping the whole
                # dialect for a file the index read would delete anything
                # the index cannot see but the regex can — an ``axios.get``
                # beside a confirmed wrapper, say — which is a silent loss
                # of recall in a change made to increase it. Only the
                # duplicates the index already produced are removed.
                found = [c for c in found if c.contract_id not in index_ids]
            called.extend(found)
        return from_parse, called, unresolved


class HttpRouteExtractor(HttpExtractor):
    """The routes alone, for a caller that keeps no client calls.

    A client call never changes a route: what a consumer dialect records in
    the mount map stands under a key of its own.
    """

    consumer_dialects = ()


__all__ = [
    "CONSUMER_DIALECTS",
    "PROVIDER_DIALECTS",
    "HttpExtractor",
    "HttpRouteExtractor",
    "normalize_http_path",
]
