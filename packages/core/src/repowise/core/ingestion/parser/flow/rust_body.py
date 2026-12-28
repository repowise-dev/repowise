"""Rust bodies as expression forms of :mod:`...type_engine.facts`.

One method per grammar node that carries a value or binds a name; any other node is read
for what is inside it. The forms Rust has of its own (a *path* as in
:mod:`.rust_syntax`, a *site* None where nothing is called or handed over)::

    ("name", name, targs, site)            ("path", path, site)
    ("member", expr, name, targs, site)    ("call", callee, exprs)
    ("struct", path, ((field, expr), ...), rest)
    ("closure", ((pattern, TRef), ...), TRef, body)
    ("try", expr)      ("await", expr)     ("async", block)
    ("item", expr, index, is a range)      ("range", from, to, inclusive)
    ("operator", op, left, right)          ("unary", op, expr)
    ("block", statements, value, scope)    *scope* names the items the block declares
    ("let", pattern, TRef, value, else)    ("test", pattern, expr)      ("all", tests)
    ("if", test, then, else)               ("match", expr, ((pattern, guard, value), ...))
    ("while", test, body)                  ("for", pattern, expr, body) ("loop", body)
    ("return", expr)   ("break", expr)     ("macro", path, site, exprs)

A pattern::

    ("bind", name, pattern or None)        ("or", patterns)
    ("slice", patterns)                    a part of it may be ("rest", name): ``name @ ..``
    ("row", path or None, patterns, rest)  a tuple, or a tuple struct; *rest*: where ``..``
                                           stands, None without one
    ("fields", path, ((field, pattern), ...))                   None binds nothing
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from tree_sitter import Parser

from ...type_engine.facts import Expr, TRef
from ...type_engine.limits import MAX_NESTING
from ..grammars import _get_language
from .chains import ChainReader
from .rust_syntax import SKIPPED, SyntaxReader, named

Pattern = tuple[Any, ...] | None

_LITERALS: dict[str, TRef] = {
    "string_literal": ("n", "str", (), None),
    "raw_string_literal": ("n", "str", (), None),
    "char_literal": ("n", "char", (), None),
    "boolean_literal": ("n", "bool", (), None),
}
_NUMBERS = ("usize", "isize", "u8", "u16", "u32", "u64", "u128", "i8", "i16", "i32", "i64", "i128")
#: Reads as nothing: no name, no call and no value anybody uses.
_NOTHING: tuple[Expr, ...] = (None, ("seq", ()))
ITEMS = frozenset(
    {
        "associated_type",
        "const_item",
        "enum_item",
        "extern_crate_declaration",
        "foreign_mod_item",
        "function_item",
        "function_signature_item",
        "impl_item",
        "macro_definition",
        "mod_item",
        "static_item",
        "struct_item",
        "trait_item",
        "type_item",
        "union_item",
        "use_declaration",
    }
)
#: Tokens a call written out in a macro's arguments is made of.
_CHAIN = frozenset(
    {"identifier", "self", "super", "crate", ".", "::", "?", "token_tree", "integer_literal"}
)
#: Macros whose value is made of what they are given.
_KEEPS_VALUE = frozenset({"vec", "dbg"})
#: Macros that are given functions by name: ``routes![list, users::show]``.
_HANDED_FUNCTIONS = frozenset({"routes"})


def _previous_statement(statement: Any) -> Any:
    previous = statement.prev_named_sibling
    while previous is not None and previous.type in {"line_comment", "block_comment"}:
        previous = previous.prev_named_sibling
    return previous


class BodyReader(ChainReader, SyntaxReader):
    """Reads the expressions of one member. *declare* takes the block nodes that hold
    items and gives the name of their scope, which is open while the block is read."""

    CALL = "call_expression"
    LINKS = frozenset(
        {
            *("call_expression", "generic_function", "field_expression", "index_expression"),
            *("try_expression", "await_expression"),
        }
    )

    def __init__(self, source: bytes, declare: Callable[[BodyReader, list[Any]], Any]) -> None:
        super().__init__(source)
        self.sites: list[tuple[int, int]] = []
        self._declare = declare
        self._depth = 0

    def _site(self, name: Any) -> int:
        self.sites.append((name.start_byte + self.base, self.line(name)))
        return len(self.sites) - 1

    def read(self, node: Any) -> Expr:
        if node is None or self._depth >= MAX_NESTING:
            return None
        self._depth += 1
        try:
            return self._form(node)
        finally:
            self._depth -= 1

    def _form(self, node: Any) -> Expr:
        kind = node.type
        reader: Callable[[Any], Expr] | None = getattr(self, f"_{kind}", None)
        if reader is not None:
            return reader(node)
        if kind in _LITERALS:
            return ("lit", _LITERALS[kind])
        return ("seq", tuple(e for e in map(self.read, named(node)) if e not in _NOTHING))

    def _all(self, nodes: list[Any]) -> tuple[Expr, ...]:
        return tuple(map(self.read, nodes))

    # -- Names -------------------------------------------------------------

    def _identifier(self, node: Any) -> Expr:
        return ("name", self.text(node), (), None)

    _self = _identifier

    def _scoped_identifier(self, node: Any) -> Expr:
        return ("path", self.path(node), None)

    def _handed(self, node: Any) -> Expr:
        """A value given away, which may be a function."""
        if node.type == "identifier":
            return ("name", self.text(node), (), self._site(node))
        if node.type == "scoped_identifier":
            return ("path", self.path(node), self._site(node.child_by_field_name("name")))
        if node.type == "generic_function":
            return self._callee(node)
        return self.read(node)

    def _field_expression(
        self, node: Any, targs: tuple[TRef, ...] = (), called: bool = False
    ) -> Expr:
        name = node.child_by_field_name("field")
        value = self.read(node.child_by_field_name("value"))
        return ("member", value, self.text(name), targs, self._site(name) if called else None)

    def _generic_function(self, node: Any) -> Expr:
        return self._callee(node, called=False)

    # -- Calls -------------------------------------------------------------

    def _callee(self, node: Any, called: bool = True) -> Expr:
        targs: tuple[TRef, ...] = ()
        if node.type == "generic_function":
            targs = self.arguments(node.child_by_field_name("type_arguments"))
            node = node.child_by_field_name("function")
        if node.type == "field_expression":
            return self._field_expression(node, targs, called)
        if node.type == "identifier":
            return ("name", self.text(node), targs, self._site(node) if called else None)
        if node.type == "scoped_identifier":
            path = self.path(node)
            if targs and path:
                path = (*path[:-1], (path[-1][0], targs))
            name = node.child_by_field_name("name")
            return ("path", path, self._site(name) if called else None)
        return self.read(node)

    def _local_path(self, call: Any, function: Any) -> Any:
        """Follow `let f = Type::method; f(x);` across adjacent statements only."""
        statement = call.parent
        if function.type != "identifier" or statement.type != "expression_statement":
            return None
        binding = _previous_statement(statement)
        if binding is None or binding.type != "let_declaration":
            return None
        pattern = binding.child_by_field_name("pattern")
        if pattern is None or self.text(pattern) != self.text(function):
            return None
        return self._bound_path(binding)

    def _bound_path(self, binding: Any) -> Any:
        value = binding.child_by_field_name("value")
        if value is None or value.type != "scoped_identifier":
            return None
        return self.path(value)

    def _call_expression(self, node: Any) -> Expr:
        return self.chained(node)

    def one_call(self, node: Any) -> Expr:
        function = node.child_by_field_name("function")
        path = self._local_path(node, function)
        callee = ("path", path, self._site(function)) if path else self._callee(function)
        inside = named(node.child_by_field_name("arguments"))
        given = tuple(map(self._handed, inside))
        if given and callee is not None and callee[0] == "path":
            given = (self._referred(inside[0], given[0]), *given[1:])
        return ("call", callee, given)

    def _struct_expression(self, node: Any) -> Expr:
        fields: list[tuple[str, Expr]] = []
        rest: Expr = None
        for child in named(node.child_by_field_name("body")):
            if child.type == "field_initializer":
                name = self.text(child.child_by_field_name("field"))
                fields.append((name, self._handed(child.child_by_field_name("value"))))
            elif child.type == "shorthand_field_initializer":
                name = self.text(named(child)[-1])
                fields.append((name, ("name", name, (), None)))
            elif child.type == "base_field_initializer":
                rest = self.read(next(iter(named(child)), None))
        return ("struct", self.path(node.child_by_field_name("name")), tuple(fields), rest)

    def _closure_expression(self, node: Any) -> Expr:
        params: list[tuple[Pattern, TRef]] = []
        for child in named(node.child_by_field_name("parameters")):
            written = None
            if child.type == "parameter":
                written = self.type(child.child_by_field_name("type"))
                child = child.child_by_field_name("pattern")
            params.append((self.pattern(child), written))
        returned = self.type(node.child_by_field_name("return_type"))
        body = self.read(node.child_by_field_name("body"))
        if any(c.type == "async" for c in node.children):
            body = ("async", body)
        return ("closure", tuple(params), returned, body)

    # -- Values ------------------------------------------------------------

    def _integer_literal(self, node: Any) -> Expr:
        written = self.text(node)
        kind = next((n for n in _NUMBERS if written.endswith(n)), None)
        return ("lit", ("n", kind, (), None)) if kind is not None else ("number",)

    def _float_literal(self, _node: Any) -> Expr:
        return ("number",)

    def _unit_expression(self, _node: Any) -> Expr:
        return ("tuple", (), ())

    def _parenthesized_expression(self, node: Any) -> Expr:
        inside = named(node)
        return self._referred(inside[0], self.read(inside[0])) if inside else None

    def _referred(self, node: Any, read: Expr) -> Expr:
        """What was *read* of *node*, marked where that is ``&value``. Only a receiver, the
        first argument of a path and a ``let`` ask for it."""
        if node is None or node.type != "reference_expression" or read is None:
            return read
        mutable = any(c.type == "mutable_specifier" for c in node.children)
        return ("unary", "&mut" if mutable else "&", read)

    def _reference_expression(self, node: Any) -> Expr:
        return self._handed(node.child_by_field_name("value"))

    def _unary_expression(self, node: Any) -> Expr:
        return ("unary", node.children[0].type, self.read(named(node)[-1]))

    def _try_expression(self, node: Any) -> Expr:
        return ("try", self.read(named(node)[0]))

    def _await_expression(self, node: Any) -> Expr:
        return ("await", self.read(named(node)[0]))

    def _index_expression(self, node: Any) -> Expr:
        value, index = named(node)[:2]
        return ("item", self.read(value), self.read(index), index.type == "range_expression")

    def _range_expression(self, node: Any) -> Expr:
        inside = [c for c in node.children if c.type not in SKIPPED]
        ends = [None if c.type in ("..", "..=") else self.read(c) for c in inside]
        starts = inside[0].type not in ("..", "..=")
        stops = inside[-1].type not in ("..", "..=")
        inclusive = any(c.type == "..=" for c in inside)
        return ("range", ends[0] if starts else None, ends[-1] if stops else None, inclusive)

    def _binary_expression(self, node: Any) -> Expr:
        field = node.child_by_field_name
        return (
            "operator",
            self.text(field("operator")),
            self.read(field("left")),
            self.read(field("right")),
        )

    def _assignment_expression(self, node: Any) -> Expr:
        field = node.child_by_field_name
        return ("assign", self.read(field("left")), self.read(field("right")))

    def _compound_assignment_expr(self, node: Any) -> Expr:
        field = node.child_by_field_name
        inside = (self.read(field("left")), self.read(field("right")))
        return ("block", (("seq", inside),), None, None)

    def _tuple_expression(self, node: Any) -> Expr:
        read = tuple(map(self._handed, named(node)))
        return ("tuple", read, (None,) * len(read))

    def _array_expression(self, node: Any) -> Expr:
        length = node.child_by_field_name("length")
        return ("array", None, tuple(map(self._handed, [c for c in named(node) if c != length])))

    def _type_cast_expression(self, node: Any) -> Expr:
        field = node.child_by_field_name
        return ("cast", self.type(field("type")), self.read(field("value")))

    # -- Blocks and statements ---------------------------------------------

    def _block(self, node: Any) -> Expr:
        inside = named(node)
        items = [c for c in inside if c.type in ITEMS]
        if items:
            with self._declare(self, items) as scope:
                return self._statements(inside, scope)
        return self._statements(inside, None)

    def _statements(self, inside: list[Any], scope: str | None) -> Expr:
        statements: list[Expr] = []
        value: Expr = None
        for at, child in enumerate(inside):
            if child.type in ITEMS or child.type == "empty_statement":
                value = None
                continue
            ended = False
            if child.type == "expression_statement":
                ended = child.children[-1].type == ";"
                child = next(iter(named(child)), None)
            read = self.read(child)
            if (
                at == len(inside) - 1
                and not ended
                and (child is None or child.type != "let_declaration")
            ):
                value = read if read is not None else ("seq", ())
            elif read not in _NOTHING:
                statements.append(read)
        return ("block", tuple(statements), value, scope)

    def _inner_block(self, node: Any) -> Expr:
        return self.read(next((c for c in node.children if c.type == "block"), None))

    _unsafe_block = _const_block = _inner_block

    def _async_block(self, node: Any) -> Expr:
        return ("async", self._inner_block(node))

    def _expression_statement(self, node: Any) -> Expr:
        return self.read(next(iter(named(node)), None))

    def _let_declaration(self, node: Any) -> Expr:
        field = node.child_by_field_name
        # The names are bound after the value and the ``else`` are read.
        value = self._referred(field("value"), self.read(field("value")))
        other = self.read(field("alternative"))
        return ("let", self.pattern(field("pattern")), self.type(field("type")), value, other)

    def _let_condition(self, node: Any) -> Expr:
        field = node.child_by_field_name
        value = self.read(field("value"))
        return ("test", self.pattern(field("pattern")), value)

    def _let_chain(self, node: Any) -> Expr:
        return ("all", self._all(named(node)))

    def _if_expression(self, node: Any) -> Expr:
        field = node.child_by_field_name
        other = field("alternative")
        last = named(other)[-1] if other is not None else None
        return (
            "if",
            self.read(field("condition")),
            self.read(field("consequence")),
            self.read(last),
        )

    def _match_expression(self, node: Any) -> Expr:
        field = node.child_by_field_name
        value = self.read(field("value"))
        return ("match", value, self._arms(field("body")))

    def _arms(self, node: Any) -> tuple[Any, ...]:
        arms = []
        for arm in node.named_children:
            if arm.type != "match_arm":
                continue
            held = arm.child_by_field_name("pattern")
            pattern = self.pattern(next(iter(named(held)), None))
            guard = self.read(held.child_by_field_name("condition"))
            arms.append((pattern, guard, self.read(arm.child_by_field_name("value"))))
        return tuple(arms)

    def _while_expression(self, node: Any) -> Expr:
        field = node.child_by_field_name
        return ("while", self.read(field("condition")), self.read(field("body")))

    def _for_expression(self, node: Any) -> Expr:
        field = node.child_by_field_name
        over = self.read(field("value"))
        return ("for", self.pattern(field("pattern")), over, self.read(field("body")))

    def _loop_expression(self, node: Any) -> Expr:
        return ("loop", self.read(node.child_by_field_name("body")))

    def _return_expression(self, node: Any) -> Expr:
        return ("return", self.read(next(iter(named(node)), None)))

    def _break_expression(self, node: Any) -> Expr:
        return ("break", self.read(next(iter(named(node)), None)))

    def _continue_expression(self, _node: Any) -> Expr:
        return ("break", None)

    # -- Patterns ----------------------------------------------------------

    def pattern(self, node: Any) -> Pattern:
        """What *node* binds, None for nothing."""
        if node is None:
            return None
        match node.type:
            case "identifier" | "shorthand_field_identifier" | "self":
                return ("bind", self.text(node), None)
            case "mut_pattern" | "ref_pattern" | "reference_pattern" | "match_pattern":
                inside = [c for c in named(node) if c.type != "mutable_specifier"]
                return self.pattern(inside[-1]) if inside else None
            case "captured_pattern":
                inside = named(node)
                if inside[-1].type == "remaining_field_pattern":
                    return ("rest", self.text(inside[0]))
                return ("bind", self.text(inside[0]), self.pattern(inside[-1]))
            case "or_pattern":
                return ("or", tuple(map(self.pattern, named(node))))
            case "slice_pattern":
                return ("slice", tuple(map(self.pattern, _places(node))))
            case "tuple_pattern":
                return self._row(None, _places(node))
            case "tuple_struct_pattern":
                written = node.child_by_field_name("type")
                return self._row(self.path(written), [c for c in _places(node) if c != written])
            case "struct_pattern":
                return self._field_patterns(node)
        return None

    def _row(self, path: Any, nodes: list[Any]) -> Pattern:
        rest = next((i for i, c in enumerate(nodes) if c.type == "remaining_field_pattern"), None)
        return ("row", path, tuple(map(self.pattern, nodes)), rest)

    def _field_patterns(self, node: Any) -> Pattern:
        held = []
        for child in named(node):
            if child.type == "field_pattern":
                name = self.text(child.child_by_field_name("name"))
                inner = child.child_by_field_name("pattern")
                held.append((name, self.pattern(inner) if inner else ("bind", name, None)))
        return ("fields", self.path(node.child_by_field_name("type")), tuple(held))

    # -- Macros ------------------------------------------------------------

    def called_macro(self, node: Any) -> tuple[Any, ...]:
        """The macro *node* calls, its arguments left out."""
        written = node.child_by_field_name("macro")
        name = (
            written.child_by_field_name("name") if written.type == "scoped_identifier" else written
        )
        return ("macro", self.path(written), self._site(name), ())

    def _macro_invocation(self, node: Any) -> Expr:
        _, path, site, _ = read = self.called_macro(node)
        tree = next((c for c in node.children if c.type == "token_tree"), None)
        if tree is None:
            return read
        called = path[-1][0]
        if called == "matches":
            return ("macro", path, site, self._matches(tree))
        if called in _HANDED_FUNCTIONS:
            return ("macro", path, site, self._macro_arguments(tree, True, self._handed))
        return ("macro", path, site, self._macro_arguments(tree, called in _KEEPS_VALUE))

    def _macro_arguments(
        self, tree: Any, keep: bool, read_one: Callable[[Any], Expr] | None = None
    ) -> tuple[Expr, ...]:
        """The arguments of a macro that parse as expressions, in order, each read by
        *read_one* (:meth:`read` unless given)."""
        read_one = read_one or self.read
        read: list[Expr] = []
        for part in _separated(tree.children[1:-1]):
            if len(part) == 1 and part[0].type != "token_tree":
                if part[0].type != "string_literal":
                    read.append(read_one(part[0]))
            elif keep or any(c.type == "token_tree" for c in part):
                read += self._argument(part, read_one)
        return tuple(e for e in read if e not in _NOTHING)

    def _argument(self, tokens: list[Any], read_one: Callable[[Any], Expr]) -> list[Expr]:
        if is_labelled(tokens) or is_labelled(tokens[0].children[1:3]):
            return self._loose(tokens)
        found: list[Expr] = []
        start, end = tokens[0].start_byte, tokens[-1].end_byte
        with self.parsed(b"", start, end, b";", tokens[0].start_point[0]) as root:
            if root is not None:
                for child in named(root):
                    if child.type == "expression_statement":
                        child = next(iter(named(child)), None)
                    if child is not None and child.type == "assignment_expression":
                        # ``name = value`` names a hole of the format string.
                        child = child.child_by_field_name("right")
                    if child is not None and child.type == "static_item":
                        # ``thread_local!(static NAME: Type = value)``
                        child = child.child_by_field_name("value")
                    if child is not None and child.type not in ITEMS:
                        found.append(read_one(child))
                return found
        return self._loose(tokens)

    def _loose(self, tokens: list[Any]) -> list[Expr]:
        """The calls among *tokens* that are no expression as a whole."""
        found: list[Expr] = []
        at = 0
        while at < len(tokens):
            stop = at
            while stop < len(tokens) and tokens[stop].type in _CHAIN:
                stop += 1
            chain = tokens[at:stop]
            if len(chain) > 1 and chain[-1].type == "token_tree" and self._is_call(chain):
                row = chain[0].start_point[0]
                with self.parsed(b"", chain[0].start_byte, chain[-1].end_byte, b";", row) as root:
                    if root is not None:
                        found += [self.read(child) for child in named(root)]
                        at = stop
                        continue
            for token in chain or tokens[at : at + 1]:
                if token.type == "token_tree":
                    found += self._macro_arguments(token, keep=False)
            at = max(stop, at + 1)
        return found

    def _is_call(self, chain: list[Any]) -> bool:
        return self.text(chain[-1]).startswith("(")

    def _matches(self, tree: Any) -> tuple[Expr, ...]:
        """``matches!(value, pattern if guard)`` as the ``match`` it stands for."""
        inside = tree.children[1:-1]
        comma = next((i for i, c in enumerate(inside) if c.type == ","), None)
        if comma is None or comma == len(inside) - 1:
            return ()
        if inside[-1].type == ",":
            inside = inside[:-1]
        start, end = inside[0].start_byte, inside[-1].end_byte
        row = inside[0].start_point[0]
        with self.parsed(b"match ", start, end, b"=>()}", row, inside[comma].start_byte) as root:
            if root is not None:
                return (self.read(named(root)[0]),)
        return tuple(self._loose(inside))

    @contextmanager
    def parsed(
        self,
        before: bytes,
        start: int,
        end: int,
        after: bytes,
        row: int,
        brace: int | None = None,
    ) -> Iterator[Any]:
        """The tree of a part of the source, which starts on *row*, with *before* and
        *after* around it, None where it has an error. While it lasts, nodes of that tree
        are read. *brace* is the byte to read as ``{``."""
        part = self.source[start:end]
        if brace is not None:
            part = part[: brace - start] + b"{" + part[brace - start + 1 :]
        written = before + part + after
        root = _parser().parse(written).root_node
        if root.has_error or not root.named_child_count:
            yield None
            return
        outer = self.source, self.base, self.row
        self.row += row
        self.base += start - len(before)
        self.source = written
        try:
            yield root
        finally:
            self.source, self.base, self.row = outer


_PARSERS: list[Parser] = []


def _parser() -> Parser:
    if not _PARSERS:
        language = _get_language("rust")
        assert language is not None  # the tree being lowered came from it
        _PARSERS.append(Parser(language))
    return _PARSERS[0]


def is_labelled(tokens: list[Any]) -> bool:
    """Whether *tokens* start with ``name:`` or ``"name":``. No item and no expression
    does, so there is no need to parse them to find that out."""
    return (
        len(tokens) > 1
        and tokens[1].type == ":"
        and tokens[0].type in ("identifier", "string_literal")
    )


def _separated(tokens: list[Any]) -> Iterator[list[Any]]:
    """*tokens* split at commas and semicolons, those between closure bars left alone."""
    part: list[Any] = []
    in_bars = False
    before = None
    for token in tokens:
        kind = token.type
        if kind == "|" and (in_bars or before in (None, "=", "=>", "move", "{", "(")):
            in_bars = not in_bars
        if kind in (",", ";") and not in_bars:
            if part:
                yield part
            part, before = [], None
            continue
        if kind not in SKIPPED:
            part.append(token)
            before = kind
    if part:
        yield part


def _places(pattern: Any) -> list[Any]:
    """The parts of a *pattern* in order, ``_`` among them, which the grammar gives no name."""
    parts = [c for c in pattern.children if c.is_named or c.type == "_"]
    return [c for c in parts if c.type not in SKIPPED]
