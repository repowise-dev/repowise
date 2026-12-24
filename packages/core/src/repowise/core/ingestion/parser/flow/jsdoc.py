"""The types a JavaScript file writes in the comments in front of its declarations."""

from __future__ import annotations

import re
from collections.abc import Iterator
from functools import lru_cache
from typing import Any, NamedTuple

from tree_sitter import Parser

from ..grammars import _get_language
from .typescript_scope import text

_TAG = re.compile(r"@(param|arg|argument|returns?|type|typedef|property|prop|template)\b\s*")
_NAME = re.compile(r"\s*(\[?)\s*([\w$.]+)")
_STARS = re.compile(r"^\s*\*? ?", re.M)
#: What stands between a function and the statement its comment is written over.
_AROUND = frozenset(
    {
        "variable_declarator", "lexical_declaration", "variable_declaration", "export_statement",
        "assignment_expression", "expression_statement", "pair", "field_definition", "return_statement",
    }
)  # fmt: skip


class Doc(NamedTuple):
    """The types of one comment, each a node of the TypeScript grammar."""

    params: dict[str, Any]
    #: The parameters a caller may leave out.
    optional: frozenset[str]
    returns: Any
    type: Any
    #: ``(name, type, properties)`` of each type it declares.
    typedefs: tuple[tuple[str, Any, tuple[tuple[str, Any], ...]], ...]


NOTHING = Doc({}, frozenset(), None, None, ())


def comment_over(node: Any) -> Any:
    """The documentation comment over *node*, or over the statement it is the value of."""
    while node is not None:
        before = node.prev_sibling
        if before is not None and before.type == "comment":
            return before if before.text.startswith(b"/**") else None
        around = node.parent
        if around is None or around.type not in _AROUND:
            return None
        node = around
    return None


def doc_over(node: Any) -> Doc:
    comment = comment_over(node)
    return read_doc(text(comment)) if comment is not None else NOTHING


@lru_cache(maxsize=256)
def read_doc(comment: str) -> Doc:
    if "@" not in comment:
        return NOTHING
    params: dict[str, Any] = {}
    optional = set()
    returns = type_ = None
    typedefs: list[tuple[str, Any, list[tuple[str, Any]]]] = []
    for tag, written, rest in _tags(_STARS.sub("", comment[3:-2])):
        node = _type(written) if written is not None else None
        name = _NAME.match(rest)
        if tag in ("param", "arg", "argument"):
            if name is not None and node is not None and "." not in name[2]:
                params[name[2]] = node
                if name[1] or (written or "").endswith("="):
                    optional.add(name[2])
        elif tag in ("return", "returns"):
            returns = node
        elif tag == "type":
            type_ = node
        elif tag == "typedef" and name is not None:
            typedefs.append((name[2], node, []))
        elif tag in ("property", "prop") and typedefs and name is not None:
            typedefs[-1][2].append((name[2], node))
    held = tuple((name, node, tuple(fields)) for name, node, fields in typedefs)
    return Doc(params, frozenset(optional), returns, type_, held)


def _tags(body: str) -> Iterator[tuple[str, str | None, str]]:
    """``(tag, type in braces, what follows)`` of each tag."""
    for tag in _TAG.finditer(body):
        at = tag.end()
        if not body.startswith("{", at):
            yield tag[1], None, body[at : at + 200]
            continue
        depth, end = 0, at
        for end in range(at, len(body)):
            depth += {"{": 1, "}": -1}.get(body[end], 0)
            if depth == 0:
                break
        yield tag[1], body[at + 1 : end].strip(), body[end + 1 : end + 200]


def _type(written: str) -> Any:
    """The type *written* in a comment, whose own forms are put in TypeScript's."""
    plain = written.strip().removesuffix("=").removeprefix("...").removeprefix("!").replace(".<", "<")
    if plain.startswith("?"):
        plain = f"{plain[1:]} | null"
    plain = re.sub(r"\bObject<", "Record<", plain)
    if plain in ("*", "", "?") or plain.startswith("function("):
        return None
    grammar = _get_language("typescript")
    if grammar is None:
        return None
    root = Parser(grammar).parse(f"type _ = {plain};".encode()).root_node
    alias = root.named_children[0] if root.named_children and not root.has_error else None
    # A node keeps its tree alive.
    return alias.child_by_field_name("value") if alias is not None else None
