"""Reading values out of a syntax tree for :mod:`.sinks`: names, constants and built strings."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tree_sitter import Node

    from .sink_specs import SinkSpec

_DEPTH_MAX = 12
_ESCAPE = re.compile(r"\\(.)", re.S)
_CONSTANT_NAME = re.compile(r"_*[A-Z][A-Z0-9_]*")
_COMMENTS = frozenset({"line_comment", "block_comment", "comment"})


@dataclass(frozen=True)
class Piece:
    """Part of a built string: *text*, or a *hole* whose value is known at run time."""

    text: str
    hole: Node | None
    #: The whole expression the piece was written in.
    origin: Node


@dataclass(frozen=True)
class Binding:
    """What a name is declared as: its type, and the value it starts with."""

    node: Node
    type: str
    value: Node | None
    #: The method it is local to, ``None`` for a field.
    function: Node | None
    parameter: bool = False


def children(node: Node) -> list[Node]:
    """The named children of *node* without comments."""
    return [c for c in node.named_children if c.type not in _COMMENTS]


def _interpolated_value(hole: Node) -> Node:
    """The expression inside ``{value:format}``."""
    return next((c for c in children(hole) if not c.type.startswith("interpolation_")), hole)


def walk(node: Node) -> Iterator[Node]:
    stack = [node]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.named_children))


class SourceTree:
    """One parsed file, read through its language's :class:`SinkSpec`."""

    def __init__(self, spec: SinkSpec, root: Node, source: bytes) -> None:
        self.spec = spec
        self.root = root
        self._source = source
        self._fields: dict[int, dict[str, Binding]] = {}
        self._locals: dict[int, dict[str, list[Binding]]] = {}
        self._assigned: dict[int, dict[str, list[tuple[Node, str, Node]]]] = {}
        #: Locals being read, so two that build each other end.
        self._holding: set[tuple[int, str]] = set()
        self.nodes: dict[str, list[Node]] = {}
        for node in walk(root):
            self.nodes.setdefault(node.type, []).append(node)

    def text(self, node: Node | None) -> str:
        return (
            self._source[node.start_byte : node.end_byte].decode("utf-8", "replace") if node else ""
        )

    def of(self, *kinds: str) -> list[Node]:
        """Every node of one of *kinds* in the file."""
        return [node for kind in kinds for node in self.nodes.get(kind, ())]

    # -- calls -----------------------------------------------------------------

    def callee(self, call: Node) -> tuple[Node | None, str]:
        """The receiver (``None`` when bare) and method name of *call*."""
        name = call.child_by_field_name("name")
        if name is not None:
            return call.child_by_field_name("object"), self.text(name)
        function = call.child_by_field_name("function")
        if function is None:
            return None, ""
        receiver = function.child_by_field_name("expression") or function.child_by_field_name(
            "condition"
        )
        member = function.child_by_field_name("name")
        if member is None and receiver is not None:  # ``db?.Query(...)``
            member = children(function)[-1].child_by_field_name("name")
        return receiver, self.text(member or function).partition("<")[0]

    def arguments(self, call: Node) -> list[Node]:
        """The argument expressions of *call*, unwrapped."""
        arguments = call.child_by_field_name("arguments")
        if arguments is None:
            return []
        return [self._unwrapped(a) for a in children(arguments)]

    def _unwrapped(self, node: Node) -> Node:
        """*node* without brackets or a cast to text; ``(int) id`` is kept, as no text."""
        while node.type in ("argument", "parenthesized_expression", "cast_expression"):
            inner = children(node)
            cast = node.child_by_field_name("type")
            if not inner or (
                node.type == "cast_expression" and self.type_name(cast) not in self.spec.text_types
            ):
                break
            node = inner[-1]
        return node

    def type_name(self, node: Node | None) -> str:
        """The simple name of a type: no package, generics or nullable mark."""
        name = self.text(node).partition("<")[0].rstrip("?[] .")
        return name.rpartition(".")[2]

    # -- names -----------------------------------------------------------------

    def enclosing(self, node: Node, kinds: frozenset[str]) -> Node | None:
        parent = node.parent
        while parent is not None and parent.type not in kinds:
            parent = parent.parent
        return parent

    def binding(self, node: Node, name: str) -> Binding | None:
        """The declaration *name* reads at *node*: a local, a parameter, then a field."""
        closure = self.enclosing(node, self.spec.lambdas | self.spec.functions)
        while closure is not None and closure.type in self.spec.lambdas:
            parameters = closure.child_by_field_name("parameters")
            if parameters is not None and name in map(self.text, walk(parameters)):
                return self._lambda_parameter(parameters, name)
            closure = self.enclosing(closure, self.spec.lambdas | self.spec.functions)
        function = self.enclosing(node, self.spec.functions)
        while function is not None:
            found = self._locals_of(function).get(name)
            if found:
                # Two locals of one name live in separate blocks: neither is sure.
                return found[0] if len(found) == 1 else None
            function = self.enclosing(function, self.spec.functions)
        owner = self.enclosing(node, self.spec.types)
        while owner is not None:
            if name in (fields := self._fields_of(owner)):
                return fields[name]
            owner = self.enclosing(owner, self.spec.types)
        return None

    def _lambda_parameter(self, parameters: Node, name: str) -> Binding | None:
        """A lambda's own parameter, which hides an outer name; None without a written type."""
        for node in walk(parameters):
            if node.type in self.spec.parameters:
                found, bound = self._bound(node, node, None, parameter=True)
                if found == name and bound.type:
                    return bound
        return None

    def _locals_of(self, function: Node) -> dict[str, list[Binding]]:
        if function.id not in self._locals:
            table: dict[str, list[Binding]] = {}
            loop, loop_name, loop_value = self.spec.loop
            for node in walk(function):
                if node.type == "variable_declarator":
                    bound = self._declared(node, function)
                elif node.type in self.spec.parameters:
                    bound = self._bound(node, node, function, parameter=True)
                elif node.type == loop:
                    name = node.child_by_field_name(loop_name)
                    value = node.child_by_field_name(loop_value)
                    kind = self.type_name(node.child_by_field_name("type"))
                    bound = (self.text(name), Binding(node, kind, value, function))
                else:
                    continue
                table.setdefault(bound[0], []).append(bound[1])
            self._locals[function.id] = table
        return self._locals[function.id]

    def _bound(
        self, node: Node, typed: Node, function: Node | None, *, parameter: bool = False
    ) -> tuple[str, Binding]:
        name = node.child_by_field_name("name")
        value = node.child_by_field_name("value")
        if value is None and not parameter and name is not None:
            rest = [c for c in children(node) if c.start_byte >= name.end_byte]
            value = rest[-1] if rest else None
        kind = self.type_name(typed.child_by_field_name("type"))
        return self.text(name), Binding(node, kind, value, function, parameter)

    def _declared(self, declarator: Node, function: Node | None) -> tuple[str, Binding]:
        return self._bound(declarator, declarator.parent or declarator, function)

    def _fields_of(self, owner: Node) -> dict[str, Binding]:
        if owner.id not in self._fields:
            table: dict[str, Binding] = {}
            body = owner.child_by_field_name("body")
            for member in children(body) if body is not None else []:
                if member.type not in self.spec.fields:
                    continue
                if member.child_by_field_name("name") is not None:  # a C# property
                    name, bound = self._bound(member, member, None)
                    table[name] = bound
                    continue
                for node in walk(member):
                    if node.type == "variable_declarator":
                        name, bound = self._declared(node, None)
                        table.setdefault(name, bound)
            self._fields[owner.id] = table
        return self._fields[owner.id]

    def _is_constant_field(self, bound: Binding) -> bool:
        member: Node | None = bound.node
        while member is not None and member.type not in self.spec.fields:
            member = member.parent
        if member is None:
            return False
        before = self._source[member.start_byte : bound.node.start_byte]
        words = set(re.findall(r"\w+", before.decode("utf-8", "replace")))
        owner = self.enclosing(member, self.spec.types)
        return any(m <= words for m in self.spec.constant_modifiers) or (
            owner is not None and owner.type == "interface_declaration"
        )

    def assignments(self, function: Node, name: str) -> list[tuple[Node, str, Node]]:
        """Each ``name = value`` and ``name += value`` in *function*: node, operator, value."""
        if function.id not in self._assigned:
            table: dict[str, list[tuple[Node, str, Node]]] = {}
            for node in walk(function):
                left, right = (node.child_by_field_name(f) for f in ("left", "right"))
                if node.type != "assignment_expression" or left is None or right is None:
                    continue
                operator = self._source[left.end_byte : right.start_byte].split(b"=")[0].strip()
                table.setdefault(self.text(left), []).append((node, operator.decode() + "=", right))
            self._assigned[function.id] = table
        return self._assigned[function.id].get(name, [])

    # -- constants -------------------------------------------------------------

    def is_constant(self, node: Node, depth: int = 0) -> bool:
        """Whether *node* holds the same value on every run, as far as this file shows."""
        node = self._unwrapped(node)
        if depth > _DEPTH_MAX:
            return False
        if node.type in self.spec.literals or node.type in self.spec.strings:
            return True
        if node.type == "identifier":
            return self._is_constant_name(node, depth)
        if node.type in self.spec.members:
            name = self.text(node.child_by_field_name("field") or node.child_by_field_name("name"))
            return _CONSTANT_NAME.fullmatch(name) is not None
        if node.type in ("ternary_expression", "conditional_expression"):
            return all(self.is_constant(c, depth + 1) for c in children(node)[-2:])
        if node.type in ("binary_expression", "interpolated_string_expression", *self.spec.arrays):
            return all(self.is_constant(c, depth + 1) for c in self._operands(node))
        return False

    def _operands(self, node: Node) -> list[Node]:
        if node.type == "interpolated_string_expression":
            return [_interpolated_value(c) for c in children(node) if c.type == "interpolation"]
        skipped = {"type", "dimensions"}
        return [
            c
            for i, c in enumerate(node.children)
            if c.is_named and c.type not in _COMMENTS and node.field_name_for_child(i) not in skipped
        ]

    def _is_constant_name(self, node: Node, depth: int) -> bool:
        name = self.text(node)
        bound = self.binding(node, name)
        if bound is None:
            return _CONSTANT_NAME.fullmatch(name) is not None
        if bound.parameter or bound.value is None:
            return False
        if bound.function is None and not self._is_constant_field(bound):
            return False
        if bound.function is not None and self.assignments(bound.function, name):
            return False
        return self.is_constant(bound.value, depth + 1)

    def is_accepted_everywhere(self, node: Node | None) -> bool:
        """Whether *node*, a function's body, only returns ``true``."""
        while node is not None:
            if self.text(node) == "true":
                return True
            inner = children(node)
            if len(inner) != 1 or node.type not in (
                "block", "return_statement", "arrow_expression_clause", "parenthesized_expression",
            ):  # fmt: skip
                return False
            node = inner[0]
        return False

    # -- built strings ---------------------------------------------------------

    def pieces(self, node: Node, origin: Node | None = None, depth: int = 0) -> list[Piece] | None:
        """*node* as text and holes, or ``None`` when it is not a string built in this file."""
        node = self._unwrapped(node)
        origin = origin or node
        if depth > _DEPTH_MAX:
            return None
        if node.type in self.spec.strings:
            return [Piece(self._literal(node), None, origin)]
        if node.type == "binary_expression":
            return self._sum(node, origin, depth)
        if node.type == "interpolated_string_expression":
            return self._interpolated(node, origin, depth)
        if node.type in self.spec.calls:
            return self._formatted(node, origin)
        if node.type == "identifier":
            return self._held(node, depth)
        return None

    def _part(self, node: Node, origin: Node, depth: int) -> list[Piece]:
        """The pieces of an operand: its own when built here, else one hole."""
        inner = self.pieces(node, origin, depth + 1)
        if inner is not None:
            return inner
        return [Piece("", self._unwrapped(node), origin)]

    def _literal(self, node: Node) -> str:
        parts = [self.text(c) for c in walk(node) if c.type in self.spec.string_parts]
        text = "".join(parts) if parts else self.text(node).strip("@$\"'")
        return _ESCAPE.sub(lambda m: " " if m.group(1) in "nrt" else m.group(1), text)

    def _sum(self, node: Node, origin: Node, depth: int) -> list[Piece] | None:
        left, right = (node.child_by_field_name(f) for f in ("left", "right"))
        if left is None or right is None:
            return None
        if not self._source[left.end_byte : right.start_byte].strip().startswith(b"+"):
            return None
        return self._part(left, origin, depth) + self._part(right, origin, depth)

    def _interpolated(self, node: Node, origin: Node, depth: int) -> list[Piece]:
        found: list[Piece] = []
        for child in children(node):
            if child.type == "interpolation":
                found += self._part(_interpolated_value(child), origin, depth)
            elif child.type in self.spec.string_parts:
                text = self.text(child).replace("{{", "{").replace("}}", "}")
                found.append(Piece(text, None, origin))
        return found

    def _formatted(self, node: Node, origin: Node) -> list[Piece] | None:
        receiver, name = self.callee(node)
        arguments = self.arguments(node)
        if f"{self.text(receiver)}.{name}" not in self.spec.format_calls or not arguments:
            return None
        template, *values = arguments
        if template.type not in self.spec.strings:
            return None
        text, found, at = self._literal(template), [], 0
        for i, slot in enumerate(self.spec.format_slot.finditer(text)):
            number = re.match(r"%(\d+)\$|\{(\d+)", slot.group())
            index = i
            if number is not None:
                index = int(number.group(1)) - 1 if number.group(1) else int(number.group(2))
            found.append(Piece(text[at : slot.start()], None, origin))
            if index < len(values):
                found.append(Piece("", values[index], origin))
            at = slot.end()
        return [*found, Piece(text[at:], None, origin)]

    def _held(self, node: Node, depth: int) -> list[Piece] | None:
        """The string a constant or a local grown with ``+=`` before *node* holds."""
        name = self.text(node)
        bound = self.binding(node, name)
        if bound is None or bound.parameter or bound.value is None:
            return None
        if bound.function is None:
            if not self._is_constant_field(bound):
                return None
            return self.pieces(bound.value, None, depth + 1)
        key = (bound.node.id, name)
        if key in self._holding:
            return None
        self._holding.add(key)
        try:
            return self._grown(node, bound, depth)
        finally:
            self._holding.discard(key)

    def _grown(self, node: Node, bound: Binding, depth: int) -> list[Piece] | None:
        """What the local *bound* holds at *node*: its first value and each ``+=`` before it."""
        if bound.value is None or bound.function is None:
            return None
        found = self.pieces(bound.value, None, depth + 1)
        name = self.text(node)
        for _assignment, operator, value in self.assignments(bound.function, name):
            if value.start_byte >= node.start_byte:
                continue
            if operator != "+=" or found is None:
                return None  # set again: which value reaches the call is not read
            found = found + self._part(value, value, depth)
        return found
