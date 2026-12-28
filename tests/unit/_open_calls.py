"""Read the open calls of a graph in a test."""

from __future__ import annotations

from typing import Any

from repowise.core.ingestion.open_calls import OpenCall, recorded


def open_calls(graph: Any) -> list[OpenCall]:
    """Every open call of the graph, file by file."""
    return [
        call for path, node in sorted(graph.nodes(data=True)) for call in recorded(path, node) or ()
    ]
