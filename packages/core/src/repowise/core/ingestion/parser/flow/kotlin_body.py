"""Kotlin bodies as the expression forms of :mod:`...type_engine.facts`.

One method per grammar node that carries a value or binds a name; any other node is
read for what is inside it. Besides the shared forms, Kotlin has::

    ("this", label)  ("base", TRef, label)      labels as in ``this@Outer``
    ("and", l, r)  ("or", l, r)  ("not", expr)  the tests that narrow a name
    ("is", expr, TRef, negated)                 ("elvis", left, right)
    ("if", test, then, otherwise)               ("when", subject, ((tests, body), ...))
    ("return", expr, label)                     ("jump",)
    ("while", test, body, assigned)             ("for", names, TRef, over, body, assigned)
    ("try", block, ((name, TRef, block), ...), block)
    ("ref", expr or None, name, site)           ``Foo::bar``
    ("delegate", expr)                          what a property delegated to *expr* holds
    ("local", type name, name or None, parts)   a class or an object inside a body
    ("super", TRef, args, site)                 ("own", args, site): ``this(...)``

A lambda is ``("lambda", params, body, True, False, label)``, *params* None where it has
an implicit ``it``. An anonymous function has ``("function", expr, return TRef, receiver
TRef)`` as its body. An argument's mode is ``*`` for a spread array and ``{`` for a
lambda behind the parentheses.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from ...models import STRING_LITERAL_RECEIVER, CallReceiver, CallSite
from ...type_engine.facts import REST, UNREAD, Bound, Expr, Param, TRef, plain
from ...type_engine.limits import MAX_NESTING
from .chains import ChainReader

if TYPE_CHECKING:
    from .kotlin import KotlinFile

_SKIPPED = frozenset(
    {"line_comment", "block_comment", "annotation", "modifiers", "label", "file_annotation"}
)
_TYPES = frozenset(
    {"user_type", "nullable_type", "function_type", "parenthesized_type", "non_nullable_type"}
)
_STRINGS = ("string_literal", "multiline_string_literal")
_COMPARISONS = frozenset({"==", "!=", "===", "!==", "<", ">", "<=", ">="})
_PREFIXES = frozenset({"!", "-", "+", "++", "--"})


def library_type(name: str) -> TRef:
    """A type of the ``kotlin`` package that code writes without naming it."""
    return ("n", f"kotlin.{name}", (), None)


BOOLEAN, INT, LONG, UINT, ULONG, FLOAT, DOUBLE, CHAR, STRING, UNIT = map(
    library_type,
    ("Boolean", "Int", "Long", "UInt", "ULong", "Float", "Double", "Char", "String", "Unit"),
)


def text(node: Any) -> str:
    return node.text.decode("utf-8", "replace") if node is not None else ""


def simple(node: Any) -> str:
    """The name *node* writes, without the backticks around it."""
    return text(node).strip("`")


def child(node: Any, *kinds: str) -> Any:
    return next((c for c in node.children if c.type in kinds), None)


def named(node: Any) -> list[Any]:
    """The children that stand for something."""
    return [c for c in node.children if c.is_named and c.type not in _SKIPPED]


# -- Types ---------------------------------------------------------------------


def type_ref(node: Any) -> TRef:
    """The type *node* writes. Whether it may be null is not kept."""
    if node is None:
        return None
    match node.type:
        case "user_type":
            found: TRef = None
            for part in node.children:
                if part.type == "identifier":
                    found = ("n", simple(part), (), found)
                elif part.type == "type_arguments" and found is not None:
                    found = (*found[:2], type_arguments(part), found[3])
            return found or UNREAD
        case "nullable_type" | "parenthesized_type" | "non_nullable_type":
            return type_ref(child(node, *_TYPES))
        case "function_type":
            return _function_type(node)
        case "type_projection":
            return type_ref(child(node, *_TYPES)) or UNREAD
    return UNREAD


def _function_type(node: Any) -> TRef:
    before = True
    params: list[TRef] = []
    returned: TRef = UNREAD
    has_receiver = False
    for part in node.children:
        if part.type == "function_type_parameters":
            before = False
            for param in part.children:
                if param.type == "parameter":
                    params.append(type_ref(child(param, *_TYPES)))
                elif param.type in _TYPES:
                    params.append(type_ref(param))
        elif part.type in _TYPES:
            if before:
                has_receiver = True
                params.append(type_ref(part))
            else:
                returned = type_ref(part)
    return ("fn", tuple(params), returned, has_receiver)


def type_arguments(node: Any) -> tuple[TRef, ...]:
    return tuple(type_ref(c) for c in node.children if c.type == "type_projection")


def type_parameters(node: Any) -> tuple[tuple[str, ...], tuple[str, ...], tuple[Bound, ...]]:
    """The names, variances and bounds of the type parameters *node* declares."""
    names: list[str] = []
    ways: list[str] = []
    bounds: list[Bound] = []
    declared, limits = child(node, "type_parameters"), child(node, "type_constraints")
    for param in declared.children if declared is not None else ():
        if param.type != "type_parameter":
            continue
        name = simple(child(param, "identifier"))
        names.append(name)
        modifiers = text(child(param, "type_parameter_modifiers")).split()
        ways.append(next((w for w in ("in", "out") if w in modifiers), ""))
        written = child(param, *_TYPES)
        if written is not None:
            bounds.append(Bound(name, type_ref(written)))
    for limit in limits.children if limits is not None else ():
        if limit.type == "type_constraint":
            bounds.append(
                Bound(simple(child(limit, "identifier")), type_ref(child(limit, *_TYPES)))
            )
    return tuple(names), tuple(ways), tuple(bounds)


def parameters(node: Any) -> tuple[Param, ...]:
    """The parameters of a function or a constructor, a default as ``("null",)``."""
    read: list[Param] = []
    rest = False
    for part in node.children if node is not None else ():
        if part.type == "parameter_modifiers":
            rest = "vararg" in text(part).split()
        elif part.type in ("parameter", "class_parameter"):
            modifiers = child(part, "modifiers", "parameter_modifiers")
            rest = rest or (modifiers is not None and "vararg" in text(modifiers).split())
            default: Expr = ("null",) if child(part, "=") is not None else None
            name = simple(child(part, "identifier"))
            written = type_ref(child(part, *_TYPES))
            read.append(Param(name, written, REST if rest else None, default))
            rest = False
        elif part.type == "=" and read:
            read[-1] = read[-1]._replace(default=("null",))
    return tuple(read)


def receiver_type(node: Any, name: Any) -> TRef:
    """The type an extension is written for: it stands before the declared *name*."""
    for part in node.children:
        if name is not None and part.start_byte >= name.start_byte:
            return None
        if part.type in _TYPES:
            return type_ref(part)
    return None


def returned_type(node: Any) -> TRef:
    """The type behind the parameters of a function, None where none is written."""
    behind = False
    for part in node.children:
        if part.type == "function_value_parameters":
            behind = True
        elif behind and part.type in _TYPES:
            return type_ref(part)
    return None


def _number(node: Any) -> Expr:
    written = text(node).lower().replace("_", "")
    if node.type == "float_literal":
        return ("lit", FLOAT if written.endswith("f") else DOUBLE)
    suffix = written.lstrip("0123456789abcdefx") if not written.startswith("0x") else written
    if "u" in suffix:
        return ("lit", ULONG if written.endswith("l") else UINT)
    if written.endswith("l"):
        return ("lit", LONG)
    try:
        value = int(written, 0) if written[:2] in ("0x", "0b") else int(written)
    except ValueError:
        return ("lit", INT)
    # Only an ``Int`` is also a ``Long`` where one is asked for.
    return ("lit", INT, value) if value < 1 << 31 else ("lit", LONG)


def _is_generic_call(node: Any) -> bool:
    """Whether *node* is ``f<T>(x)``, which the grammar reads as two comparisons."""
    if node.type != "binary_expression" or len(node.children) != 3:
        return False
    left, op, right = node.children
    return (
        op.type == ">"
        and right.type == "parenthesized_expression"
        and left.type == "binary_expression"
        and len(left.children) == 3
        and left.children[1].type == "<"
    )


def _as_type(node: Any) -> TRef:
    """A type argument that the grammar read as an expression (``T``, ``a.B``)."""
    if node.type == "identifier":
        return ("n", simple(node), (), None)
    if node.type == "navigation_expression" and len(node.children) == 3:
        around = _as_type(node.children[0])
        return ("n", simple(node.children[2]), (), around) if around != UNREAD else UNREAD
    return UNREAD


class KotlinBody(ChainReader):
    """Reads the expressions and statements of one member."""

    CALL = "call_expression"
    LINKS = frozenset(
        {"call_expression", "navigation_expression", "index_expression", "unary_expression"}
    )

    def __init__(self, file: KotlinFile, owner: int) -> None:
        self.file = file
        #: The number of the type around, in the file's header.
        self.owner = owner
        self.sites: list[tuple[int, int]] = []
        self._depth = 0
        #: The names assigned to in each loop around.
        self._assigned: list[set[str]] = []

    def read(self, node: Any) -> Expr:
        if node is None or self._depth >= MAX_NESTING:
            return None
        self._depth += 1
        try:
            reader: Callable[[Any], Expr] | None = getattr(self, f"_{node.type}", None)
            if reader is not None:
                return reader(node)
            inside = named(node)
            if len(inside) == 1:
                return self.read(inside[0])
            return ("block", tuple(self.read(c) for c in inside)) if inside else None
        finally:
            self._depth -= 1

    # -- Calls -------------------------------------------------------------

    def site(self, at: Any, name: str, receiver: Any = None, count: int | None = 0) -> int:
        """The number of the call whose name stands at *at*, which becomes a call site."""
        line = at.start_point[0] + 1
        self.sites.append((at.start_byte, line))
        written, inner = _written_receiver(receiver)
        self.file.calls.append(
            CallSite(
                name,
                written,
                self.file.ids.around(at),
                line,
                count,
                receiver_call=inner,
                start_byte=at.start_byte,
            )
        )
        return len(self.sites) - 1

    def _call_expression(self, node: Any) -> Expr:
        return self.chained(node)

    def one_call(self, node: Any) -> Expr:
        inside = named(node)
        callee, targs, args = inside[0], None, None
        last = None
        for part in inside[1:]:
            if part.type == "type_arguments":
                targs = part
            elif part.type == "value_arguments":
                args = part
            elif part.type in ("annotated_lambda", "lambda_literal"):
                last = part
        if last is not None and args is None:
            # ``f(a) { }`` is one call, which the grammar reads as two.
            if callee.type == "call_expression" and _has_arguments(callee):
                inside = named(callee)
                callee = inside[0]
                args = next(c for c in inside if c.type == "value_arguments")
                targs = targs or next((c for c in inside if c.type == "type_arguments"), None)
            elif _is_generic_call(callee):
                left, _, args = callee.children
                return self._called(left.children[0], (_as_type(left.children[2]),), args, last)
        return self._called(callee, type_arguments(targs) if targs is not None else (), args, last)

    def _called(self, callee: Any, targs: tuple[TRef, ...], args: Any, last: Any) -> Expr:
        while callee.type in ("unary_expression", "annotated_expression") and _is_prefixed(callee):
            # ``!f(x)`` is read as ``(!f)(x)``.
            callee = named(callee)[-1]
        count = _count(args) + (last is not None)
        target: Expr
        name = ""
        if callee.type == "identifier":
            name = simple(callee)
            target = ("name", name, targs, self.site(callee, text(callee), None, count))
        elif callee.type == "navigation_expression" and _selects(callee):
            receiver, at = callee.children[0], callee.children[-1]
            held = self._receiver(receiver)
            name = simple(at)
            target = ("member", held, name, targs, self.site(at, text(at), receiver, count))
        elif _is_generic_call(callee):
            left, _, first = callee.children
            target = self._called(left.children[0], (_as_type(left.children[2]),), first, None)
        else:
            target = self.read(callee)
        given = self.arguments(args, name)
        if last is not None:
            given = (*given, (None, "{", self._lambda(last, name)))
        return ("call", target, given)

    def _receiver(self, node: Any) -> Expr:
        while node.type == "unary_expression" and _is_prefixed(node):
            node = named(node)[-1]
        return self.read(node)

    def arguments(self, node: Any, label: str) -> tuple[Any, ...]:
        """The arguments of a call of *label*, which a lambda among them can return from."""
        if node is None:
            return ()
        if node.type == "parenthesized_expression":
            return tuple((None, None, self._argument(c, label)) for c in named(node))
        given = []
        for part in node.children:
            if part.type != "value_argument":
                continue
            inside = named(part)
            if not inside:
                continue
            is_named = child(part, "=") is not None and len(inside) > 1
            value, mode = inside[-1], None
            if value.type == "spread_expression":
                value, mode = named(value)[-1], "*"
            given.append(
                (simple(inside[0]) if is_named else None, mode, self._argument(value, label))
            )
        return tuple(given)

    def _argument(self, node: Any, label: str) -> Expr:
        if node.type in ("lambda_literal", "annotated_lambda"):
            return self._lambda(node, label)
        return self.read(node)

    def _infix_expression(self, node: Any) -> Expr:
        inside = named(node)
        if len(inside) != 3 or inside[1].type != "identifier":
            return self._all(inside)
        left, at, right = inside
        site = self.site(at, text(at), left, 1)
        name = simple(at)
        held = self._receiver(left)
        return (
            "call",
            ("member", held, name, (), site),
            ((None, None, self._argument(right, name)),),
        )

    def _callable_reference(self, node: Any) -> Expr:
        """``::f``, ``Foo<T>::f``, ``Foo::class``."""
        return self._reference(node, node.children[0] if node.children[0].type != "::" else None)

    def _reference(self, node: Any, receiver: Any) -> Expr:
        at = node.children[-1]
        held: Expr = None
        if receiver is not None:
            written = receiver.type in _TYPES
            held = ("type", type_ref(receiver)) if written else self._receiver(receiver)
        if text(at) == "class":
            return ("typed", (held,), library_type("reflect.KClass"))
        self.sites.append((at.start_byte, at.start_point[0] + 1))
        return ("ref", held, simple(at), len(self.sites) - 1)

    # -- Names and values --------------------------------------------------

    def _all(self, nodes: Iterable[Any]) -> Expr:
        return ("block", tuple(self.read(node) for node in nodes))

    def _identifier(self, node: Any) -> Expr:
        name = text(node)
        match name:
            case "null":
                return ("null",)
            case "true" | "false":
                return ("lit", BOOLEAN)
            case "continue" | "break":
                return ("jump",)
        return ("name", simple(node), (), None)

    def _navigation_expression(self, node: Any) -> Expr:
        receiver, at = node.children[0], node.children[-1]
        if any(c.type == "::" for c in node.children):
            return self._reference(node, receiver)
        if at.type != "identifier":
            return self._all(named(node))
        return ("member", self._receiver(receiver), simple(at), (), None)

    def _this_expression(self, node: Any) -> Expr:
        label = child(node, "identifier")
        return ("this", simple(label) if label is not None else None)

    def _super_expression(self, node: Any) -> Expr:
        label, written = child(node, "identifier"), child(node, *_TYPES)
        return ("base", type_ref(written), simple(label) if label is not None else None)

    def _index_expression(self, node: Any) -> Expr:
        held, *given = named(node)
        return ("index", self._receiver(held), tuple((None, None, self.read(c)) for c in given))

    def _number_literal(self, node: Any) -> Expr:
        return _number(node)

    _float_literal = _number_literal

    def _character_literal(self, _node: Any) -> Expr:
        return ("lit", CHAR)

    def _string_literal(self, node: Any) -> Expr:
        inside = [c for c in node.children if c.type == "interpolation"]
        if not inside:
            return ("lit", STRING)
        return ("typed", tuple(self.read(c) for c in inside), STRING)

    _multiline_string_literal = _string_literal

    def _collection_literal(self, node: Any) -> Expr:
        return ("typed", tuple(self.read(c) for c in named(node)), UNREAD)

    # -- Operators ---------------------------------------------------------

    def _unary_expression(self, node: Any) -> Expr:
        held = self.read(named(node)[0]) if named(node) else None
        return ("not", held) if node.children[0].type == "!" else held

    def _binary_expression(self, node: Any) -> Expr:
        if _is_generic_call(node):
            left, _, args = node.children
            return self._called(left.children[0], (_as_type(left.children[2]),), args, None)
        if len(node.children) != 3:
            return self._all(named(node))
        left, op, right = node.children
        a, b = self.read(left), self.read(right)
        match op.type:
            case "&&":
                return ("and", a, b)
            case "||":
                return ("or", a, b)
            case "?:":
                return ("elvis", a, b)
        if op.type in _COMPARISONS:
            return ("typed", (a, b), BOOLEAN)
        return ("binary", op.type, a, b)

    def _in_expression(self, node: Any) -> Expr:
        return ("typed", tuple(self.read(c) for c in named(node)), BOOLEAN)

    def _range_expression(self, node: Any) -> Expr:
        inside = named(node)
        if len(inside) != 2:
            return self._all(inside)
        return ("binary", "..", self.read(inside[0]), self.read(inside[1]))

    def _is_expression(self, node: Any) -> Expr:
        written = child(node, *_TYPES)
        negated = child(node, "!is") is not None
        return ("is", self.read(named(node)[0]), type_ref(written), negated)

    def _as_expression(self, node: Any) -> Expr:
        written = child(node, *_TYPES)
        mode = "?" if child(node, "as?") is not None else ""
        return ("cast", type_ref(written), self.read(named(node)[0]), mode)

    # -- Functions as values -----------------------------------------------

    def _lambda(self, node: Any, label: str | None) -> Expr:
        if node.type == "annotated_lambda":
            own = child(node, "label")
            label = text(own).strip("@` ") if own is not None else label
            node = child(node, "lambda_literal")
            if node is None:
                return None
        params: Any = None
        body: list[Any] = []
        arrow = any(c.type == "->" for c in node.children)
        for part in node.children:
            if part.type == "lambda_parameters":
                params = tuple(
                    _variable(c)
                    for c in part.children
                    if c.type in ("variable_declaration", "multi_variable_declaration")
                )
            elif part.is_named and part.type not in _SKIPPED:
                body.append(part)
        if arrow and params is None:
            params = ()
        self._depth += 1
        try:
            return ("lambda", params, self._statements(body), True, False, label)
        finally:
            self._depth -= 1

    def _lambda_literal(self, node: Any) -> Expr:
        return self._lambda(node, None)

    _annotated_lambda = _lambda_literal

    def _anonymous_function(self, node: Any) -> Expr:
        params = parameters(child(node, "function_value_parameters"))
        receiver = receiver_type(node, child(node, "function_value_parameters"))
        body = ("function", self.body(child(node, "function_body")), returned_type(node), receiver)
        return ("lambda", tuple((p.name, p.type) for p in params), body, False, False, None)

    def body(self, node: Any) -> Expr:
        """What stands behind the header of a function or an accessor."""
        if node is None:
            return None
        inside = named(node)
        if child(node, "=") is not None:
            return ("return", self.read(inside[0]) if inside else None, None)
        return self.read(inside[0]) if inside else ("block", ())

    # -- Statements --------------------------------------------------------

    def _statements(self, nodes: Iterable[Any]) -> Expr:
        return ("block", tuple(self.read(node) for node in nodes))

    def _block(self, node: Any) -> Expr:
        return self._statements(named(node))

    _control_structure_body = _block
    _ERROR = _block

    def _property_declaration(self, node: Any) -> Expr:
        names = child(node, "variable_declaration", "multi_variable_declaration")
        if names is None:
            return self._all(named(node))
        name, written = _variable(names)
        delegate = child(node, "property_delegate")
        value: Expr
        if delegate is not None:
            value = ("delegate", self.read(named(delegate)[0]) if named(delegate) else None)
        else:
            value = self.read(initial_value(node))
        if isinstance(name, tuple):
            return ("destructure", name, value)
        return ("bind", name, written, value)

    def _assignment(self, node: Any) -> Expr:
        inside = named(node)
        if len(inside) != 2:
            return self._all(inside)
        target, value = self.read(inside[0]), self.read(inside[1])
        if target is not None and target[0] == "name":
            for around in self._assigned:
                around.add(target[1])
        return ("assign", target, value)

    def _if_expression(self, node: Any) -> Expr:
        test, then, otherwise = _branches(node)
        return ("if", self.read(test), self.read(then), self.read(otherwise))

    def _when_expression(self, node: Any) -> Expr:
        subject = child(node, "when_subject")
        held: Any = None
        if subject is not None:
            variable = child(subject, "variable_declaration")
            name, written = _variable(variable) if variable is not None else (None, None)
            values = [c for c in named(subject) if c.type != "variable_declaration"]
            held = (name, written, self.read(values[-1]) if values else None)
        entries = tuple(self._entry(c) for c in node.children if c.type == "when_entry")
        return ("when", held, entries)

    def _entry(self, node: Any) -> Any:
        tests: list[Expr] = []
        body: Any = None
        behind = False
        for part in node.children:
            if part.type == "->":
                behind = True
            elif part.type == "else":
                tests.append(("else",))
            elif not part.is_named or part.type in _SKIPPED:
                continue
            elif behind:
                body = part
            elif part.type == "type_test":
                negated = child(part, "!is") is not None
                tests.append(("is", None, type_ref(child(part, *_TYPES)), negated))
            else:
                tests.append(self.read(part))
        return tuple(tests), self.read(body)

    def _range_test(self, node: Any) -> Expr:
        return ("typed", tuple(self.read(c) for c in named(node)), BOOLEAN)

    def _loop(self, read: Callable[[], Expr]) -> tuple[Expr, tuple[str, ...]]:
        """What *read* reads as the body of a loop, and the names it assigns to."""
        self._assigned.append(set())
        held = read()
        return held, tuple(sorted(self._assigned.pop()))

    def _for_statement(self, node: Any) -> Expr:
        variable = child(node, "variable_declaration", "multi_variable_declaration")
        inside = [c for c in named(node) if c != variable]
        names, written = _variable(variable) if variable is not None else ("_", None)
        over = self.read(inside[0]) if inside else None
        body, assigned = self._loop(lambda: self.read(inside[1]) if len(inside) > 1 else None)
        return ("for", names, written, over, body, assigned)

    def _while_statement(self, node: Any) -> Expr:
        inside = named(node)
        test, assigned = self._loop(lambda: self._statement_pair(inside))
        assert test is not None
        return ("while", test[0], test[1], assigned)

    def _statement_pair(self, inside: list[Any]) -> Expr:
        test = self.read(inside[0]) if inside else None
        return (test, self.read(inside[1]) if len(inside) > 1 else None)

    def _do_while_statement(self, node: Any) -> Expr:
        # The test sees the names of the body, so they are one block.
        held, assigned = self._loop(lambda: self._all(named(node)))
        return ("while", None, held, assigned)

    def _try_expression(self, node: Any) -> Expr:
        block, last = self.read(child(node, "block")), None
        caught = []
        for part in node.children:
            if part.type == "catch_block":
                name = simple(child(part, "identifier"))
                written = type_ref(child(part, *_TYPES))
                caught.append((name, written, self.read(child(part, "block"))))
            elif part.type == "finally_block":
                last = self.read(child(part, "block"))
        return ("try", block, tuple(caught), last)

    def _return_expression(self, node: Any) -> Expr:
        inside, label = named(node), None
        if node.children[0].type.endswith("@") and inside:
            label, inside = simple(inside[0]), inside[1:]
        value = self.read(inside[0]) if inside else None
        return ("return", value, label)

    def _throw_expression(self, node: Any) -> Expr:
        return ("exit", self._all(named(node)))

    def _jump_expression(self, node: Any) -> Expr:
        return ("jump",)

    # -- Declarations inside a body ----------------------------------------

    def _function_declaration(self, node: Any) -> Expr:
        member = self.file.function(node)
        defaults = self.file.defaults(child(node, "function_value_parameters"), self)
        body = self.body(child(node, "function_body"))
        if member.ret is None:
            member = member._replace(value=body)
        return ("localfn", plain(member), ("block", (*defaults, body)) if defaults else body)

    def _class_declaration(self, node: Any) -> Expr:
        return self.file.local_type(node, simple(child(node, "identifier")), self)

    _object_declaration = _class_declaration

    def _object_literal(self, node: Any) -> Expr:
        return self.file.local_type(node, None, self)

    def _type_alias(self, node: Any) -> Expr:
        return None

    def _import(self, _node: Any) -> Expr:
        return None


def initial_value(node: Any) -> Any:
    """The node a property starts from, or None."""
    children = node.children
    for at, part in enumerate(children[:-1]):
        if part.type == "=":
            behind = (c for c in children[at + 1 :] if c.type not in _SKIPPED)
            return next(behind, None)
    return None


def _variable(node: Any) -> tuple[Any, TRef]:
    """The name or the names a variable declaration binds, and the type it writes."""
    if node.type == "multi_variable_declaration":
        parts = [c for c in node.children if c.type == "variable_declaration"]
        return tuple(_variable(c)[0] for c in parts), None
    name = child(node, "identifier")
    return simple(name) if name is not None else "_", type_ref(child(node, *_TYPES))


def _branches(node: Any) -> tuple[Any, Any, Any]:
    """The test, the branch and the ``else`` branch of an ``if``."""
    found: list[Any] = [None, None, None]
    at = 0
    for part in node.children:
        if part.type == ")" and at == 0:
            at = 1
        elif part.type == "else":
            at = 2
        elif part.is_named and part.type not in _SKIPPED:
            found[at] = part
    return found[0], found[1], found[2]


def _is_prefixed(node: Any) -> bool:
    return bool(node.children) and node.children[0].type in _PREFIXES and bool(named(node))


def _selects(node: Any) -> bool:
    """Whether *node* is ``a.b``, not ``a::b``."""
    return node.children[-1].type == "identifier" and not any(c.type == "::" for c in node.children)


def _has_arguments(call: Any) -> bool:
    kinds = [c.type for c in call.children]
    return "value_arguments" in kinds and "annotated_lambda" not in kinds


def _count(args: Any) -> int:
    if args is None:
        return 0
    if args.type == "parenthesized_expression":
        return len(named(args))
    return sum(c.type == "value_argument" for c in args.children)


def _written_receiver(node: Any) -> tuple[str | None, CallReceiver | None]:
    """What a call is written on: a path of names, or the name of the call before it."""
    if node is None:
        return None, None
    while node.type == "unary_expression" and named(node):
        node = named(node)[-1]
    if node.type in _STRINGS:
        return STRING_LITERAL_RECEIVER, None
    if node.type == "call_expression":
        callee = named(node)[0]
        while callee.type == "call_expression":
            # ``f(a) { }``
            callee = named(callee)[0]
        at = callee.children[-1] if callee.type == "navigation_expression" else callee
        if at.type == "identifier":
            return None, CallReceiver(text(at), None, None)
        return None, None
    if node.type in ("identifier", "this_expression", "super_expression", "navigation_expression"):
        path = "".join(text(node).split()).replace("!!", "").replace("?.", ".")
        return (path if "(" not in path and "[" not in path else None), None
    return None, None
