"""Structure-keyed disk cache for betweenness centrality.

Exact betweenness (Brandes) is the most expensive metric kernel on every
ingest — and an incremental ``repowise update`` recomputes it for the whole
graph even when the docstring-only edit it processed didn't change a single
edge. Betweenness is a pure function of the *structure* of the (unweighted)
subgraph it runs on, so values cache safely keyed by a signature over the
sorted node and edge sets: content edits that don't move call/heritage/import
edges hit exactly.

A structural change used to mean a full recompute, which made "add one
function" the most expensive shape of edit there is — an order of magnitude
dearer than a body-only one. It barely moves the answer: on a 13k-symbol graph
one added function left every surviving rank within four places. So
:meth:`CentralityCache.lookup` serves the last exact scoring while the graph
has drifted no further from it than ``max_churn`` nodes-plus-edges, and reports
how far that is.

The reference set stays pinned to the last *exact* scoring rather than
advancing on each reuse, so churn accumulates monotonically and the staleness
window cannot be walked past one edit at a time.

One entry per kind (``file`` / ``symbol``) — the cache answers "how far is the
graph from the one I last scored?", not a history. Thread-safe because the init
pipeline computes both kinds concurrently. Best-effort by design: any
load/save error degrades to a fresh computation.

PageRank rides in the same file, reused only on an exact signature match (and
only for unweighted graphs, see ``cached_pagerank``). A reused value is the one
the previous run computed and persisted; a fresh one would normally differ only
in the last bits, because summation follows insertion order. So does the last
default execution-flow report, keyed by ``execution_flow_signature``.

Note for the >30k-node sampled path (``nx.betweenness_centrality(k=...)``):
sampling is seedless, so recomputing the same graph yields slightly
different values run to run. A cache hit returns the previously sampled
values — deterministic where the status quo was not.
"""

from __future__ import annotations

import hashlib
import threading
import weakref
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Any

import structlog

from repowise.core.cache_seal import dump_sealed_pickle, load_sealed_pickle

log = structlog.get_logger(__name__)

# 2 when betweenness was made order-independent: the signature keys on graph
# structure only, so a warm cache would keep serving the old, insertion-order-
# dependent values and two installs at the same commit would still disagree.
# 3 when entries gained the scored edge set and commit, needed to answer "how
# far has the graph drifted, and which nodes were never in this scoring".
# 4 when file betweenness moved to the graph without test-to-test edges; a
# churn-budget hit would otherwise keep serving the old scoring.
_CACHE_VERSION = 4
_CACHE_FILENAME = "centrality_cache.pkl"

__all__ = [
    "BetweennessScoring",
    "CentralityCache",
    "CommunityEntry",
    "fingerprints",
    "subgraph_signature",
]


def subgraph_signature(graph) -> str:
    """Hash the structure (sorted nodes + edges) of *graph*.

    Attributes are deliberately excluded — betweenness on these subgraphs is
    unweighted, and the subgraph constructors already filtered edges by type.
    """
    h = hashlib.sha256()
    nodes = sorted(graph.nodes())
    _hash_terminated(h, nodes)
    h.update(b"\x01")
    if graph.is_directed():
        # ``sorted(graph.edges())``'s order, without a tuple per edge.
        _hash_terminated(h, (f"{u}\x00{v}" for u in nodes for v in sorted(graph.adj[u])))
    else:
        _hash_terminated(h, (f"{u}\x00{v}" for u, v in sorted(graph.edges())))
    return h.hexdigest()


def _hash_terminated(h, items) -> None:
    """Feed *h* each of *items* followed by a NUL, encoded a block at a time."""
    items = iter(items)
    while block := list(islice(items, 4096)):
        block.append("")
        h.update("\x00".join(block).encode("utf-8", "replace"))


def fingerprints(items) -> frozenset[int]:
    """64-bit fingerprints of *items* (strings), so drift can be counted by set difference."""
    return frozenset(
        int.from_bytes(hashlib.blake2b(item.encode(errors="replace"), digest_size=8).digest(), "big")
        for item in items
    )


def _edge_fingerprints(graph) -> frozenset[int]:
    """Fingerprint each edge, so churn can be *counted* and not just detected.

    The signature answers "identical?"; measuring drift needs a set difference.
    Fingerprints rather than the ``(u, v)`` pairs because this is persisted per
    repository and each pair is two full symbol paths.
    """
    return frozenset(
        int.from_bytes(
            hashlib.blake2b(f"{u}\x00{v}".encode(errors="replace"), digest_size=8).digest(),
            "big",
        )
        for u, v in graph.edges()
    )


@dataclass(frozen=True)
class _Entry:
    """One kind's last exact scoring, and the structure it was scored on."""

    signature: str
    values: dict[str, float]
    edges: frozenset[int]
    scored_commit: str | None


