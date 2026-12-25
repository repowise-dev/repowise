"""Which names of a JavaScript or TypeScript file mean its constant at a place in it.

``const base = '/all'`` says nothing of ``base`` in
``function f(base) { get(base + '/orders') }``. The scopes come from the syntax tree, which
is only built for a file where a constant's name is also written like a binding.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import defaultdict
from functools import lru_cache
from typing import TYPE_CHECKING, NamedTuple

from .strings import JS_SYNTAX, visible_constants

if TYPE_CHECKING:
    from collections.abc import Iterator

    from tree_sitter import Node

    from .strings import StringSyntax

#: The parents under which an identifier in this field is a binding, not a use.
_BINDS = {
    "variable_declarator": "name",
    "required_parameter": "pattern",
    "optional_parameter": "pattern",
    "arrow_function": "parameter",
    "catch_clause": "parameter",
    "pair_pattern": "value",
    "object_assignment_pattern": "left",
    "assignment_pattern": "left",
    "for_in_statement": "left",
    "function_declaration": "name",
    "generator_function_declaration": "name",
    "function_signature": "name",
    "internal_module": "name",
}
_FUNCTIONS = frozenset(
    {
        "arrow_function",
        "function_declaration",
        "function_expression",
        "generator_function",
        "generator_function_declaration",
        "method_definition",
    }
)
_BLOCKS = frozenset(
    {
        "catch_clause",
        "class_static_block",
        "for_in_statement",
        "for_statement",
        "statement_block",
        "switch_body",
    }
)
#: Types and functions without a body: their parameters name nothing that runs.
_TYPES = frozenset(
    {
        "abstract_method_signature",
        "call_signature",
        "construct_signature",
        "constructor_type",
        "function_signature",
        "function_type",
        "method_signature",
    }
)
#: A name where a parameter, a pattern or a variable may stand. ``${base}`` is a use.
#: Without ``const``: a second ``const`` of the name already retires the constant.
_LIKE_A_BINDING_RE = re.compile(
    r"(?:(?:(?<!\$)\{|[(),\[:]|\.\.\.|\*/|@[\w$.]+(?![\w$.])|"
    r"\b(?:let|var|private|public|protected|readonly))\s*"
    r"(?P<name>[A-Za-z_$][\w$]*)(?=\s*(?:[,)}\]:=?;]|/[/*]|$))"
    r"|(?<![\w$.])(?P<arrow>[A-Za-z_$][\w$]*)\s*=>|\bfor\b[^(\n]{0,10}\(\s*\w+\s+(?P<each>[\w$]+))",
    re.MULTILINE,
)


def node_text(node: Node | None) -> str:
    return node.text.decode("utf-8", errors="replace") if node is not None and node.text else ""


def walk(node: Node) -> Iterator[Node]:
    pending = [node]
    while pending:
        current = pending.pop()
        yield current
        pending += current.named_children


def is_field(node: Node, parent: Node, field: str | None) -> bool:
    return field is not None and parent.child_by_field_name(field) == node


def binds_name(node: Node, parent: Node) -> bool:
    """Whether the identifier *node* of *parent* gives its name a meaning, and is no use of it."""
    if parent.type in ("array_pattern", "rest_pattern", "formal_parameters"):
        return True
    return is_field(node, parent, _BINDS.get(parent.type))


def parse_js(content: str, tsx: bool) -> Node | None:
    """The syntax tree of *content*, None when it does not parse cleanly."""
    from tree_sitter import Parser

    from repowise.core.ingestion.parser import _get_language

    grammar = _get_language("tsx" if tsx else "typescript")
    if grammar is None:
        return None
    root = Parser(grammar).parse(content.encode("utf-8")).root_node
    return None if root.has_error else root


class _Within(NamedTuple):
    """What holds a node: the spans of its block and its function, and its declaration."""

    block: tuple[int, int]
    function: tuple[int, int]
    #: The span a declaration's names hold in, and whether it is a ``const``.
    declared: tuple[tuple[int, int], bool] | None = None


def _inside(node: Node, within: _Within) -> _Within:
    """What holds the children of *node*, which *within* holds."""
    kind = node.type
    if kind in _FUNCTIONS or kind in _BLOCKS:
        span = (node.start_byte, node.end_byte)
        return _Within(span, span if kind in _FUNCTIONS else within.function)
    if kind == "variable_declaration":  # `var` holds in the whole function
        return within._replace(declared=(within.function, False))
    if kind == "lexical_declaration":
        is_const = node_text(node.child_by_field_name("kind")) == "const"
        return within._replace(declared=(within.block, is_const))
    return within


def _bindings(root: Node) -> Iterator[tuple[str, tuple[int, int], bool]]:
    """``(name, the span it holds in, whether it is no plain const)`` of each binding.

    What holds a node goes down with it: to climb from each name would read a deep tree
    again and again.
    """
    whole = (root.start_byte, root.end_byte)
    pending: list[tuple[Node, Node, _Within]] = [
        (child, root, _Within(whole, whole)) for child in root.named_children
    ]
    while pending:
        node, parent, within = pending.pop()
        kind = node.type
        if kind in _TYPES:
            continue
        if kind == "shorthand_property_identifier_pattern" or (
            kind == "identifier" and binds_name(node, parent)
        ):
            span, is_const = within.declared or (within.block, False)
            yield node_text(node), span, not (is_const and parent.type == "variable_declarator")
            continue
        inside = _inside(node, within)
        for child in node.named_children:
            named = kind in _FUNCTIONS and is_field(child, node, "name")
            pending.append((child, node, within if named else inside))


class _Scopes:
    """The names of one text that may be bound more than once, and where each is hidden."""

    def __init__(self, content: str) -> None:
        self._content = content
        self.names = frozenset(
            m[m.lastgroup] for m in _LIKE_A_BINDING_RE.finditer(content) if m.lastgroup
        )
        #: ``name -> (offsets, whether it is hidden from each on)``, in bytes. Read when asked for.
        self._hidden: dict[str, tuple[list[int], list[bool]]] | None = None
        self._constants: dict[str, str] = {}
        self._roots: frozenset[str] = frozenset()
        self._visible: dict[frozenset[str], dict[str, str]] = {}

    def visible(self, constants: dict[str, str], pos: int) -> dict[str, str]:
        if constants is not self._constants:
            self._constants, self._visible = constants, {}
            self._roots = self.names.intersection(name.partition(".")[0] for name in constants)
        if not self._roots:
            return constants
        if self._hidden is None:
            self._hidden = self._read()
        at = pos if self._content.isascii() else len(self._content[:pos].encode("utf-8"))
        hidden = frozenset(name for name in self._roots if self._is_hidden(name, at))
        if not hidden:
            return constants
        if hidden not in self._visible:
            self._visible[hidden] = visible_constants(constants, hidden)
        return self._visible[hidden]

    def _is_hidden(self, name: str, at: int) -> bool:
        starts, hides = (self._hidden or {}).get(name, ((), ()))
        index = bisect_right(starts, at) - 1
        return index >= 0 and hides[index]

    def _read(self) -> dict[str, tuple[list[int], list[bool]]]:
        root = parse_js(self._content, False) or parse_js(self._content, True)
        spans: dict[str, set[tuple[int, int, bool]]] = defaultdict(set)
        for name, (start, end), hides in _bindings(root) if root is not None else ():
            if name in self.names:
                spans[name].add((start, -end, hides))
        return {name: _flattened(found) for name, found in spans.items()}


def _flattened(spans: set[tuple[int, int, bool]]) -> tuple[list[int], list[bool]]:
    """Nested ``(start, -end, hides)`` as the places where the innermost one changes."""
    starts: list[int] = [0]
    hides: list[bool] = [False]
    open_: list[tuple[int, bool]] = []

    def close(until: float) -> None:
        while open_ and open_[-1][0] <= until:
            end, _ = open_.pop()
            starts.append(end)
            hides.append(open_[-1][1] if open_ else False)

    for start, end, hiding in sorted(spans):
        close(start)
        open_.append((-end, hiding))
        starts.append(start)
        hides.append(hiding)
    close(float("inf"))
    return starts, hides


@lru_cache(maxsize=16)
def _scopes(content: str) -> _Scopes:
    return _Scopes(content)


def constants_at(
    constants: dict[str, str], content: str, pos: int, syntax: StringSyntax
) -> dict[str, str]:
    """*constants* of *content* without those that a parameter or a local hides at *pos*.

    JS and TS only. A file that does not parse cleanly hides none.
    """
    if syntax is not JS_SYNTAX or not constants:
        return constants
    return _scopes(content).visible(constants, pos)


__all__ = ["binds_name", "constants_at", "is_field", "node_text", "parse_js", "walk"]
