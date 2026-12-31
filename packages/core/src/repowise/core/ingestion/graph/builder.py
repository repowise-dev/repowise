"""GraphBuilder — constructs the directed dependency graph from ParsedFiles.

This module holds the structural core (node/edge construction, import
resolution driver, lifecycle). Metrics, edge augmentation, resolution passes,
and serialisation are provided by mixins in sibling modules to keep every
file under the project's 400-line ceiling.
"""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path, PurePosixPath
from typing import Any

import networkx as nx
import structlog

from ...analysis.public_api import stamp_public_api
from ...build_units import BuildUnitIndex
from ...cancellation import check_cancelled
from ...pipeline.progress import emit_warning
from ..build_reads import paths_inside, recording_opens
from ..cohesion import (
    MODULE_DECLARATION_HINT,
    SAME_PACKAGE_HINT,
    TEMPLATE_PATH_HINT,
    UNIT_FANOUT_LANGUAGES,
    withdraw_weak_hint,
)
from ..external_calls import ExternalCallSite
from ..languages.apex_namespace import spell_apex_names
from ..languages.godot_project import script_symbol_id
from ..languages.pascal_names import spell_pascal_names
from ..languages.python_modules import dotted_module_for
from ..models import GlobImport, Import, ParsedFile, combine_load_kinds, share_names
from ..nested_identity import owners_by_id
from ..resolution_containment import Failure, failure_summary, resolve_contained
from ..resolvers import ResolverContext
from ..resolvers.cpp_workspace import _INDEX_KEY as CPP_INDEX_KEY
from ..resolvers.go import read_go_module_path, read_go_modules
from ..resolvers.go_workspace import cached_go_index, go_package_files
from ..resolvers.jvm_workspace import _INDEX_KEY as JVM_INDEX_KEY
from ..resolvers.ruby_rails import get_or_build_rails_index
from ..resolvers.typescript import detect_platform_files, resolve_template_path
from ..symbol_identity import (
    MODULE_SYMBOL_NAME,
    module_symbol_id,
    takes_shared_id,
)
from ..type_ref_resolution import resolve_type_refs
from ._edges import EdgesMixin
from ._import_targets import resolve_import_targets
from ._metrics import MetricsMixin
from ._passes import FRAMEWORK, PASSES, REGISTRATIONS, BuildMode, BuildRun, Reach
from ._rehydrate import RehydrateMixin
from ._resolvers import ResolveMixin
from ._scoped import ScopedBuildMixin
from ._serialize import SerializeMixin
from ._stem import build_stem_map

log = structlog.get_logger(__name__)

def _clear_resolved_imports(parsed: ParsedFile) -> None:
    """Undo what a raising import resolution may have written onto *parsed*."""
    for imp in parsed.imports:
        imp.resolved_file = None
        for binding in imp.bindings:
            binding.source_file = None


def _merge_load_kind(data: dict[str, Any], imp: Import) -> None:
    """Fold one more import into an edge's ``type_only`` / ``deferred`` /
    ``guarded`` marks, by :func:`~repowise.core.ingestion.models.combine_load_kinds`
    (one unguarded load-time import makes the edge a runtime one). ``deferred``
    and ``guarded`` are stored only when true."""
    edge = (bool(data.get("type_only")), bool(data.get("deferred")), bool(data.get("guarded")))
    kind = (imp.type_only, imp.deferred, imp.guarded)
    data["type_only"], *lazy = combine_load_kinds(edge, kind)
    for key, value in zip(("deferred", "guarded"), lazy, strict=True):
        if value:
            data[key] = True
        else:
            data.pop(key, None)


