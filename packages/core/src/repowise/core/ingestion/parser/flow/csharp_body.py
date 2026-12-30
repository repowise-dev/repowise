"""C# bodies as the expression forms of :mod:`...type_engine.facts`.

One method per grammar node that carries a value or binds a name; any other node is
read for what is inside it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ...type_engine.facts import REST, UNREAD, Bound, Expr, Member, Param, TRef, plain
from ...type_engine.limits import MAX_NESTING
from .chains import ChainReader

_KEYWORD_TYPES = {
    "bool": "Boolean",
    "byte": "Byte",
    "char": "Char",
    "decimal": "Decimal",
    "double": "Double",
    "float": "Single",
    "int": "Int32",
    "long": "Int64",
    "nint": "IntPtr",
    "nuint": "UIntPtr",
    "object": "Object",
    "sbyte": "SByte",
    "short": "Int16",
    "string": "String",
    "uint": "UInt32",
    "ulong": "UInt64",
    "ushort": "UInt16",
    "void": "Void",
}
_SKIPPED = frozenset(
    {
        "attribute_list",
        "comment",
        "modifier",
        "preproc_region",
        "preproc_endregion",
        "preproc_nullable",
        "preproc_pragma",
        "using_directive",
    }
)
#: Nodes whose value is their one child's.
_WRAPPERS = frozenset(
    {
        "parenthesized_expression",
        "expression_statement",
        "expression_element",
        "checked_expression",
        "ref_expression",
        "arrow_expression_clause",
        "collection_element",
        "global_statement",
    }
)
_PARAMETER_MODES = {w: w for w in ("this", "out", "ref", "in")} | {"params": REST}
_LITERALS = {
    "string_literal": "String",
    "verbatim_string_literal": "String",
    "raw_string_literal": "String",
    "boolean_literal": "Boolean",
    "character_literal": "Char",
}
_NESTED_FUNCTIONS = frozenset(
    {"lambda_expression", "anonymous_method_expression", "local_function_statement"}
)
#: Reads as nothing: no name, no call and no value anybody uses.
_NOTHING: tuple[Expr, ...] = (None, ("null",), ("seq", ()))
_TUPLE_NAMES = frozenset({"tuple_pattern", "parenthesized_variable_designation"})


def framework_type(name: str) -> TRef:
    """A type C# writes as a keyword or a literal, by its full name."""
    return ("n", f"System.{name}", (), None)


_BOOL, _INT, _STRING, _TYPE = map(framework_type, ("Boolean", "Int32", "String", "Type"))


