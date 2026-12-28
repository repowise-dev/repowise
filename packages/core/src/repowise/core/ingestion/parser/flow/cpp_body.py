"""C++ statements and expressions as type-engine facts.

A name is the ``("n", ...)`` reference it writes (:mod:`.cpp_syntax`), as only the types
in reach tell a function from a type::

    ("name", TRef, site)            ("call", callee, args)
    ("chain", expr, links)          ``a.b(x)->c``: (arrow, TRef, site, args or None) for each
    ("make", TRef, args, braces, site)
    ("lit", word)  ("zero",)        ("str", word)  ("null",)  ("this",)
    ("cast", TRef, expr)            ("new", TRef, args or None, is array, site)
    ("var", name, TRef, init, site) init: None, or (how, args), *how* one of ``( { =``
    ("bindings", names, TRef, expr) ("range", variable, expr, body)
    ("un", op, expr)                ("bin", first, ((op, expr), ...))
    ("assign", op, target, value)   ("cond", ((test, then), ...), other)
    ("item", expr, args)            ("list", exprs)  ("pack", expr)
    ("block", exprs)  ("seq", exprs)  ("last", exprs)   the last one's value
    ("lambda", params, ret, captures, body)             ("return", expr)
    ("local", name, space)          a type declared in the body
    ("alias", name, tparams, TRef)  ("using", TRef)     ("usens", TRef)
    ("init", TRef, args, braces, site)                  a base or field of a constructor
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from typing import Any

from ...models import CallSite
from ...type_engine.facts import Bound, Expr, TRef, plain
from ..calls import _cpp_reads_as_comparison
from .cpp_syntax import SPECIFIERS, Declared, SyntaxReader, child_of, final, first, text, unscoped
from .symbols import SymbolIds

#: A deeper expression is not read, so that the lowering stays inside Python's own limit.
_MAX_DEPTH = 90
_CASTS = frozenset({"static_cast", "reinterpret_cast", "const_cast", "dynamic_cast"})
_NAMES = frozenset(
    {"identifier", "qualified_identifier", "template_function", "field_identifier", "operator_name"}
    | {"type_identifier", "template_type", "dependent_name", "namespace_identifier"}
)
_CHARS = {"L": "wchar_t", "u": "char16_t", "U": "char32_t", "u8": "char8_t"}
_SUFFIXES = {"s": "string", "sv": "string_view"}
_SKIPPED = frozenset(
    {"comment", "break_statement", "continue_statement", "goto_statement", "attribute_declaration"}
    | {"attribute_specifier", "access_specifier", "statement_identifier", "preproc_include"}
    | {"preproc_directive"}
    | {"gnu_asm_expression", "literal_suffix", "string_content"}
)
#: What the compiler puts in place of a name.
_PREDEFINED: dict[Any, Expr] = {
    **dict.fromkeys(("__func__", "__FUNCTION__", "__PRETTY_FUNCTION__", "__FILE__"), ("str", "char")),
    **dict.fromkeys(("__LINE__", "__COUNTER__"), ("lit", "int")),
}
_INTEGERS = {"l": "long", "ll": "long long", "z": "long"}
#: Forms no name is called in.
_PLAIN = frozenset({"lit", "zero", "str", "null", "this", "local"})


_NUMBER_RE = re.compile(r"[-+]?(?!0$)(\d[\w.']*)")
_TEXT_RE = re.compile(r'"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'')
_BRACES_RE = re.compile(r"\{[^{}]*\}")
_VARIABLE_RE = re.compile(
    r"(?:static\s+)?(const\s+)?([A-Za-z_]\w*(?:::[A-Za-z_]\w*)*)(?:\s+|(?=[*&]))([*&\s]*)([A-Za-z_]\w*)\s*(?:=.*|\(.*\))?",
    re.DOTALL,
)
_PRIMITIVES = frozenset({"bool", "char", "double", "float", "int", "long", "short"})
#: Words that stand ahead of a name and are no type, or a type nobody can tell from the text.
_NO_TYPES = frozenset(
    {"auto", "break", "case", "class", "continue", "delete", "do", "else", "enum", "extern", "goto", "if"}
    | {"namespace", "new", "return", "signed", "struct", "template", "throw", "typedef", "typename"}
    | {"union", "unsigned", "using", "void"}
)
_MADE_RE = re.compile(r"(?:::)?([A-Za-z_]\w*(?:::[A-Za-z_]\w*)*)\s*\{.*\}", re.DOTALL)


def _number_type(written: str) -> str:
    written = written.lower().replace("'", "")
    if "p" in written or (not written.startswith("0x") and any(c in written for c in ".e")):
        return {"f": "float", "l": "long double"}.get(written[-1], "double")
    suffix = written[len(written.rstrip("ulz")) :]
    word = _INTEGERS.get(suffix.replace("u", ""), "int")
    return f"unsigned {word}" if "u" in suffix else word


def macro_value(value: str) -> TRef:
    """The type of what a macro without parameters stands for, where its text shows it:
    a number, a text or ``A::B{..}``. A zero may be a null pointer."""
    value = value.replace("\\\n", " ").strip()
    while value.startswith("(") and value.endswith(")") and ")" not in value[:-1]:
        value = value[1:-1].strip()
    if number := _NUMBER_RE.fullmatch(value):
        return ("prim", _number_type(number[1]))
    if value.startswith('"') and value.endswith('"'):
        return ("arr", ("const", ("prim", "char")))
    made = _MADE_RE.fullmatch(value)
    return _named(made[1]) if made is not None else None


def _named(path: str) -> TRef:
    """``A::B`` as a reference."""
    if path in _PRIMITIVES:
        return ("prim", path)
    ref: TRef = None
    for word in path.split("::"):
        ref = ("n", word, None, ref)
    return ref


def _marked(ref: TRef, fixed: bool, marks: str) -> TRef:
    """*ref* with the ``const`` ahead of it and the ``*`` and ``&`` behind."""
    ref = ("const", ref) if fixed else ref
    for mark in "".join(marks.split()):
        ref = ("arr", ref) if mark == "*" else ("ref", ref, "&")
    return ref


def macro_variables(value: str, params: Collection[str]) -> tuple[Bound, ...]:
    """The variables that a macro with the text *value* declares where it stands as a
    statement, and without a name the macros that stand so in it. *params*: its own."""
    if ";" not in value and "=" not in value:
        return ()
    found = []
    # What is in braces stays in there, and a text has no name.
    value, inner = _TEXT_RE.sub('""', value.replace("\\\n", " ").replace("\\\r\n", " ")), 1
    while inner:
        value, inner = _BRACES_RE.subn(";", value)
    for part in value.split(";"):
        if made := _VARIABLE_RE.fullmatch(part.strip()):
            fixed, path, marks, name = made.groups()
            if name in params or path in params or path.split("::")[0] in _NO_TYPES:
                continue
            found.append(Bound(name, _marked(_named(path), bool(fixed), marks)))
        elif part.strip().isidentifier() and part.strip() not in _NO_TYPES | set(params):
            found.append(Bound("", ("n", part.strip(), None, None)))
    return tuple(found)


def shows_nothing(expr: Expr) -> bool:
    """Whether *expr* can hold no call."""
    return expr is None or expr[0] in _PLAIN


#: What an argument looks like where it reads as a parameter: ``a``, ``a(b)``, ``a[b]``.
_ARGUMENT_SHAPES = (None, "abstract_function_declarator", "abstract_array_declarator")


class BodyReader(SyntaxReader):
    def __init__(self, ids: SymbolIds) -> None:
        self.ids = ids
        #: The sites of the body being read, None for an expression kept in the header.
        self.sites: list[tuple[int, int]] | None = None
        #: The symbol of the function whose body is read, None outside of one.
        self.caller: str | None = None
        self._depth = 0
        #: Where the names stand that have a site.
        self.read: set[int] = set()

    def site(
        self, node: Any, args: int | None = None, how: str = "call", at: Any = None
    ) -> int | None:
        """The number of the site at the name *node*; its call where no query found it.
        *at*: where it is placed, if not at the name."""
        if node is None or self.sites is None:
            return None
        placed = at if at is not None else node
        start, line = placed.start_byte, int(placed.start_point[0]) + 1
        call = self.ids.called.get(start)
        if call is None and how != "name":
            call = self.ids.called[start] = CallSite(
                text(node), None, self.ids.around(placed), line, args,
                start_byte=start, is_construction=how == "make",
            )  # fmt: skip
            self.ids.calls.append(call)
        if call is not None and self.caller is not None:
            # Two functions can share a line: only the body tells them apart.
            call.caller_symbol_id = self.caller
        self.read.add(start)
        self.sites.append((start, line))
        return len(self.sites) - 1

    # -- Reading ---------------------------------------------------------------

    def expression(self, node: Any) -> Expr:
        if node is None or node.type in _SKIPPED:
            return None
        if self._depth > _MAX_DEPTH:
            return None
        self._depth += 1
        try:
            read = _READERS.get(node.type)
            if read is not None:
                made: Expr = read(self, node)
                return made
            return _seq(self.each(node.named_children))
        finally:
            self._depth -= 1

    def each(self, nodes: Iterable[Any]) -> list[Expr]:
        return [e for e in map(self.expression, nodes) if e is not None]

    def values(self, node: Any) -> tuple[Expr, ...]:
        """The arguments in the parentheses or braces *node*. One of unknown value is None."""
        if node is None:
            return ()
        # Braces may hold a table of functions.
        read = self._reference if node.type == "initializer_list" else self.expression
        return tuple([read(c) for c in node.named_children if c.type != "comment"])

    # -- Values ----------------------------------------------------------------

    def _name(self, node: Any) -> Expr:
        ref = self.ref(node)
        known = _PREDEFINED.get(ref[1]) if ref is not None else None
        return known or ("name", ref, None)

    def _reference(self, node: Any) -> Expr:
        """A bare name in a place where a function may be handed over."""
        if node is not None and node.type == "identifier":
            return ("name", self.ref(node), self.site(node, how="name"))
        return self.expression(node)

    def _number(self, node: Any) -> Expr:
        written = text(node)
        return ("zero",) if written == "0" else ("lit", _number_type(written))

    def _char(self, node: Any) -> Expr:
        return ("lit", _CHARS.get(text(node).partition("'")[0], "char"))

    def _string(self, node: Any) -> Expr:
        if node.type == "concatenated_string":
            node = child_of(node, "string_literal", "raw_string_literal") or node
        return ("str", _CHARS.get(text(node).partition('"')[0].rstrip("R"), "char"))

    def _suffixed(self, node: Any) -> Expr:
        """``"text"s``, ``"text"sv`` and a call of ``operator""_x``."""
        suffix = text(child_of(node, "literal_suffix"))
        is_text = child_of(node, "string_literal", "raw_string_literal") is not None
        if suffix.startswith("_"):
            args: tuple[Expr, ...] = (("lit", "unsigned long long"),)
            if is_text:
                args = (("str", "char"), ("lit", "unsigned long"))
            return ("call", ("name", ("n", f'operator""{suffix}', None, None), None), args)
        made = _SUFFIXES.get(suffix)
        if made is None or not is_text:
            return ("seq", ())
        return ("cast", ("n", made, None, ("n", "std", None, None)), None)

    def _define(self, node: Any) -> Expr:
        self.directive(node)
        return None

    def _parenthesized(self, node: Any) -> Expr:
        return self.expression(first(node))

    def _binary(self, node: Any) -> Expr:
        rest: list[tuple[str, Expr]] = []
        while node.type == "binary_expression":
            op = node.child_by_field_name("operator")
            rest.append((text(op), self.expression(node.child_by_field_name("right"))))
            node = node.child_by_field_name("left")
        # Sites are numbered in any order: only the walk needs the order of the operands.
        first = self.expression(node)
        return ("bin", first, tuple(reversed(rest)))

    def _unary(self, node: Any) -> Expr:
        op = node.child_by_field_name("operator")
        return ("un", text(op), self.expression(node.child_by_field_name("argument")))

    def _assignment(self, node: Any) -> Expr:
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        given = self._reference if left is not None and left.type == "field_expression" else self.expression
        op = text(node.child_by_field_name("operator"))
        return ("assign", op, self.expression(left), given(right))

    def _conditional(self, node: Any) -> Expr:
        arms: list[tuple[Expr, Expr]] = []
        while node is not None and node.type == "conditional_expression":
            field = node.child_by_field_name
            arms.append((self.expression(field("condition")), self.expression(field("consequence"))))
            node = field("alternative")
        return ("cond", tuple(arms), self.expression(node))

    def _comma(self, node: Any) -> Expr:
        read: list[Expr] = []
        while node is not None and node.type == "comma_expression":
            read.append(self.expression(node.child_by_field_name("left")))
            node = node.child_by_field_name("right")
        return ("last", (*read, self.expression(node)))

    def _item(self, node: Any) -> Expr:
        field = node.child_by_field_name
        return ("item", self.expression(field("argument")), self.values(field("indices")))

    def _list(self, node: Any) -> Expr:
        return ("list", tuple([self._reference(c) for c in node.named_children if c.type != "comment"]))

    def _pair(self, node: Any) -> Expr:
        return self._reference(node.child_by_field_name("value"))

    def _pack(self, node: Any) -> Expr:
        return ("pack", self.expression(first(node)))

    def _sizeof(self, node: Any) -> Expr:
        value = node.child_by_field_name("value")
        inner = self.expression(value) if value is not None else None
        size = ("lit", "unsigned long")
        return size if shows_nothing(inner) else ("last", (inner, size))

    def _cast(self, node: Any) -> Expr:
        field = node.child_by_field_name
        return ("cast", self.descriptor(field("type")), self.expression(field("value")))

    def _new(self, node: Any) -> Expr:
        field = node.child_by_field_name
        written, given = field("type"), field("arguments")
        before = self.values(field("placement"))
        args = self.values(given) if given is not None else None
        length = field("declarator")
        # The values of an array are one element each, for whatever constructor takes one.
        one = given is not None and length is None
        site = self.site(self.last(written), len(args or ()), "make") if one else None
        made: Expr = ("new", self.type(written), args, length is not None, site)
        extra = [e for e in (*before, self.expression(length)) if not shows_nothing(e)]
        return ("last", (*extra, made)) if extra else made

    def _literal(self, node: Any) -> Expr:
        """``T{..}``."""
        field = node.child_by_field_name
        written = field("type")
        args = self.values(field("value"))
        site = None
        # ``(T){..}`` fills the fields in, it runs no constructor of its own.
        if written is not None and written.type not in ("primitive_type", "sized_type_specifier", "type_descriptor"):
            site = self.site(self.last(written), len(args), "make")
        return ("make", self.type(written), args, True, site)

    def _lambda(self, node: Any) -> Expr:
        field = node.child_by_field_name
        captured = tuple(
            (text(c.child_by_field_name("left")).lstrip("&"), self.expression(c.child_by_field_name("right")))
            for c in (field("captures").named_children if field("captures") is not None else ())
            if c.type == "lambda_capture_initializer"
        )
        declarator = field("declarator")
        params: Any = ()
        ret = None
        if declarator is not None:
            params = plain(self.parameters(declarator.child_by_field_name("parameters")))
            ret = self._returned(declarator, None)
        return ("lambda", params, ret, captured, self.expression(field("body")))

    # -- Calls -----------------------------------------------------------------

    def _chain(self, node: Any) -> Expr:
        """``a.b(x)->c``, in a loop: a builder has as many calls in one chain as it likes."""
        links: list[tuple[bool, TRef, int | None, tuple[Expr, ...] | None]] = []
        while node is not None:
            args = None
            accessed = node
            if node.type == "call_expression":
                accessed = unscoped(node.child_by_field_name("function"))
                args = self.values(node.child_by_field_name("arguments"))
            if accessed is None or accessed.type != "field_expression":
                break
            named = accessed.child_by_field_name("field")
            if named is not None and named.type == "destructor_name":
                named = None
            site = self.site(self.last(named), len(args)) if args is not None else None
            links.append((any(c.type == "->" for c in accessed.children), self.ref(named), site, args))
            node = accessed.child_by_field_name("argument")
        return ("chain", self.expression(node), tuple(reversed(links)))

    def _call(self, node: Any) -> Expr:
        field = node.child_by_field_name
        called, given = field("function"), field("arguments")
        if called is None:
            return _seq(self.each(node.named_children))
        called = unscoped(called)
        kind = called.type
        listed = [c for c in given.named_children if c.type != "comment"] if given is not None else []
        if kind in ("primitive_type", "sized_type_specifier"):
            return ("cast", self.type(called), _seq(list(map(self.expression, listed))))
        if kind == "template_function":
            name = field("function").child_by_field_name("name")
            if text(name) in _CASTS:
                wanted = self.arguments(called.child_by_field_name("arguments"))
                value = self.expression(listed[0]) if listed else None
                return ("cast", wanted[0] if wanted else None, value)
        if kind == "field_expression":
            return self._chain(node)
        if kind in _NAMES:
            registers = kind == "identifier" and text(called).isupper()
            read = self._reference if registers else self.expression
            site = None if _compares(called) else self.site(self.last(called), len(listed))
            return ("call", ("name", self.ref(called), site), tuple(map(read, listed)))
        return ("call", self.expression(called), tuple(map(self.expression, listed)))

    # -- Statements ------------------------------------------------------------

    def _block(self, node: Any) -> Expr:
        held = node.named_children
        ends = next((i for i, child in enumerate(held) if _is_function(child)), len(held))
        read = self.each(held[:ends])
        if ends < len(held):
            self.outside(held[ends:])
        return ("block", tuple(read)) if read else None

    def directive(self, node: Any) -> None:
        """Read a ``#define`` or an ``#undef`` that stands in a body."""
        raise NotImplementedError

    def outside(self, nodes: list[Any]) -> None:
        """Read *nodes*, which the parser put into a body, where they belong."""
        raise NotImplementedError

    def _if(self, node: Any) -> Expr:
        """All arms of an ``else if`` ladder as one block, where the later ones see the
        variables of the earlier conditions, too."""
        read: list[Expr] = []
        while node is not None and node.type == "if_statement":
            otherwise = node.child_by_field_name("alternative")
            read += self.each(c for c in node.named_children if c != otherwise)
            node = first(otherwise) if otherwise is not None else None
        read += self.each((node,))
        return ("block", tuple(read)) if read else None

    def _return(self, node: Any) -> Expr:
        return ("return", self.expression(first(node)))

    def _condition(self, node: Any) -> Expr:
        return _seq(self.each(node.named_children))

    def _range(self, node: Any) -> Expr:
        field = node.child_by_field_name
        first = self.expression(field("initializer"))
        over = self.expression(field("right"))
        variable = self._variable(self.based(node), field("declarator"), None)
        loop: Expr = ("range", variable, over, self.expression(field("body")))
        return ("block", (first, loop)) if first is not None else loop

    def _catch(self, node: Any) -> Expr:
        params = self.parameters(node.child_by_field_name("parameters"))
        caught = [("var", p.name, p.type, None, None) for p in params if p.name]
        body = self.expression(node.child_by_field_name("body"))
        return ("block", (*caught, body)) if body is not None else None

    def _statement(self, node: Any) -> Expr:
        """A statement with variables of its own."""
        read = self.each(node.named_children)
        return ("block", tuple(read)) if read else None

    # -- Declarations ----------------------------------------------------------

    def declaration(self, node: Any) -> Expr:
        base = self.based(node)
        made: list[Expr] = []
        written = node.child_by_field_name("type")
        if written is not None and written.type in SPECIFIERS and base is not None:
            named = base[1] if base[0] == "const" else base
            if named is not None and named[0] == "local":
                made.append(named)
        for i, declarator in enumerate(node.children_by_field_name("declarator")):
            made.append(self._variable(base, declarator, node, written, i > 0))
        if not made:
            return None
        return _seq(made)

    def _variable(
        self, base: TRef, node: Any, around: Any, written: Any = None, later: bool = False
    ) -> Expr:
        """One variable of a declaration, None where a function is declared. *later*: not
        the first, so the place of the type is taken."""
        made = self.wrapped(base, node)
        init = self._first_value(made, _given(node, around))
        if made.node is None or (made.function is not None and init is None):
            return None
        if made.node.type == "structured_binding_declarator":
            names = tuple(text(c) for c in made.node.named_children)
            return ("bindings", names, made.type, init[1][0] if init and init[1] else None)
        site = None
        if init is not None and init[0] != "=" and made.type is base and _names_a_class(written):
            site = self.site(self.last(written), len(init[1]), "make", made.node if later else None)
        return ("var", text(made.node), made.type, init, site)

    def _first_value(self, made: Declared, given: Any) -> Expr:
        """What a variable starts as, with how that is written: ``(``, ``{`` or ``=``."""
        if made.function is not None:
            args = self._as_arguments(made.function)
            return ("(", args) if args is not None and made.node.type == "identifier" else None
        if given is None:
            return None
        how = {"argument_list": "(", "initializer_list": "{"}.get(given.type)
        return (how, self.values(given)) if how else ("=", (self.expression(given),))

    def _as_arguments(self, function: Any) -> tuple[Expr, ...] | None:
        """``T v(a, b)`` reads as a function that takes an *a* and a *b*. The arguments,
        None where it can only be a function."""
        listed = function.child_by_field_name("parameters")
        params = [c for c in listed.named_children if c.type != "comment"] if listed is not None else []
        if not params or child_of(function, "trailing_return_type") is not None:
            return None
        args: list[Expr] = []
        for param in params:
            arg = self._as_argument(param)
            if arg is None:
                return None
            args.append(arg)
        return tuple(args)

    def _as_argument(self, param: Any) -> Expr:
        """The expression that reads as the parameter *param*, None for a real one."""
        written = param.child_by_field_name("type")
        if param.type != "parameter_declaration" or written is None or child_of(param, "type_qualifier"):
            return None
        declarator = param.child_by_field_name("declarator")
        shape = declarator.type if declarator is not None else None
        if written.type not in _NAMES or shape not in _ARGUMENT_SHAPES:
            return None
        if declarator is None:
            return ("name", self.ref(written), None)
        if shape == "abstract_array_declarator":
            index = self.expression(declarator.child_by_field_name("size"))
            return ("item", ("name", self.ref(written), None), (index,))
        inner = self._as_arguments(declarator)
        listed = declarator.child_by_field_name("parameters")
        if inner is None and listed is not None and listed.named_children:
            return None
        inner = inner or ()
        return ("call", ("name", self.ref(written), self.site(self.last(written), len(inner))), inner)

    def _alias(self, node: Any) -> Expr:
        return ("alias", text(node.child_by_field_name("name")), (), self.type(node.child_by_field_name("type")))

    def _typedef(self, node: Any) -> Expr:
        base = self.based(node)
        made: list[Expr] = [base] if base is not None and base[0] == "local" else []
        for declarator in node.children_by_field_name("declarator"):
            one = self.wrapped(base, declarator)
            if one.node is not None:
                made.append(("alias", text(one.node), (), one.type))
        return _seq(made)

    def _using(self, node: Any) -> Expr:
        named = first(node)
        whole = any(c.type == "namespace" for c in node.children)
        return ("usens" if whole else "using", self.ref(named))

    def _namespace_alias(self, node: Any) -> Expr:
        target = final(node)
        return ("alias", text(node.child_by_field_name("name")), (), self.ref(target))

    def _type_alone(self, node: Any) -> Expr:
        """``struct S { };`` in a body."""
        made = self.type(node)
        return made if made is not None and made[0] == "local" else None

    def _macro_loop(self, node: Any) -> Expr:
        """``for_each(x, list) { .. }``: a call with a block, which reads as a function."""
        declarator = node.child_by_field_name("declarator")
        body = self.expression(node.child_by_field_name("body"))
        if node.child_by_field_name("type") is not None or declarator is None:
            return body
        named = declarator.child_by_field_name("declarator")
        if named is None or named.type != "identifier":
            return body
        listed = declarator.child_by_field_name("parameters")
        count = sum(c.type != "comment" for c in listed.named_children) if listed is not None else 0
        called: Expr = ("call", ("name", self.ref(named), self.site(named, count)), ())
        return ("seq", (called, body)) if body is not None else called

    def _template(self, node: Any) -> Expr:
        """A template of a body: only an alias is one, or the parser lost its way."""
        return self.expression(final(node))