@dataclass(frozen=True)
class CommunityEntry:
    """One kind's last full community detection, and the input it ran on.

    *code* is the partition code's fingerprint; an entry from other code is never
    reused. *nodes* and *edges* fingerprint the input (:func:`fingerprints`).
    *extra* is whatever else the detection returned (the file kind's community
    info and algorithm name).
    """

    code: str
    signature: str
    assignment: dict[str, int]
    nodes: frozenset[int]
    edges: frozenset[int]
    scored_commit: str | None
    extra: Any = None


@dataclass(frozen=True)
class BetweennessScoring:
    """Cached values, plus what a caller needs to judge their age.

    ``churn`` is how many nodes and edges the graph now differs by from the one
    these were computed on — 0 for an exact hit. Nodes absent from ``values``
    appeared since and have never been scored; callers must say so rather than
    let them read as a legitimate 0.0.
    """

    values: dict[str, float]
    scored_commit: str | None
    churn: int


class CentralityCache:
    """Pickle-backed ``kind -> last exact scoring`` store."""

    def __init__(self, cache_dir: Path | str) -> None:
        self._path = Path(cache_dir) / _CACHE_FILENAME
        self._entries: dict[str, _Entry] = {}
        # kind -> (signature, alpha, values). Exact-signature reuse only: unlike
        # betweenness, PageRank is cheap enough that drift is never worth serving.
        self._pagerank: dict[str, tuple[str, float, dict[str, float]]] = {}
        # kind -> last full community detection; reused like betweenness.
        self._communities: dict[str, CommunityEntry] = {}
        # (signature, report) of the last default-config flow trace; exact reuse only.
        self._flows: tuple[str, Any] | None = None
        self._lock = threading.Lock()
        self._loaded = False
        self._signatures: dict[str, tuple[weakref.ref, str]] = {}
        self._signature_lock = threading.Lock()
        # Between :meth:`hold` and :meth:`release`: whether a put waits for the write there.
        self._holding = False
        self._unsaved = False

    def __getstate__(self) -> dict:
        # A ``threading.Lock`` is not picklable, and the GraphBuilder that owns
        # this cache is pickled to hand graph state across a process boundary
        # (e.g. the hosted static-state bundle). Drop the lock here; the entries
        # are the only state worth carrying. ``__setstate__`` restores a fresh
        # lock.
        state = self.__dict__.copy()
        state["_lock"] = None
        state["_signature_lock"] = None
        state["_signatures"] = {}  # weak references do not pickle
        state["_holding"] = state["_unsaved"] = False
        return state

    def __setstate__(self, state: dict) -> None:
        self.__dict__.update(state)
        self._lock = threading.Lock()
        self._signature_lock = threading.Lock()
        self.__dict__.setdefault("_signatures", {})
        self.__dict__.setdefault("_pagerank", {})
        self.__dict__.setdefault("_communities", {})
        self.__dict__.setdefault("_flows", None)
        self.__dict__.setdefault("_holding", False)
        self.__dict__.setdefault("_unsaved", False)

    def hold(self) -> None:
        """Write the file once for the cheap results put from here on, at :meth:`release`.

        The file holds every kind, so each write costs as much as all of them.
        Betweenness takes minutes to score on a large repository and is still
        written at once, for a run that is stopped.
        """
        with self._lock:
            self._holding = True

    def release(self) -> None:
        """End :meth:`hold` and write what waited."""
        with self._lock:
            self._holding = False
            if self._unsaved:
                self._save_locked()

    def _save_or_hold(self) -> None:
        """Persist now, or at :meth:`release`; caller holds ``_lock``."""
        if self._holding:
            self._unsaved = True
        else:
            self._save_locked()

    def signature(self, kind: str, graph) -> str:
        """:func:`subgraph_signature` of *graph*, hashed once per subgraph object.

        PageRank and betweenness of a kind run on the same subgraph, often on
        concurrent threads; the lock makes the second caller wait for the first
        hash instead of repeating it. Weakly held so a released subgraph frees.
        """
        with self._signature_lock:
            memo = self._signatures.get(kind)
            if memo is not None and memo[0]() is graph:
                return memo[1]
            signature = subgraph_signature(graph)
            self._signatures[kind] = (weakref.ref(graph), signature)
            return signature

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            payload = load_sealed_pickle(self._path, domain=_CACHE_FILENAME)
            if payload.get("version") != _CACHE_VERSION:
                return
            self._entries = payload.get("entries", {})
            # Optional key: files written before PageRank was cached lack it.
            self._pagerank = payload.get("pagerank", {})
            self._communities = payload.get("communities", {})
            # Optional key: files written before flows were cached read as a miss.
            self._flows = payload.get("flows")
        except FileNotFoundError:
            return
        except Exception as exc:  # corrupt / unsigned / unreadable -> recompute
            log.debug("centrality_cache_load_failed", error=str(exc))

    def _save_locked(self) -> None:
        """Persist every entry atomically; caller holds ``_lock``."""
        try:
            payload = {
                "version": _CACHE_VERSION,
                "entries": self._entries,
                "pagerank": self._pagerank,
                "communities": self._communities,
                "flows": self._flows,
            }
            dump_sealed_pickle(self._path, payload, domain=_CACHE_FILENAME)
            self._unsaved = False
        except Exception as exc:
            log.debug("centrality_cache_save_failed", error=str(exc))

    def lookup_pagerank(
        self, kind: str, *, signature: str, alpha: float
    ) -> dict[str, float] | None:
        """Return *kind*'s stored PageRank if it was computed on this exact structure."""
        with self._lock:
            self._ensure_loaded()
            entry = self._pagerank.get(kind)
        if entry is None or entry[0] != signature or entry[1] != alpha:
            return None
        return dict(entry[2])

    def put_pagerank(
        self, kind: str, *, signature: str, alpha: float, values: dict[str, float]
    ) -> None:
        """Record *kind*'s PageRank for this structure and persist atomically."""
        with self._lock:
            self._ensure_loaded()
            self._pagerank[kind] = (signature, alpha, dict(values))
            self._save_or_hold()

    def lookup_flows(self, *, signature: str) -> Any | None:
        """The stored flow report if it was traced on this exact signature, else ``None``."""
        with self._lock:
            self._ensure_loaded()
            entry = self._flows
        if not isinstance(entry, tuple) or len(entry) != 2 or entry[0] != signature:
            return None
        return entry[1]

    def put_flows(self, *, signature: str, report: Any) -> None:
        """Record the flow report traced on *signature* and persist atomically."""
        with self._lock:
            self._ensure_loaded()
            self._flows = (signature, report)
            self._save_or_hold()

    def lookup(
        self, kind: str, graph, *, signature: str, max_churn: int
    ) -> BetweennessScoring | None:
        """Return the last exact scoring for *kind* if *graph* is close enough.

        ``None`` when there is no entry, or when the graph has drifted further
        than *max_churn* nodes-plus-edges from the one that was scored; both
        mean the caller must recompute.
        """
        with self._lock:
            self._ensure_loaded()
            entry = self._entries.get(kind)
        if entry is None:
            return None
        if entry.signature == signature:
            return BetweennessScoring(dict(entry.values), entry.scored_commit, 0)
        # Both compute paths return one entry per node, so the scored node set
        # is the values' keys.
        nodes = set(graph.nodes())
        scored = entry.values.keys()
        churn = len(nodes - scored) + len(scored - nodes)
        churn += len(_edge_fingerprints(graph) ^ entry.edges)
        if churn > max_churn:
            return None
        return BetweennessScoring(dict(entry.values), entry.scored_commit, churn)

    def put(
        self,
        kind: str,
        signature: str,
        values: dict[str, float],
        *,
        graph,
        scored_commit: str | None,
    ) -> None:
        """Record an exact scoring for *kind* and persist atomically."""
        with self._lock:
            self._ensure_loaded()
            self._entries[kind] = _Entry(
                signature, dict(values), _edge_fingerprints(graph), scored_commit
            )
            self._save_locked()

    def lookup_communities(
        self,
        kind: str,
        *,
        signature: str,
        code: str,
        nodes: frozenset[int] | None = None,
        edges: frozenset[int] | None = None,
    ) -> tuple[CommunityEntry, int, int] | None:
        """*kind*'s last full detection, with how far the input has drifted from it.

        Returns ``(entry, node churn, edge churn)``: ``(entry, 0, 0)`` on an exact
        *signature* match, the counted drift when the caller passes the input's
        *nodes* and *edges* fingerprints (:func:`fingerprints`), else ``None``.
        ``None`` too when there is no entry or it is from other partition code.
        Judging the drift is the caller's: kinds tolerate different changes.
        """
        with self._lock:
            self._ensure_loaded()
            entry = self._communities.get(kind)
        if entry is None or entry.code != code:
            return None
        if entry.signature == signature:
            return entry, 0, 0
        if nodes is None or edges is None:
            return None
        return entry, len(nodes ^ entry.nodes), len(edges ^ entry.edges)

    def put_communities(
        self,
        kind: str,
        *,
        signature: str,
        code: str,
        assignment: dict[str, int],
        nodes: frozenset[int] = frozenset(),
        edges: frozenset[int] = frozenset(),
        scored_commit: str | None,
        extra: Any = None,
        persist: bool = True,
    ) -> None:
        """Record a full detection for *kind* and persist atomically.

        ``persist=False`` holds it for the next put that persists, so two kinds
        detected together cost one write of the whole cache.
        """
        with self._lock:
            self._ensure_loaded()
            self._communities[kind] = CommunityEntry(
                code, signature, dict(assignment), nodes, edges, scored_commit, extra
            )
            if persist:
                self._save_or_hold()