class SyntaxReader:
    """Types, parameters and modifiers as written."""

    def __init__(self, source: bytes) -> None:
        self._source = source

    def text(self, node: Any) -> str:
        """The source of *node*; "" for a part that broken code leaves out."""
        if node is None:
            return ""
        return self._source[node.start_byte : node.end_byte].decode("utf-8", "replace")

    def modifiers(self, node: Any) -> tuple[str, ...]:
        return tuple(self.text(c) for c in node.children if c.type == "modifier")

    def type(self, node: Any) -> TRef:
        """The type *node* writes; None where it writes ``var`` or nothing."""
        kind = node.type if node is not None else "implicit_type"
        match kind:
            case "implicit_type":
                return None
            case "predefined_type":
                word = self.text(node)
                return framework_type(_KEYWORD_TYPES.get(word, word))
            case "identifier":
                return ("n", self.text(node), (), None)
            case "generic_name":
                return ("n", self.text(node.children[0]), self.type_arguments(node), None)
            case "qualified_name":
                name = self.type(node.child_by_field_name("name"))
                if name is None or name == UNREAD:
                    return UNREAD
                return (*name[:3], self.type(node.child_by_field_name("qualifier")))
            case "alias_qualified_name":
                name = self.type(node.child_by_field_name("name"))
                alias = self.text(node.child_by_field_name("alias"))
                if name is None or name == UNREAD or alias == "global":
                    return name
                return (*name[:3], ("n", alias, (), None))
            case "nullable_type":
                return ("opt", self.type(node.child_by_field_name("type")))
            case "array_type":
                return ("arr", self.type(node.child_by_field_name("type")))
            case "tuple_type":
                elements = [c for c in node.children if c.type == "tuple_element"]
                names = [c.child_by_field_name("name") for c in elements]
                return (
                    "tup",
                    tuple(self.type(c.child_by_field_name("type")) for c in elements),
                    tuple(self.text(n) if n is not None else None for n in names),
                )
            case "ref_type" | "scoped_type":
                return self.type(node.child_by_field_name("type"))
        return UNREAD

    def type_arguments(self, node: Any) -> tuple[TRef, ...]:
        for child in node.children:
            if child.type == "type_argument_list":
                written = tuple(self.type(c) for c in child.children if c.is_named)
                # ``typeof(Box<,>)`` names no argument.
                return written or (UNREAD,) * (1 + sum(c.type == "," for c in child.children))
        return ()

    def type_parameters(
        self, node: Any
    ) -> tuple[tuple[str, ...], tuple[str, ...], tuple[Bound, ...]]:
        """The names, variances and bounds of the type parameters *node* declares."""
        names: list[str] = []
        variances: list[str] = []
        bounds: list[Bound] = []
        for child in node.children:
            if child.type == "type_parameter_list":
                for param in child.children:
                    if param.type == "type_parameter":
                        names.append(self.text(param.child_by_field_name("name")))
                        way = next((c.type for c in param.children if c.type in ("in", "out")), "")
                        variances.append(way)
            elif child.type == "type_parameter_constraints_clause":
                owner = next(c for c in child.children if c.type == "identifier")
                for bound in child.children:
                    if bound.type != "type_parameter_constraint":
                        continue
                    written = bound.child_by_field_name("type")
                    if written is not None:
                        bounds.append(Bound(self.text(owner), self.type(written)))
                    elif self.text(bound) == "struct":
                        bounds.append(Bound(self.text(owner), framework_type("ValueType")))
        return tuple(names), tuple(variances), tuple(bounds)

    def parameters(self, node: Any) -> tuple[Param, ...]:
        if node is None:
            return ()
        read: list[Param] = []
        for at, child in enumerate(node.children):
            if child.type == "parameter":
                name = child.child_by_field_name("name")
                words = [self.text(c) for c in child.children if c.type == "modifier"]
                mode = next((_PARAMETER_MODES[w] for w in words if w in _PARAMETER_MODES), None)
                optional = any(c.type == "=" for c in child.children)
                read.append(
                    Param(
                        self.text(name) if name is not None else "_",
                        self.type(child.child_by_field_name("type")),
                        mode,
                        # C# takes only a constant here, which calls nothing.
                        ("null",) if optional else None,
                    )
                )
            elif child.type == "params" or self._is_params(child):
                # The grammar leaves a ``params`` array as loose tokens of the list.
                rest = [c for c in node.children[at + 1 :] if c.is_named and c.type not in _SKIPPED]
                if len(rest) >= 2:
                    read.append(Param(self.text(rest[-1]), self.type(rest[0]), REST))
                break
        return tuple(read)

    def _is_params(self, node: Any) -> bool:
        return node.type == "modifier" and self.text(node) == "params"


def _named(node: Any) -> list[Any]:
    """The children that stand for something."""
    return [
        child
        for child in node.children
        if (child.is_named or child.type in ("this", "base")) and child.type not in _SKIPPED
    ]


def initial_value(declarator: Any) -> Any:
    """The node a variable declarator starts from, or None."""
    children = declarator.children
    for at, child in enumerate(children[:-1]):
        if child.type == "=":
            return children[at + 1]
    return None


def _ends(block: Any) -> str | None:
    """How a block ends: "value" when it returns one, "never" when it always throws."""
    pending = [block]
    while pending:
        node = pending.pop()
        if node.type == "return_statement":
            return "value" if _named(node) else None
        if node.type not in _NESTED_FUNCTIONS:
            pending.extend(node.children)
    inside = _named(block)
    return "never" if inside and inside[-1].type == "throw_statement" else None


