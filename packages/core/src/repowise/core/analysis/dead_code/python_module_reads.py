"""Unused Python names an importer may read from their module without writing them.

``import shop.actions as acts`` and then ``getattr(acts, f"do_{name}")``, or
``dispatch(acts, name)``, uses ``do_export`` and never names it. An importer that
only writes ``acts.used`` shows every name it uses; one that hands the module
itself on does not, so the finding keeps its confidence but is not safe to delete.

Read per importer and by name. So a module that another file takes from the
importer (``from tools.run import acts``), or reaches through its package, is not
followed, and a parameter with the module's name counts as the module.
"""

from __future__ import annotations

import ast
import warnings
from collections import defaultdict
from collections.abc import Iterator
from pathlib import PurePosixPath
from typing import Any

from .models import DeadCodeFindingData, DeadCodeKind

#: Called on the module with a written name, these touch that name only.
_NAMED_ACCESS = frozenset({"getattr", "hasattr", "setattr", "delattr", "object"})

#: Read on the module, these give any of its names.
_OPEN_ATTRIBUTES = frozenset({"__dict__", "__getattribute__"})


def withhold_handed_on_modules(
    findings: list[DeadCodeFindingData], graph: Any, source_map: dict[str, bytes]
) -> list[DeadCodeFindingData]:
    """Clear ``safe_to_delete`` on what such an importer may use, and name it.

    Mutates in place and returns the same list.
    """
    reads = _ModuleReads(graph, source_map)
    for finding in findings:
        if (
            finding.safe_to_delete
            and finding.kind is DeadCodeKind.UNUSED_EXPORT
            and finding.file_path.endswith(".py")
            and (reader := reads.reader(finding.file_path)) is not None
        ):
            finding.safe_to_delete = False
            finding.evidence.append(
                f"`{reader}` may read any name of this module without writing it"
            )
    return findings


class _ModuleReads:
    """Which importer hands a module on, each file read once."""

    def __init__(self, graph: Any, source_map: dict[str, bytes]) -> None:
        self._graph = graph
        self._source_map = source_map
        self._readers: dict[str, str | None] = {}
        self._handed_on: dict[str, frozenset[str] | None] = {}

    def reader(self, path: str) -> str | None:
        """The first file that imports the module at *path* and hands it on."""
        if path not in self._readers:
            self._readers[path] = next(
                (p for p in self._importers(path) if self._hands_on(p, path)), None
            )
        return self._readers[path]

    def _importers(self, path: str) -> list[str]:
        if path not in self._graph:
            return []
        return sorted(
            str(p)
            for p in self._graph.predecessors(path)
            if self._graph.get_edge_data(p, path, {}).get("edge_type") == "imports"
        )

    def _hands_on(self, importer: str, path: str) -> bool:
        if importer not in self._handed_on:
            self._handed_on[importer] = _handed_on(importer, self._source_map.get(importer))
        modules = self._handed_on[importer]
        return modules is None or any(_names(module, path) for module in modules)


def _names(module: str, path: str) -> bool:
    """Whether *module*, from :func:`_imports`, can be the file at *path*."""
    dotted = f".{'.'.join(PurePosixPath(path).with_suffix('').parts)}"
    if module.startswith("."):
        return module == dotted
    # Either may have a folder more: a source root, or the repository as the package.
    return dotted.endswith(f".{module}") or module.endswith(dotted)


def _handed_on(path: str, source: bytes | None) -> frozenset[str] | None:
    """The modules (or names) *source* imports and uses other than as ``module.name``;
    None when it cannot be read, so it may use any."""
    if source is None:
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # the file's own, such as a bad escape
            tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return None
    # One name may stand for two modules, in two functions or after a failed import.
    bound: dict[str, set[str]] = defaultdict(set)
    for written, module in _imports(tree, path):
        bound[written].add(module)
    found: set[str] = set()
    stack: list[ast.AST] = [tree]
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.Name, ast.Attribute)):
            if (written := _written(node)) in bound:
                if isinstance(node.ctx, ast.Load):
                    found |= bound[written]
                continue
            if isinstance(node, ast.Attribute) and (owner := _written(node.value)) in bound:
                if node.attr in _OPEN_ATTRIBUTES:
                    found |= bound[owner]
                continue
        children = list(ast.iter_child_nodes(node))
        if _touches_a_written_name(node) and _written(node.args[0]) in bound:
            children.remove(node.args[0])
        stack.extend(children)
    return frozenset(found)


def _imports(tree: ast.Module, path: str) -> Iterator[tuple[str, str]]:
    """``(how the file at *path* writes it, the module or name it stands for)``,
    a relative one spelled out from the root with a leading dot."""
    folder = PurePosixPath(path).parts[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.asname or alias.name, alias.name
        elif isinstance(node, ast.ImportFrom):
            base = [node.module] if node.module else []
            if node.level:
                base = ["", *folder[: len(folder) - (node.level - 1)], *base]
            for alias in node.names:
                yield alias.asname or alias.name, ".".join([*base, alias.name])


def _written(node: ast.AST) -> str:
    """``a.b.c`` for a dotted name, ``""`` for anything else."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    return ".".join([node.id, *reversed(parts)]) if isinstance(node, ast.Name) else ""


def _touches_a_written_name(node: ast.AST) -> bool:
    """``getattr(module, "name")``, ``patch.object(module, "name")``."""
    return (
        isinstance(node, ast.Call)
        and _written(node.func).rpartition(".")[2] in _NAMED_ACCESS
        and len(node.args) > 1
        and isinstance(node.args[1], ast.Constant)
    )


__all__ = ["withhold_handed_on_modules"]
