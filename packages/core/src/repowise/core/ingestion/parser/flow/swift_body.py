"""Swift bodies as the expression forms of :mod:`...type_engine.facts`.

One method per grammar node that carries a value or binds a name; any other node is
read for what is inside it. Besides the shared forms, Swift has::

    ("dot", name, (), site)                     ``.name``: a static member of the type
                                                its place asks for
    ("unwrap", expr)  ("chain", expr)           ``x?`` or ``x!``, and all that hangs on it
    ("num", type name)  ("str", exprs)          literals, which other types take too
    ("items", exprs)  ("pairs", ((k, v), ...))  ``[a, b]`` and ``[k: v]``
    ("coalesce", l, r)  ("compare", l, r, op)   ("op", op, l, r), without l for ``-r``
    ("as", expr, TRef, "?" or "")               ("typeof", expr)
    ("keypath", TRef, names)                    ("getter", name, TRef, body)
    ("let", pattern, TRef, value)               ("setter", name, body)
    ("if", conditions, then, otherwise)         ("guard", conditions, otherwise)
    ("while", conditions, body)                 ("for", pattern, TRef, over, test, body)
    ("cases", expr, ((patterns, test, body), ...))
    ("try", block, ((pattern, block), ...))
    ("func", parameter names, defaults, body)   the root of a function's body

A ``lambda`` has the type written as ``-> T`` as its last part.
A condition is ``(pattern, unwraps, expr)``, its pattern None where it only tests. A
pattern is ``("any",)``, ``("bind", name)``, ``("tuple", patterns)``, ``("some",
pattern)``, ``("is", TRef)``, ``("as", pattern, TRef)``, ``("case", TRef, name,
patterns or None)`` or ``("expr", expr)``. The mode of an argument is ``{`` for a
closure behind the parentheses and ``&`` for a variable that is handed over.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from ...lang_helpers.source_prep import SWIFT_SELF
from ...models import STRING_LITERAL_RECEIVER, CallReceiver, CallSite
from ...type_engine.facts import UNREAD, Expr, TRef, plain
from ...type_engine.limits import MAX_NESTING

if TYPE_CHECKING:
    from .swift import SwiftFile

TRAILING = "{"
BY_REFERENCE = "&"

_COMMENTS = frozenset({"comment", "multiline_comment", "directive", "diagnostic"})
TYPE_NODES = frozenset(
    {
        "user_type",
        "optional_type",
        "array_type",
        "dictionary_type",
        "tuple_type",
        "function_type",
        "existential_type",
        "opaque_type",
        "protocol_composition_type",
        "suppressed_constraint",
        "metatype",
        "type_pack_expansion",
        "type_parameter_pack",
    }
)
_STRINGS = ("line_string_literal", "multi_line_string_literal", "raw_string_literal")
#: The nodes of a chain. Each holds the part before it first.
_LINKS = frozenset({"navigation_expression", "call_expression", "postfix_expression"})
#: What is no operator and holds none in front.
_NO_OPERATOR = frozenset(
    {"simple_identifier", "self_expression", "super_expression", "line_string_literal"}
)
_WAITING = frozenset({"try_expression", "await_expression", "consume_expression", "unsafe_expression"})
#: The nodes that may hold statements beside their own where the grammar lost a brace.
_HOLDING = frozenset({"lambda_literal", "switch_statement", "if_statement", "for_statement"})
#: The statements that give no value, so that a body of one of them returns none.
_NO_VALUE = frozenset(
    {
        "property_declaration",
        "assignment",
        "for_statement",
        "while_statement",
        "repeat_while_statement",
        "guard_statement",
        "do_statement",
        "control_transfer_statement",
        "function_declaration",
        "class_declaration",
        "protocol_declaration",
        "typealias_declaration",
    }
)


def text(node: Any) -> str:
    return node.text.decode("utf-8", "replace") if node is not None else ""


def simple(node: Any) -> str:
    """The name *node* writes, without the backticks around it."""
    return text(node).strip("`")


def type_in(node: Any) -> Any:
    """The first child that writes a type."""
    for c in node.children:
        if c.type in TYPE_NODES:
            return c
    return None


def child(node: Any, *kinds: str) -> Any:
    # Asked half a million times a repository: a loop costs half of what ``next`` does.
    for c in node.children:
        if c.type in kinds:
            return c
    return None


def named(node: Any) -> list[Any]:
    """The children that stand for something."""
    return [c for c in node.children if c.is_named and c.type not in _COMMENTS]


# -- Types ---------------------------------------------------------------------


def library_type(name: str, *args: TRef) -> TRef:
    """A type of the standard library that code writes without naming it."""
    return ("n", name, args, ("n", "Swift", (), None))


BOOL = library_type("Bool")
#: The operators that bind less than a comparison, with their nodes, and those that bind
#: less than ``??``.
_JOINS = {"&&": "conjunction_expression", "||": "disjunction_expression"}
_TESTS = {
    **_JOINS,
    **dict.fromkeys(("==", "!=", "===", "!=="), "equality_expression"),
    **dict.fromkeys(("<", ">", "<=", ">="), "comparison_expression"),
}
#: The operator ``!``, which the grammar has several words for.
NOT = "!"
VOID: TRef = ("tup", (), ())


def type_ref(node: Any) -> TRef:
    """The type *node* writes."""
    if node is None:
        return None
    match node.type:
        case "user_type":
            return _user_type(node)
        case "type_identifier" | "simple_identifier":
            return ("n", simple(node), (), None)
        case "optional_type":
            return ("opt", _inner(node))
        case "array_type":
            return library_type("Array", _inner(node))
        case "dictionary_type":
            held = [type_ref(c) for c in node.children if c.type in TYPE_NODES]
            return library_type("Dictionary", *held) if len(held) == 2 else UNREAD
        case "tuple_type":
            return _tuple_type(node)
        case "function_type":
            return _function_type(node)
        case "existential_type" | "opaque_type" | "type_pack_expansion" | "type_parameter_pack":
            return _inner(node)
        case "protocol_composition_type":
            return ("all", tuple(type_ref(c) for c in node.children if c.type in TYPE_NODES))
    return UNREAD


def _inner(node: Any) -> TRef:
    return type_ref(type_in(node)) or UNREAD


def _user_type(node: Any) -> TRef:
    found: TRef = None
    for part in node.children:
        if part.type == "type_identifier":
            name = simple(part)
            if found is not None and name in ("Type", "Protocol"):
                found = ("meta", found)
            else:
                found = ("n", name, (), found)
        elif part.type == "type_arguments" and found is not None and found[0] == "n":
            found = (*found[:2], type_arguments(part), found[3])
    return found or UNREAD


def type_arguments(node: Any) -> tuple[TRef, ...]:
    return tuple(type_ref(c) for c in node.children if c.type in TYPE_NODES)


def _tuple_type(node: Any) -> TRef:
    refs: list[TRef] = []
    names: list[str | None] = []
    for item in node.children:
        if item.type in TYPE_NODES:
            refs.append(type_ref(item))
            names.append(None)
        elif item.type == "tuple_type_item":
            written = type_in(item)
            name = child(item, "simple_identifier")
            refs.append(type_ref(written) or UNREAD)
            names.append(simple(name) if name is not None else None)
    return refs[0] if len(refs) == 1 else ("tup", tuple(refs), tuple(names))


def _function_type(node: Any) -> TRef:
    held = [c for c in node.children if c.type in TYPE_NODES]
    if len(held) != 2:
        return UNREAD
    taken = type_ref(held[0])
    if held[0].type != "tuple_type":
        params: tuple[TRef, ...] = (taken,)
    else:
        items = [c for c in held[0].children if c.type == "tuple_type_item" or c.type in TYPE_NODES]
        params = (taken,) if len(items) == 1 else taken[1] if taken is not None else ()
    return ("fn", params, type_ref(held[1]))


def takes_async(node: Any) -> bool:
    """Whether the type *node* is an ``async`` function, or one that may be missing."""
    while node is not None and node.type in ("optional_type", "tuple_type", "tuple_type_item"):
        inside = [c for c in node.children if c.type in TYPE_NODES or c.type == "tuple_type_item"]
        node = inside[0] if len(inside) == 1 else None
    return node is not None and node.type == "function_type" and child(node, "async") is not None


def written_type(node: Any) -> TRef:
    """The type of a ``: T`` that *node* is or holds."""
    held = node if node is None or node.type == "type_annotation" else child(node, "type_annotation")
    return type_ref(type_in(held)) if held is not None else None


def as_type(node: Any) -> TRef:
    """The type an expression spells: ``[Int]`` or ``Foo.Bar`` in front of a call."""
    match node.type:
        case "simple_identifier":
            return ("n", simple(node), (), None)
        case "navigation_expression":
            held, name = as_type(node.children[0]), _selected_name(node)
            return ("n", simple(name), (), held) if held is not None and name is not None else None
        case "array_literal":
            inside = named(node)
            elem = as_type(inside[0]) if len(inside) == 1 else None
            return library_type("Array", elem) if elem is not None else None
        case "dictionary_literal":
            pair = [as_type(c) for c in named(node)]
            return library_type("Dictionary", *pair) if len(pair) == 2 and all(pair) else None
        case "postfix_expression" | "optional_chain_marker":
            held = as_type(node.children[0])
            return ("opt", held) if held is not None else None
        case _ if node.type in TYPE_NODES:
            return type_ref(node)
        case "tuple_expression":
            inside = named(node)
            return as_type(inside[0]) if len(inside) == 1 else None
    return None


def _selected_name(node: Any) -> Any:
    suffix = node.children[-1]
    if suffix.type != "navigation_suffix":
        suffix = child(node, "navigation_suffix")
    return child(suffix, "simple_identifier", "integer_literal") if suffix is not None else None


# -- Bodies --------------------------------------------------------------------


class _Suffix:
    """The arguments of one call, which the grammar may have in two places."""

    __slots__ = ("args", "children", "count", "listed")
    type = "call_suffix"

    def __init__(self, children: Sequence[Any]) -> None:
        self.children = children
        kinds = [c.type for c in children]
        self.listed = children[kinds.index("value_arguments")] if "value_arguments" in kinds else None
        inside = self.listed.children if self.listed is not None else ()
        self.args = [c for c in inside if c.type == "value_argument"]
        self.count = len(self.args) + kinds.count("lambda_literal")


class SwiftBody:
    """The body of one member, its calls numbered in source order."""

    def __init__(self, file: SwiftFile, symbol_id: str | None = None) -> None:
        self.file = file
        #: The symbol of the function that is read, None where it has none.
        self._symbol_id = symbol_id
        self.sites: list[tuple[int, int]] = []
        #: The mark of the types it declares, None as long as it has none.
        self.scope: str | None = None
        self._depth = 0
        #: The highest ``$n`` in each closure around, -1 for none.
        self._numbered: list[int] = []
        #: Whether each closure around waits for something.
        self._awaits: list[bool] = []
        #: Whether each closure and local function around has a ``return`` with a value.
        self._gives: list[bool] = []
        #: The operators whose last operand a chain is read on, see :meth:`_on_last`.
        self._opened: set[int] = set()
        #: Per link of a chain read so far, what the chain starts with and whether it has a ``?``.
        self._starts: dict[int, Any] = {}
        self._optional: dict[int, bool] = {}
        #: The variable the next ``.name`` is written on, where the grammar takes its name
        #: for a word of the language.
        self._before_dot: str | None = None

    def site(self, name: Any, called: str, receiver: Any, count: int) -> int:
        """The number of the call of the node *name*, which writes *called*. It is recorded
        as a call."""
        line = name.start_point[0] + 1
        self.sites.append((name.start_byte, line))
        written, before = _written_receiver(receiver)
        if receiver is None and self._before_dot and name.parent.type == "prefix_expression":
            written, self._before_dot = self._before_dot, None
        self.file.calls.append(
            CallSite(
                called,
                written,
                self._caller(line),
                line,
                count,
                receiver_call=before,
                bare_name_fallback=receiver is not None and written is None and before is None,
                start_byte=name.start_byte,
            )
        )
        return len(self.sites) - 1

    def _caller(self, line: int) -> str | None:
        """The symbol a call on *line* is of."""
        ids = self.file.ids
        return self._symbol_id if self._symbol_id is not None and line in ids.shared else ids.around(line)

    # -- Reading -----------------------------------------------------------

    def read(self, node: Any) -> Expr:
        if node is None or self._depth >= MAX_NESTING:
            return None
        kind = node.type
        if kind in _COMMENTS:
            return None
        self._depth += 1
        try:
            if kind not in _READERS:
                _READERS[kind] = getattr(SwiftBody, f"_{kind}", None)
            reader = _READERS[kind]
            if reader is None:
                return self._all(named(node))
            if kind in _HOLDING and child(node, "ERROR") is not None:
                return self._lost(node)
            made: Expr = reader(self, node)
            return made
        finally:
            self._depth -= 1

    def _all(self, nodes: Iterable[Any]) -> Expr:
        """What is inside a node that gives no value anybody asks for."""
        held = [e for node in nodes if (e := self.read(node)) is not None]
        return ("seq", tuple(held)) if held else None

    def _lost(self, node: Any) -> Expr:
        """What is inside a node whose own form was lost with a brace."""
        self._gives.append(False)
        held = self._all(named(node))
        gives = self._gives.pop()
        if gives and self._gives and node.type != "lambda_literal":
            self._gives[-1] = True
        return held

    def statements(self, nodes: Sequence[Any]) -> Expr:
        return ("block", tuple(self.read(node) for node in nodes))

    def body(self, node: Any) -> Expr:
        """The statements in the braces of *node*; one that only gives a value returns it."""
        held = self._inside(node)
        if len(held) == 1 and held[0].type not in _NO_VALUE:
            return ("return", self.read(held[0]))
        return self.statements(held)

    @staticmethod
    def _inside(node: Any) -> list[Any]:
        if node is None:
            return []
        held = node if node.type == "statements" else child(node, "statements")
        return named(held) if held is not None else []

    # -- Names and literals ------------------------------------------------

    def _simple_identifier(self, node: Any) -> Expr:
        name = simple(node)
        if name.startswith("$") and name[1:].isdigit() and self._numbered:
            self._numbered[-1] = max(self._numbered[-1], int(name[1:]))
        return ("name", name, (), None)

    def _self_expression(self, _node: Any) -> Expr:
        return ("this",)

    def _super_expression(self, _node: Any) -> Expr:
        return ("base",)

    def _nil_literal(self, _node: Any) -> Expr:
        return ("null",)

    def _boolean_literal(self, _node: Any) -> Expr:
        return ("lit", BOOL)

    def _integer_literal(self, _node: Any) -> Expr:
        return ("num", "Int")

    _hex_literal = _oct_literal = _bin_literal = _integer_literal

    def _real_literal(self, _node: Any) -> Expr:
        return ("num", "Double")

    def _line_string_literal(self, node: Any) -> Expr:
        inside = [
            self._all(named(c)) if c.type == "interpolated_expression" else self.read(c)
            for c in node.children
            if "interpolat" in c.type
        ]
        return ("str", tuple(e for e in inside if e is not None))

    _multi_line_string_literal = _raw_string_literal = _line_string_literal

    def _interpolated_expression(self, node: Any) -> Expr:
        return self._all(named(node))

    def _special_literal(self, node: Any) -> Expr:
        kind = text(node)
        return ("num", "Int") if kind in ("#line", "#column") else ("str", ())

    def _array_literal(self, node: Any) -> Expr:
        return ("items", tuple(self.read(c) for c in named(node)))

    def _dictionary_literal(self, node: Any) -> Expr:
        held = [self.read(c) for c in named(node)]
        return ("pairs", tuple(zip(held[::2], held[1::2], strict=False)))

    def _tuple_expression(self, node: Any) -> Expr:
        values: list[Expr] = []
        names: list[str | None] = []
        label: str | None = None
        for i, part in enumerate(node.children):
            if not part.is_named or part.type in _COMMENTS:
                continue
            follows = node.children[i + 1].type if i + 1 < len(node.children) else ""
            if part.type == "simple_identifier" and follows == ":":
                label = simple(part)
                continue
            values.append(self.read(part))
            names.append(label)
            label = None
        return values[0] if len(values) == 1 else ("tuple", tuple(values), tuple(names))

    # -- Members and calls -------------------------------------------------

    def _on_last(self, node: Any, apply: Callable[[Any], Expr]) -> Expr:
        """What *apply* makes of the operand in *node* that is written in front of a
        ``.name`` or an argument list: the grammar lets ``!a.f`` and ``a + b`` take
        what stands behind their last operand alone."""
        kind = node.type
        if kind in _NO_OPERATOR:
            return apply(node)
        operator = self._operator_under(node) if kind in _LINKS else None
        if operator is not None:

            def whole(held: Any) -> Expr:
                at = operator
                while at.id != held.id:
                    self._opened.add(at.id)
                    at = _last_operand(at)
                return apply(node)

            return self._on_last(operator, whole)
        if kind in _LINKS and node.id not in self._opened:
            return apply(node)
        if node.id in self._opened:
            return self._on_last(_last_operand(node), apply)
        last = _last_field(node)
        if last is not None and kind != "tuple_expression":
            left = self.read(node.child_by_field_name("lhs") or node.child_by_field_name("value"))
            return self._operation(node, left, self._on_last(last, apply))
        return self._on_only(node, kind, apply)

    def _on_only(self, node: Any, kind: str, apply: Callable[[Any], Expr]) -> Expr:
        """:meth:`_on_last` for a *node* that is no operator between two operands."""
        if kind == "ternary_expression":
            test, first, other = named(node)[:3]
            read = self.read(test), self.read(first)
            return ("choice", read[0], (read[1], self._on_last(other, apply)))
        if kind == "prefix_expression" and node.children[0].type != ".":
            made = self._on_last(node.children[-1], apply)
            return ("lit", BOOL) if made is None else self._prefixed(node, made)
        if kind == "await_expression":
            return self._awaited(self._on_last(node.children[-1], apply))
        if kind in _WAITING:
            return self._on_last(node.children[-1], apply)
        return apply(node)

    def _operator_under(self, node: Any) -> Any:
        """The operator at the start of the chain *node*, ``!a`` in ``!a.f().g()``, unless
        the chain is read as what stands behind its last operand already."""
        behind: list[int] = []
        while node.type in _LINKS and node.id not in self._starts:
            behind.append(node.id)
            node = node.children[0]
        start = self._starts.get(node.id, node)
        self._starts.update(dict.fromkeys(behind, start))
        return start if _is_operator(start) and start.id not in self._opened else None

    def _receiver(self, node: Any) -> Expr:
        """What stands in front of a dot, which may be a type."""
        kind = node.type
        if kind in ("array_literal", "dictionary_literal"):
            written = as_type(node)
            first = _first_name(node)
            if written is not None and first.lstrip("_")[:1].isupper():
                return ("type", written)
        if kind in TYPE_NODES:
            return ("type", type_ref(node))
        return self._link(node)

    def _link(self, node: Any) -> Expr:
        """*node* as a part of a longer chain, which alone says whether all is optional."""
        held = self.read(node)
        if held is not None and held[0] == "await" and held[1] is not None:
            return ("await", held[1][1]) if held[1][0] == "chain" else held
        return held[1] if held is not None and held[0] == "chain" else held

    def _navigation_expression(self, node: Any) -> Expr:
        made = self._on_last(node.children[0], lambda held: self._select(node, held))
        return self._chained(node, made)

    def _select(self, node: Any, held: Any) -> Expr:
        name = _selected_name(node)
        return self._selected(node, held, simple(name) if name is not None else None)

    def _selected(self, node: Any, held: Any, name: str | None) -> Expr:
        """*held* with the ``.name`` that *node* writes behind it."""
        if held.type == "key_path_expression":
            root = child(held, *TYPE_NODES, "type_identifier")
            return ("keypath", type_ref(root), (name or "",))
        receiver = self._receiver(held)
        if receiver is not None and receiver[0] == "keypath":
            return (*receiver[:2], (*receiver[2], name or ""))
        if child(node, "?", "optional_chain_marker") is not None:
            receiver = ("unwrap", receiver)
        if name is None:
            return receiver
        return ("member", receiver, name, (), None)

    def _chained(self, node: Any, made: Expr) -> Expr:
        """*made*, read of *node*, marked as optional where a ``?`` in it may end it."""
        if made is not None and made[0] == "await":
            return ("await", self._chained(node, made[1]))
        if made is None or made[0] not in ("member", "call", "index"):
            return made
        return ("chain", made) if self._is_optional(node) else made

    def _is_optional(self, node: Any) -> bool:
        """Whether the chain *node* has a ``?`` in it. Each link keeps its answer for the
        next one."""
        behind: list[int] = []
        while node.type in _LINKS and node.id not in self._optional:
            if child(node, "?", "optional_chain_marker") is not None:
                self._optional[node.id] = True
                break
            behind.append(node.id)
            node = node.children[0]
        answer = self._optional.get(node.id, False)
        self._optional.update(dict.fromkeys(behind, answer))
        return answer

    def _key_path_expression(self, node: Any) -> Expr:
        return ("keypath", type_ref(child(node, *TYPE_NODES, "type_identifier")), ())

    def _call_expression(self, node: Any) -> Expr:
        held_in = child(node, "call_suffix")
        if held_in is None:
            return self._all(named(node))
        suffix = _Suffix(held_in.children)
        made = self._on_last(node.children[0], lambda held: self._call(held, suffix, node))
        return self._chained(node, made)

    def _call(self, callee: Any, suffix: _Suffix, node: Any) -> Expr:
        listed = suffix.listed
        alone = listed is None and callee.type == "call_expression"
        before = child(callee, "call_suffix") if alone else None
        if before is not None and _is_listed_alone(before):
            # The grammar reads ``let a = f(b) { }`` as a call of what ``f(b)`` gives.
            joined = _Suffix([*before.children, *suffix.children])
            return self._on_last(callee.children[0], lambda held: self._call(held, joined, callee))
        if listed is not None and listed.children[0].type == "[":
            held = self._link(callee)
            if child(node, "?", "optional_chain_marker") is not None:
                held = ("unwrap", held)
            return ("index", held, self.arguments(suffix))
        return self._called(callee, suffix)

    def _called(self, callee: Any, suffix: _Suffix) -> Expr:
        while (kind := callee.type) == "postfix_expression" and callee.children[-1].type in ("bang", "?"):
            callee = callee.children[0]
        name, receiver = callee, None
        count = suffix.count
        written: Expr
        match kind:
            case "simple_identifier":
                called = text(callee)
                if called == "defer":
                    return self._all(c for c in suffix.children if c.type == "lambda_literal")
                if called == "type" and _asks_type(suffix):
                    return ("typeof", self.arguments(suffix)[0][2])
                called = called.strip("`")
                written = ("name", called, (), self.site(callee, called, None, count))
                if called.startswith("$"):
                    self._simple_identifier(callee)
            case "navigation_expression":
                name = _selected_name(callee)
                receiver = callee.children[0]
                if name is None or name.type != "simple_identifier":
                    return ("call", self._link(callee), self.arguments(suffix))
                return self._on_last(
                    receiver, lambda held: self._member_call(callee, name, held, suffix)
                )
            case "prefix_expression":
                name = callee.children[-1]
                if name.type != "simple_identifier":
                    return ("call", self._link(callee), self.arguments(suffix))
                called = simple(name)
                written = ("dot", called, (), self.site(name, called, None, count))
            case "array_literal" | "dictionary_literal":
                made = as_type(callee)
                if made is None:
                    return self._all((callee, suffix))
                return ("call", ("type", made), self.arguments(suffix))
            case _:
                return ("call", self._link(callee), self.arguments(suffix))
        return ("call", written, self.arguments(suffix))

    def _member_call(self, callee: Any, name: Any, held: Any, suffix: _Suffix) -> Expr:
        called = simple(name)
        receiver = self._selected(callee, held, called)
        site = self.site(name, called, held, suffix.count)
        if receiver is None or receiver[0] != "member":
            return ("call", receiver, self.arguments(suffix))
        return ("call", (*receiver[:4], site), self.arguments(suffix))

    def _constructor_expression(self, node: Any) -> Expr:
        written, held = type_in(node), child(node, "constructor_suffix")
        if written is None or held is None:
            return self._all(named(node))
        suffix = _Suffix(held.children)
        name = next((c for c in reversed(written.children) if c.type == "type_identifier"), None)
        site = self.site(name, simple(name), None, suffix.count) if name is not None else None
        return ("call", ("type", type_ref(written), site), self.arguments(suffix))

    def arguments(self, suffix: _Suffix) -> tuple[Any, ...]:
        if len(suffix.children) == 1 and suffix.listed is not None:
            return tuple([self._argument(c) for c in suffix.args])
        made: list[Any] = []
        label: str | None = None
        for part in suffix.children:
            if part.type == "value_arguments":
                made += [self._argument(c) for c in part.children if c.type == "value_argument"]
            elif part.type == "simple_identifier":
                label = simple(part)
            elif part.type == "lambda_literal":
                made.append((label, TRAILING, self.read(part)))
                label = None
        return tuple(made)

    def _argument(self, node: Any) -> Any:
        inside = named(node)
        at = inside[0] if inside and inside[0].type == "value_argument_label" else None
        label = simple(at) if at is not None else None
        value = inside[-1] if inside else None
        if value is None or value is at:
            # ``f(x:y:)`` names a function by its labels.
            return (label, None, None)
        if value.type == "prefix_expression" and value.children[0].type == "&":
            return (label, BY_REFERENCE, self.read(value.children[-1]))
        return (None if label == "_" else label, None, self.read(value))

    def _macro_invocation(self, node: Any) -> Expr:
        behind = child(node, "call_suffix")
        if behind is None:
            return None
        given = self.arguments(_Suffix(behind.children))
        held = [value for _, _, value in given if value is not None]
        if held and simple(child(node, "simple_identifier")) == "require":
            # ``#require(x)`` of the Testing library gives what an optional holds.
            return ("unwrap", held[0])
        return ("seq", tuple(held)) if held else None

    def _selector_expression(self, node: Any) -> Expr:
        """``#selector(tap(_:))`` runs the function later that it names by its labels, and
        ``#selector(tap)`` the one of that name."""
        inside = named(node)
        call = inside[0] if inside and child(node, "getter:", "setter:") is None else None
        if call is not None and call.type == "as_expression":
            call = call.children[0]
        if call is not None and call.type in ("simple_identifier", "navigation_expression"):
            return self._named(call)
        if call is None or call.type != "call_expression":
            return None
        read = self.read(call)
        if read is None or read[0] != "call":
            return None
        listed = child(child(call, "call_suffix"), "value_arguments")
        labels = [
            simple(at)
            for part in (listed.children if listed is not None else ())
            for at in part.children
            if at.type == "value_argument_label"
        ]
        given = tuple((None if label == "_" else label, None, None) for label in labels)
        return ("typed", (("call", read[1], given),), ("n", "Selector", (), None))

    def _named(self, node: Any) -> Expr:
        """The function *node* names without its labels."""
        name = _selected_name(node) if node.type == "navigation_expression" else node
        if name is None or name.type != "simple_identifier":
            return None
        held = node.children[0] if name is not node else None
        read = self.read(node)
        return ("named", read, self.site(name, simple(name), held, 0))

    # -- Operators ---------------------------------------------------------

    def _prefix_expression(self, node: Any) -> Expr:
        inside = node.children[-1]
        if node.children[0].type == ".":
            return ("dot", simple(inside), (), None)
        return self._prefixed(node, self.read(inside))

    @staticmethod
    def _prefixed(node: Any, held: Expr) -> Expr:
        sign = node.children[0]
        op = NOT if sign.type == "bang" else text(sign)
        plain = held is None or held[0] == "num" or op == "&"
        return held if plain else ("op", op, None, held)

    def _postfix_expression(self, node: Any) -> Expr:
        made = self._on_last(node.children[0], lambda held: ("unwrap", self.read(held)))
        return made

    def _binary(self, node: Any) -> Expr:
        left, right = node.child_by_field_name("lhs"), node.child_by_field_name("rhs")
        if left is None or right is None:
            return self._all(named(node))
        generic = self._generic_call(node, left, right)
        if generic is not None:
            return generic
        return self._operation(node, self.read(left), self.read(right))

    _additive_expression = _multiplicative_expression = _comparison_expression = _binary
    _equality_expression = _conjunction_expression = _disjunction_expression = _binary
    _infix_expression = _bitwise_operation = _binary

    def _generic_call(self, node: Any, left: Any, right: Any) -> Expr:
        """``Foo<Int>.f(x)``, which the grammar reads as two comparisons."""
        if node.type != "comparison_expression" or right.type != "comparison_expression":
            return None
        inside, behind = right.child_by_field_name("lhs"), right.child_by_field_name("rhs")
        ops = [c.type for c in (*node.children, *right.children) if c.type in ("<", ">")]
        if ops != ["<", ">"] or behind is None or inside is None:
            return None
        around, arg = as_type(left), as_type(inside)
        if around is None or arg is None or not _starts_with_dot(behind):
            return None
        return self._behind(behind, ("type", (*around[:2], (arg,), around[3])))

    def _behind(self, node: Any, first: Expr) -> Expr:
        """The chain *node* that starts with ``.name``, as members of *first*."""
        held = self.read(node)

        def moved(expr: Any) -> Any:
            if not isinstance(expr, tuple) or not expr:
                return expr
            if expr[0] == "dot":
                return ("member", first, *expr[1:])
            if expr[0] in ("member", "call", "index", "chain", "unwrap"):
                return (expr[0], moved(expr[1]), *expr[2:])
            return expr

        made: Expr = moved(held)
        return made

    def _operation(self, node: Any, left: Expr, right: Expr) -> Expr:
        op = text(node.child_by_field_name("op"))
        behind = node.child_by_field_name("rhs")
        match node.type:
            case "nil_coalescing_expression":
                return _bound(("coalesce", left), right, behind, _TESTS)
            case "comparison_expression" | "equality_expression":
                return _bound(("compare", left, op or text(node.children[1])), right, behind, _JOINS)
            case "conjunction_expression" | "disjunction_expression":
                return ("compare", left, right, op or text(node.children[1]))
            case "range_expression":
                return ("op", op or text(node.children[1]), left, right)
        if op in ("==", "!=", "<", ">", "<=", ">=", "===", "!==", "~="):
            return ("compare", left, right, op)
        return ("op", op or text(node.children[1]), left, right)

    def _nil_coalescing_expression(self, node: Any) -> Expr:
        held = named(node)
        if len(held) != 2:
            return self._all(held)
        return _bound(("coalesce", self.read(held[0])), self.read(held[1]), held[1], _TESTS)

    def _range_expression(self, node: Any) -> Expr:
        held = [self.read(c) for c in named(node)]
        return ("op", text(node.child_by_field_name("op")) or text(node.children[1]), held[0], held[-1])

    def _first(self, node: Any) -> Expr:
        held = named(node)
        return self.read(held[0]) if held else None

    def _open_end_range_expression(self, node: Any) -> Expr:
        return ("op", "...", self._first(node), None)

    def _open_start_range_expression(self, node: Any) -> Expr:
        op = "..<" if node.children[0].type == "..<" else "..."
        return ("op", op, None, self._first(node))

    def _ternary_expression(self, node: Any) -> Expr:
        held = [self.read(c) for c in named(node)]
        return ("choice", held[0], tuple(held[1:]))

    def _try_expression(self, node: Any) -> Expr:
        held = self.read(node.children[-1])
        operator = child(node, "try_operator")
        if operator is not None and child(operator, "?") is not None:
            return ("chain", held[1] if held is not None and held[0] == "chain" else held)
        return held

    def _await_expression(self, node: Any) -> Expr:
        return self._awaited(self.read(node.children[-1]))

    def _awaited(self, held: Expr) -> Expr:
        if self._awaits:
            self._awaits[-1] = True
        return ("await", held)

    def _consume_expression(self, node: Any) -> Expr:
        """``copy x``, or ``copy.f()``: a variable of that name in front of its member."""
        value = node.children[-1]
        if not _starts_with_dot(value):
            return self.read(value)
        self._before_dot = text(node.children[0])
        read = self._behind(value, ("name", self._before_dot, (), None))
        self._before_dot = None
        return read

    _unsafe_expression = _consume_expression

    def _as_expression(self, node: Any) -> Expr:
        written = type_ref(type_in(node))
        mode = "?" if "?" in text(child(node, "as_operator")) else ""
        made = self._on_last(node.children[0], lambda held: ("as", self.read(held), written, mode))
        return made

    def _check_expression(self, node: Any) -> Expr:
        return ("typed", (self.read(node.children[0]),), BOOL)

    def _assignment(self, node: Any) -> Expr:
        target, value = node.child_by_field_name("target"), node.child_by_field_name("result")
        operator = text(node.child_by_field_name("operator"))
        held = child(target, "simple_identifier") if target is not None else None
        left = None if held is not None and text(held) == "_" else self._target(target)
        if operator != "=":
            return ("op", operator, left, self.read(value))
        return ("assign", left, self.read(value))

    def _target(self, node: Any) -> Expr:
        inside = named(node) if node is not None else []
        held = self.read(inside[0]) if inside else None
        return held[1] if held is not None and held[0] == "chain" else held

    # -- Closures ----------------------------------------------------------

    def _lambda_literal(self, node: Any) -> Expr:
        captured = self._captured(child(node, "capture_list"))
        head = child(node, "lambda_function_type")
        params = _closure_parameters(head)
        held = self._inside(node)
        self._numbered.append(-1)
        self._awaits.append(head is not None and child(head, "async") is not None)
        self._gives.append(False)
        single = len(held) == 1 and held[0].type not in _NO_VALUE
        body = self.read(held[0]) if single else self.statements(held)
        numbered, waits, gives = self._numbered.pop(), self._awaits.pop(), self._gives.pop()
        if head is None:
            params = [(f"${i}", None) for i in range(numbered + 1)]
        if captured:
            body = ("block", (*captured, ("return", body) if single else body))
            single = False
        ends = None if single else "value" if gives else _ends(held)
        return ("lambda", tuple(params), body, not single, waits, ends, _returned(head))

    def _captured(self, node: Any) -> list[Expr]:
        made: list[Expr] = []
        for item in node.children if node is not None else ():
            value = item.child_by_field_name("value") if item.type == "capture_list_item" else None
            if value is not None:
                name = simple(child(item, "simple_identifier"))
                made.append(("let", ("bind", name), None, self.read(value)))
        return made

    # -- Statements --------------------------------------------------------

    def _statements(self, node: Any) -> Expr:
        return self.statements(named(node))

    def _control_transfer_statement(self, node: Any) -> Expr:
        values = [c for c in named(node) if c.type != "throw_keyword"]
        if node.children[0].type == "throw_keyword":
            return ("exit", self._all(values))
        if (word := node.children[0].type) in ("return", "yield"):
            if values and self._gives and word == "return":
                self._gives[-1] = True
            return ("return", self.read(values[0]) if values else None)
        return None

    def _property_declaration(self, node: Any) -> Expr:
        made: list[Expr] = []
        for pattern, written, value, block in bindings(node):
            if block is not None and value is None:
                made.append(("getter", _bound_name(pattern), written, self.accessors(block)))
                continue
            made.append(("let", self.pattern(pattern), written, self.read(value)))
            if block is not None:
                made.append(self.accessors(block))
        return made[0] if len(made) == 1 else ("seq", tuple(made))

    def accessors(self, block: Any) -> Expr:
        """The bodies of a property's ``get``, ``set``, ``willSet`` and ``didSet``."""
        made: list[Expr] = []
        for part in block.children:
            match part.type:
                case "computed_getter" | "computed_modify":
                    made.append(self.body(part))
                case "computed_setter" | "willset_clause" | "didset_clause":
                    given = "oldValue" if part.type == "didset_clause" else "newValue"
                    own = child(part, "simple_identifier")
                    name = simple(own) if own is not None else given
                    made.append(("setter", name, self.statements(self._inside(part))))
                case "statements":
                    return self.body(part)
        return ("block", tuple(made))

    def _function_declaration(self, node: Any) -> Expr:
        member = self.file.function(node)
        self._gives.append(False)
        around, self._symbol_id = self._symbol_id, member.symbol_id or self._symbol_id
        read = self.function(node)
        self._symbol_id = around
        self._gives.pop()
        return ("localfn", plain(member), read)

    def function(self, node: Any) -> Expr:
        """The names of the parameters in the body, their defaults, and the body."""
        names: list[str] = []
        defaults: list[Expr] = []
        for param, default in parameters_of(node):
            held = [c for c in param.children if c.type == "simple_identifier"]
            names.append(simple(held[-1]) if held else "_")
            defaults.append(self.read(default))
        block = child(node, "function_body")
        body = self.body(block) if block is not None else None
        computed = child(node, "computed_property")
        if computed is not None:
            body = self.accessors(computed)
        return ("func", tuple(names), tuple(defaults), body)

    def _class_declaration(self, node: Any) -> Expr:
        self.file.local_type(node, self)
        return None

    _protocol_declaration = _typealias_declaration = _class_declaration

    def _init_declaration(self, node: Any) -> Expr:
        return self.function(node)

    def _conditions(self, node: Any) -> tuple[tuple[Any, ...], list[Any]]:
        """The conditions of *node*, and what stands behind them."""
        parts: list[list[Any]] = [[]]
        depth = 0
        rest: list[Any] = []
        children = node.children[1:]
        for i, part in enumerate(children):
            if depth == 0 and part.type in ("{", "else", "statements"):
                rest = children[i:]
                break
            depth += {"(": 1, ")": -1}.get(part.type, 0)
            if part.type == "," and depth == 0:
                parts.append([])
            elif part.type not in _COMMENTS:
                parts[-1].append(part)
        return tuple(self._condition(p) for p in parts if p), rest

    def _condition(self, parts: list[Any]) -> Any:
        first = parts[0]
        split = next((i for i, p in enumerate(parts) if p.type == "="), None)
        if first.type not in ("case", "value_binding_pattern"):
            return (None, False, self._all(parts) if len(parts) > 1 else self.read(first))
        value = parts[split + 1] if split is not None and split + 1 < len(parts) else None
        # The names are only bound behind the value.
        read = self.read(value)
        left = parts[:split]
        if first.type == "case":
            return (self._pattern_of(left[1:]), False, read)
        name = next((simple(p) for p in left if p.type == "simple_identifier"), None)
        bound: Any = ("bind", name) if name is not None else ("any",)
        written = written_type(next((p for p in left if p.type == "type_annotation"), None))
        if written is not None:
            bound = ("as", bound, written)
        if split is None and name is not None:
            # ``if let name`` reads the variable it is named for.
            read = ("this",) if name == "self" else ("name", name, (), None)
        return (bound, True, read)

    def _if_statement(self, node: Any) -> Expr:
        conditions, rest = self._conditions(node)
        at = next((i for i, p in enumerate(rest) if p.type == "else"), len(rest))
        then = self._branch(rest[:at])
        otherwise = self._branch(rest[at + 1 :]) if at < len(rest) else None
        return ("if", conditions, then, otherwise)

    def _branch(self, parts: Iterable[Any]) -> Expr:
        for part in parts:
            if part.type == "if_statement":
                return self.read(part)
            if part.type == "statements":
                return self.statements(named(part))
        return ("block", ())

    def _guard_statement(self, node: Any) -> Expr:
        conditions, rest = self._conditions(node)
        return ("guard", conditions, self._branch(rest))

    def _while_statement(self, node: Any) -> Expr:
        conditions, rest = self._conditions(node)
        return ("while", conditions, self._branch(rest))

    def _repeat_while_statement(self, node: Any) -> Expr:
        block, test = child(node, "statements"), node.child_by_field_name("condition")
        body = self.statements(named(block) if block is not None else ())
        return ("seq", (body, self.read(test)))

    def _for_statement(self, node: Any) -> Expr:
        item, over = node.child_by_field_name("item"), node.child_by_field_name("collection")
        written = written_type(child(node, "type_annotation"))
        read = self.read(over)
        pattern = self.pattern(item) if item is not None else ("any",)
        clause = child(node, "where_clause")
        test = self._all(c for c in named(clause) if c.type != "where_keyword") if clause else None
        return ("for", pattern, written, read, test, self._branch(node.children))

    def _do_statement(self, node: Any) -> Expr:
        block = self._branch(node.children)
        caught: list[Any] = []
        for part in node.children:
            if part.type != "catch_block":
                continue
            held = child(part, "pattern")
            pattern = self.pattern(held) if held is not None else ("bind", "error")
            clause = child(part, "where_clause")
            tested = self._all(named(clause)) if clause is not None else None
            caught.append((pattern, tested, self._branch(part.children)))
        return ("try", block, tuple(caught))

    def _switch_statement(self, node: Any) -> Expr:
        subject = self.read(node.child_by_field_name("expr"))
        return ("cases", subject, tuple(self._entry(c) for c in node.children if c.type == "switch_entry"))

    def _entry(self, node: Any) -> Any:
        patterns: list[Any] = []
        tests: list[Any] = []
        for part in named(node):
            if part.type == "switch_pattern":
                patterns.append(self.pattern(child(part, "pattern") or part))
            elif part.type not in ("statements", "where_keyword", "default_keyword", "modifiers"):
                tests.append(part)
        return tuple(patterns), self._all(tests), self._branch(node.children)

    # -- Patterns ----------------------------------------------------------

    def pattern(self, node: Any) -> Any:
        if node.type == "simple_identifier":
            return ("bind", simple(node))
        return self._pattern_of(
            [c for c in node.children if c.type != "case" and c.type not in _COMMENTS]
        )

    def _pattern_of(self, parts: list[Any]) -> Any:
        binds = bool(parts) and parts[0].type == "value_binding_pattern"
        parts = parts[1:] if binds else parts
        if parts and parts[-1].type == "?":
            return ("some", self._pattern_of(parts[:-1]))
        kinds = [p.type for p in parts]
        if not parts or kinds == ["wildcard_pattern"]:
            return ("any",)
        if kinds[0] == "is":
            return ("is", type_ref(next((p for p in parts if p.type in TYPE_NODES), None)))
        if "as" in kinds or "as_operator" in kinds:
            at = kinds.index("as") if "as" in kinds else kinds.index("as_operator")
            return ("as", self._pattern_of(parts[:at]), type_ref(parts[-1]))
        if "." in kinds:
            return self._case_pattern(parts, kinds)
        return self._plain_pattern(parts, kinds)

    def _plain_pattern(self, parts: list[Any], kinds: list[str]) -> Any:
        """A pattern without ``is``, ``as`` or a dot."""
        if kinds[0] == "(":
            held = [self.pattern(p) for p in parts if p.type == "pattern"]
            return held[0] if len(held) == 1 else ("tuple", tuple(held))
        if len(parts) == 1:
            if kinds[0] == "pattern":
                return self.pattern(parts[0])
            if kinds[0] == "simple_identifier":
                return ("bind", simple(parts[0]))
            if kinds[0] in TYPE_NODES:
                return ("is", type_ref(parts[0]))
        named_parts = [p for p in parts if p.type == "simple_identifier"]
        if named_parts and "pattern" in kinds:
            # ``case let some(v)`` as the grammar has it without its dot.
            return self._case_pattern(parts, kinds)
        return ("expr", self._all(parts) if len(parts) > 1 else self.read(parts[0]))

    def _case_pattern(self, parts: list[Any], kinds: list[str]) -> Any:
        """``.name(patterns)``, with the type in front of the dot if one is written."""
        around: TRef = None
        name = ""
        for part in parts:
            if part.type == "(":
                break
            if part.type == "simple_identifier":
                if name:
                    around = ("n", name, (), around)
                name = simple(part)
            elif part.type in TYPE_NODES:
                around = type_ref(part)
        held = tuple(self.pattern(p) for p in parts if p.type == "pattern")
        return ("case", around, name, held if "(" in kinds else None)


