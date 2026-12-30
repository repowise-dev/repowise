"""How much each file and function was used when the index was written."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class StoredUsage:
    """The counts the most-used gates read, of the graph the last run stored."""

    #: Files that use each file, and distinct reliable callers of each function.
    dependents: Mapping[str, int]
    callers: Mapping[str, int]

    @classmethod
    def of(cls, graph_builder: Any, parsed_paths: set[str]) -> StoredUsage | None:
        """Counted from the snapshot this update loaded. ``None`` without one, or when the
        stored health was not written for its graph (an update of uncommitted edits)."""
        previous = getattr(graph_builder, "previous_seed_edges", None)
        if previous is None or previous.get("health_behind"):
            return None
        graph = graph_builder.graph()
        dependents, callers = _count(previous["edges"])
        # The bar is over the files health parses, and every run parses all of them. One the
        # graph has and this run did not parse (a data file) was not among them; one that is
        # gone was.
        return cls(
            {p: n for p, n in dependents.items() if p in parsed_paths or p not in graph}, callers
        )


def _count(edges: Iterable[tuple[str, str, dict]]) -> tuple[dict[str, int], dict[str, int]]:
    from repowise.core.analysis.change_health.index_context import dependents_counts
    from repowise.core.analysis.execution_graph import is_reliable_execution_edge
    from repowise.core.ids import SYMBOL_SEP
    from repowise.core.ingestion.models import NON_CODE_EDGE_TYPES

    uses, calls = [], set()
    for source, target, attrs in edges:
        edge_type = attrs.get("edge_type", "imports")
        if source == target:
            continue
        if is_reliable_execution_edge(edge_type, attrs.get("resolution_origin")):
            calls.add((source, target))
        # Most edges are between symbols: left out here, not in a list of all of them.
        if edge_type not in NON_CODE_EDGE_TYPES and SYMBOL_SEP not in source:
            uses.append((source, target, attrs.get("hint_source")))
    return dependents_counts(uses), Counter(target for _, target in calls)
