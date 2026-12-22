"""Python heritage extraction."""

from __future__ import annotations

from tree_sitter import Node

from ...models import HeritageRelation
from ...type_names import bare_type_name, strip_type_arguments
from ..helpers import node_text


def _extract_python_heritage(
    def_node: Node, name: str, line: int, src: str, out: list[HeritageRelation]
) -> None:
    """Python: class Foo(Bar, Baz, metaclass=Meta)."""
    superclasses = def_node.child_by_field_name("superclasses")
    if superclasses is None:
        for child in def_node.children:
            if child.type == "argument_list":
                superclasses = child
                break
    if superclasses is None:
        return

    for child in superclasses.children:
        if child.type in ("(", ")", ","):
            continue
        if child.type == "keyword_argument":
            continue
        text = strip_type_arguments(node_text(child, src).strip())
        bare = bare_type_name(text)
        if bare:
            out.append(
                HeritageRelation(
                    child_name=name,
                    parent_name=bare,
                    kind="extends",
                    line=line,
                    written=text if "." in text else "",
                )
            )