#: The method that reads each node met so far.
_READERS: dict[str, Any] = {}


def bindings(node: Any) -> list[tuple[Any, TRef, Any, Any]]:
    """Each ``name: T = value { ... }`` of a property declaration, as nodes but the type."""
    made: list[list[Any]] = []
    behind = False
    for part in node.children:
        if part.type == "pattern" and not behind:
            made.append([part, None, None, None])
        elif not made:
            continue
        elif part.type == "=":
            behind = True
        elif part.type == ",":
            behind = False
        elif part.type == "type_annotation":
            made[-1][1] = written_type(part)
        elif part.type in ("computed_property", "willset_didset_block"):
            made[-1][3] = part
        elif behind and part.is_named and part.type not in _COMMENTS:
            made[-1][2], behind = part, False
    return [(p, t, v, b) for p, t, v, b in made]


def _bound_name(pattern: Any) -> str:
    return simple(child(pattern, "simple_identifier"))


def parameters_of(node: Any) -> list[tuple[Any, Any]]:
    """The parameters of a function and the default behind each, or None."""
    made: list[tuple[Any, Any]] = []
    behind = False
    for part in node.children:
        if part.type == ")":
            break
        if part.type == "parameter":
            made.append((part, None))
            behind = False
        elif part.type == "=":
            behind = True
        elif behind and part.is_named and part.type not in _COMMENTS and made:
            made[-1] = (made[-1][0], part)
            behind = False
    return made