def _seq(read: list[Expr]) -> Expr:
    if not read:
        return None
    return read[0] if len(read) == 1 else ("seq", tuple(read))


def _given(node: Any, around: Any) -> Any:
    """The value that the declarator *node* of the declaration *around* is written with."""
    if node is not None and node.type == "init_declarator":
        return node.child_by_field_name("value")
    if node is None or around is None:
        return None
    # ``if (T t = f())`` has the value beside the declarator.
    return around.child_by_field_name("value") or around.child_by_field_name("default_value")


def _names_a_class(written: Any) -> bool:
    """Whether the type *written* may be one that has constructors."""
    plain_types = ("primitive_type", "sized_type_specifier", "placeholder_type_specifier", "decltype")
    return written is not None and written.type not in (*plain_types, *SPECIFIERS)


def _is_function(node: Any) -> bool:
    """Whether *node* defines a function. No body holds one: the parser lost a brace before it."""
    if node.type == "declaration":
        # ``void f() { MACRO() }``: a missing semicolon turns the body into a value.
        node = node.child_by_field_name("declarator")
        return bodied(node) is not None
    if node.type != "function_definition" or node.child_by_field_name("body") is None:
        return False
    function = _declarator_of(node)
    named = function.child_by_field_name("declarator") if function is not None else None
    if named is None or named.type == "qualified_identifier":
        return named is not None
    written = node.child_by_field_name("type")
    # ``MACRO each(x) { }`` is a loop.
    return written is not None and not (written.type == "type_identifier" and text(written).isupper())


