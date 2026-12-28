"""Cross-function io-in-loop / N+1 detection (the Tier-B moat).

The same-function detector (``complexity.walker`` + ``biomarkers.io_in_loop``)
catches a sink *written directly inside* a loop. The pattern no commodity
linter ships is the **cross-function** one: a loop in function ``A`` calls a
helper ``B`` (directly, or transitively within a few hops) and ``B`` executes an
I/O boundary. Each loop iteration pays for ``B``'s round-trip — an N+1 — but the
loop and the sink live in different functions, so a file-local pass cannot see
it.

This module is the bridge between three things that already exist:

  * the walker's per-function facts (:class:`PerfFnFacts`) — which callees each
    function invokes inside a loop body, and which functions hold a *bare*
    (non-loop) sink;
  * the resolved symbol-level ``calls`` graph the engine already has (file +
    symbol nodes, ``calls`` edges between ``path::name`` symbol ids);
  * the sink-agnostic :mod:`.reachability` walk.

It runs **once per analyze()** and is ``O(V + E)`` bounded by ``max_depth``:
one pass to index symbol nodes, one pass to extract ``calls`` adjacency, one
multi-source reverse BFS from the sink-holding functions, then a cheap
per-function lookup. No new graph is built; the depth bound and the
BFS-from-sinks memoization keep it inside the index-time budget.

Soundness (honest limits — these cap recall, never precision):

  * **Static call graph.** Dynamic dispatch, monkeypatching, callbacks passed
    as values, and reflection produce no ``calls`` edge, so a sink reached only
    that way is invisible. ORM lazy-loading (a sink that fires on attribute
    access, not a visible call) is likewise out of reach.
  * **Depth bound.** ``max_depth`` bounds the reachability walk *from the
    loop-nested callee* to the sink (per the design); the loop owner ``A`` is
    one further labelling hop in the reported path, not a counted reachability
    hop. Chains longer than that from the callee are not followed.
  * **First-hop compatibility.** New indexes retain the resolved call's source
    line, so the loop-nested call selects the exact graph edge. Indexes created
    before that fact existed fall back to matching the owner's resolved callees
    by name until the next refresh.
  * **Caches.** A cached function with parameters counts as run on every call,
    also when the loop passes it the same value each time.
  * **Incremental runs.** When only a subset of files is walked, a sink-holding
    callee that was not itself re-walked is absent from the sink set; full
    detection requires a whole-repo analyze (the index recomputes there).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from repowise.core.ingestion.decorator_names import decorator_base

from .callgraph import CallGraphIndex
from .sink_reach import collect_sink_reaching_hits

if TYPE_CHECKING:
    from ..complexity import FileComplexity, PerfHit

# Cross-function hits carry this so the biomarker can phrase them distinctly
# while still scoring under the same ``io_in_loop`` / ``performance`` budget.
CROSSFN_KIND = "io_in_loop"

_CACHES = frozenset({"lru_cache", "cache"})
_NO_PARAMETERS = re.compile(r"def\s+\w+\s*\(\s*\)")
_CACHES_NOTHING = re.compile(r"(?:\(|\bmaxsize\s*=)\s*(?:0|False)\b")


def _functools_caches(parsed: Any) -> set[str]:
    """How *parsed* writes ``functools.cache`` / ``lru_cache``, aliases included."""
    names: set[str] = set()
    for imp in parsed.imports:
        if imp.module_path != "functools":
            continue
        for bound in imp.bindings:
            if bound.is_module_alias:
                names.update(f"{bound.local_name}.{cache}" for cache in _CACHES)
            elif bound.exported_name in _CACHES:
                names.add(bound.local_name)
    return names


def _cached_for_good(parsed_files: Iterable[Any]) -> set[str]:
    """Python functions ``functools`` caches that take no argument: their body runs
    once per process, however often a loop calls them.

    One with a parameter (``self`` included) runs again for each new value, and one
    defined in another function gets a new cache with each call of it, so both
    still count.
    """
    found: set[str] = set()
    for parsed in parsed_files:
        if getattr(parsed.file_info, "language", None) != "python":
            continue
        caches = _functools_caches(parsed)
        if not caches:
            continue
        found.update(
            sym.id
            for sym in parsed.symbols
            if (sym.kind == "method" or not sym.parent_name)
            and _NO_PARAMETERS.match(sym.signature or "")
            and any(
                decorator_base(d) in caches and not _CACHES_NOTHING.search(d)
                for d in sym.decorators
            )
        )
    return found


def collect_crossfn_io_in_loop(
    walked: Iterable[tuple[Any, FileComplexity]],
    graph: Any,
    *,
    index: CallGraphIndex | None = None,
    max_depth: int = 3,
) -> dict[str, list[PerfHit]]:
    """Cross-function ``io_in_loop`` hits, keyed by the loop-owning file path.

    ``walked`` is the engine's ``(parsed_file, FileComplexity)`` list; ``graph``
    is the resolved dependency graph (file + symbol nodes with ``calls``
    edges), or ``None``. ``index`` is an optional pre-built
    :class:`CallGraphIndex` (the engine builds one and shares it across the
    graph passes); when omitted it is built from ``graph``. Each returned
    :class:`PerfHit` carries the sink's boundary kind in ``detail``, the
    ``A -> ... -> sink`` symbol path in ``path`` (non-empty ``path`` is what
    marks a hit as cross-function), and the ``resolution_basis`` the index
    used to select the exact first-hop edge.

    The walk itself lives in :func:`.sink_reach.collect_sink_reaching_hits`,
    shared with the lock-held-I/O pass; only the entry set and the hit kind
    differ between the two.
    """
    walked = list(walked)
    return collect_sink_reaching_hits(
        walked,
        graph,
        entries=lambda fact: fact.loop_call_targets,
        kind=CROSSFN_KIND,
        index=index,
        max_depth=max_depth,
        carry_loop=True,
        runs_once=_cached_for_good(parsed for parsed, _fcx in walked),
    )
