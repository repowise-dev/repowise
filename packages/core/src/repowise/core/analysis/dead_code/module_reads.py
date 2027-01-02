"""An unused name is not safe to delete when an importer uses its whole module.

``getattr(acts, name)()`` and ``require('./acts')[name]()`` use a name they never
write. Such a finding keeps its confidence and is for review.
"""

from __future__ import annotations

from typing import Any

from .js_module_reads import js_handed_on
from .mentions import _is_js_ts
from .models import DeadCodeFindingData, DeadCodeKind
from .python_module_reads import python_handed_on


def withhold_handed_on_modules(
    findings: list[DeadCodeFindingData],
    graph: Any,
    parsed_files: dict[str, Any],
    source_map: dict[str, bytes],
) -> list[DeadCodeFindingData]:
    """Clear ``safe_to_delete`` on what such an importer may use, and name it.

    Mutates in place and returns the same list.
    """
    handed_on: dict[str, set[str]] = {}
    readers: dict[str, str | None] = {}
    for finding in findings:
        path = finding.file_path
        if not (
            finding.safe_to_delete and finding.kind is DeadCodeKind.UNUSED_EXPORT and path in graph
        ):
            continue
        if path.endswith(".py"):
            read = python_handed_on
        elif _is_js_ts(path):
            read = js_handed_on
        else:
            continue
        if path not in readers:
            importers = sorted(str(p) for p in graph.predecessors(path) if p in parsed_files)
            for importer in importers:
                if importer not in handed_on:
                    handed_on[importer] = read(parsed_files[importer], source_map.get(importer))
            readers[path] = next((p for p in importers if path in handed_on[p]), None)
        if readers[path] is not None:
            finding.safe_to_delete = False
            finding.evidence.append(
                f"`{readers[path]}` may read any name of this module without writing it"
            )
    return findings


__all__ = ["withhold_handed_on_modules"]
