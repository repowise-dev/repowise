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

from pathlib import Path
from typing import TYPE_CHECKING

from ..base import ScanContext, select_files
from ..dialect import ContractDialect, run_dialect, union_extensions
from ..langs import PYTHON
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
from .spring import SpringDialect

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from repowise.core.workspace.contracts import Contract
    from repowise.core.workspace.repo_index import IndexedSymbol, RepoIndex

    from ..base import SourceFile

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
        """
        scanned = select_files(repo_path, self.source_extensions(), exclude, files)
        root = Path(repo_path)
        per_file: list[dict[str, str]] = []
        for rel_path, suffix, content in scanned:
            per_file += self._file_mounts(
                ScanContext(repo_alias, rel_path, suffix, content, repo_root=root)
            )
        mounts = merge_mount_maps(per_file)

        contracts: list[Contract] = []
        for rel_path, suffix, content in scanned:
            ctx = ScanContext(
                repo_alias, rel_path, suffix, content, mounts, repo_index, repo_root=root
            )
            contracts += self._file_contracts(ctx, stats)
        return contracts

    def _file_mounts(self, ctx: ScanContext) -> list[dict[str, str]]:
        """What *ctx*'s file adds to the repo-wide ``router-var -> mount-prefix`` map.

        Any dialect may expose ``collect_mounts(ctx)``: a router mount, where
        an app serves its routes, or a client instance another file imports.
        Results are merged across every file, dropping any key two files
        disagree on (see :func:`merge_mount_maps`).
        """
        out: list[dict[str, str]] = []
        for dialect in self.provider_dialects + self.consumer_dialects:
            collect = getattr(dialect, "collect_mounts", None)
            if collect is None or ctx.suffix not in dialect.extensions:
                continue
            # A collector may gate its repo-wide pass apart from extraction.
            if ctx.has_any(getattr(dialect, "mount_requires", dialect.requires)):
                found = collect(ctx)
                if found:
                    out.append(found)
        return out

    def _file_contracts(self, ctx: ScanContext, stats: dict[str, int] | None) -> list[Contract]:
        """One file's contracts: the index passes' first, then each dialect's."""
        from ..from_index import CONSUMER_INDEX_SUFFIXES, symbols_for_content

        # Python sits in both sets now, so one test covers the provider
        # pass (which reads the declarations above a span) and the consumer
        # pass (which reads the span itself).
        indexed = ctx.suffix in CONSUMER_INDEX_SUFFIXES
        # Only spans that can still describe this file's text supersede the
        # regex; a missing or overrun entry leaves the dialect in charge.
        symbols = symbols_for_content(ctx, ctx.content.count("\n") + 1) if indexed else []
        from_parse, declared = self._file_routes(ctx, symbols)
        calls_from_parse, called = self._file_calls(ctx, symbols, stats)
        return [*from_parse, *calls_from_parse, *declared, *called]

    def _file_routes(
        self, ctx: ScanContext, symbols: Sequence[IndexedSymbol]
    ) -> tuple[list[Contract], list[Contract]]:
        """One file's routes: ``(read from the index, read by the dialects)``."""
        from ..from_index import extract_http_providers

        # Run the index pass first: it only supersedes the text dialect for
        # a file it actually produced routes for. A file that yielded no
        # decorated symbols (a grammar the parser stumbled on, a route
        # shape the queries do not capture) must not silently delete the
        # routes the regex can still see in the file's text.
        from_parse = (
            extract_http_providers(ctx, symbols, ctx.content.split("\n"))
            if symbols and ctx.suffix in PYTHON
            else []
        )
        declared: list[Contract] = []
        for dialect in self.provider_dialects:
            if from_parse and dialect.name in _INDEX_BACKED_DIALECTS:
                continue  # superseded by the index pass above
            declared.extend(run_dialect(dialect, ctx))
        return from_parse, declared

    def _file_calls(
        self, ctx: ScanContext, symbols: Sequence[IndexedSymbol], stats: dict[str, int] | None
    ) -> tuple[list[Contract], list[Contract]]:
        """One file's client calls: ``(read from the index, read by the dialects)``."""
        from .index_clients import extract_consumers

        # Under the same per-file supersede rule: calls at the
        # sites of wrappers confirmed to reach an HTTP sink.
        from_parse: list[Contract] = []
        if symbols and self.consumer_dialects:
            from_parse, unresolved = extract_consumers(ctx, symbols)
            if stats is not None and unresolved:
                stats["http_consumer_unresolved"] = (
                    stats.get("http_consumer_unresolved", 0) + unresolved
                )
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
        return from_parse, called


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