def _implied_name(value: Expr) -> str | None:
    """The name ``new { order.Id }`` and ``(order.Id, 1)`` give an element."""
    if value is None:
        return None
    return value[1] if value[0] == "name" else value[2] if value[0] == "member" else None


#: The types an integer can have, first fit: its end, and the suffixes it may have.
_INTEGERS = (
    ("Int32", 1 << 31, ""),
    ("UInt32", 1 << 32, "u"),
    ("Int64", 1 << 63, "l"),
)


class BodyReader(ChainReader, SyntaxReader):
    """Reads the expressions and statements of one member."""

    CALL = "invocation_expression"
    LINKS = frozenset(
        {
            *("invocation_expression", "member_access_expression", "element_access_expression"),
            *("conditional_access_expression", "postfix_unary_expression"),
        }
    )

    def __init__(self, source: bytes) -> None:
        super().__init__(source)
        self.sites: list[tuple[int, int]] = []
        self._depth = 0

    def _site(self, name: Any) -> int:
        self.sites.append((name.start_byte, name.start_point[0] + 1))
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
        reader: Callable[[Any], Expr] | None = getattr(self, f"_{node.type}", None)
        if reader is not None:
            return reader(node)
        if node.type in _LITERALS:
            return ("lit", framework_type(_LITERALS[node.type]))
        children = _named(node)
        if len(children) == 1 and (node.type in _WRAPPERS or node.type.endswith("_statement")):
            return self.read(children[0])
        return ("seq", tuple(e for e in map(self.read, children) if e not in _NOTHING))

    def _all(self, nodes: list[Any]) -> tuple[Expr, ...]:
        return tuple(map(self.read, nodes))

    # -- Names -------------------------------------------------------------

    def _simple(self, node: Any, called: bool = False) -> tuple[str, tuple[TRef, ...], int | None]:
        """A simple name, its type arguments and, when it is called, its site."""
        head = node.children[0] if node.type == "generic_name" else node
        arguments = self.type_arguments(node) if head is not node else ()
        return self.text(head), arguments, self._site(head) if called else None

    def _identifier(self, node: Any) -> Expr:
        return ("name", *self._simple(node))

    _generic_name = _identifier

    def _alias_qualified_name(self, node: Any) -> Expr:
        return self.read(node.child_by_field_name("name"))

    def _qualified_name(self, node: Any) -> Expr:
        qualifier = self.read(node.child_by_field_name("qualifier"))
        return ("member", qualifier, *self._simple(node.child_by_field_name("name")))

    def _member_access_expression(self, node: Any, called: bool = False) -> Expr:
        receiver = self.read(node.child_by_field_name("expression"))
        return ("member", receiver, *self._simple(node.child_by_field_name("name"), called))

    def _conditional_access_expression(self, node: Any) -> Expr:
        receiver = self.read(node.child_by_field_name("condition"))
        return self._bound_to(receiver, node.children[-1])

    def _bound_to(self, receiver: Expr, node: Any, called: bool = False) -> Expr:
        """What follows a ``?.``, read on *receiver*."""
        field = node.child_by_field_name
        match node.type:
            case "member_binding_expression":
                return ("member", receiver, *self._simple(field("name"), called))
            case "element_binding_expression":
                return ("index", receiver, self._arguments(node))
            case "invocation_expression":
                callee = self._bound_to(receiver, field("function"), called=True)
                return ("call", callee, self._arguments(field("arguments")))
            case "member_access_expression":
                inner = self._bound_to(receiver, field("expression"))
                return ("member", inner, *self._simple(field("name"), called))
            case "element_access_expression":
                inner = self._bound_to(receiver, field("expression"))
                return ("index", inner, self._arguments(field("subscript")))
            case "conditional_access_expression":
                inner = self._bound_to(receiver, field("condition"))
                return self._bound_to(inner, node.children[-1], called)
        return ("seq", (receiver, self.read(node)))

    def _this(self, _node: Any) -> Expr:
        return ("this",)

    def _base(self, _node: Any) -> Expr:
        return ("base",)

    def _predefined_type(self, node: Any) -> Expr:
        return ("type", self.type(node))

    _nullable_type = _array_type = _predefined_type

    # -- Calls -------------------------------------------------------------

    def _arguments(self, node: Any) -> tuple[tuple[str | None, str | None, Expr], ...]:
        read = []
        for argument in node.children if node is not None else ():
            if argument.type != "argument":
                continue
            name = argument.child_by_field_name("name")
            mode = next((c.type for c in argument.children if c.type in ("out", "ref", "in")), None)
            values = [c for c in _named(argument) if c != name]
            if values:
                label = self.text(name) if name is not None else None
                read.append((label, mode, self.read(values[-1])))
        return tuple(read)

    def _callee(self, node: Any) -> Expr:
        if node.type in ("identifier", "generic_name"):
            return ("name", *self._simple(node, called=True))
        if node.type == "member_access_expression":
            return self._member_access_expression(node, called=True)
        if node.type == "conditional_access_expression":
            receiver = self.read(node.child_by_field_name("condition"))
            return self._bound_to(receiver, node.children[-1], called=True)
        return self.read(node)

    def _invocation_expression(self, node: Any) -> Expr:
        return self.chained(node)

    def one_call(self, node: Any) -> Expr:
        function = node.child_by_field_name("function")
        if function.type == "identifier" and self.text(function) == "nameof":
            return ("lit", _STRING)
        callee = self._callee(function)
        return ("call", callee, self._arguments(node.child_by_field_name("arguments")))

    def _element_access_expression(self, node: Any) -> Expr:
        receiver = self.read(node.child_by_field_name("expression"))
        return ("index", receiver, self._arguments(node.child_by_field_name("subscript")))

    def _object_creation_expression(self, node: Any) -> Expr:
        written = node.child_by_field_name("type")
        name = written
        while name.type in ("qualified_name", "alias_qualified_name", "nullable_type"):
            name = name.child_by_field_name("type" if name.type == "nullable_type" else "name")
        site = self._site(name.children[0] if name.type == "generic_name" else name)
        arguments = self._arguments(node.child_by_field_name("arguments"))
        fields = self.read(node.child_by_field_name("initializer"))
        return ("new", self.type(written), arguments, fields, site)

    def _implicit_object_creation_expression(self, node: Any) -> Expr:
        arguments = next((c for c in node.children if c.type == "argument_list"), None)
        fields = next((c for c in node.children if c.type == "initializer_expression"), None)
        return ("new", None, self._arguments(arguments), self.read(fields), self._site(node))

    def constructor_call(self, keyword: Any, arguments: Any) -> Expr:
        """``: base(...)`` or ``: this(...)``."""
        which = "this" if keyword.type == "this" else "base"
        return ("construct", which, self._arguments(arguments), self._site(keyword))

    # -- Values ------------------------------------------------------------

    def _integer_literal(self, node: Any) -> Expr:
        written = self.text(node).lower().replace("_", "")
        digits = written.rstrip("ul")
        base = {"0x": 16, "0b": 2}.get(digits[:2], 10)
        value, suffix = int(digits, base), written[len(digits) :]
        for name, size, needs in _INTEGERS:
            if value < size and set(suffix) <= set(needs):
                return ("lit", framework_type(name), value)
        return ("lit", framework_type("UInt64"), value)

    def _real_literal(self, node: Any) -> Expr:
        kinds = {"f": "Single", "m": "Decimal"}
        return ("lit", framework_type(kinds.get(self.text(node).lower()[-1], "Double")))

    def _null_literal(self, _node: Any) -> Expr:
        return ("null",)

    def _typeof_expression(self, _node: Any) -> Expr:
        return ("lit", _TYPE)

    def _sizeof_expression(self, _node: Any) -> Expr:
        return ("lit", _INT)

    def _default_expression(self, node: Any) -> Expr:
        written = node.child_by_field_name("type")
        return ("default", self.type(written)) if written is not None else ("null",)

    def _interpolated_string_expression(self, node: Any) -> Expr:
        inside = [
            child
            for part in _named(node)
            if part.type == "interpolation"
            for child in _named(part)
            if not child.type.startswith("interpolation_")
        ]
        return ("typed", self._all(inside), _STRING)

    def _initializer_expression(self, node: Any) -> Expr:
        return ("fields", self._all(_named(node)))

    def _anonymous_object_creation_expression(self, node: Any) -> Expr:
        names: list[str | None] = []
        values: list[Expr] = []
        part: list[Any] = []
        for child in node.children:
            if child.type not in ("new", "{", "}", ",", "comment"):
                part.append(child)
            elif part and child.type in (",", "}"):
                value = self.read(part[-1])
                named = len(part) > 1 and part[1].type == "="
                names.append(self.text(part[0]) if named else _implied_name(value))
                values.append(value)
                part = []
        return ("tuple", tuple(values), tuple(names))

    def _tuple_expression(self, node: Any) -> Expr:
        held = self._arguments(node)
        names = tuple(name or _implied_name(value) for name, _, value in held)
        return ("tuple", tuple(value for _, _, value in held), names)

    def _with_expression(self, node: Any) -> Expr:
        value, *changes = _named(node)
        return ("with", self.read(value), self._all(changes))

    def _array_creation_expression(self, node: Any) -> Expr:
        written = self.type(node.child_by_field_name("type"))
        return ("array", written, self._elements(node))

    def _implicit_array_creation_expression(self, node: Any) -> Expr:
        return ("array", None, self._elements(node))

    def _elements(self, node: Any) -> tuple[Expr, ...]:
        filled = next((c for c in node.children if c.type == "initializer_expression"), None)
        return self._all(_named(filled)) if filled is not None else ()

    def _collection_expression(self, node: Any) -> Expr:
        read = []
        for element in _named(node):
            inner = element
            while inner.type in ("collection_element", "expression_element") and _named(inner):
                inner = _named(inner)[0]
            spread = inner.type == "spread_element"
            read.append((spread, self.read(_named(inner)[0] if spread else inner)))
        return ("list", tuple(read))

    def _binary_expression(self, node: Any) -> Expr:
        field = node.child_by_field_name
        operator = self.text(field("operator"))
        return ("binary", operator, self.read(field("left")), self.read(field("right")))

    def _conditional_expression(self, node: Any) -> Expr:
        field = node.child_by_field_name
        test = self.read(field("condition"))
        return ("choice", test, (self.read(field("consequence")), self.read(field("alternative"))))

    def _cast_expression(self, node: Any) -> Expr:
        written = self.type(node.child_by_field_name("type"))
        return ("cast", written, self.read(node.child_by_field_name("value")))

    def _as_expression(self, node: Any) -> Expr:
        written = self.type(node.child_by_field_name("right"))
        return ("cast", written, self.read(node.child_by_field_name("left")))

    def _await_expression(self, node: Any) -> Expr:
        return ("await", self.read(_named(node)[0]))

    def _prefix_unary_expression(self, node: Any) -> Expr:
        value = self.read(_named(node)[0])
        operator = node.children[0].type
        if operator == "!":
            return ("typed", (value,), _BOOL)
        return ("assign", value, None) if operator in ("++", "--") else value

    def _postfix_unary_expression(self, node: Any) -> Expr:
        value = self.read(_named(node)[0])
        return ("assign", value, None) if node.children[-1].type in ("++", "--") else value

    def _assignment_expression(self, node: Any) -> Expr:
        field = node.child_by_field_name
        return ("assign", self.read(field("left")), self.read(field("right")))

    # -- Functions ---------------------------------------------------------

    def _lambda(self, node: Any, params: Any, body: Any) -> Expr:
        block = body.type == "block"
        waits = any(
            self.text(c) == "async" for c in node.children if c.type in ("modifier", "async")
        )
        read: tuple[Any, ...] | None
        if params is not None and params.type in ("implicit_parameter", "identifier"):
            read = plain((Param(self.text(params)),))
        elif params is None and node.type == "anonymous_method_expression":
            read = None  # ``delegate { }`` fits any parameter list
        else:
            read = plain(self.parameters(params))
        return ("lambda", read, self.read(body), block, waits, _ends(body) if block else None)

    def _lambda_expression(self, node: Any) -> Expr:
        field = node.child_by_field_name
        return self._lambda(node, field("parameters"), field("body"))

    def _anonymous_method_expression(self, node: Any) -> Expr:
        body = next(c for c in node.children if c.type == "block")
        return self._lambda(node, node.child_by_field_name("parameters"), body)

    def _local_function_statement(self, node: Any) -> Expr:
        field = node.child_by_field_name
        names, _, bounds = self.type_parameters(node)
        member = Member(
            self.text(field("name")),
            "local",
            self.parameters(field("parameters")),
            names,
            bounds,
            self.type(field("type") or field("returns")),
            self.modifiers(node),
        )
        return ("localfn", plain(member), self.returned(field("body")))

    def returned(self, body: Any) -> Expr:
        """A function's body, an expression one as what it returns."""
        if body is None:
            return None
        read = self.read(body)
        return ("return", read) if body.type == "arrow_expression_clause" else read

    # -- Statements --------------------------------------------------------

    def _block(self, node: Any) -> Expr:
        return ("block", self._all(_named(node)))

    _using_statement = _for_statement = _fixed_statement = _block

    def _variable_declaration(self, node: Any) -> Expr:
        written = self.type(node.child_by_field_name("type"))
        read: list[Expr] = []
        for declarator in node.children:
            if declarator.type != "variable_declarator":
                continue
            value = self.read(initial_value(declarator))
            pattern = next((c for c in declarator.children if c.type in _TUPLE_NAMES), None)
            if pattern is not None:
                read.append(("destructure", self._names(pattern), value))
            else:
                name = declarator.child_by_field_name("name")
                read.append(("bind", self.text(name), written, value))
        return read[0] if len(read) == 1 else ("seq", tuple(read))

    def _names(self, node: Any) -> tuple[Any, ...]:
        read: list[Any] = []
        for child in node.children:
            if child.type == "identifier":
                read.append(self.text(child))
            elif child.type == "discard":
                read.append("_")
            elif child.type in _TUPLE_NAMES:
                read.append(self._names(child))
        return tuple(read)

    def _declaration_expression(self, node: Any) -> Expr:
        name = node.child_by_field_name("name")
        if name is None:
            return None
        if name.type in _TUPLE_NAMES:
            return ("destructure", self._names(name), None)
        return ("outvar", self.text(name), self.type(node.child_by_field_name("type")))

    def _foreach_statement(self, node: Any) -> Expr:
        field = node.child_by_field_name
        left = field("left")
        names = self.text(left) if left.type == "identifier" else self._names(left)
        written = self.type(field("type"))
        return ("foreach", names, written, self.read(field("right")), self.read(field("body")))

    def _return_statement(self, node: Any) -> Expr:
        value = _named(node)
        return ("return", self.read(value[0]) if value else None)

    def _yield_statement(self, node: Any) -> Expr:
        value = _named(node)
        return ("yield", self.read(value[0]) if value else None)

    def _throw_expression(self, node: Any) -> Expr:
        value = _named(node)
        return ("exit", self.read(value[0]) if value else None)

    _throw_statement = _throw_expression

    def _catch_clause(self, node: Any) -> Expr:
        read: list[Expr] = []
        for child in _named(node):
            if child.type != "catch_declaration":
                read.append(self.read(child))
                continue
            name = child.child_by_field_name("name")
            if name is not None:
                written = self.type(child.child_by_field_name("type"))
                read.append(("bind", self.text(name), written, None))
        return ("block", tuple(read))

    # -- Patterns ----------------------------------------------------------

    def _is_expression(self, node: Any) -> Expr:
        return ("typed", (self.read(node.child_by_field_name("left")),), _BOOL)

    def _is_pattern_expression(self, node: Any) -> Expr:
        field = node.child_by_field_name
        return ("typetest", self.read(field("expression")), self._pattern(field("pattern")))

    def _pattern(self, node: Any) -> tuple[Any, ...]:
        field = node.child_by_field_name
        name = field("name")
        label = self.text(name) if name is not None and name.type == "identifier" else None
        match node.type:
            case "declaration_pattern":
                return (label, self.type(field("type")), (), ())
            case "var_pattern":
                held = next((c for c in node.children if c.type == "identifier"), None)
                return (self.text(held) if held is not None else None, None, (), ())
            case "constant_pattern":
                return (None, None, (), self._all(_named(node)))
            case "recursive_pattern":
                return (label, self.type(field("type")), self._subpatterns(node), ())
        inner = [c for c in _named(node) if c.type.endswith("pattern")]
        return (None, None, tuple((None, self._pattern(c)) for c in inner), ())

    def _subpatterns(self, node: Any) -> tuple[tuple[str | None, tuple[Any, ...]], ...]:
        """The parts of ``{ A: p }`` and ``(p, q)``."""
        read: list[tuple[str | None, tuple[Any, ...]]] = []
        for clause in node.children:
            if clause.type not in ("property_pattern_clause", "positional_pattern_clause"):
                continue
            for part in clause.children:
                held = [c for c in part.children if c.is_named] if part.type == "subpattern" else []
                if held:
                    named = clause.type == "property_pattern_clause" and len(held) > 1
                    label = self.text(held[0]) if named else None
                    read.append((label, self._pattern(held[-1])))
        return tuple(read)

    def _switch_expression(self, node: Any) -> Expr:
        subject, *arms = _named(node)
        read = []
        for arm in arms:
            if arm.type == "switch_expression_arm":
                pattern, *guards, value = _named(arm)
                read.append((self._pattern(pattern), self._all(guards), self.read(value)))
        return ("switch", self.read(subject), tuple(read))

    def _switch_statement(self, node: Any) -> Expr:
        read = []
        for section in node.child_by_field_name("body").children:
            if section.type != "switch_section":
                continue
            inside = _named(section)
            patterns = [c for c in inside if c.type.endswith("pattern")]
            rest = [c for c in inside if c not in patterns]
            tested = tuple((None, self._pattern(c)) for c in patterns)
            pattern = tested[0][1] if len(tested) == 1 else (None, None, tested, ())
            read.append((pattern, (), ("block", self._all(rest))))
        return ("switch", self.read(node.child_by_field_name("value")), tuple(read))

    # -- Queries -----------------------------------------------------------

    def _query_expression(self, node: Any) -> Expr:
        read: list[tuple[str, str | None, TRef, tuple[Expr, ...]]] = []
        for clause in node.children:
            if not clause.is_named:
                continue
            inside = _named(clause)
            match clause.type:
                case "from_clause":
                    name = self.text(clause.child_by_field_name("name"))
                    written = self.type(clause.child_by_field_name("type"))
                    read.append(("from", name, written, (self.read(inside[-1]),)))
                case "let_clause":
                    read.append(("let", self.text(inside[0]), None, (self.read(inside[-1]),)))
                case "join_clause":
                    name = self.text(next(c for c in inside if c.type == "identifier"))
                    into = [c for c in inside if c.type == "join_into_clause"]
                    rest = [c for c in inside[1:] if c not in into]
                    read.append(("join", name, None, self._all(rest)))
                    read += [("into", self.text(_named(c)[0]), None, ()) for c in into]
                case "select_clause" | "group_clause":
                    keyword = clause.type.removesuffix("_clause")
                    read.append((keyword, None, None, self._all(inside)))
                case "identifier":
                    read.append(("into", self.text(clause), None, ()))
                case _:
                    read.append(("where", None, None, self._all(inside)))
        return ("query", tuple(read))