class GraphBuilder(
    MetricsMixin, ResolveMixin, EdgesMixin, SerializeMixin, RehydrateMixin, ScopedBuildMixin
):
    """Build a dependency graph from a collection of ParsedFile objects.

    Usage::

        builder = GraphBuilder()
        for parsed in parsed_files:
            builder.add_file(parsed)
        graph = builder.build()
        pr = builder.pagerank()
    """

    def __init__(
        self,
        repo_path: Path | str | None = None,
        *,
        exclude_patterns: list[str] | None = None,
        centrality_cache_dir: Path | str | None = None,
        head_commit: str | None = None,
        include_submodules: bool = False,
        include_nested_repos: bool = False,
    ) -> None:
        self._graph: nx.DiGraph = nx.DiGraph()
        self._parsed_files: dict[str, ParsedFile] = {}  # path → ParsedFile
        # Raw source bytes the caller already read, keyed like _parsed_files.
        # Populated via ``set_source_map`` before ``build()``; the language
        # warmups that scan file text read it instead of re-opening every
        # file. Empty means "not supplied": every reader falls back to disk.
        self._source_map: dict[str, bytes] = {}
        # Launcher names the traverser read from pyproject.toml; set by the
        # pipelines that walk the repo, empty for a builder fed files directly.
        self.console_scripts: frozenset[str] = frozenset()
        self._pytest_roots: Any | None = None
        self._built = False
        # What every resolver context of this file set shares, made once:
        # the stem map and the Go modules, which walk the tree. Reset by
        # ``add_file``.
        self._context_inputs: tuple[dict[str, list[str]], Any, str | None] | None = None
        # Resolver-built DotNetProjectIndex, stashed by build() for the
        # dynamic-hints phase to reuse (see build()).
        self.dotnet_index: Any | None = None
        # The repo's build units, collected by build() from the warmed
        # resolver indexes, or read from the store for a rehydrated builder.
        # None until either happens.
        self.build_units: BuildUnitIndex | None = None
        # {file: the package calls its call sites make}, for the files this
        # process's last build() resolved calls for: every file on a full build,
        # the patch scope on a scoped one (``external_call_scope``, None for
        # full). None when no build ran here (a rehydrated builder), so a writer
        # leaves the stored rows alone.
        self.external_call_sites: dict[str, list[ExternalCallSite]] | None = None
        self.external_call_scope: frozenset[str] | None = None
        self.external_calls_complete = True
        # The repository files the patch planner and build() opened, or tried to.
        self.build_reads: frozenset[str] = frozenset()
        # {declaration id: definition id} the seed snapshot stamped, for a
        # patch that re-resolves no file (``_resolve_calls``). None unseeded.
        self._seeded_pairings: dict[str, str] | None = None
        # {(file, partial type's bare name): every file declaring a fragment
        # of that type}, filled by ``_resolve_dotnet_partials`` so the call
        # resolver can treat the fragments as the one class scope they are.
        self._partial_fragments: dict[tuple[str, str], tuple[str, ...]] = {}
        # {C# file: namespaces its project's global usings bring in}, filled by
        # ``_resolve_dotnet_same_namespace`` for the call resolver.
        self._csharp_project_usings: dict[str, frozenset[str]] = {}
        # ``TraversalStats`` for the walk that produced this graph, stashed by
        # the caller. Carried here rather than widened into the return tuples
        # of ``build_repo_graph``/``rebuild_graph_and_git`` (ten unpack sites
        # across the CLI, workspace and tests) because the only consumer is the
        # dead-code analyzer, which already receives this object. It needs to
        # know which source files the walk dropped on size: without that,
        # "nothing imports this" cannot be told apart from "the importer was
        # never read" (#1237).
        self.traversal_stats: Any | None = None
        self._repo_path: Path | None = Path(repo_path) if repo_path else None
        # Mirrors the traverser flags: when submodules or nested repos are
        # indexed, resolver filesystem scans must not prune them (both are
        # ``.git``-bearing subdirs to fs_walk's prune_nested_git).
        self._prune_nested_git: bool = not (include_submodules or include_nested_repos)
        self._tsconfig_resolver: Any | None = None  # TsconfigResolver (lazy import)
        # Optional structure-keyed disk cache for betweenness (the most
        # expensive metric kernel). Opt-in via *centrality_cache_dir* — the
        # ingest paths pass ``<repo>/.repowise``; ad-hoc builders are unchanged.
        self._centrality_cache: Any | None = None
        # The framework scan cache lives beside it, under the same opt-in.
        self._cache_dir: Path | str | None = centrality_cache_dir
        if centrality_cache_dir is not None:
            try:
                from ._centrality_cache import CentralityCache

                self._centrality_cache = CentralityCache(centrality_cache_dir)
            except Exception:
                self._centrality_cache = None
        # Stamped onto an exact betweenness scoring so a later reuse can say
        # which commit the values are from. Passed in rather than read here:
        # reaching for HEAD from ``ingestion`` would invert the package order.
        self._head_commit: str | None = head_commit
        # kind -> BetweennessScoring, read by persistence to stamp each node.
        self._betweenness_scoring: dict[str, Any] = {}
        # Set by an update that re-scores every file: communities are detected
        # afresh instead of reusing a partition the graph has drifted from.
        self.fresh_communities: bool = False

        import pathspec

        self._exclude = pathspec.PathSpec.from_lines("gitwildmatch", exclude_patterns or [])

        # Community / flow / metric caches (invalidated on build)
        self._community_cache: dict[str, int] | None = None
        self._symbol_community_cache: dict[str, int] | None = None
        self._community_info_cache: dict[int, Any] | None = None
        self._community_algo: str = ""
        self._pagerank_cache: dict[str, float] | None = None
        self._betweenness_cache: dict[str, float] | None = None
        self._in_degree_cache: dict[str, int] | None = None
        self._out_degree_cache: dict[str, int] | None = None
        self._symbol_pagerank_cache: dict[str, float] | None = None
        self._symbol_betweenness_cache: dict[str, float] | None = None
        self._execution_flow_cache: Any | None = None
        # (key, parsed files, plans) of ``flow_pages.plans_for_index``.
        self._flow_plan_cache: tuple[Any, ...] | None = None
        # What ``entries.collect`` read of this graph: name -> (key, value).
        self._entry_cache: dict[str, tuple[Any, ...]] = {}
        # The run's routes (``pipeline.held_routes``), read against this graph.
        self.held_routes: Any | None = None
        # The last run's entry list, held by a run without routes.
        self.stored_entries: Any | None = None
        # Why the run holds none, for its log line.
        self.routes_not_held: str | None = None
        # The code origins this run's stored routes and statement sites were read
        # by, by table (``incremental.routes``).
        self.origins_read_by: dict[str, Any] = {}
        # The stored symbols that step read, for the repo's contracts.
        self.stored_symbols: Any | None = None
        # Filtered-subgraph caches — rebuilt lazily; guarded by a lock because
        # the init pipeline computes metrics concurrently (asyncio.to_thread).
        import threading

        self._subgraph_lock = threading.Lock()
        self._file_subgraph_cache: nx.DiGraph | None = None
        self._symbol_subgraph_cache: nx.DiGraph | None = None
        self._centrality_subgraph_cache: nx.DiGraph | None = None
        # Shared import-name maps (built once per build(), injected into the
        # call + heritage resolvers; reset whenever files change).
        self._import_name_maps: Any | None = None
        # {path: imports a framework writes for the file with no statement}
        # (Nuxt auto-imports), made each build and never stored on ParsedFile,
        # so the parse cache and the resolution cache keep the file's own list.
        self._implicit_imports: dict[str, list[Import]] = {}
        # {path: the targets each of its imports resolved to, in order}. A
        # patch compares these to decide which files an edit re-routes.
        self.import_resolutions: dict[str, list[tuple[str, ...]]] = {}
        # {path: what its typed calls rest on}, for the files the last build()
        # resolved whose language keeps that (``type_engine.stored_reads``).
        self.engine_reads: dict[str, tuple[tuple[Any, ...], ...]] = {}
        # Multi-arm macro files an update re-parsed for new macro facts, not new bytes.
        self.macro_reparsed_paths: frozenset[str] = frozenset()
        # The spotlights an update picked over this graph (``select_spotlights``), so its
        # clean-up of the old ones does not rank the whole repository again.
        self.spotlight_picks: dict[tuple[str, str], str] | None = None
        # Files a resolution pass skipped this build (``resolution_containment``).
        self.resolve_failures: list[Failure] = []
        # ``co_changes`` edges a refreshing patch set aside; see
        # ``restore_co_change_edges``.
        self._stashed_co_changes: list[tuple[str, str, dict[str, Any]]] = []

    def __getstate__(self) -> dict:
        # GraphBuilder is pickled to hand a fully-built graph (structure +
        # materialized metric caches) across a process boundary without a
        # re-clone + re-run of the pipeline — e.g. the hosted static-state
        # bundle that feeds doc generation. ``threading.Lock`` is not
        # picklable, so drop it; every other member (the NetworkX graph,
        # ParsedFiles, metric caches, the resolvers) pickles fine.
        # ``__setstate__`` recreates the lock.
        state = self.__dict__.copy()
        state["_subgraph_lock"] = None
        # restricted_view holds lambdas, which don't pickle; they rebuild lazily.
        state["_centrality_subgraph_cache"] = None
        # Its key holds object ids, meaningless in another process.
        state["_flow_plan_cache"] = None
        state["_entry_cache"] = {}
        # The call resolver a build keeps for its framework edges is a closure.
        state["_call_resolver"] = None
        # Held for the run that read them only.
        state["held_routes"] = None
        state["origins_read_by"] = {}
        state["stored_symbols"] = None
        return state

    def __setstate__(self, state: dict) -> None:
        import threading

        self.__dict__.update(state)
        self._subgraph_lock = threading.Lock()
        # A bundle pickled by an older build predates this cache attribute, and
        # this is an explicit cross-version process boundary — default it rather
        # than let the first centrality_subgraph() call raise AttributeError.
        self.__dict__.setdefault("_centrality_subgraph_cache", None)
        self.__dict__.setdefault("fresh_communities", False)
        self.__dict__.setdefault("_implicit_imports", {})
        self.__dict__.setdefault("held_routes", None)
        self.__dict__.setdefault("routes_not_held", None)
        self.__dict__.setdefault("_entry_cache", {})
        self.__dict__.setdefault("origins_read_by", {})
        self.__dict__.setdefault("stored_symbols", None)

    def set_tsconfig_resolver(self, resolver: Any) -> None:
        """Attach a :class:`TsconfigResolver` for TS/JS path-alias resolution."""
        self._tsconfig_resolver = resolver

    def _invalidate_metric_caches(self) -> None:
        """Clear every cached metric (called on build + add_file)."""
        self._community_cache = None
        self._symbol_community_cache = None
        self._community_info_cache = None
        self._community_algo = ""
        self._pagerank_cache = None
        self._betweenness_cache = None
        self._in_degree_cache = None
        self._out_degree_cache = None
        self._symbol_pagerank_cache = None
        self._symbol_betweenness_cache = None
        self._execution_flow_cache = None
        # Set when a kernel fell back to an empty answer; see ``metric_memo``.
        self._metric_failed = False
        self._flow_plan_cache = None
        self._entry_cache = {}
        self.held_routes = None
        self.routes_not_held = None
        self.origins_read_by = {}
        self.stored_symbols = None
        self._file_subgraph_cache = None
        self._symbol_subgraph_cache = None
        self._centrality_subgraph_cache = None
        self._import_name_maps = None

    def _invalidate_subgraph_caches(self) -> None:
        """Clear only the filtered-subgraph caches.

        Called by graph mutations that historically did NOT clear the metric
        caches (co-change edge refresh, framework edges) — those keep their
        existing semantics, but a cached subgraph must never go stale
        structurally.
        """
        self._file_subgraph_cache = None
        self._symbol_subgraph_cache = None
        self._centrality_subgraph_cache = None

    def release_graph(self) -> None:
        """Drop the in-memory NetworkX object after metrics are materialized.

        For large-repo scale work: once file-level metrics have been loaded
        from SQL via :meth:`load_metrics_from_sql`, callers that no longer need
        graph traversal (e.g. the fast-mode pipeline, which generates no docs)
        can release the structural graph to free memory. Metric reads continue
        to be served from the loaded caches.

        ``_built`` stays True so a subsequent ``graph()`` call returns the
        empty graph rather than silently (and expensively) rebuilding the
        structure we deliberately dropped.
        """
        self._graph = nx.DiGraph()
        self._built = True
        self._invalidate_subgraph_caches()  # they hold the old structure — free it

    # ------------------------------------------------------------------
    # Building
    # ------------------------------------------------------------------

    def set_source_map(self, source_map: dict[str, bytes] | None) -> None:
        """Hand the builder the source bytes already read for the indexed set.

        Call before :meth:`build`. Keys must match ``file_info.path`` (the
        same repo-relative POSIX key ``add_file`` registers under).
        """
        self._source_map = source_map or {}

    def set_pytest_roots(self, roots: Any) -> None:
        """Hand the builder where pytest collects (the traverser's ``pytest_roots``)."""
        self._pytest_roots = roots

    def resolver_context(self, graph: nx.DiGraph) -> ResolverContext:
        """The import-resolution context :meth:`build` resolves against.

        *graph* receives the external nodes resolvers create; a caller that
        only wants answers passes a throwaway graph.
        """
        path_set = set(self._parsed_files.keys())
        if self._context_inputs is None:
            go_modules = read_go_modules(self._repo_path, prune_nested_git=self._prune_nested_git)
            go_module_path = go_modules[-1][1] if go_modules else read_go_module_path(self._repo_path)
            self._context_inputs = (build_stem_map(path_set), go_modules, go_module_path)
        stem_map, go_modules, go_module_path = self._context_inputs
        return ResolverContext(
            path_set=path_set,
            stem_map=stem_map,
            graph=graph,
            repo_path=self._repo_path,
            prune_nested_git=self._prune_nested_git,
            tsconfig_resolver=self._tsconfig_resolver,
            go_module_path=go_module_path,
            go_modules=go_modules,
            has_sfc_files=any(p.endswith((".vue", ".svelte", ".astro")) for p in path_set),
            has_platform_files=detect_platform_files(path_set),
            parsed_files=self._parsed_files,
            source_map=self._source_map,
        )

    def _collect_implicit_imports(self, ctx: ResolverContext) -> None:
        """Set :attr:`_implicit_imports` for every file (Nuxt auto-imports, the precompiled
        headers of C++)."""
        from ..resolvers.cpp_workspace import precompiled_imports
        from ..resolvers.nuxt import nuxt_auto_imports

        self._implicit_imports = {}
        for read in (nuxt_auto_imports, precompiled_imports):
            try:
                # No file is both a script and a C++ source.
                self._implicit_imports.update(read(self._parsed_files, ctx))
            except Exception as exc:  # a reader bug must not fail the index
                log.warning("implicit_imports_failed", reader=read.__name__, error=str(exc))

    def _collect_build_units(self, ctx: ResolverContext) -> None:
        """Set :attr:`build_units` from the indexes the warmups left on *ctx*."""
        from repowise.core.build_units.collect import collect_build_units

        try:
            self.build_units = collect_build_units(ctx)
        except Exception as exc:  # a unit reader bug must not fail the index
            log.warning("build_units_collection_failed", error=str(exc))
            self.build_units = None

    def _shared_cpp_index(self, ctx: ResolverContext) -> Any | None:
        """The warmup's C/C++ workspace index, when the call resolver would build the same.

        The call resolver's own index walks the tree pruning nested git
        repositories; the warmup's is that index only when this build prunes
        them too.
        """
        return getattr(ctx, CPP_INDEX_KEY, None) if self._prune_nested_git else None

    def add_file(self, parsed: ParsedFile) -> None:
        """Register one parsed file and its symbols in the graph."""
        path = parsed.file_info.path
        share_names(parsed)
        self._parsed_files[path] = parsed
        self._built = False  # invalidate cached metrics
        self._context_inputs = None

        # --- File node ---
        self._graph.add_node(
            path,
            node_type="file",
            language=parsed.file_info.language,
            symbol_count=parsed.symbol_count,
            has_error=bool(parsed.parse_errors),
            is_test=parsed.file_info.is_test,
            is_entry_point=parsed.file_info.is_entry_point,
            is_reachability_root=parsed.file_info.is_reachability_root,
            docstring=parsed.docstring,
            # Same-file references (Python): names used intra-module in a
            # non-call/non-import position. Rescues them in the unused-export
            # pass. An immutable frozenset (never mutated post-stamp, unlike
            # ``local_type_uses`` which the type-ref phase ``.update()``s).
            local_refs=parsed.local_refs,
        )

        # --- Symbol nodes ---
        for sym in parsed.symbols:
            # A declaration must never displace a definition already indexed
            # under this id — the same rule ``call_resolver._build_indices``
            # applies to its own symbol table, and it belongs here too because
            # the id is ``<path>::<name>``, so a C++ header that defines a
            # class and re-declares it later (a second namespace block, a
            # template primary declaration beside its specializations) collapses
            # both into one node and the *last* emission wins. Left unguarded,
            # the one-line declaration overwrites a definition's span, kind and
            # ``is_declaration``, and every consumer that tells the two apart
            # then reads the header line as the whole symbol.
            if not takes_shared_id(self._graph.nodes.get(sym.id), sym):
                self._graph.add_edge(path, sym.id, edge_type="defines")
                continue

            self._graph.add_node(
                sym.id,
                node_type="symbol",
                kind=sym.kind,
                name=sym.name,
                qualified_name=sym.qualified_name,
                file_path=path,
                start_line=sym.start_line,
                end_line=sym.end_line,
                visibility=sym.visibility,
                is_async=sym.is_async,
                language=sym.language,
                parent_name=sym.parent_name,
                signature=sym.signature,
                extension_receiver=sym.extension_receiver,
                decorators=sym.decorators,
                modifiers=sym.modifiers,
                explicit_interface=sym.explicit_interface,
                is_exported_symbol=sym.is_exported_symbol,
                is_declaration=sym.is_declaration,
                is_synthesized=sym.is_synthesized,
                docstring=sym.docstring,
            )

            # DEFINES edge: file → symbol
            self._graph.add_edge(
                path,
                sym.id,
                edge_type="defines",
            )

        # HAS_METHOD edge: class/struct → method
        # Resolved in a second pass over the file's symbols so declaration order in
        # the file (e.g. Go methods declared above structs, or Rust impl blocks) does
        # not drop containment edges when the method precedes its container.
        owners = owners_by_id(parsed.symbols)
        for sym in parsed.symbols:
            if sym.parent_name and sym.kind == "method":
                parent_id = owners.get(sym.id)
                if parent_id in self._graph and sym.id in self._graph:
                    self._graph.add_edge(
                        parent_id,
                        sym.id,
                        edge_type="has_method",
                    )

        # --- Synthetic module-level symbol for top-level calls ---
        module_sym_id = module_symbol_id(path)
        self._graph.add_node(
            module_sym_id,
            node_type="symbol",
            kind="module",
            name=MODULE_SYMBOL_NAME,
            file_path=path,
            start_line=0,
            end_line=0,
            visibility="private",
            language=parsed.file_info.language,
            docstring=parsed.docstring,
        )
        self._graph.add_edge(path, module_sym_id, edge_type="defines")
        self._add_script_functions(parsed)

    def _add_script_functions(self, parsed: ParsedFile) -> None:
        """HAS_METHOD from a GDScript file's class to the functions at its top level. The
        script is the class, so no declaration is written around them."""
        if parsed.file_info.language != "gdscript":
            return
        owner = script_symbol_id(parsed)
        for sym in parsed.symbols:
            if sym.kind == "function" and sym.parent_name is None:
                self._graph.add_edge(owner, sym.id, edge_type="has_method")

    def _qualify_python_symbols(self) -> None:
        """Rename Python symbols to their importable dotted module.

        The parser sees one file, so it dots the raw repository path and a
        src-layout symbol carries the layout prefix
        (``packages.core.src.pkg.mod.f``). The importable name needs every
        repository path, which only exists here. A file with no derivable
        module keeps the path form. Derived from the path each time, so
        re-running it, or running it on a cached parse, gives the same names.
        ``Symbol.id`` is untouched.
        """
        path_set = set(self._parsed_files)
        for path, parsed in self._parsed_files.items():
            if parsed.file_info.language != "python":
                continue
            module = dotted_module_for(path, path_set)
            if module is None:
                module = PurePosixPath(path).with_suffix("").as_posix().replace("/", ".")
            for sym in parsed.symbols:
                prefix = f"{module}.{sym.parent_name.replace('::', '.')}" if sym.parent_name else module
                sym.qualified_name = f"{prefix}.{sym.name}"
                if sym.id in self._graph:
                    self._graph.nodes[sym.id]["qualified_name"] = sym.qualified_name

    def build(
        self,
        progress: Any | None = None,
        *,
        scope: Collection[str] | None = None,
        refresh_global: bool = False,
    ) -> nx.DiGraph:
        """Resolve imports and calls, add edges. Returns the finalized graph.

        *progress* is an optional ``ProgressCallback`` (duck-typed). When
        provided, sub-phase events ``graph.imports`` / ``graph.heritage`` /
        ``graph.calls`` are emitted so the CLI can surface per-file progress
        instead of a single opaque "0/1" bar over the whole build.

        *scope* turns this into a patch of an already-resolved graph: the graph
        must have been seeded with every other file's resolved edges
        (:meth:`seed_resolved_edges`), and only the files named here have their
        outgoing import, call and reference edges re-resolved. It is only
        correct when every file the edit can make resolve differently is in
        scope (see ``pipeline.incremental.surface`` and ``.affected``); the
        caller owns that check. ``None`` is the full build.

        *refresh_global* is for a scoped patch whose edit changed what other
        files can see (added or removed files, a changed surface). The passes
        a scoped build otherwise leaves to the seed (registration edges,
        override dispatch, public API) re-run over the whole graph, and seeded
        nodes nothing points at any more are dropped, as a full build would
        never create them.
        """
        self._invalidate_metric_caches()
        # Set again by the call pass; a build that stops before it writes none.
        self.external_call_sites, self.external_call_scope = None, None
        self.resolve_failures = []
        self.engine_reads = {}
        self._qualify_python_symbols()
        # Apex and Pascal names are case-insensitive; every resolver keys on
        # the declared spelling.
        spell_apex_names(self._parsed_files.values())
        spell_pascal_names(self._parsed_files.values())

        scope_set = None if scope is None else frozenset(scope)
        if scope_set is None:
            mode = BuildMode.FULL
            self.import_resolutions = {}
        else:
            mode = BuildMode.REFRESH if refresh_global else BuildMode.PATCH
        self._clear_stale_edges(mode, scope_set)
        if mode is BuildMode.REFRESH:
            # Before the warmups and resolvers, which re-create every node a
            # full build has, linked or not.
            self._drop_unreferenced_seed_nodes()

        with recording_opens() as opened:
            run = BuildRun(self.resolver_context(self._graph), mode, scope_set, progress)
            self._prepare_resolution(run)
            for graph_pass in PASSES:
                if graph_pass.run is not None and graph_pass.runs(mode):
                    graph_pass.run(self, run)
            self._finish_build(run)
        if self._repo_path is not None:
            self.build_reads |= paths_inside(self._repo_path, opened)
        return self._graph

    def _prepare_resolution(self, run: BuildRun) -> None:
        """Build the shared indexes and node marks the passes read."""
        # Some languages need an expensive one-time index built before any
        # per-file import resolution can run. Doing it here, under a dedicated
        # phase event, keeps the cost out of ``graph.imports`` and surfaces
        # a meaningful progress label instead of a stuck per-file bar.
        from ..graph_warmups import run_warmups

        run_warmups(self._parsed_files, run.ctx, progress=run.progress)
        self._collect_build_units(run.ctx)
        self._collect_implicit_imports(run.ctx)

        # Tests the import graph cannot see into, from the bytes already held,
        # so selection reads a stored fact and never re-reads test files.
        from ..always_run import stamp_always_run

        try:
            stamp_always_run(
                self._graph, self._parsed_files, self._source_map, self.console_scripts
            )
        except Exception as exc:  # a detector bug must not fail the index
            log.warning("always_run_detection_failed", error=str(exc))

    def _resolve_import_edges(self, run: BuildRun) -> None:
        """Resolve each file's imports and record the files they reach."""
        ctx, progress, import_targets = run.ctx, run.progress, run.import_targets
        if run.scope is not None:
            # Files outside the scope keep the edges the seed carried; their
            # import sets are read back off those instead of being resolved.
            self._seed_import_targets(import_targets, run.scope)

        # Per-language import-resolution timing — surfaces which language is
        # actually dominating the import loop on multi-language repos
        # (audit #30). Persisted to state.json for after-the-fact analysis.
        import time as _t

        lang_import_time: dict[str, float] = {}

        import_items = self._scoped_items(run.scope)
        if progress:
            progress.on_phase_start("graph.imports", len(import_items))
        for path, parsed in import_items:
            _lang = parsed.file_info.language
            _t0 = _t.monotonic()
            file_imports: set[str] = set()
            # A unit fan-out that resolves to the importer's own package lands on
            # its siblings; those edges are cohesion, not dependency. See
            # repowise.core.ingestion.cohesion.
            _unit_fanout = _lang in UNIT_FANOUT_LANGUAGES
            _own_dir = PurePosixPath(path).parent.as_posix() if _unit_fanout else ""
            resolved = resolve_contained(
                self.resolve_failures,
                "imports",
                path,
                self._resolve_file_imports,
                path,
                parsed,
                ctx,
            )
            if resolved is None:
                # Left out of ``import_resolutions``, so the next patch rebuilds in full.
                _clear_resolved_imports(parsed)
                resolved = [()] * len(parsed.imports)
            else:
                self.import_resolutions[path] = resolved
            for imp, targets in zip(parsed.imports, resolved, strict=True):
                if targets:
                    imp.resolved_file = targets[0]
                for target in targets:
                    file_imports.add(target)
                    self._add_import_edge(path, target, imp, _unit_fanout, _own_dir)
            # Already resolved, and kept out of ``import_resolutions``, which
            # lines up with ``parsed.imports`` one for one.
            for imp in self._implicit_imports.get(path, ()):
                file_imports.add(imp.resolved_file)
                self._add_import_edge(path, imp.resolved_file, imp, _unit_fanout, _own_dir)
            import_targets[path] = file_imports
            lang_import_time[_lang] = lang_import_time.get(_lang, 0.0) + (_t.monotonic() - _t0)
            check_cancelled()
            if progress:
                progress.on_item_done("graph.imports")
        if progress:
            _phase_done = getattr(progress, "on_phase_done", None)
            if _phase_done is not None:
                _phase_done("graph.imports")
        if lang_import_time:
            log.info(
                "import_resolution_per_language",
                seconds={k: round(v, 2) for k, v in lang_import_time.items()},
            )

    def _resolve_template_paths(self, ctx: ResolverContext, scope: frozenset[str] | None) -> None:
        """Link a file to each file a template path of its ``import()`` may load.

        A pair another edge joins keeps that edge and what it says of the load;
        only the wildcard is added, which keeps the target's exports live.
        """
        for path, parsed in self._scoped_items(scope):
            computed = [i for i in parsed.imports if isinstance(i, GlobImport) and i.computed]
            if computed:
                self._restate_imported_names(path, parsed)
            for imp in computed:
                targets = resolve_contained(
                    self.resolve_failures, "template_paths", path, resolve_template_path, imp, path, ctx
                )
                for target in targets or ():
                    edge = self._graph.get_edge_data(path, target)
                    if edge is not None:
                        names = edge.get("imported_names") or []
                        edge["imported_names"] = list(dict.fromkeys([*names, *imp.imported_names]))
                        continue
                    self._graph.add_edge(
                        path,
                        target,
                        edge_type="imports",
                        imported_names=list(imp.imported_names),
                        type_only=False,
                        hint_source=TEMPLATE_PATH_HINT,
                    )

    def _restate_imported_names(self, path: str, parsed: ParsedFile) -> None:
        """Give *path*'s seeded import edges the names its imports write, without
        the wildcard a template path added when it still matched the target."""
        names: dict[str, list[str]] = {}
        resolved = zip(parsed.imports, self.import_resolutions.get(path, ()), strict=False)
        implicit = ((i, (i.resolved_file,)) for i in self._implicit_imports.get(path, ()))
        for imp, targets in (*resolved, *implicit):
            for target in targets:
                names.setdefault(target, []).extend(imp.imported_names)
        for target, written in names.items():
            edge = self._graph.get_edge_data(path, target)
            if edge is not None and edge.get("edge_type") == "imports":
                edge["imported_names"] = list(dict.fromkeys(written))

    def _workspace_cpp_index(self, ctx: ResolverContext) -> Any | None:
        """The C/C++ workspace index import resolution used."""
        return getattr(ctx, CPP_INDEX_KEY, None)

    def _resolve_heritage_edges(self, run: BuildRun) -> None:
        self._resolve_heritage(
            run.import_targets,
            progress=run.progress,
            scope=run.scope,
            jvm_index=getattr(run.ctx, JVM_INDEX_KEY, None),
        )

    def _resolve_call_edges(self, run: BuildRun) -> None:
        """The call pass, handed the indexes the build already made."""
        ctx = run.ctx
        self._resolve_calls(
            run.import_targets,
            progress=run.progress,
            scope=run.scope,
            registrations=REGISTRATIONS.runs(run.mode),
            framework=FRAMEWORK.reach(run.mode) is Reach.EVERYTHING,
            cpp_index=self._shared_cpp_index(ctx),
            rails_index=get_or_build_rails_index(ctx),
            jvm_index=getattr(ctx, JVM_INDEX_KEY, None),
            dotnet_index=getattr(ctx, "_dotnet_index", None),
        )
        self._seeded_pairings = None  # read once: the next build seeds again or resolves

    def _stamp_public_api(self, run: BuildRun) -> None:
        """Mark the symbols each package exports, read off the resolved imports."""
        try:
            go_index = cached_go_index(run.ctx)
            stamp_public_api(
                self._graph,
                self._parsed_files,
                go_package_files(go_index) if go_index is not None else None,
            )
        except Exception as exc:  # a reader bug must not fail the index
            log.warning("public_api_stamp_failed", error=str(exc))

    def _finish_build(self, run: BuildRun) -> None:
        """Record what the passes skipped, and log what they drew."""
        self._built = True
        if summary := failure_summary(self.resolve_failures):
            # Unrecorded, so the next update rebuilds in full instead of seeding the gap.
            for _, path, _ in self.resolve_failures:
                self.import_resolutions.pop(path, None)
            log.warning("graph_build_files_skipped", failures=len(self.resolve_failures))
            emit_warning(run.progress, summary)

        # Keep the resolver-built DotNetProjectIndex reachable after the
        # context goes out of scope: the dynamic-hints phase (XAML) needs
        # the same type map and otherwise rebuilds the index from disk.
        # Only stashed when this build pruned nested git repos, because a
        # standalone rebuild always prunes — the maps must be identical.
        self.dotnet_index = getattr(run.ctx, "_dotnet_index", None) if self._prune_nested_git else None

        # Count edge types for logging
        edge_counts: dict[str, int] = {}
        for _, _, d in self._graph.edges(data=True):
            et = d.get("edge_type", "imports")
            edge_counts[et] = edge_counts.get(et, 0) + 1

        file_nodes = sum(
            1 for _, d in self._graph.nodes(data=True) if d.get("node_type", "file") == "file"
        )
        symbol_nodes = sum(
            1 for _, d in self._graph.nodes(data=True) if d.get("node_type") == "symbol"
        )

        log.info(
            "Graph built",
            file_nodes=file_nodes,
            symbol_nodes=symbol_nodes,
            edges=self._graph.number_of_edges(),
            edge_types=edge_counts,
        )

    def _resolve_file_imports(
        self, path: str, parsed: ParsedFile, ctx: ResolverContext
    ) -> list[tuple[str, ...]]:
        """The targets of each of *parsed*'s imports, in order; writes nothing to the graph."""
        language = parsed.file_info.language
        return [resolve_import_targets(imp, path, language, ctx) for imp in parsed.imports]

    def _add_import_edge(
        self, path: str, target: str, imp: Any, unit_fanout: bool, own_dir: str
    ) -> None:
        """Add or merge the ``imports`` edge ``path -> target`` for *imp*."""
        # Aggregate imported_names on parallel edges
        if self._graph.has_edge(path, target):
            existing = self._graph[path][target].get("imported_names", [])
            # First-seen order: a set's order changes with the hash seed, so
            # the same import was stored differently on every run.
            merged = list(dict.fromkeys(existing + imp.imported_names))
            self._graph[path][target]["imported_names"] = merged
            if not imp.is_module_declaration:
                withdraw_weak_hint(self._graph[path][target])
            _merge_load_kind(self._graph[path][target], imp)
            return
        edge_attrs: dict[str, Any] = {
            "edge_type": "imports",
            "imported_names": list(imp.imported_names),
            "type_only": imp.type_only,
        }
        if imp.deferred:
            edge_attrs["deferred"] = True
        if imp.guarded:
            edge_attrs["guarded"] = True
        # ``external:`` targets are excluded before the
        # directory test, not after: an external node id has no
        # directory, and a single-segment one such as
        # ``external:strings`` yields parent ``"."`` — which is
        # exactly own_dir for any root-level file, so every
        # dot-free stdlib import from the repo root would
        # otherwise be stamped a same-package sibling.
        if (
            unit_fanout
            and not target.startswith("external:")
            and PurePosixPath(target).parent.as_posix() == own_dir
        ):
            edge_attrs["hint_source"] = SAME_PACKAGE_HINT
        elif imp.is_module_declaration:
            edge_attrs["hint_source"] = MODULE_DECLARATION_HINT
        self._graph.add_edge(path, target, **edge_attrs)

    def _resolve_type_ref_edges(
        self,
        ctx: ResolverContext,
        import_targets: dict[str, set[str]],
        progress: Any | None = None,
        scope: frozenset[str] | None = None,
    ) -> None:
        """Add type-use edges and widen ``import_targets`` with import-like out-edges."""
        parsed = (
            self._parsed_files
            if scope is None
            else {path: self._parsed_files[path] for path in scope if path in self._parsed_files}
        )
        if progress:
            progress.on_phase_start("graph.type_refs", len(parsed))
        type_use_counts = resolve_type_refs(parsed, ctx, self._graph, self.resolve_failures)
        for path in parsed:
            for _, target, data in self._graph.out_edges(path, data=True):
                # Treat both real ``using`` imports and synthesised
                # type-use edges as import-like for downstream heritage
                # / call resolution. Without this, type-use edges would
                # only contribute to file-reachability — not to
                # ``import_targets`` which gates cross-file call /
                # heritage lookups.
                # ``no_scope_widening`` marks a type-use edge whose target was
                # inferred (the repo declares that type name in exactly one
                # file) rather than read off an import the file actually
                # writes. Such an edge is real evidence the target is used, so
                # it still counts for file reachability and the unused-export
                # pass, but it is not evidence that this file's bare names
                # resolve into the target — feeding it to ``import_targets``
                # let unrelated same-named symbols match and minted false call
                # edges (measured on goose: 25% precision on the edges it
                # gained).
                if data.get("edge_type") in ("imports", "type_use") and not data.get(
                    "no_scope_widening"
                ):
                    import_targets.setdefault(path, set()).add(target)
        if progress:
            _phase_done = getattr(progress, "on_phase_done", None)
            if _phase_done is not None:
                _phase_done("graph.type_refs")
        del type_use_counts  # used only for logging inside resolve_type_refs

    def _resolve_salesforce_schema(self) -> None:
        """SOQL/DML/trigger objects and lookup fields, bound to schema symbols."""
        from ..salesforce_schema import add_schema_edges

        added = add_schema_edges(self._graph, self._parsed_files, self._repo_path)
        log.info("Salesforce schema edges resolved", total=added)

    def _resolve_pascal_property_accessors(self) -> None:
        """A property runs the methods its ``read``/``write`` clauses name."""
        from ..languages.pascal_properties import pascal_property_accessors

        for prop_id, accessor_id, line in pascal_property_accessors(
            self._parsed_files, self._source_map
        ):
            if (
                prop_id in self._graph
                and accessor_id in self._graph
                and not self._graph.has_edge(prop_id, accessor_id)
            ):
                self._graph.add_edge(
                    prop_id,
                    accessor_id,
                    edge_type="calls",
                    call_lines=[line],
                    confidence=1.0,
                    resolution_origin="pascal_property_accessor",
                )

    def graph(self) -> nx.DiGraph:
        """Return the graph (building it first if necessary)."""
        if not self._built:
            self.build()
        return self._graph
