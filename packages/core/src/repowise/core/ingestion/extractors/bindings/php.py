"""PHP import-binding extraction."""

from __future__ import annotations

from tree_sitter import Node

from ...models import NamedBinding
from ..helpers import node_text

_NAME_NODES = frozenset({"name", "qualified_name"})

#: ``use function`` / ``use const`` import a function or constant, never a
#: class file, so they bind nothing the resolver could follow.
_NON_CLASS_KINDS = frozenset({"function", "const"})


def _clause(clause: Node, prefix: str, src: str, wanted: str) -> tuple[str, str] | None:
    """``(fully qualified name, local name)`` for one ``namespace_use_clause``, None
    where it imports another kind of thing than *wanted*."""
    target = alias = ""
    saw_as = False
    for sub in clause.children:
        if sub.type in _NON_CLASS_KINDS:
            if sub.type != wanted:
                return None
            wanted = "class"
        elif sub.type == "as":
            saw_as = True
        elif sub.type in _NAME_NODES:
            if saw_as:
                alias = node_text(sub, src)
            elif not target:
                target = node_text(sub, src).lstrip("\\")
    if not target or wanted != "class":
        return None
    fqn = f"{prefix}\\{target}" if prefix else target
    return fqn, alias or php_class_name(fqn)


def php_class_name(name: str) -> str:
    """The class a bare, relative or fully qualified name denotes, as declared.

    ``imported_names`` carries names as the target file declares them, so
    ``use A\\B as C`` imports ``B`` and ``\\A\\B::class`` names ``B``.
    """
    return name.rsplit("\\", 1)[-1]


def php_use_clauses(stmt_node: Node, src: str, wanted: str = "class") -> list[tuple[str, str]]:
    """Every ``(fully qualified name, local name)`` one ``use`` declaration binds.

    Covers ``use A\\B;``, ``use A\\B as C, D\\E;`` and the grouped
    ``use A\\{B, C\\D as E};``, whose clauses carry only the part after the
    shared prefix. Imports of another kind than *wanted* (``class``, ``function`` or
    ``const``) are skipped.
    """
    prefix = ""
    out: list[tuple[str, str]] = []
    for child in stmt_node.children:
        if child.type in _NON_CLASS_KINDS:
            if child.type != wanted:
                return []
            wanted = "class"  # said once for every clause
        elif child.type == "namespace_name":
            prefix = node_text(child, src).lstrip("\\")
        elif child.type == "namespace_use_clause":
            if (bound := _clause(child, "", src, wanted)) is not None:
                out.append(bound)
        elif child.type == "namespace_use_group":
            for clause in child.children:
                if clause.type == "namespace_use_clause" and (
                    bound := _clause(clause, prefix, src, wanted)
                ) is not None:
                    out.append(bound)
    return out


def extract_php_bindings(stmt_node: Node, src: str) -> tuple[list[str], list[NamedBinding]]:
    """Extract bindings from PHP use declarations."""
    clauses = php_use_clauses(stmt_node, src)
    return [php_class_name(fqn) for fqn, _ in clauses], [
        NamedBinding(local_name=local, exported_name=fqn, source_file=None)
        for fqn, local in clauses
    ]
