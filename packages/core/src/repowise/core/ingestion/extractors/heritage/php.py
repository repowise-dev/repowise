"""PHP heritage extraction."""

from __future__ import annotations

from tree_sitter import Node

from ...models import HeritageKind, HeritageRelation
from ...type_names import bare_type_name, qualified_spelling
from ..helpers import node_text

# A namespaced reference (``\Ns\Qual``) is a ``qualified_name``, not a ``name``,
# so accepting only the latter dropped every namespaced parent, interface and
# trait outright.
_NAME_NODES = frozenset({"name", "qualified_name"})


def _named_children_text(node: Node, src: str, name: str) -> list[tuple[str, Node]]:
    """Return ``(bare name, child)`` for each named child differing from *name*."""
    out: list[tuple[str, Node]] = []
    for sub in node.children:
        if sub.type in _NAME_NODES:
            parent = bare_type_name(node_text(sub, src))
            if parent and parent != name:
                out.append((parent, sub))
    return out


def _relation(
    child: str, parent: str, kind: HeritageKind, line: int, node: Node, src: str
) -> HeritageRelation:
    written = qualified_spelling(node_text(node, src))
    return HeritageRelation(child, parent, kind, line, written)


def _base_clause(clause: Node, name: str, line: int, src: str, out: list[HeritageRelation]) -> None:
    """``class Foo extends Bar``."""
    for parent, node in _named_children_text(clause, src, name):
        out.append(_relation(name, parent, "extends", line, node, src))


def _interface_clause(
    clause: Node, name: str, line: int, src: str, out: list[HeritageRelation]
) -> None:
    """``class Foo implements IFoo, IBar``."""
    for parent, node in _named_children_text(clause, src, name):
        out.append(_relation(name, parent, "implements", line, node, src))


def _trait_uses(body: Node, name: str, src: str, out: list[HeritageRelation]) -> None:
    """``use TraitName;`` statements inside the class body."""
    for stmt in body.children:
        if stmt.type != "use_declaration":
            continue
        for trait_name, node in _named_children_text(stmt, src, name):
            out.append(_relation(name, trait_name, "mixin", stmt.start_point[0] + 1, node, src))


def _extract_php_heritage(
    def_node: Node, name: str, line: int, src: str, out: list[HeritageRelation]
) -> None:
    """PHP: ``class Foo extends Bar implements IFoo, IBar; use TraitName;``."""
    for child in def_node.children:
        if child.type == "base_clause":
            _base_clause(child, name, line, src, out)
        elif child.type == "class_interface_clause":
            _interface_clause(child, name, line, src, out)
        elif child.type == "declaration_list":
            _trait_uses(child, name, src, out)