def _bound(first: Any, right: Expr, behind: Any, looser: Mapping[str, str]) -> Expr:
    """``a == b && c`` as ``(a == b) && c``: the grammar gives an operator all of a *right*,
    the node *behind*, whose own operator is one of the *looser*. *first* is the operator's
    form and what stands in front of it."""
    if behind is not None and behind.type in looser.values():
        inside, after = right, []
        while inside is not None and inside[0] == "compare" and inside[3] in looser:
            after.append(inside)
            inside = inside[1]
        made: Expr = (*first[:2], inside, *first[2:])
        for held in reversed(after):
            made = ("compare", made, *held[2:])
        return made
    return (*first[:2], right, *first[2:])


def _closure_parameters(head: Any) -> list[tuple[str, TRef]]:
    around = child(head, "lambda_function_type_parameters") if head is not None else None
    params: list[tuple[str, TRef]] = []
    for part in around.children if around is not None else ():
        if part.type == "lambda_parameter":
            names = [c for c in part.children if c.type == "simple_identifier"]
            name = simple(names[-1]) if names else "_"
            params.append(("self" if name == SWIFT_SELF else name, type_ref(type_in(part))))
    return params


def _returned(head: Any) -> TRef:
    """The ``-> T`` in the head of a closure."""
    behind = False
    for part in head.children if head is not None else ():
        behind = behind or part.type == "->"
        if behind and part.type in TYPE_NODES:
            return type_ref(part)
    return None


