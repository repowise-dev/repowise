"""Graph metric computation (PageRank, betweenness, communities, degrees).

These methods are mixed into :class:`GraphBuilder`. They read the metric
caches and ``_graph`` set up in the builder's ``__init__``.

Large-repo SQL routing
----------------------
When metric values have been materialized to SQL (the ``graph_metrics``
table), :meth:`load_metrics_from_sql` pre-fills the file-level caches so the
expensive NetworkX kernels (notably betweenness on 30k+ nodes) are never
recomputed — subsequent reads are served straight from the materialized
snapshot. The structural graph stays available for traversal.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, NamedTuple

import networkx as nx
import structlog

from ..cohesion import cannot_close_cycle
from ..models import NON_CODE_EDGE_TYPES, SYMBOL_USE_EDGE_TYPES
from ..symbol_identity import file_of_symbol
from ..symbol_use import SymbolUse, symbol_use_counts

log = structlog.get_logger(__name__)

_LARGE_REPO_THRESHOLD = 30_000  # nodes — above this, algorithms are expensive

# How far the graph may drift from the last exact betweenness scoring before it
# is rescored, as a fraction of nodes-plus-edges. Set at the knee of a sweep
# that deleted symbols and rescored: rankings held to ~55 churn on a 27k-element
# graph and broke well before 190.
#
# Not a worst case. Betweenness is not Lipschitz in edge count, so removing a
# single bridge between two subsystems reroutes every path that crossed it
# while scoring as churn 1. Tolerable only because the values carry the commit
# they were scored at.
_CHURN_BUDGET_FRACTION = 0.002

# Brandes cost (~nodes x edges) below which a graph keeps exact-signature-only
# reuse. Sequential NetworkX on a fully reachable graph took 0.7 s at 1.2e6,
# 2 s at 4e6 and 45 s at 3.2e7, so mid graphs under the parallel threshold
# were paying tens of seconds for every added call edge.
_CHURN_BUDGET_MIN_COST = 1e6

# The caches :meth:`MetricsMixin.compute_metrics_parallel` primes, which
# :meth:`MetricsMixin.metric_memo` carries to the next run.
_MEMO_CACHES = (
    "_pagerank_cache",
    "_betweenness_cache",
    "_symbol_pagerank_cache",
    "_symbol_betweenness_cache",
    "_community_cache",
    "_symbol_community_cache",
    "_community_info_cache",
    "_execution_flow_cache",
)


def is_test_to_test_edge(g: nx.DiGraph, u: str, v: str) -> bool:
    """Whether both ends are test material; such edges carry no centrality."""
    return bool(g.nodes[u].get("is_test") and g.nodes[v].get("is_test"))


def without_non_code_edges(g: nx.DiGraph) -> nx.DiGraph:
    """Read-only view of *g* minus doc links and ``co_changes``: the edges no code dependency runs on."""
    return nx.subgraph_view(
        g,
        filter_edge=lambda u, v: g.edges[u, v].get("edge_type") not in NON_CODE_EDGE_TYPES,
    )


def _exact_symbol_betweenness(g: nx.DiGraph) -> dict[str, float]:
    """Score a directed symbol graph exactly, skipping isolated nodes."""
    from ._betweenness import betweenness_centrality_fast

    n = g.number_of_nodes()
    connected = [node for node, degree in g.degree() if degree]
    if not connected or n <= 2:
        return dict.fromkeys(g, 0.0)
    if len(connected) == n:
        return betweenness_centrality_fast(g, normalized=True)

    # Isolates lie on no shortest path, so removing them leaves raw scores
    # unchanged. Keep the full symbol population in the normalization factor.
    raw = betweenness_centrality_fast(g.subgraph(connected).copy(), normalized=False)
    scale = 1 / ((n - 1) * (n - 2))
    values = dict.fromkeys(g, 0.0)
    for node, score in raw.items():
        values[node] = score * scale
    return values


class _CommunityKey(NamedTuple):
    """A partition input's signature, plus node and edge fingerprints to count drift."""

    signature: str
    nodes: frozenset[int]
    edges: frozenset[int]


def _symbol_community_input(builder: Any, undirected: nx.Graph) -> _CommunityKey:
    """The symbol partition input's :class:`_CommunityKey`."""
    from ._centrality_cache import fingerprints

    return _CommunityKey(
        signature=builder._centrality_cache.signature("symbol_communities", undirected),
        nodes=fingerprints(undirected.nodes()),
        edges=fingerprints(f"{u}\0{v}" for u, v in undirected.edges()),
    )


