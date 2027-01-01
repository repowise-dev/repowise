"""The severity ranker, reusable as a precision GATE.

The performance pillar already ranks findings by *blast radius*: a hit in a
widely-called function matters more than the same hit in a cold leaf. The
ranker is also used as a **precision gate**, not only a sort key. Some patterns
are noisy when flagged everywhere (a bare O(n^2) nested loop; a blocking I/O
call outside any loop) but become high-signal the moment they sit in a hot,
widely-called function. The gate fires those markers *only there*.

"Hot" is one whole-program signal a file-local linter cannot compute:

  * **centrality** - the function's symbol node has a top-quintile number of
    distinct direct predecessors in the reliable execution graph (the
    ``CallGraphIndex`` in-degree). A latency or quadratic cost in a widely
    called function is paid at every one of those call sites. It is not proof
    that a request reaches the function (no request-handler entry set exists),
    so the markers it gates say "hot/central", never "request-reachable".

Churn is deliberately not a second arm. How often a file is edited is not how
often it runs, so it cannot support the call-frequency claim these markers
make in their own reason text. Churn still earns rank in
``opportunity_rank``; it does not decide whether a finding exists.

Without a graph the gate degrades to "nothing is hot" - the markers behind it
simply do not fire, never a false positive.
"""

from __future__ import annotations

from collections.abc import Mapping

from repowise.core.stats import percentile

from .callgraph import CallGraphIndex

#: The bar an empty distribution yields: larger than any input, so nothing
#: clears it and an empty distribution gates everything out.
UNREACHABLE_BAR = 1 << 30

#: The markers that need a hot function.
RANKED_MARKERS: frozenset[str] = frozenset({"nested_loop_quadratic", "hot_path_sync_io"})


def hot_bar(in_degree: Mapping[str, int], *, centrality_pct: float = 0.8) -> int:
    """The caller count from which a function is hot: the top quintile of the called
    ones. At least 2, so a shallow graph does not call one caller "central"."""
    called = [d for d in in_degree.values() if d >= 1]
    return max(2, percentile(called, centrality_pct, default=UNREACHABLE_BAR))


def moved_hot_functions(was: Mapping[str, int], now: Mapping[str, int]) -> set[str]:
    """The functions hot by one count of callers that are not, or not with as many, by the
    other: the function crossed the bar or the bar crossed it."""

    def hot(in_degree: Mapping[str, int]) -> set[tuple[str, int]]:
        bar = hot_bar(in_degree)
        return {(symbol, n) for symbol, n in in_degree.items() if n >= bar}

    return {symbol for symbol, _ in hot(was) ^ hot(now)}


class PerfRanker:
    """Decides whether a function is *hot* enough for a centrality-gated marker.

    Build once per ``analyze()`` from the shared :class:`CallGraphIndex`; call
    :meth:`is_hot` per candidate hit. The centrality threshold (top-quintile
    caller count) is computed up front from the repo-wide distribution, so the
    gate adapts to the repo instead of assuming a fixed bar.
    """

    __slots__ = ("_hot_in_degree", "_index")

    def __init__(
        self,
        index: CallGraphIndex | None,
        *,
        centrality_pct: float = 0.8,
    ) -> None:
        self._index = index
        self._hot_in_degree = hot_bar(
            index.in_degree if index else {}, centrality_pct=centrality_pct
        )

    # -- the gate -------------------------------------------------------------

    def callers(self, path: str, func_start: int) -> int:
        """Distinct direct callers of the function at ``(path, func_start)``; 0 if unknown."""
        if self._index is None:
            return 0
        sid = self._index.resolve_function(path, func_start)
        return 0 if sid is None else self._index.in_degree.get(sid, 0)

    def is_central(self, path: str, func_start: int) -> bool:
        """True if the function at ``(path, func_start)`` is top-quintile-called."""
        return self.callers(path, func_start) >= self._hot_in_degree

    def is_hot(self, path: str, func_start: int) -> bool:
        """Central enough to carry a marker that claims a hot, widely-called function.

        Pure when no graph is available: nothing is hot, so nothing fires.
        """
        return self.is_central(path, func_start)
