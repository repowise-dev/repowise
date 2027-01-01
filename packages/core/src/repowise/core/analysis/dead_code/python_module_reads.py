"""Unused Python names an importer may read from their module by a computed name.

``import shop.actions as acts`` and then ``getattr(acts, f"do_{name}")`` uses
``do_export`` without writing it. The export pass rescues a module imported under
its own name; under another one the finding is listed, keeps its confidence, and
is never safe to delete.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Any

from .models import DeadCodeFindingData, DeadCodeKind
from .passes.unused_exports import COMPUTED_ATTRIBUTE_RE


def withhold_computed_reads(
    findings: list[DeadCodeFindingData], graph: Any, source_map: dict[str, bytes]
) -> list[DeadCodeFindingData]:
    """Clear ``safe_to_delete`` on what such an importer may use, and name it.

    Mutates in place and returns the same list.
    """
    readers: dict[str, str | None] = {}
    for finding in findings:
        path = finding.file_path
        if not (
            finding.safe_to_delete
            and finding.kind is DeadCodeKind.UNUSED_EXPORT
            and path.endswith(".py")
        ):
            continue
        if path not in readers:
            readers[path] = _computed_reader(path, graph, source_map)
        if readers[path] is not None:
            finding.safe_to_delete = False
            finding.evidence.append(
                f"`{readers[path]}` imports this module and reads attributes by a computed name"
            )
    return findings


def _computed_reader(path: str, graph: Any, source_map: dict[str, bytes]) -> str | None:
    """The first file that imports the module at *path* whole and computes a name."""
    if path not in graph:
        return None
    where = PurePosixPath(path)
    name = where.parent.name if where.stem == "__init__" else where.stem
    if not name:
        return None
    whole = re.compile(rb"\bimport\b[^\n#]*\b" + re.escape(name.encode()) + rb"\b")
    for importer in sorted(str(p) for p in graph.predecessors(path)):
        blob = source_map.get(importer, b"")
        if (
            graph.get_edge_data(importer, path, {}).get("edge_type") == "imports"
            and whole.search(blob)
            and COMPUTED_ATTRIBUTE_RE.search(blob)
        ):
            return importer
    return None


__all__ = ["withhold_computed_reads"]
