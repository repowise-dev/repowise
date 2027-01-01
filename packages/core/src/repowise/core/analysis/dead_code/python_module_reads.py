"""Unused Python names an importer may read from their module without writing them.

``import shop.actions as acts`` and then ``getattr(acts, f"do_{name}")``, or
``dispatch(acts, name)``, uses ``do_export`` and never names it. An importer that
only writes ``acts.used`` shows every name it uses; one that hands the module
itself on does not, so the finding keeps its confidence but is not safe to delete.

Read per importer, so a module that another file takes from the importer
(``from tools.run import acts``) is not followed.
"""

from __future__ import annotations

import ast
import warnings
from collections.abc import Iterator
from pathlib import PurePosixPath
from typing import Any

from .models import DeadCodeFindingData, DeadCodeKind

#: Read on the module, these give any of its names.
_OPEN_ATTRIBUTES = frozenset({"__dict__", "__getattribute__"})


def withhold_handed_on_modules(
    findings: list[DeadCodeFindingData], graph: Any, source_map: dict[str, bytes]
) -> list[DeadCodeFindingData]:
    """Clear ``safe_to_delete`` on what such an importer may use, and name it.

    Mutates in place and returns the same list.
    """
    handed_on: dict[str, frozenset[str]] = {}
    for finding in findings:
        path = finding.file_path
        if not (
            finding.safe_to_delete
            and finding.kind is DeadCodeKind.UNUSED_EXPORT
            and path.endswith(".py")
            and path in graph
        ):
            continue
        for importer in sorted(str(p) for p in graph.predecessors(path)):
            if graph.get_edge_data(importer, path, {}).get("edge_type") != "imports":
                continue
            if importer not in handed_on:
                handed_on[importer] = _handed_on(source_map.get(importer, b""))
            if any(_names(module, path) for module in handed_on[importer]):
                finding.safe_to_delete = False
                finding.evidence.append(
                    f"`{importer}` passes this whole module on, so it may read any name in it"
                )
                break
    return findings


def _names(module: str, path: str) -> bool:
    """Whether *module*, as an import wrote it, can be the file at *path*."""
    dotted = ".".join(PurePosixPath(path).with_suffix("").parts)
    return f".{dotted}".endswith(f".{module}")


def _handed_on(source: bytes) -> frozenset[str]:
    """The modules (or names) *source* imports and uses other than as ``module.name``."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # the file's own, such as a bad escape
            tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return frozenset()
    bound = dict(_imports(tree))
    found: set[str] = set()
    stack: list[ast.AST] = [tree]
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.Name, ast.Attribute)):
            written = _written(node)
            if written in bound:
                found.add(bound[written])
                continue
            if isinstance(node, ast.Attribute) and (owner := _written(node.value)) in bound:
                if node.attr in _OPEN_ATTRIBUTES:
                    found.add(bound[owner])
                continue
        children = list(ast.iter_child_nodes(node))
        if _reads_a_written_name(node):
            children.remove(node.args[0])
        stack.extend(children)
    return frozenset(found)


def _imports(tree: ast.Module) -> Iterator[tuple[str, str]]:
    """``(how the file writes it, the module or name it stands for)``."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.asname or alias.name, alias.name
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                name = f"{node.module}.{alias.name}" if node.module else alias.name
                yield alias.asname or alias.name, name


def _written(node: ast.AST) -> str:
    """``a.b.c`` for a dotted name, ``""`` for anything else."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    return ".".join([node.id, *reversed(parts)]) if isinstance(node, ast.Name) else ""


def _reads_a_written_name(node: ast.AST) -> bool:
    """``getattr(module, "name")``: the name is there to read."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in ("getattr", "hasattr")
        and len(node.args) > 1
        and isinstance(node.args[1], ast.Constant)
    )


__all__ = ["withhold_handed_on_modules"]