class MetricsMixin:
    """Centrality + community + degree metrics for :class:`GraphBuilder`."""

    # ------------------------------------------------------------------
    # SQL-backed metric routing (large repos)
    # ------------------------------------------------------------------

    def load_metrics_from_sql(self, metrics: dict[str, dict[str, Any]]) -> None:
        """Pre-fill the file-level metric caches from a materialized snapshot.

        *metrics* maps ``node_id`` → a dict with any of ``pagerank``,
        ``betweenness``, ``community_id``, ``in_degree``, ``out_degree``.
        After this call, the corresponding metric methods return the snapshot
        values without recomputing them via NetworkX.
        """
        self._pagerank_cache = {n: float(m.get("pagerank", 0.0)) for n, m in metrics.items()}
        self._betweenness_cache = {n: float(m.get("betweenness", 0.0)) for n, m in metrics.items()}
        self._community_cache = {n: int(m.get("community_id", 0)) for n, m in metrics.items()}
        self._in_degree_cache = {n: int(m.get("in_degree", 0)) for n, m in metrics.items()}
        self._out_degree_cache = {n: int(m.get("out_degree", 0)) for n, m in metrics.items()}
        log.info("graph.metrics_loaded_from_sql", nodes=len(metrics))

    def file_metrics_snapshot(self) -> dict[str, dict[str, Any]]:
        """Return the file-level metrics as a ``node_id → metrics`` dict.

        Used to materialize the ``graph_metrics`` table. Computes every metric
        from NetworkX (or returns the cached/SQL-loaded values when present).
        """
        from repowise.core.analysis.communities import stored_community_id

        pr = self.pagerank()
        bc = self.betweenness_centrality()
        cd = self.community_detection()
        ind = self.in_degree()
        outd = self.out_degree()
        # Sorted: this dict's order becomes the graph_metrics row order, which
        # load_metrics_from_sql then replays into the metric caches. Set
        # iteration order would carry a run's hash seed into the next run's
        # rankings.
        nodes = sorted(set(pr) | set(bc) | set(cd) | set(ind) | set(outd))
        return {
            n: {
                "pagerank": pr.get(n, 0.0),
                "betweenness": bc.get(n, 0.0),
                "community_id": stored_community_id(cd, n),
                "in_degree": ind.get(n, 0),
                "out_degree": outd.get(n, 0),
            }
            for n in nodes
        }

    # ------------------------------------------------------------------
    # Subgraphs
    # ------------------------------------------------------------------

    def file_subgraph(self) -> nx.DiGraph:
        """Return a subgraph containing only file-level nodes and import edges.

        Cached per build — five metric kernels (SCC, PageRank, betweenness,
        in/out degree) read it, and rebuilding the filtered copy per call is
        O(V+E) each time. The cache is guarded by ``_subgraph_lock`` because
        the init pipeline computes metrics concurrently via
        ``asyncio.to_thread``. Callers must treat the result as read-only.
        """
        cached = self._file_subgraph_cache
        if cached is not None:
            return cached
        with self._subgraph_lock:
            if self._file_subgraph_cache is not None:
                return self._file_subgraph_cache
            g = self.graph()
            file_nodes = [
                n
                for n, d in g.nodes(data=True)
                if d.get("node_type", "file") in ("file", "external")
            ]
            sub = g.subgraph(file_nodes).copy()
            # A file never depends on itself; a self-loop only feeds PageRank
            # the node's own rank back to it.
            edges_to_remove = [
                (u, v)
                for u, v, d in sub.edges(data=True)
                if u == v or d.get("edge_type") in NON_CODE_EDGE_TYPES
            ]
            sub.remove_edges_from(edges_to_remove)
            self._file_subgraph_cache = sub
            return sub

    def cycle_subgraph(self) -> nx.DiGraph:
        """Return :meth:`file_subgraph` minus the edges no runtime cycle runs
        through (:func:`~repowise.core.ingestion.cohesion.cannot_close_cycle`).

        A cohesion edge records that two files are one compilation unit — Go
        package siblings, JVM same-package classes, C# partial fragments, a C++
        header/implementation pair — not that one depends on the other. See
        :mod:`repowise.core.ingestion.cohesion`. Left in, they turn every
        cohesive package into a fabricated import cycle.

        A ``dynamic_uses`` edge is a hint match, not a resolved dependency — the
        .NET extractor among others links every file declaring a type of a given
        short name, so two unrelated same-named classes in different projects
        form a false two-file cycle (#2886). Type-only and deferred
        (function-local) imports never run at module load, so they cannot make
        one either. The predicate is shared with
        ``refactoring.graph_signals._is_cycle_edge``: this method feeds the wiki
        SCC pages and the repo-overview cycle list, that one feeds
        ``break_cycle`` plans.

        Kept separate from :meth:`file_subgraph` deliberately: PageRank,
        betweenness and the degree kernels must keep seeing cohesion edges,
        because dead-code and orphan detection are the whole reason the resolver
        passes synthesise them.

        Built lazily — only cycle callers pay for it — and cached like the other
        subgraphs. A ``restricted_view`` rather than a filtered copy: on a 30k-node
        repo a second full copy of the file graph is real memory for a graph we
        only ever read. Callers must treat the result as read-only.
        """
        return self._file_edge_view(
            "_cycle_subgraph_cache",
            lambda base, u, v, d: cannot_close_cycle(d),
        )

    def centrality_subgraph(self) -> nx.DiGraph:
        """Return :meth:`file_subgraph` minus test-to-test edges, for PageRank and betweenness.

        A suite's imports of its own fixtures and helpers say nothing about
        which production files matter, yet they made ``tests/conftest.py`` rank
        beside core modules. An edge with one production endpoint stays: a test
        importing a module is a real (weak) vote for it.

        Degrees and dead code keep :meth:`file_subgraph`: a helper only tests
        import is still reachable. Callers must treat the result as read-only.
        """
        return self._file_edge_view(
            "_centrality_subgraph_cache",
            lambda base, u, v, d: is_test_to_test_edge(base, u, v),
        )

    def _file_edge_view(
        self, cache_attr: str, hide: Callable[[nx.DiGraph, str, str, dict], bool]
    ) -> nx.DiGraph:
        """Cache a ``restricted_view`` of :meth:`file_subgraph` hiding edges where *hide* holds."""
        cached = getattr(self, cache_attr)
        if cached is not None:
            return cached
        # Resolve the base graph BEFORE taking the lock: file_subgraph() takes
        # the same lock, and threading.Lock is not reentrant.
        base = self.file_subgraph()
        with self._subgraph_lock:
            cached = getattr(self, cache_attr)
            if cached is not None:
                return cached
            hidden = [(u, v) for u, v, d in base.edges(data=True) if hide(base, u, v, d)]
            sub = nx.restricted_view(base, [], hidden)
            setattr(self, cache_attr, sub)
            return sub

    def symbol_subgraph(self) -> nx.DiGraph:
        """Return a subgraph of symbol nodes connected by call + heritage edges.

        File-to-symbol ``defines`` edges and class-to-method ``has_method``
        ownership edges are dropped so that the resulting centrality
        scores reflect call/heritage flow rather than containment.

        Cached per build (see :meth:`file_subgraph` for the locking
        rationale). Callers must treat the result as read-only.
        """
        cached = self._symbol_subgraph_cache
        if cached is not None:
            return cached
        with self._subgraph_lock:
            if self._symbol_subgraph_cache is not None:
                return self._symbol_subgraph_cache
            g = self.graph()
            symbol_nodes = [n for n, d in g.nodes(data=True) if d.get("node_type") == "symbol"]
            sub = g.subgraph(symbol_nodes).copy()
            edges_to_remove = [
                (u, v)
                for u, v, d in sub.edges(data=True)
                # Was ("calls", "extends", "implements"), which dropped
                # method_implements — so Go structural interface satisfaction
                # never contributed to symbol centrality.
                if d.get("edge_type") not in SYMBOL_USE_EDGE_TYPES
            ]
            sub.remove_edges_from(edges_to_remove)
            self._symbol_subgraph_cache = sub
            return sub

    # ------------------------------------------------------------------
    # File-level metrics
    # ------------------------------------------------------------------

    def strongly_connected_components(self) -> list[frozenset[str]]:
        """Return SCCs as a list of frozensets, in a run-stable order.

        Computed over :meth:`cycle_subgraph`, so files that are merely siblings
        in one compilation unit do not read as a cycle.

        NetworkX yields components in graph-iteration order, and the graph's
        node insertion order varies between runs (git-indexer threads finish
        in whatever order they finish). Callers that index into this list, such
        as the wiki's SCC page ids and the repo-overview cycle listing, would
        otherwise name the same cycle differently on two runs at the same
        HEAD. Sorting by size then by first member fixes the order to
        something that depends only on the component contents.
        """
        return sorted(
            (frozenset(scc) for scc in nx.strongly_connected_components(self.cycle_subgraph())),
            key=lambda scc: (-len(scc), min(scc)),
        )

    def pagerank(self, alpha: float = 0.85) -> dict[str, float]:
        """Return PageRank scores for file nodes only (cached)."""
        if self._pagerank_cache is not None:
            return self._pagerank_cache
        from ._pagerank import cached_pagerank

        self._pagerank_cache = cached_pagerank(
            self.centrality_subgraph(),
            kind="file",
            alpha=alpha,
            cache=getattr(self, "_centrality_cache", None),
        )
        return self._pagerank_cache

    def betweenness_centrality(self) -> dict[str, float]:
        """Return betweenness centrality for file nodes (cached)."""
        if self._betweenness_cache is not None:
            return self._betweenness_cache
        g = self.centrality_subgraph()
        if g.number_of_nodes() == 0:
            self._betweenness_cache = {}
            return self._betweenness_cache
        self._betweenness_cache = self._betweenness_with_disk_cache("file", g)
        return self._betweenness_cache

    def in_degree(self) -> dict[str, int]:
        """Return in-degree (number of importers) for each file node (cached)."""
        if self._in_degree_cache is not None:
            return self._in_degree_cache
        g = self.file_subgraph()
        self._in_degree_cache = {n: int(d) for n, d in g.in_degree()}
        return self._in_degree_cache

    def out_degree(self) -> dict[str, int]:
        """Return out-degree (number of dependencies) for each file node (cached)."""
        if self._out_degree_cache is not None:
            return self._out_degree_cache
        g = self.file_subgraph()
        self._out_degree_cache = {n: int(d) for n, d in g.out_degree()}
        return self._out_degree_cache

    # ------------------------------------------------------------------
    # Communities
    # ------------------------------------------------------------------

    def community_detection(self) -> dict[str, int]:
        """Assign a community ID to each file node.

        With the disk cache attached, the last full detection is reused while
        the file set (with each file's test flag and language) is unchanged and
        its links have drifted no further than the churn budget betweenness
        uses: an unchanged input gives the same result, a drifted one keeps the
        earlier partition and its community info. The reference stays pinned to
        that detection, so drift accumulates and the first update past the
        budget, or one that adds, removes or reclassifies a file, detects afresh.
        So does any build with ``fresh_communities`` set (an update's full
        health re-score), which an unchanged input still answers from the cache.

        Test and example files never shape the production partition, so when
        the file set changed by them alone the last production partition is
        held to the same rule against the production files and their links,
        and only the placing of test and example files and the community info
        is redone. On an unchanged production input that equals a fresh
        detection, and becomes the new reference.
        """
        if self._community_cache is not None:
            return self._community_cache

        from repowise.core.analysis.communities import (
            file_community_input,
            place_file_communities,
            production_community_input,
            split_file_nodes,
        )

        try:
            repo_path = getattr(self, "_repo_path", None)
            repo_name = repo_path.name if repo_path else None
            files = split_file_nodes(self._graph)
            key = self._community_key(
                "file", lambda: file_community_input(self._graph, repo_name, files)
            )
            reuse = key and self._reusable_communities(
                "file", key, self._churn_budget_for(len(key.nodes), len(key.edges)), False
            )
            extra = reuse[0].extra if reuse else None
            if isinstance(extra, tuple) and len(extra) == 2:
                self._community_cache = dict(reuse[0].assignment)
                self._community_info_cache, self._community_algo = extra
                return self._community_cache
            prod_key = key and self._community_key(
                "file_production", lambda: production_community_input(self._graph, files)
            )
            held = self._held_production_partition(prod_key)
            assignment, info, algo, production = place_file_communities(
                self._graph, repo_name=repo_name, production=held, files=files
            )
            self._community_cache = assignment
            self._community_info_cache = info
            self._community_algo = algo
            # A result on a held partition is not written: the references stay
            # pinned to the last full detection, and writing the cache costs
            # more than placing the test files again.
            if production is not held and key:
                if prod_key:
                    self._store_communities(
                        "file_production",
                        prod_key,
                        production.assignment,
                        extra=production,
                        persist=False,
                    )
                self._store_communities("file", key, assignment, extra=(info, algo))
        except Exception as exc:
            log.warning("community_detection_failed", error=str(exc))
            file_nodes = [
                n for n, d in self._graph.nodes(data=True) if d.get("node_type", "file") == "file"
            ]
            self._community_cache = {n: 0 for n in file_nodes}
            self._community_info_cache = {}
            self._community_algo = "failed"
        return self._community_cache

    def _held_production_partition(self, key: Any | None) -> Any | None:
        """The stored production partition a file detection may stand on, else ``None``."""
        from repowise.core.analysis.communities import ProductionPartition

        if not key:
            return None
        reuse = self._reusable_communities(
            "file_production", key, self._churn_budget_for(len(key.nodes), len(key.edges)), False
        )
        if reuse and isinstance(reuse[0].extra, ProductionPartition):
            return reuse[0].extra
        return None

    def symbol_communities(self) -> dict[str, int]:
        """Assign a community ID to each symbol node using call/heritage edges.

        With the disk cache attached, the last full detection is reused while
        the call graph has drifted from its input no further than the churn
        budget betweenness uses, carried onto the current symbols by
        :func:`~repowise.core.analysis.communities.carry_symbol_communities`.
        The reference stays pinned to that detection, so drift accumulates and
        the first update past the budget, or any build with ``fresh_communities``
        set, detects afresh.
        """
        if self._symbol_community_cache is not None:
            return self._symbol_community_cache

        from repowise.core.analysis.communities import (
            carry_symbol_communities,
            detect_symbol_communities,
            symbol_community_graph,
        )

        try:
            undirected = symbol_community_graph(self._graph)
            key = self._community_key("symbol", lambda: _symbol_community_input(self, undirected))
            reuse = key and self._reusable_communities(
                "symbol", key, self._churn_budget(undirected), True
            )
            if reuse:
                entry, churn = reuse
                self._symbol_community_cache = (
                    dict(entry.assignment)
                    if churn == 0
                    else carry_symbol_communities(entry.assignment, undirected)
                )
                return self._symbol_community_cache
            self._symbol_community_cache = detect_symbol_communities(self._graph, undirected)
            if key:
                self._store_communities("symbol", key, self._symbol_community_cache)
        except Exception as exc:
            log.warning("symbol_community_detection_failed", error=str(exc))
            self._symbol_community_cache = {}
            self._metric_failed = True
        return self._symbol_community_cache

    def _community_key(self, kind: str, build: Callable[[], Any]) -> Any | None:
        """*build*'s partition-input key, or ``None`` without a cache or when it fails."""
        if getattr(self, "_centrality_cache", None) is None:
            return None
        try:
            return build()
        except Exception as exc:
            log.debug("community_cache_key_failed", kind=kind, error=str(exc))
            return None

    def _reusable_communities(
        self, kind: str, key: Any, budget: int, new_nodes_ok: bool
    ) -> tuple[Any, int] | None:
        """``(entry, churn)`` of the stored detection this input may reuse, else ``None``.

        An unchanged input always may. A drifted one may while its churn stays
        within *budget*, no ``fresh_communities`` is asked for, and (unless
        *new_nodes_ok*) its node set is the one detected.
        """
        from repowise.core.analysis.communities import community_code_fingerprint

        try:
            hit = self._centrality_cache.lookup_communities(
                kind,
                signature=key.signature,
                code=community_code_fingerprint(),
                nodes=key.nodes,
                edges=key.edges,
            )
        except Exception as exc:
            log.debug("community_cache_lookup_failed", kind=kind, error=str(exc))
            return None
        if hit is None:
            return None
        entry, node_churn, edge_churn = hit
        churn = node_churn + edge_churn
        drifted_ok = (
            not self.fresh_communities and churn <= budget and (new_nodes_ok or node_churn == 0)
        )
        if entry.signature != key.signature and not drifted_ok:
            return None
        log.info(
            "communities_reused_from_cache",
            kind=kind,
            churn=churn,
            scored_commit=entry.scored_commit,
        )
        return entry, churn

    def _store_communities(
        self,
        kind: str,
        key: Any,
        assignment: dict[str, int],
        extra: Any = None,
        persist: bool = True,
    ) -> None:
        """Pin a full detection as *kind*'s reference; best-effort like every cache write."""
        from repowise.core.analysis.communities import community_code_fingerprint

        try:
            self._centrality_cache.put_communities(
                kind,
                signature=key.signature,
                code=community_code_fingerprint(),
                assignment=assignment,
                nodes=key.nodes,
                edges=key.edges,
                scored_commit=self._head_commit,
                extra=extra,
                persist=persist,
            )
        except Exception as exc:
            log.debug("community_cache_store_failed", kind=kind, error=str(exc))

    def community_info(self) -> dict[int, Any]:
        """Return metadata for each file-level community."""
        if self._community_info_cache is None:
            assignment = self.community_detection()
            if self._community_info_cache is None:
                # The store keeps each file's community id, not what describes it.
                self._community_info_cache = self._info_of_stored_communities(assignment)
        return self._community_info_cache or {}

    def _info_of_stored_communities(self, assignment: dict[str, int]) -> dict[int, Any]:
        """The info of a partition read from the store, ``{}`` when the files moved on."""
        from repowise.core.analysis.communities import (
            ProductionPartition,
            place_file_communities,
            split_file_nodes,
        )

        files = split_file_nodes(self._graph)
        if any(path not in assignment for path in files.production):
            return {}
        held = ProductionPartition(
            {path: assignment[path] for path in files.production}, {}, frozenset(), "stored"
        )
        repo_path = getattr(self, "_repo_path", None)
        return place_file_communities(
            self._graph,
            repo_name=repo_path.name if repo_path else None,
            production=held,
            files=files,
        )[1]

    # ------------------------------------------------------------------
    # Symbol-level metrics
    # ------------------------------------------------------------------

    def symbol_pagerank(self, alpha: float = 0.85) -> dict[str, float]:
        """Return PageRank scores for symbol nodes only (cached).

        Computed on the call/heritage symbol subgraph — this is what the
        UI's per-symbol "graph metrics" panel reads. Without it every
        symbol shows ``Not indexed in graph``.
        """
        if self._symbol_pagerank_cache is not None:
            return self._symbol_pagerank_cache
        from ._pagerank import cached_pagerank

        sub = self.symbol_subgraph()
        if sub.number_of_nodes() == 0:
            self._symbol_pagerank_cache = {}
            return self._symbol_pagerank_cache
        self._symbol_pagerank_cache = cached_pagerank(
            sub,
            kind="symbol",
            alpha=alpha,
            cache=getattr(self, "_centrality_cache", None),
        )
        self._release_symbol_subgraph()
        return self._symbol_pagerank_cache

    def symbol_uses(self) -> dict[str, SymbolUse]:
        """Production callers per symbol (see :func:`symbol_use_counts`).

        Uncached: one linear pass over the edges, read once per selection.
        """
        return symbol_use_counts(self.graph())

    def symbol_betweenness_centrality(self) -> dict[str, float]:
        """Return betweenness centrality for symbol nodes (cached)."""
        if self._symbol_betweenness_cache is not None:
            return self._symbol_betweenness_cache
        sub = self.symbol_subgraph()
        if sub.number_of_nodes() == 0:
            self._symbol_betweenness_cache = {}
            return self._symbol_betweenness_cache
        self._symbol_betweenness_cache = self._betweenness_with_disk_cache("symbol", sub)
        self._release_symbol_subgraph()
        return self._symbol_betweenness_cache

    def _release_symbol_subgraph(self) -> None:
        """Drop the cached symbol subgraph once both symbol kernels have scored it.

        It is a full copy of every symbol node and call edge, and these two
        kernels are its only readers; kept, it sat beside the graph for the
        rest of the run. A later caller gets it rebuilt on demand.
        """
        if self._symbol_pagerank_cache is not None and self._symbol_betweenness_cache is not None:
            with self._subgraph_lock:
                self._symbol_subgraph_cache = None

    def betweenness_scoring(self, kind: str) -> Any | None:
        """Return the provenance of *kind*'s betweenness, or ``None`` if unscored.

        A :class:`~._centrality_cache.BetweennessScoring`. Persistence stamps
        each node from it, so a symbol that appeared after the last exact
        scoring is recorded as never scored rather than as a legitimate zero.
        """
        return self._betweenness_scoring.get(kind)

    def _churn_budget(self, g: nx.DiGraph) -> int:
        """How far *g* may drift from its last exact scoring before rescoring.

        Zero below :data:`_CHURN_BUDGET_MIN_COST`: there the recompute takes
        under a second, so trading accuracy for it buys nothing and small graphs
        keep exact-signature-only reuse. Above it, proportional to the graph,
        because the same absolute delta perturbs a large ranking far less than
        a small one.
        """
        return self._churn_budget_for(g.number_of_nodes(), g.number_of_edges())

    @staticmethod
    def _churn_budget_for(n: int, e: int) -> int:
        """:meth:`_churn_budget` of a graph with *n* nodes and *e* edges."""
        if n * e < _CHURN_BUDGET_MIN_COST:
            return 0
        return int((n + e) * _CHURN_BUDGET_FRACTION)

    def _betweenness_with_disk_cache(self, kind: str, g: nx.DiGraph) -> dict[str, float]:
        """Compute betweenness for *g*, consulting the structure-keyed disk cache.

        With a cache attached (see ``GraphBuilder(centrality_cache_dir=...)``)
        the previous exact scoring is reused both when the structure is
        unchanged and when it has drifted no further than the churn budget.
        Drifting past the budget, cache errors, or no cache all fall through to
        the exact computation used before.
        """
        cache = getattr(self, "_centrality_cache", None)
        signature: str | None = None
        if cache is not None:
            try:
                signature = cache.signature(kind, g)
                hit = cache.lookup(kind, g, signature=signature, max_churn=self._churn_budget(g))
                if hit is not None:
                    log.info(
                        "betweenness_reused_from_cache",
                        kind=kind,
                        nodes=len(hit.values),
                        churn=hit.churn,
                        scored_commit=hit.scored_commit,
                    )
                    self._betweenness_scoring[kind] = hit
                    return hit.values
            except Exception as exc:
                log.debug("centrality_cache_lookup_failed", kind=kind, error=str(exc))
                signature = None

        n = g.number_of_nodes()
        if n > _LARGE_REPO_THRESHOLD:
            k = min(500, n)
            # Seeded: k-sampling is the one randomized kernel left in the
            # pipeline. Unseeded it made every large-repo index emit a
            # different betweenness ranking (typst's entry-point order
            # flapped between runs). The kernel also fixes the population
            # order the sample is drawn from.
            from ._sampled_betweenness import sampled_betweenness_centrality

            values = sampled_betweenness_centrality(g, k=k, seed=42)
        elif kind == "symbol":
            values = _exact_symbol_betweenness(g)
        else:
            from ._betweenness import betweenness_centrality_fast

            values = betweenness_centrality_fast(g, normalized=True)
        from ._centrality_cache import BetweennessScoring

        self._betweenness_scoring[kind] = BetweennessScoring(values, self._head_commit, 0)
        if cache is not None and signature is not None:
            try:
                cache.put(kind, signature, values, graph=g, scored_commit=self._head_commit)
            except Exception as exc:
                log.debug("centrality_cache_store_failed", kind=kind, error=str(exc))
        return values

    # ------------------------------------------------------------------
    # Execution flows + bulk priming
    # ------------------------------------------------------------------

    def execution_flows(self, config: Any | None = None) -> Any:
        """Trace execution flows from entry-point symbols (cached when ``config`` is None).

        With the disk cache attached, a default trace is reused across runs on an
        exact ``execution_flow_signature`` match, except on a build with
        ``fresh_communities`` set, which traces afresh and replaces it.
        """
        from repowise.core.analysis.execution_flows import (
            ExecutionFlowReport,
            trace_execution_flows,
        )

        # Only the no-config path is cached — callers that pass custom
        # FlowConfig still get a fresh trace.
        if config is None and self._execution_flow_cache is not None:
            return self._execution_flow_cache

        file_cd = self.community_detection()
        merged_cd: dict[str, int] = dict(file_cd)

        sym_cd = self.symbol_communities()
        merged_cd.update(sym_cd)

        for node_id in self._graph.nodes():
            if node_id not in merged_cd and "::" in node_id:
                file_path = file_of_symbol(node_id)
                if file_path in file_cd:
                    merged_cd[node_id] = file_cd[file_path]

        signature = self._flow_signature(merged_cd) if config is None else None
        stored = self._reusable_flows(signature)
        if stored is not None:
            self._execution_flow_cache = stored
            return stored

        try:
            report = trace_execution_flows(self._graph, merged_cd, config)
        except Exception as exc:
            log.warning("execution_flow_tracing_failed", error=str(exc))
            if config is None:
                self._metric_failed = True
            report = ExecutionFlowReport(
                total_entry_points_scored=0,
                total_flows=0,
                flows=[],
            )
            signature = None
        if config is None:
            self._execution_flow_cache = report
            if signature is not None:
                self._store_flows(signature, report)
        return report

    def _flow_signature(self, community_map: dict[str, int]) -> str | None:
        """The disk cache key of a default trace, or ``None`` without a cache or on failure."""
        if getattr(self, "_centrality_cache", None) is None:
            return None
        from repowise.core.analysis.execution_flows import execution_flow_signature

        try:
            return execution_flow_signature(self._graph, community_map)
        except Exception as exc:
            log.debug("execution_flow_signature_failed", error=str(exc))
            return None

    def _reusable_flows(self, signature: str | None) -> Any | None:
        """The report stored for *signature*, unless this build asked for fresh analysis."""
        if signature is None or self.fresh_communities:
            return None
        try:
            report = self._centrality_cache.lookup_flows(signature=signature)
        except Exception as exc:
            log.debug("execution_flow_cache_lookup_failed", error=str(exc))
            return None
        if report is not None:
            log.info("execution_flows_reused_from_cache")
        return report

    def _store_flows(self, signature: str, report: Any) -> None:
        """Persist a default trace; best-effort like every cache write."""
        try:
            self._centrality_cache.put_flows(signature=signature, report=report)
        except Exception as exc:
            log.debug("execution_flow_cache_store_failed", error=str(exc))

    def metric_memo(self) -> dict[str, Any] | None:
        """Every primed global metric as one picklable record, or ``None``.

        ``None`` while any kernel is unprimed or fell back after a failure: a
        memo is replayed as the answer for an unchanged graph, so a failure
        must be retried, not kept.
        """
        values = {name: getattr(self, name) for name in _MEMO_CACHES}
        if (
            any(value is None for value in values.values())
            or self._community_algo == "failed"
            or getattr(self, "_metric_failed", False)
        ):
            return None
        return {
            **values,
            "_community_algo": self._community_algo,
            "_betweenness_scoring": dict(self._betweenness_scoring),
        }

    def restore_metric_memo(self, memo: Any) -> bool:
        """Prime every metric cache from a :meth:`metric_memo` record; whether it applied.

        The caller vouches that the graph is the one the memo was computed on.
        """
        if not isinstance(memo, dict) or any(memo.get(name) is None for name in _MEMO_CACHES):
            return False
        for name in _MEMO_CACHES:
            setattr(self, name, memo[name])
        self._community_algo = memo.get("_community_algo") or ""
        self._metric_failed = False
        self._betweenness_scoring = dict(memo.get("_betweenness_scoring") or {})
        return True

    async def compute_metrics_parallel(self) -> None:
        """Eagerly populate all metric caches with fan-out parallelism.

        Runs PageRank, betweenness, file/symbol community detection in
        parallel via ``asyncio.gather`` + ``asyncio.to_thread`` (the
        scipy- and igraph-backed kernels release the GIL during heavy
        compute, so true parallelism is achievable). Execution flows then
        run after, since they depend on the community caches.

        Calling this is optional — every metric falls back to lazy
        computation, so existing call sites keep working unchanged.
        """
        import asyncio as _asyncio

        await _asyncio.gather(
            _asyncio.to_thread(self.pagerank),
            _asyncio.to_thread(self.betweenness_centrality),
            _asyncio.to_thread(self.symbol_pagerank),
            _asyncio.to_thread(self.symbol_betweenness_centrality),
            _asyncio.to_thread(self.community_detection),
            _asyncio.to_thread(self.symbol_communities),
        )
        # execution_flows reads from the community caches just primed above.
        await _asyncio.to_thread(self.execution_flows)

    def node_membership_snapshot(self) -> dict[str, dict[str, Any]]:
        """Materialize SCC + symbol-community memberships as a ``node_id → {...}`` map.

        Two structural facts the graph carries but never persisted as rows:

        - **File-level SCCs** (import cycles). Only non-trivial components
          (``size >= 2``) are emitted — a singleton is not a cycle — each with
          a stable ``scc_id`` and the cycle ``scc_size``.
        - **Symbol communities** (call/heritage clusters). Only communities of
          ``size >= 2`` are emitted (a lone symbol is not a community).

        Read back by the web layer (and the break-cycle / move-method
        detectors' downstream queries) without rebuilding the NetworkX graph.
        Computed from the cached metric kernels, so calling it is cheap once
        the graph is built.
        """
        out: dict[str, dict[str, Any]] = {}

        # strongly_connected_components() is run-stably ordered, so the
        # scc_id persisted on GraphNodeMembership names the same cycle across
        # runs at the same HEAD.
        for scc_id, scc in enumerate(self.strongly_connected_components()):
            if len(scc) < 2:
                continue
            for node in scc:
                out[node] = {
                    "node_type": "file",
                    "scc_id": scc_id,
                    "scc_size": len(scc),
                    "symbol_community_id": None,
                }

        sym_communities = self.symbol_communities()
        community_sizes: dict[int, int] = {}
        for cid in sym_communities.values():
            community_sizes[cid] = community_sizes.get(cid, 0) + 1
        for node, cid in sym_communities.items():
            if community_sizes.get(cid, 0) < 2:
                continue
            entry = out.get(node)
            if entry is None:
                out[node] = {
                    "node_type": "symbol",
                    "scc_id": None,
                    "scc_size": 0,
                    "symbol_community_id": int(cid),
                }
            else:
                entry["symbol_community_id"] = int(cid)
        return out
