"""Java types and bodies as the forms of :mod:`...type_engine.facts`.

Forms that only Java has::

    ("ops", first, ((op, expr), ...))         operators of one chain, left to right
    ("unary", op, expr)                       ("update", expr): ``i++``
    ("this", TRef or None)                    ("base", TRef or None): ``A.this``, ``A.super``
    ("new", TRef, args, local, site)          *local*: the class body written behind it
    ("inner", outer, name, targs, args, local, site)     ``outer.new Name(..)``
    ("ref", target, name, targs, site)        ``target::name``, a constructor as ``new``
    ("if", ((test, then), ...), other, after)     a ladder of ``else if``. *after*: how the
                                              first test went where the code goes on behind
    ("loop", first, test, body, tests last, ends)    *ends*: only by its test
    ("constant", name, TRef, value)           a ``final`` variable, as ``bind``
    ("local", type name, given, ((member, nth, body), ...))

A TRef ``("infer",)`` is the ``<>`` of a diamond. A class inside a body is a type of the
header too, under a name no other one has: the types written for it here use that name.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from ...models import CallSite
from ...type_engine.facts import REST, Bound, Expr, Param, TRef
from ...type_engine.limits import MAX_NESTING
from .symbols import SymbolIds

OBJECT: TRef = ("n", "java.lang.Object", (), None)
INFER: TRef = ("infer",)
#: The names that no declaration can have: a value of them has the type written for it.
_INFERRED = frozenset({"var", "val"})

_SKIPPED = frozenset(
    {
        *("line_comment", "block_comment", "modifiers", "marker_annotation", "annotation"),
        *("break_statement", "continue_statement", "string_fragment", "identifier_label"),
    }
)
_LITERALS = {
    "string_literal": "java.lang.String",
    "true": "boolean",
    "false": "boolean",
}
_INTEGERS = frozenset(f"{base}_integer_literal" for base in ("decimal", "hex", "octal", "binary"))
_FLOATS = frozenset({"decimal_floating_point_literal", "hex_floating_point_literal"})
_TYPE_NODES = frozenset(
    {
        *("type_identifier", "scoped_type_identifier", "generic_type", "array_type"),
        *("integral_type", "floating_point_type", "boolean_type", "void_type", "annotated_type"),
    }
)
_LOCAL_TYPES = frozenset(
    {"class_declaration", "interface_declaration", "enum_declaration", "record_declaration"}
)
#: The nodes of a constant expression, with the types that a cast writes.
_CONSTANT = frozenset(
    {
        *_INTEGERS,
        *_FLOATS,
        *("character_literal", "string_literal", "string_fragment", "escape_sequence"),
        *("true", "false", "identifier", "field_access", "parenthesized_expression"),
        *("unary_expression", "binary_expression", "ternary_expression", "cast_expression"),
    }
)
_ESCAPES = {"b": 8, "t": 9, "n": 10, "f": 12, "r": 13, "s": 32, '"': 34, "'": 39, "\\": 92}
_LOOPS = frozenset({"while_statement", "do_statement", "for_statement"})
#: What a ``return`` or a ``throw`` in it does not leave the code around.
_OWN_ENDS = frozenset({"lambda_expression", "class_body", *_LOCAL_TYPES})


def named(name: str, *args: TRef) -> TRef:
    return ("n", name, args, None)


def _is_empty(node: Any) -> bool:
    return node is None or node.type in ("line_comment", "block_comment")


class SyntaxReader:
    """Types and parameters as written."""

    def __init__(self, source: bytes) -> None:
        self._source = source
        #: What a simple type name stands for in the code being read, innermost last: a
        #: class of a body, or a type parameter that the header of one cannot name.
        self.renamed: list[dict[str, TRef]] = []

    def text(self, node: Any) -> str:
        if node is None:
            return ""
        return self._source[node.start_byte : node.end_byte].decode("utf-8", "replace")

    # -- Types ---------------------------------------------------------------

    def type(self, node: Any) -> TRef:
        if node is None:
            return None
        kind = node.type
        if kind == "type_identifier":
            return self._simple(self.text(node), ())
        if kind in ("integral_type", "floating_point_type", "boolean_type", "void_type"):
            return named(self.text(node))
        if kind == "generic_type":
            base = self.type(_first_type(node))
            args = next((c for c in node.children if c.type == "type_arguments"), None)
            if base is None or base[0] != "n":
                return base
            return ("n", base[1], self.type_arguments(args), base[3])
        if kind == "scoped_type_identifier":
            parts = [c for c in node.named_children if c.type in _TYPE_NODES]
            before, last = self.type(parts[0]) if len(parts) > 1 else None, self.text(parts[-1])
            return ("n", last, (), before)
        if kind == "array_type":
            return self.arrays(
                self.type(node.child_by_field_name("element")),
                node.child_by_field_name("dimensions"),
            )
        if kind == "annotated_type":
            return self.type(_first_type(node))
        if kind == "wildcard":
            how = "super" if any(c.type == "super" for c in node.children) else "extends"
            return ("wild", self.type(_first_type(node)) or OBJECT, how)
        return None

    def _simple(self, name: str, args: tuple[TRef, ...]) -> TRef:
        for held in reversed(self.renamed):
            if name in held:
                known = held[name]
                return known if known is not None else ("n", name, args, None)
        return None if name in _INFERRED else ("n", name, args, None)

    def type_arguments(self, node: Any) -> tuple[TRef, ...]:
        if node is None:
            return ()
        written = [c for c in node.named_children if c.type in _TYPE_NODES or c.type == "wildcard"]
        return tuple(map(self.type, written)) if written else (INFER,)

    def arrays(self, t: TRef, dimensions: Any) -> TRef:
        """*t* with an array around it for each ``[]`` of *dimensions*."""
        for _ in range(self.text(dimensions).count("[")):
            t = ("arr", t)
        return t

    def type_parameters(self, node: Any) -> tuple[tuple[str, ...], tuple[Bound, ...]]:
        """The names and the bounds that the declaration *node* writes for its own."""
        held = next((c for c in node.children if c.type == "type_parameters"), None)
        names: list[str] = []
        bounds: list[Bound] = []
        for one in held.named_children if held is not None else ():
            if one.type != "type_parameter":
                continue
            name = next(self.text(c) for c in one.children if c.type == "type_identifier")
            names.append(name)
            for bound in (c for c in one.children if c.type == "type_bound"):
                written = (c for c in bound.named_children if c.type in _TYPE_NODES)
                bounds += [Bound(name, self.type(c)) for c in written]
        return tuple(names), tuple(bounds)

    def modifiers(self, node: Any) -> tuple[str, ...]:
        held = next((c for c in node.children if c.type == "modifiers"), None)
        return tuple(c.type for c in held.children if not c.is_named) if held is not None else ()

    def parameters(self, node: Any) -> tuple[Param, ...]:
        read: list[Param] = []
        for one in node.named_children if node is not None else ():
            if one.type == "formal_parameter":
                name = one.child_by_field_name("name")
                t = self.arrays(
                    self.type(one.child_by_field_name("type")),
                    one.child_by_field_name("dimensions"),
                )
                read.append(Param(self.text(name), t))
            elif one.type == "spread_parameter":
                inside = next((c for c in one.children if c.type == "variable_declarator"), None)
                name = inside.child_by_field_name("name") if inside is not None else None
                read.append(Param(self.text(name), ("arr", self.type(_first_type(one))), REST))
        return tuple(read)


def _first_type(node: Any) -> Any:
    return next((c for c in node.named_children if c.type in _TYPE_NODES), None)


class BodyReader(SyntaxReader):
    """Expressions and statements. One method per kind of node that carries a value or
    binds a name; any other node is read for what is inside it."""

    def __init__(self, source: bytes, ids: SymbolIds) -> None:
        super().__init__(source)
        self.ids = ids
        #: The called names of the body being read: where each starts, and its line.
        self.sites: list[tuple[Any, int]] = []
        self._depth = 0

    def local_type(self, node: Any, base: TRef = None) -> Expr:
        """The class *node* that stands in a body, its members read here. *base*: what a
        class without a name derives from."""
        raise NotImplementedError

    def site(self, node: Any, name: str, args: int | None, how: str = "call") -> int:
        """The number of the site at *node*, which calls *name*, and its call where no
        query found it."""
        start, line = node.start_byte, int(node.start_point[0]) + 1
        if start not in self.ids.called:
            made = CallSite(
                target_name=name,
                receiver_name=None,
                caller_symbol_id=self.ids.around(node),
                line=line,
                argument_count=args,
                start_byte=start,
                is_construction=how == "make",
            )
            self.ids.called[start] = made
            self.ids.calls.append(made)
        self.sites.append((start, line))
        return len(self.sites) - 1

    # -- Reading ---------------------------------------------------------------

    def read(self, node: Any) -> Expr:
        if node is None or node.type in _SKIPPED:
            return None
        if self._depth >= MAX_NESTING:
            return None
        self._depth += 1
        try:
            reader = _READERS.get(node.type)
            if reader is not None:
                return reader(self, node)
            if node.type in _LITERALS:
                t = named(_LITERALS[node.type])
                truth = {"true": 1, "false": 0}.get(node.type)
                return ("lit", t) if truth is None else ("lit", t, truth)
            if node.type in _INTEGERS:
                return self._integer(self.text(node).replace("_", ""))
            if node.type == "character_literal":
                return _character(self.text(node))
            if node.type in _FLOATS:
                return ("lit", named("float" if self.text(node)[-1:] in "fF" else "double"))
            return self.inside(node.named_children)
        finally:
            self._depth -= 1

    def each(self, nodes: Iterable[Any]) -> tuple[Expr, ...]:
        return tuple(e for e in map(self.read, nodes) if e is not None)

    def inside(self, nodes: Iterable[Any]) -> Expr:
        """What only runs what is inside it."""
        read = self.each(nodes)
        return ("seq", read) if read else None

    def arguments(self, node: Any) -> tuple[Any, ...]:
        if node is None:
            return ()
        written = [c for c in node.named_children if not _is_empty(c)]
        return tuple((None, None, self.read(c)) for c in written)

    # -- Expressions -----------------------------------------------------------

    def _identifier(self, node: Any) -> Expr:
        return ("name", self.text(node), (), None)

    def _null(self, _node: Any) -> Expr:
        return ("null",)

    def _this(self, _node: Any) -> Expr:
        return ("this", None)

    def _super(self, _node: Any) -> Expr:
        return ("base", None)

    def _parenthesized(self, node: Any) -> Expr:
        return self.read(next((c for c in node.named_children if not _is_empty(c)), None))

    def _as_type(self, node: Any) -> TRef:
        """The type that the names *node* write in front of ``.this`` or ``.super``."""
        if node.type == "field_access":
            before = self._as_type(node.child_by_field_name("object"))
            return ("n", self.text(node.child_by_field_name("field")), (), before)
        name = self.text(node)
        return self._simple(name, ()) if node.type == "identifier" else self.type(node)

    def _field(self, node: Any) -> Expr:
        around, field = node.child_by_field_name("object"), node.child_by_field_name("field")
        if field is None or field.type == "this":
            return ("this", self._as_type(around))
        if any(c.type == "super" for c in node.children[1:]):
            return ("member", ("base", self._as_type(around)), self.text(field), (), None)
        return ("member", self.read(around), self.text(field), (), None)

    def _call(self, node: Any) -> Expr:
        # A chain has as many levels as calls, so it is read in a loop, its start first.
        spine = [node]
        while (on := spine[-1].child_by_field_name("object")) is not None:
            if on.type != "method_invocation" or _names_super(spine[-1]):
                break
            spine.append(on)
        first = spine.pop()
        before = None
        if on is not None:
            before = ("base", self._as_type(on)) if _names_super(first) else self.read(on)
        name, targs, at, args = self._link(first)
        callee = ("name", name, targs, at) if on is None else ("member", before, name, targs, at)
        start: Expr = ("call", callee, args)
        if not spine:
            return start
        *links, (name, targs, at, args) = [self._link(one) for one in reversed(spine)]
        before = ("chain", start, tuple(links)) if links else start
        return ("call", ("member", before, name, targs, at), args)

    def _link(self, node: Any) -> tuple[str, tuple[TRef, ...], int, tuple[Any, ...]]:
        """The name, type arguments, site and arguments of one call."""
        field = node.child_by_field_name
        name, given = field("name"), field("arguments")
        written, targs = self.text(name), self.type_arguments(field("type_arguments"))
        at = self.site(name, written, sum(not _is_empty(c) for c in given.named_children))
        return written, targs, at, self.arguments(given)

    def _new(self, node: Any) -> Expr:
        field = node.child_by_field_name
        written, body = (
            field("type"),
            next((c for c in node.children if c.type == "class_body"), None),
        )
        t, name = self.type(written), _last_name(written)
        count = sum(not _is_empty(c) for c in field("arguments").named_children)
        first = node.children[0]
        outer = self.read(first) if first.type != "new" else None
        at = self.site(name, self.text(name), count, "make")
        args = self.arguments(field("arguments"))
        local = self.local_type(body, t) if body is not None else None
        if outer is not None and t is not None and t[0] == "n":
            return ("inner", outer, t[1], t[2], args, local, at)
        return ("new", t, args, local, at)

    def _construct(self, node: Any) -> Expr:
        field = node.child_by_field_name
        which = field("constructor")
        around = self.read(field("object"))
        count = sum(not _is_empty(c) for c in field("arguments").named_children)
        name = self.constructed(which.type)
        at = self.site(which, name or which.type, count, "make")
        made = ("construct", "this" if which.type == "this" else "base",
                self.arguments(field("arguments")), at)  # fmt: skip
        return ("seq", (around, made)) if around is not None else made

    def constructed(self, which: str) -> str:
        """The name of the class whose constructor ``this(..)`` or ``super(..)`` runs."""
        raise NotImplementedError

    def _reference(self, node: Any) -> Expr:
        parts = [c for c in node.children if not _is_empty(c)]
        on, last = parts[0], parts[-1]
        targs = next((c for c in parts[1:] if c.type == "type_arguments"), None)
        target: Expr
        if on.type == "super":
            target = ("base", None)
        elif on.type == "scoped_type_identifier" and self.text(on).endswith(".super"):
            target = ("base", self.type(on.named_children[0]))
        elif on.type in _TYPE_NODES:
            target = ("type", self.type(on))
        else:
            target = self.read(on)
        if last.type != "new":
            at = self.site(last, self.text(last), None)
            return ("ref", target, self.text(last), self.type_arguments(targs), at)
        if on.type == "array_type":
            return ("ref", target, "new", (), None)
        if on.type in ("identifier", "field_access"):
            target = ("type", self._as_type(on))
        name = self.text(_last_name(on) or on).rpartition(".")[2]
        return ("ref", target, "new", (), self.site(last, name, None, "make"))

    def _cast(self, node: Any) -> Expr:
        # Of several types the first is the one a lambda is written for.
        written = self.type(node.child_by_field_name("type"))
        return ("cast", written, self.read(node.child_by_field_name("value")))

    def _class_literal(self, node: Any) -> Expr:
        return ("lit", named("java.lang.Class", self.type(_first_type(node))))

    @staticmethod
    def _integer(text: str) -> Expr:
        t, bits = (named("long"), 64) if text[-1:] in "lL" else (named("int"), 32)
        text = text.rstrip("lL")
        octal = text[:1] == "0" and text.isdecimal()
        try:
            value = int(text, 8 if octal else 0)
        except ValueError:
            return ("lit", t)
        if text[:1] == "0" and value >> (bits - 1):
            # In hexadecimal the bits are written.
            value -= 1 << bits
        return ("lit", t, value)

    def _ternary(self, node: Any) -> Expr:
        field = node.child_by_field_name
        arms = (self.read(field("consequence")), self.read(field("alternative")))
        return ("choice", self.read(field("condition")), arms)

    def _binary(self, node: Any) -> Expr:
        rest: list[tuple[str, Expr]] = []
        spine: list[Any] = []
        while node.type == "binary_expression":
            spine.append(node)
            node = node.child_by_field_name("left")
        first = self.read(node)
        for one in reversed(spine):
            operator = self.text(one.child_by_field_name("operator"))
            rest.append((operator, self.read(one.child_by_field_name("right"))))
        return ("ops", first, tuple(rest))

    def _unary(self, node: Any) -> Expr:
        operator = self.text(node.child_by_field_name("operator"))
        return ("unary", operator, self.read(node.child_by_field_name("operand")))

    def _update(self, node: Any) -> Expr:
        return ("update", self.read(next(c for c in node.named_children if not _is_empty(c))), None)

    def _assign(self, node: Any) -> Expr:
        field = node.child_by_field_name
        target, value = self.read(field("left")), self.read(field("right"))
        if self.text(field("operator")) != "=":
            # What it stores is not what its right side has to be.
            return ("update", target, value)
        return ("assign", target, value)

    def _index(self, node: Any) -> Expr:
        field = node.child_by_field_name
        return ("index", self.read(field("array")), ((None, None, self.read(field("index"))),))

    def _new_array(self, node: Any) -> Expr:
        t = self.type(node.child_by_field_name("type"))
        lengths: list[Any] = []
        for dimensions in node.children_by_field_name("dimensions"):
            if dimensions.type == "dimensions_expr":
                t = ("arr", t)
                lengths += dimensions.named_children
            else:
                t = self.arrays(t, dimensions)
        value = node.child_by_field_name("value")
        if value is not None:
            return ("array", t, self.each(value.named_children))
        return ("typed", self.each(lengths), t)

    def _array_values(self, node: Any) -> Expr:
        return ("array", None, self.each(node.named_children))

    def _lambda(self, node: Any) -> Expr:
        written, body = node.child_by_field_name("parameters"), node.child_by_field_name("body")
        params: tuple[tuple[str, TRef], ...]
        if written.type == "identifier":
            params = ((self.text(written), None),)
        elif written.type == "inferred_parameters":
            named_ = (c for c in written.named_children if c.type == "identifier")
            params = tuple((self.text(c), None) for c in named_)
        else:
            params = tuple((p.name, p.type) for p in self.parameters(written))
        block = body.type == "block"
        return ("lambda", params, self.read(body), block, False, _ends(body) if block else None)

    def _instanceof(self, node: Any) -> Expr:
        field = node.child_by_field_name
        pattern = field("pattern")
        if pattern is not None:
            tested = self._pattern(pattern)
        else:
            name = field("name")
            tested = (
                self.text(name) if name is not None else None,
                self.type(field("right")),
                (),
                (),
            )
        return ("typetest", self.read(field("left")), tested)

    def _pattern(self, node: Any) -> Any:
        if node.type == "pattern":
            return self._pattern(next(c for c in node.named_children if not _is_empty(c)))
        if node.type == "record_pattern":
            name = next(c for c in node.named_children if not _is_empty(c))
            body = next((c for c in node.named_children if c.type == "record_pattern_body"), None)
            held = body.named_children if body is not None else ()
            parts = tuple((None, self._pattern(c)) for c in held if not _is_empty(c))
            t = self._as_type(name) if name.type == "identifier" else self.type(name)
            return (None, t, parts, ())
        # ``String s``, in ``instanceof``, a ``case`` or a part of a record.
        name = next((c for c in reversed(node.named_children) if c.type == "identifier"), None)
        return (self.text(name) if name is not None else None, self.type(_first_type(node)), (), ())

    # -- Statements ------------------------------------------------------------

    def _block(self, node: Any) -> Expr:
        self.renamed.append({})
        try:
            read = self.each(node.named_children)
        finally:
            self.renamed.pop()
        return ("block", read) if read else None

    def _in_block(self, node: Any) -> Expr:
        read = self.each(node.named_children)
        return ("block", read) if read else None

    def _try(self, node: Any) -> Expr:
        # A ``catch`` and a ``finally`` see none of the resources.
        ended = ("catch_clause", "finally_clause")
        inside = self.each([c for c in node.named_children if c.type not in ended])
        read = self.each([c for c in node.named_children if c.type in ended])
        return ("block", (("block", inside), *read)) if inside or read else None

    def _if(self, node: Any) -> Expr:
        # A ladder of ``else if`` is read in a loop.
        steps: list[tuple[Expr, Expr]] = []
        step = node
        while step is not None and step.type == "if_statement":
            test, then = (step.child_by_field_name(f) for f in ("condition", "consequence"))
            steps.append((self.read(test), self.read(then)))
            step = step.child_by_field_name("alternative")
        other = self.read(step)
        if other is None and not any(test or then for test, then in steps):
            return None
        # ``if (!(o instanceof A a)) return;`` leaves ``a`` to what comes after it.
        after = None
        if b"instanceof" in node.child_by_field_name("condition").text:
            leaves = _leaves(node.child_by_field_name("consequence"))
            if leaves != _leaves(node.child_by_field_name("alternative")):
                after = not leaves
        return ("if", tuple(steps), other, after)

    def _loop(self, node: Any) -> Expr:
        field, many = node.child_by_field_name, node.children_by_field_name
        body = field("body")
        first, test = self.each(many("init")), self.read(field("condition"))
        inside = self.each([body, *many("update")])
        if not first and test is None and not inside:
            return None
        return ("loop", first, test, inside, node.type == "do_statement", not _breaks(body))

    def _declared(self, node: Any) -> Expr:
        written = self.type(node.child_by_field_name("type"))
        final = "final" in self.modifiers(node)
        read: list[Expr] = []
        for one in node.children_by_field_name("declarator"):
            t = self.arrays(written, one.child_by_field_name("dimensions"))
            name = self.text(one.child_by_field_name("name"))
            value = one.child_by_field_name("value")
            form = "constant" if final and is_constant(value) else "bind"
            read.append((form, name, t, self.read(value)))
        return read[0] if len(read) == 1 else ("seq", tuple(read))

    def _for_each(self, node: Any) -> Expr:
        field = node.child_by_field_name
        over = self.read(field("value"))
        t = self.arrays(self.type(field("type")), field("dimensions"))
        return ("foreach", self.text(field("name")), t, over, self.read(field("body")))

    def _return(self, node: Any) -> Expr:
        value = next((c for c in node.named_children if not _is_empty(c)), None)
        return ("return", self.read(value)) if value is not None else None

    def _yield(self, node: Any) -> Expr:
        return (
            "yield",
            self.read(next((c for c in node.named_children if not _is_empty(c)), None)),
        )

    def _throw(self, node: Any) -> Expr:
        return ("exit", self.read(next((c for c in node.named_children if not _is_empty(c)), None)))

    def _labelled(self, node: Any) -> Expr:
        return self.inside(node.named_children[1:])

    def _resource(self, node: Any) -> Expr:
        field = node.child_by_field_name
        if field("name") is None:
            return self.inside(node.named_children)
        return (
            "bind",
            self.text(field("name")),
            self.type(field("type")),
            self.read(field("value")),
        )

    def _catch(self, node: Any) -> Expr:
        held = next((c for c in node.children if c.type == "catch_formal_parameter"), None)
        read: list[Expr] = []
        if held is not None:
            written = next((c for c in held.children if c.type == "catch_type"), None)
            types = [c for c in written.named_children if c.type in _TYPE_NODES] if written else []
            caught = tuple(map(self.type, types))
            t = caught[0] if len(caught) == 1 else ("union", caught)
            read.append(("bind", self.text(held.child_by_field_name("name")), t, None))
        read.append(self.read(node.child_by_field_name("body")))
        return ("block", tuple(read))

    def _switch(self, node: Any) -> Expr:
        value = self.read(node.child_by_field_name("condition"))
        arms: list[Any] = []
        for one in node.child_by_field_name("body").named_children:
            if one.type not in ("switch_rule", "switch_block_statement_group"):
                continue
            labels = [c for c in one.named_children if c.type == "switch_label"]
            patterns, guards = [], []
            for part in (c for label in labels for c in label.named_children):
                if part.type == "guard":
                    guards += self.each(part.named_children)
                elif part.type in ("pattern", "type_pattern", "record_pattern"):
                    patterns.append(self._pattern(part))
            rest = [
                c for c in one.named_children if c.type != "switch_label" and not _is_empty(c)
            ]
            body: Expr
            if one.type == "switch_rule":
                inside = rest[0] if rest else None
                body = self.read(inside)
                if inside is not None and inside.type == "expression_statement":
                    body = ("yield", self._parenthesized(inside) if body is None else body)
            else:
                body = self.inside(rest)
            arms.append((tuple(patterns), tuple(guards), body))
        return ("switch", value, tuple(arms))

    def _type_in_body(self, node: Any) -> Expr:
        return self.local_type(node)


def _character(text: str) -> Expr:
    """The ``'a'`` or ``'\\n'`` that is written as *text*."""
    t, inside = named("char"), text[1:-1]
    if inside[:1] != "\\":
        return ("lit", t, ord(inside)) if len(inside) == 1 else ("lit", t)
    code = inside.lstrip("\\u") if inside[1:2] == "u" else inside[1:]
    try:
        value = _ESCAPES[code] if code in _ESCAPES else int(code, 16 if inside[1:2] == "u" else 8)
    except ValueError:
        return ("lit", t)
    return ("lit", t, value)


def is_constant(node: Any) -> bool:
    """Whether the initializer *node* is written like a constant expression."""
    pending = [node]
    while pending:
        one = pending.pop()
        if one is None or not (one.type in _CONSTANT or one.type in _TYPE_NODES):
            return False
        pending += [c for c in one.named_children if not _is_empty(c)]
    return True


def _last_name(node: Any) -> Any:
    """The node of the last simple name that the type *node* writes."""
    while node is not None and node.type in (
        "generic_type",
        "scoped_type_identifier",
        "annotated_type",
    ):
        held = [c for c in node.named_children if c.type in _TYPE_NODES]
        node = (held[0] if node.type == "generic_type" else held[-1]) if held else None
    return node


def _leaves(node: Any) -> bool:
    """Whether the statement *node* never goes on to the one behind it."""
    while node is not None and node.type in ("block", "if_statement"):
        if node.type == "if_statement":
            if not _leaves(node.child_by_field_name("consequence")):
                return False
            node = node.child_by_field_name("alternative")
            continue
        inside = [c for c in node.named_children if not _is_empty(c)]
        node = inside[-1] if inside else None
    if node is None:
        return False
    if node.type in _LOOPS:
        test = node.child_by_field_name("condition")
        endless = node.type == "for_statement" if test is None else test.text.strip(b"() ") == b"true"
        return endless and not _breaks(node.child_by_field_name("body"))
    if node.type == "try_statement":
        blocks = [node.child_by_field_name("body")]
        blocks += [c.child_by_field_name("body") for c in node.children if c.type == "catch_clause"]
        return all(map(_leaves, blocks))
    return node.type in (
        *("return_statement", "throw_statement", "break_statement", "continue_statement"),
        "yield_statement",
    )


def _breaks(body: Any) -> bool:
    """Whether a ``break`` in the *body* of a loop may leave it."""
    pending = [body]
    while pending:
        node = pending.pop()
        if node.type == "break_statement":
            return True
        # One with a label may leave from further inside.
        inner = node.type in _LOOPS or node.type in ("enhanced_for_statement", "switch_expression")
        if node.type not in _OWN_ENDS and not (inner and b"break " not in node.text):
            pending += node.named_children
    return False


def _names_super(call: Any) -> bool:
    """Whether the call is one of ``Type.super.name(..)``."""
    return any(c.type == "super" for c in call.children[1:])


def _ends(body: Any) -> str | None:
    """How the block of a lambda ends: with a value, never, or neither."""
    pending = [body]
    while pending:
        node = pending.pop()
        if node.type == "return_statement":
            return "value" if any(not _is_empty(c) for c in node.named_children) else None
        pending += [c for c in node.named_children if c.type not in _OWN_ENDS]
    return "never" if _leaves(body) else None


_READERS: dict[str, Callable[[BodyReader, Any], Expr]] = {
    "identifier": BodyReader._identifier,
    "null_literal": BodyReader._null,
    "this": BodyReader._this,
    "super": BodyReader._super,
    "parenthesized_expression": BodyReader._parenthesized,
    "expression_statement": BodyReader._parenthesized,
    "field_access": BodyReader._field,
    "method_invocation": BodyReader._call,
    "object_creation_expression": BodyReader._new,
    "explicit_constructor_invocation": BodyReader._construct,
    "method_reference": BodyReader._reference,
    "cast_expression": BodyReader._cast,
    "class_literal": BodyReader._class_literal,
    "ternary_expression": BodyReader._ternary,
    "binary_expression": BodyReader._binary,
    "unary_expression": BodyReader._unary,
    "update_expression": BodyReader._update,
    "assignment_expression": BodyReader._assign,
    "array_access": BodyReader._index,
    "array_creation_expression": BodyReader._new_array,
    "array_initializer": BodyReader._array_values,
    "lambda_expression": BodyReader._lambda,
    "instanceof_expression": BodyReader._instanceof,
    "block": BodyReader._block,
    "constructor_body": BodyReader._block,
    "for_statement": BodyReader._loop,
    "do_statement": BodyReader._loop,
    "try_statement": BodyReader._in_block,
    "try_with_resources_statement": BodyReader._try,
    "while_statement": BodyReader._loop,
    "if_statement": BodyReader._if,
    "local_variable_declaration": BodyReader._declared,
    "enhanced_for_statement": BodyReader._for_each,
    "return_statement": BodyReader._return,
    "yield_statement": BodyReader._yield,
    "throw_statement": BodyReader._throw,
    "labeled_statement": BodyReader._labelled,
    "resource": BodyReader._resource,
    "catch_clause": BodyReader._catch,
    "switch_expression": BodyReader._switch,
    "switch_statement": BodyReader._switch,
    **dict.fromkeys(_LOCAL_TYPES, BodyReader._type_in_body),
}