def _ends(statements: list[Any]) -> str | None:
    """How a closure of several statements ends that gives no value: maybe never."""
    last = statements[-1] if statements else None
    if last is not None and last.type == "control_transfer_statement":
        return "never" if last.children[0].type == "throw_keyword" else None
    return None


def _starts_with_dot(node: Any) -> bool:
    while node.type in _LINKS:
        node = node.children[0]
    return bool(node.type == "prefix_expression" and node.children[0].type == ".")


def _first_name(node: Any) -> str:
    while node.children and node.type != "simple_identifier":
        inside = named(node)
        if not inside:
            return ""
        node = inside[0]
    return text(node)


def _asks_type(suffix: _Suffix) -> bool:
    label = child(suffix.args[0], "value_argument_label") if suffix.args else None
    return label is not None and text(label) == "of"


def _is_listed_alone(suffix: Any) -> bool:
    """Whether *suffix* is ``(a, b)`` and nothing behind it."""
    listed = child(suffix, "value_arguments")
    return len(suffix.children) == 1 and listed is not None and listed.children[0].type == "("


def _is_operator(node: Any) -> bool:
    kind = node.type
    if kind == "prefix_expression":
        return bool(node.children[0].type != ".")
    if kind in _NO_OPERATOR or kind == "tuple_expression":
        return False
    return kind in _WAITING or kind == "ternary_expression" or _last_field(node) is not None


