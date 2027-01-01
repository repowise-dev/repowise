"""Unused Python names an importer may read from their module without writing them.

``import shop.actions as acts`` and then ``getattr(acts, f"do_{name}")``, or
``dispatch(acts, name)``, uses ``do_export`` and never names it. An importer that
only writes ``acts.used`` shows every name it uses. One that uses the module
itself does not, so the finding keeps its confidence but is not safe to delete.

Read per importer and by name: a module that another file takes from the importer,
or reaches through its package, is not followed.
"""

from __future__ import annotations

import ast
import re
import warnings
from collections import defaultdict
from collections.abc import Container, Iterator
from pathlib import PurePosixPath
from typing import Any

from .models import DeadCodeFindingData, DeadCodeKind

#: Called on the module with a written name, these touch that name only: the
#: built-ins, ``mock.patch.object``, ``monkeypatch.setattr``.
_NAMED_ACCESS_RE = re.compile(r"(?:[gs]et|has|del)attr|(?:.+\.)?(?:monkey)?patch\.(?:object|[sd]e[tl]attr)")

#: Read on the module, these give any of its names.
_OPEN_ATTRIBUTES = frozenset({"__dict__", "__getattribute__"})

_FROM_PACKAGE_RE = re.compile(r"from[\s\\]*\.+[\s\\]*import\b")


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
            finding.safe_to_delete
            and finding.kind is DeadCodeKind.UNUSED_EXPORT
            and path.endswith(".py")
            and path in graph
        ):
            continue
        if path not in readers:
            importers = sorted(str(p) for p in graph.predecessors(path) if p in parsed_files)
            for importer in importers:
                if importer not in handed_on:
                    handed_on[importer] = _handed_on(
                        parsed_files[importer], source_map.get(importer)
                    )
            readers[path] = next((p for p in importers if path in handed_on[p]), None)
        if readers[path] is not None:
            finding.safe_to_delete = False
            finding.evidence.append(
                f"`{readers[path]}` may read any name of this module without writing it"
            )
    return findings


def _handed_on(importer: Any, source: bytes | None) -> set[str]:
    """The files *importer* uses other than as ``module.name``, all it imports as a
    module when it cannot be read."""
    # One name may stand for two modules, in two functions or after a failed import.
    modules: dict[str, set[str]] = defaultdict(set)
    for imported in importer.imports:
        for binding in imported.bindings:
            if binding.source_file and _is_module(imported, binding):
                modules[binding.local_name].add(binding.source_file)
    if not modules:
        return set()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # the file's own, such as a bad escape
            tree = ast.parse(source or b"(")
    except (SyntaxError, ValueError, RecursionError):
        return set().union(*modules.values())
    return set().union(*(modules[name] for name in _used_whole(tree, modules)))


def _used_whole(tree: ast.Module, names: Container[str]) -> Iterator[str]:
    """Each of *names* where the code reads it, other than for a written attribute."""
    stack: list[ast.AST] = [tree]
    while stack:
        node = stack.pop()
        written = _written(node)
        if written in names:
            if isinstance(node.ctx, ast.Load):
                yield written
            continue
        owner = _written(node.value) if isinstance(node, ast.Attribute) else ""
        if owner in names:
            if node.attr in _OPEN_ATTRIBUTES:
                yield owner
            continue
        children = list(ast.iter_child_nodes(node))
        if _touches_a_written_name(node) and _written(node.args[0]) in names:
            children.remove(node.args[0])
        stack.extend(children)


def _is_module(imported: Any, binding: Any) -> bool:
    """Whether *binding* is its file, not a name from it."""
    path = PurePosixPath(binding.source_file)
    if binding.is_module_alias:
        return True
    if binding.exported_name != path.stem:
        return False
    # ``from .actions import actions`` takes a name, unless the package has that
    # name too. The parser spells ``from . import actions`` as ``.actions``.
    return (
        imported.module_path.rpartition(".")[2] != path.stem
        or path.parent.name == path.stem
        or _FROM_PACKAGE_RE.match(imported.raw_statement) is not None
    )


def _written(node: ast.AST) -> str:
    """``a.b.c`` for a dotted name, ``""`` for anything else."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    return ".".join([node.id, *reversed(parts)]) if isinstance(node, ast.Name) else ""


def _touches_a_written_name(node: ast.AST) -> bool:
    """``getattr(module, "name")``, ``patch.object(module, "name")``."""
    if not (isinstance(node, ast.Call) and len(node.args) > 1):
        return False
    name = node.args[1]
    return (
        isinstance(name, ast.Constant)
        and isinstance(name.value, str)
        and name.value not in _OPEN_ATTRIBUTES
        # Longer than the name and its quotes: in parts, ``"do_" "export"``.
        and name.lineno == name.end_lineno
        and name.end_col_offset - name.col_offset == len(name.value) + 2
        and _NAMED_ACCESS_RE.fullmatch(_written(node.func)) is not None
    )


__all__ = ["withhold_handed_on_modules"]
