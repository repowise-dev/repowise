"""Unused Python names an importer may read from their module without writing them.

``import shop.actions as acts`` and then ``getattr(acts, f"do_{name}")``, or
``dispatch(acts, name)``, uses ``do_export`` and never names it. An importer that
only writes ``acts.used`` shows every name it uses. One that uses the module
itself does not, so the finding keeps its confidence but is not safe to delete.

Read as text, so a name that means something else in one function counts too. A
module that another file takes from the importer is not followed.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Any

from ..security.masking import mask_comments_and_strings
from .models import DeadCodeFindingData, DeadCodeKind

_IMPORT_RE = re.compile(r"^[ \t]*(?:from\s+\S+\s+)?import\s+(?:\([^)]*\)|[^\n]*)", re.MULTILINE)

#: ``getattr(module, "name")``, ``patch.object(module, "name")``: the name is written.
_NAMED_ACCESS_RE = re.compile(r"\b(?:[gs]etattr|hasattr|delattr|object)\(\s*[\w.]+\s*,\s*(['\"])\w*\1\s*[,)]")


def withhold_handed_on_modules(
    findings: list[DeadCodeFindingData],
    graph: Any,
    parsed_files: dict[str, Any],
    source_map: dict[str, bytes],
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
            and path in graph
        ):
            continue
        if path not in readers:
            importers = sorted(str(p) for p in graph.predecessors(path) if p in parsed_files)
            readers[path] = next(
                (p for p in importers if _uses_module(path, parsed_files[p], source_map.get(p))),
                None,
            )
        if readers[path] is not None:
            finding.safe_to_delete = False
            finding.evidence.append(
                f"`{readers[path]}` may read any name of this module without writing it"
            )
    return findings


def _uses_module(path: str, importer: Any, source: bytes | None) -> bool:
    """Whether *importer* uses the module at *path* other than as ``module.name``."""
    stem = PurePosixPath(path).stem
    names = {
        binding.local_name
        for imported in importer.imports
        for binding in imported.bindings
        if binding.source_file == path
        and (
            binding.is_module_alias
            or (binding.exported_name == stem and not f".{imported.module_path}".endswith(f".{stem}"))
        )
    }
    if not names or source is None:
        return bool(names)
    text = _NAMED_ACCESS_RE.sub("", source.decode("utf-8", "replace"))
    text = _IMPORT_RE.sub("", mask_comments_and_strings(text))
    name = "|".join(map(re.escape, names))
    # Not ``module.name``, an assignment to the name, nor a keyword of a call.
    alone = r"(?!\w|\s*\.|\s*=[^=])|\s*\.\s*(?:__dict__|__getattribute__)\b"
    return re.search(rf"(?<![\w.])(?:{name})(?:{alone})", text) is not None


__all__ = ["withhold_handed_on_modules"]