def _last_field(node: Any) -> Any:
    return node.child_by_field_name("rhs") or node.child_by_field_name("if_nil")


def _last_operand(node: Any) -> Any:
    if node.type == "ternary_expression":
        return named(node)[2]
    return _last_field(node) or node.children[-1]


def _written_receiver(node: Any) -> tuple[str | None, CallReceiver | None]:
    """What a call is written on: a path of names, or the name of the call before it."""
    if node is None:
        return None, None
    kind = node.type
    while (kind == "postfix_expression" or kind in _WAITING) and (inside := named(node)):
        node = inside[0 if kind == "postfix_expression" else -1]
        kind = node.type
    if kind in _STRINGS:
        return STRING_LITERAL_RECEIVER, None
    if kind == "call_expression":
        listed = child(child(node, "call_suffix"), "value_arguments")
        if listed is not None and listed.children[0].type == "[":
            return None, None
        callee = node.children[0]
        at = _selected_name(callee) if callee.type == "navigation_expression" else callee
        if at is not None and at.type == "simple_identifier":
            return None, CallReceiver(simple(at), None, None)
        return None, None
    if kind in ("simple_identifier", "self_expression", "super_expression", "navigation_expression"):
        path = "".join(text(node).split()).replace("!", "").replace("?.", ".")
        return (path if "(" not in path and "[" not in path else None), None
    return None, None
