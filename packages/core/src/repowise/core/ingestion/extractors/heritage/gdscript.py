"""GDScript heritage extraction."""

from __future__ import annotations

from tree_sitter import Node

from ...models import HeritageRelation
from ...type_names import bare_type_name
from ..helpers import node_text


def _parent_from_extends(extends_node: Node, src: str) -> tuple[str, str] | None:
    """The bare name of the parent an ``extends_statement`` names, and what it writes.

    ``extends Foo.Bar`` names a type, ``extends "res://base.gd"`` a script by its path.
    A path is told by its quotes; ``GodotProjects.parent_symbol`` follows both.
    """
    for child in extends_node.named_children:
        if child.type == "type":
            text = node_text(child, src).strip()
            bare = bare_type_name(text)
            return (bare, text) if bare else None
        if child.type == "string":
            text = node_text(child, src).strip()
            return text.strip("\"'"), text
    return None


def _extract_gdscript_heritage(
    def_node: Node, name: str, line: int, src: str, out: list[HeritageRelation]
) -> None:
    """GDScript: ``extends Node2D`` / ``class_name Foo extends Bar`` /
    ``class Inner extends Baz:``.

    Three node types reach this function (see ``heritage_node_types`` in
    languages/specs/gdscript.py):

    ``class_definition`` -- an inner class. Usually carries its own
    ``extends`` field from the header form ``class Inner extends Baz:``,
    but the grammar also admits ``extends`` as a statement inside the
    class body, so that is checked as a fallback.

    ``extends_statement`` -- the heading of a script without a ``class_name``,
    whose class is the file.

    ``class_name_statement`` -- the script-level class. The grammar gives it
    an optional ``extends`` field, which is populated only for the one-line
    form ``class_name Foo extends Bar``. Both of these are equally idiomatic
    and far more common::

        extends Node          class_name Player
        class_name Player     extends Node

    and in both the ``extends_statement`` is a *sibling* under ``source``,
    not a child. So when the field is absent, scan the file's top level for
    a standalone ``extends_statement``. A script may legally have only one,
    so the first hit is the answer.
    """
    if def_node.type == "extends_statement":
        siblings = def_node.parent.named_children if def_node.parent is not None else ()
        if any(child.type == "class_name_statement" for child in siblings):
            return
        extends_node: Node | None = def_node
    else:
        extends_node = def_node.child_by_field_name("extends")

    if extends_node is None:
        # Where to look for a standalone `extends` depends on the node:
        # a class_name_statement's is a sibling under `source`, an inner
        # class's is a statement inside its own class_body (node-types.json
        # lists extends_statement among class_body's children, so the
        # header form is not the only way to spell it).
        scope = (
            def_node.parent
            if def_node.type == "class_name_statement"
            else def_node.child_by_field_name("body")
        )
        if scope is not None:
            for child in scope.named_children:
                if child.type == "extends_statement":
                    extends_node = child
                    break

    if extends_node is None:
        return

    parent = _parent_from_extends(extends_node, src)
    if parent is None or parent[0] == name:
        return

    out.append(
        HeritageRelation(
            child_name=name,
            parent_name=parent[0],
            kind="extends",
            line=line,
            written=parent[1],
        )
    )
