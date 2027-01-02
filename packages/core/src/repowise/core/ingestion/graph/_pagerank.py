"""PageRank over a metric subgraph, reused from the centrality cache when the structure is unchanged."""

from __future__ import annotations

from typing import Any

import networkx as nx
import structlog

log = structlog.get_logger(__name__)

try:
    # networkx's own power iteration, without the scipy sparse solver that
    # nx.pagerank dispatches to. Same arguments and scores (to float rounding),
    # pure Python. It is private but unchanged across networkx 3.3 to 3.6; if a
    # release removes it, nx.pagerank (which needs scipy installed) takes over.
    from networkx.algorithms.link_analysis.pagerank_alg import (
        _pagerank_python as _power_iteration,
    )
except ImportError:
    _power_iteration = nx.pagerank


def _unweighted_arcs(g: nx.Graph, weight: str | None) -> tuple[list[int], list[int]] | None:
    """Source and target positions of every edge, in node order; ``None`` when a weight counts."""
    if not g.is_directed() or g.is_multigraph():
        return None
    position = {node: i for i, node in enumerate(g)}
    sources: list[int] = []
    targets: list[int] = []
    for u, v, w in g.edges(data=weight, default=1):
        if w != 1:
            return None
        sources.append(position[u])
        targets.append(position[v])
    return sources, targets


def _iterate_arrays(
    nodes: list[Any],
    sources: list[int],
    targets: list[int],
    *,
    alpha: float,
    max_iter: int,
    tol: float,
) -> dict[Any, float]:
    """``_power_iteration`` over numpy arrays, equal to it in every bit.

    Scores are stored and compared, so the additions keep networkx's order: a
    node gets the share of each earlier source, then its own constant, then the
    later sources. ``bincount`` adds in array order, so the constant travels as
    one more arc per node, sorted in behind that node's edges. The two sums stay
    the builtin ``sum``, which rounds differently from numpy's.
    """
    import numpy as np

    n = len(nodes)
    edges = len(sources)
    src = np.array(sources, dtype=np.int64)
    out_degree = np.bincount(src, minlength=n)
    dangling = np.flatnonzero(out_degree == 0)
    share = 1 / out_degree[src]
    order = np.argsort(np.concatenate([src, np.arange(n)]), kind="stable")
    into = np.concatenate([np.array(targets, dtype=np.int64), np.arange(n)])[order]
    added = np.empty(edges + n)

    base = 1.0 / n
    x = np.full(n, base)
    for _ in range(max_iter):
        last = x
        dangling_sum = alpha * sum(last[dangling].tolist())
        added[:edges] = alpha * last[src] * share
        added[edges:] = dangling_sum * base + (1.0 - alpha) * base
        x = np.bincount(into, weights=added[order], minlength=n)
        if sum(np.abs(x - last).tolist()) < n * tol:
            return dict(zip(nodes, x.tolist(), strict=True))
    raise nx.PowerIterationFailedConvergence(max_iter)


def pagerank(
    g: nx.Graph,
    alpha: float = 0.85,
    personalization: dict[Any, float] | None = None,
    max_iter: int = 100,
    tol: float = 1.0e-6,
    nstart: dict[Any, float] | None = None,
    weight: str | None = "weight",
    dangling: dict[Any, float] | None = None,
) -> dict[Any, float]:
    """``nx.pagerank`` without scipy: the same arguments, defaults and errors."""
    if personalization is None and nstart is None and dangling is None and len(g):
        arcs = _unweighted_arcs(g, weight)
        if arcs is not None:
            return _iterate_arrays(list(g), *arcs, alpha=alpha, max_iter=max_iter, tol=tol)
    return _power_iteration(
        g,
        alpha=alpha,
        personalization=personalization,
        max_iter=max_iter,
        tol=tol,
        nstart=nstart,
        weight=weight,
        dangling=dangling,
    )


def _compute(g: nx.DiGraph, alpha: float, kind: str) -> dict[str, float]:
    try:
        return pagerank(g, alpha=alpha)
    except nx.PowerIterationFailedConvergence:
        log.warning("pagerank_did_not_converge_using_uniform_scores", kind=kind)
        n = g.number_of_nodes()
        return {node: 1.0 / n for node in g.nodes()}


def _is_unweighted(g: nx.DiGraph) -> bool:
    # The signature hashes structure only, but PageRank reads edge weights.
    # Every metric edge weighs 1 today; a graph that breaks that is not cached.
    return all(d.get("weight", 1) == 1 for _, out in g.adjacency() for d in out.values())


def cached_pagerank(
    g: nx.DiGraph, *, kind: str, alpha: float, cache: Any | None
) -> dict[str, float]:
    """PageRank of *g*, served from *cache* when *kind* was last scored on this exact structure.

    A body-only edit leaves every metric subgraph unchanged, so the update
    reruns nothing. Cache errors degrade to a fresh computation.
    """
    if g.number_of_nodes() == 0:
        return {}
    if not _is_unweighted(g):
        cache = None
    signature: str | None = None
    if cache is not None:
        try:
            signature = cache.signature(kind, g)
            hit = cache.lookup_pagerank(kind, signature=signature, alpha=alpha)
            if hit is not None:
                log.debug("pagerank_reused_from_cache", kind=kind, nodes=len(hit))
                return hit
        except Exception as exc:
            log.warning("pagerank_cache_lookup_failed", kind=kind, error=str(exc))
            signature = None

    values = _compute(g, alpha, kind)
    if cache is not None and signature is not None:
        try:
            cache.put_pagerank(kind, signature=signature, alpha=alpha, values=values)
        except Exception as exc:
            log.warning("pagerank_cache_store_failed", kind=kind, error=str(exc))
    return values