def bodied(node: Any) -> Any:
    """The body of the function that the ``init_declarator`` *node* is, None for a variable."""
    value = node.child_by_field_name("value") if node is not None and node.type == "init_declarator" else None
    is_body = value is not None and value.type == "initializer_list" and _declarator_of(node) is not None
    return value if is_body else None


def _declarator_of(node: Any) -> Any:
    """The declarator of a function in *node*, behind ``*`` and ``&``."""
    while node is not None and node.type != "function_declarator":
        inner = node.child_by_field_name("declarator")
        node = final(node) if inner is None and node.type == "reference_declarator" else inner
    return node


def _compares(called: Any) -> bool:
    """Whether ``f<..>(x)`` is ``a < b > (c)``."""
    return called.type == "template_function" and _cpp_reads_as_comparison(first(called))


_READERS: dict[str, Any] = {
    "identifier": BodyReader._name,
    "field_identifier": BodyReader._name,
    "type_identifier": BodyReader._name,
    "qualified_identifier": BodyReader._name,
    "template_function": BodyReader._name,
    "template_type": BodyReader._name,
    "dependent_name": BodyReader._name,
    "this": lambda _self, _node: ("this",),
    "true": lambda _self, _node: ("lit", "bool"),
    "false": lambda _self, _node: ("lit", "bool"),
    "null": lambda _self, _node: ("null",),
    "nullptr": lambda _self, _node: ("null",),
    "number_literal": BodyReader._number,
    "char_literal": BodyReader._char,
    "string_literal": BodyReader._string,
    "raw_string_literal": BodyReader._string,
    "concatenated_string": BodyReader._string,
    "user_defined_literal": BodyReader._suffixed,
    "preproc_def": BodyReader._define,
    "preproc_function_def": BodyReader._define,
    "preproc_call": BodyReader._define,
    "parenthesized_expression": BodyReader._parenthesized,
    "binary_expression": BodyReader._binary,
    "unary_expression": BodyReader._unary,
    "pointer_expression": BodyReader._unary,
    "update_expression": BodyReader._unary,
    "assignment_expression": BodyReader._assignment,
    "conditional_expression": BodyReader._conditional,
    "comma_expression": BodyReader._comma,
    "subscript_expression": BodyReader._item,
    "initializer_list": BodyReader._list,
    "initializer_pair": BodyReader._pair,
    "parameter_pack_expansion": BodyReader._pack,
    "sizeof_expression": BodyReader._sizeof,
    "alignof_expression": lambda _self, _node: ("lit", "unsigned long"),
    "cast_expression": BodyReader._cast,
    "new_expression": BodyReader._new,
    "compound_literal_expression": BodyReader._literal,
    "lambda_expression": BodyReader._lambda,
    "field_expression": BodyReader._chain,
    "call_expression": BodyReader._call,
    "compound_statement": BodyReader._block,
    "return_statement": BodyReader._return,
    "co_return_statement": BodyReader._return,
    "if_statement": BodyReader._if,
    "while_statement": BodyReader._statement,
    "for_statement": BodyReader._statement,
    "switch_statement": BodyReader._statement,
    "for_range_loop": BodyReader._range,
    "catch_clause": BodyReader._catch,
    "declaration": BodyReader.declaration,
    "alias_declaration": BodyReader._alias,
    "type_definition": BodyReader._typedef,
    "using_declaration": BodyReader._using,
    "namespace_alias_definition": BodyReader._namespace_alias,
    "function_definition": BodyReader._macro_loop,
    "template_declaration": BodyReader._template,
    **dict.fromkeys(SPECIFIERS, BodyReader._type_alone),
}
