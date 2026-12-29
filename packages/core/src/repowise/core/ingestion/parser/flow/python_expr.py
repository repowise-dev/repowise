"""Python expressions as the forms the engine evaluates (:mod:`...type_engine.languages.python`)."""

from __future__ import annotations

import re
from typing import Any

from tree_sitter import Parser

from ...type_engine.facts import Expr
from ...type_engine.limits import MAX_NESTING
from ..grammars import _get_language
from .chains import DefinedChainReader
from .definitions import State, Unit, ref
from .python_scope import Scope

_COMPREHENSIONS = {
    "list_comprehension": "list",
    "set_comprehension": "set",
    "generator_expression": "generator",
    "dictionary_comprehension": "dict",
}
_LITERALS = {
    "string": "str",
    "concatenated_string": "str",
    "integer": "int",
    "float": "float",
    "true": "bool",
    "false": "bool",
}
#: Nodes whose value is their one child's.
_WRAPPERS = frozenset({"parenthesized_expression", "type", "expression_statement"})
#: Where a name or ``a.b`` is handed over as a value (``queries/python.scm``).
_HANDED_OVER = frozenset(
    {"argument_list", "keyword_argument", "list", "tuple", "set", "pair", "return_statement"}
)
#: A string where a type may stand: ``cast("Foo", x)``, ``List["Foo"]``.
_TYPE_TEXT = re.compile(r"[A-Za-z_][\w.]*(\s*[\[|].*)?", re.DOTALL)


#: The text of a string is kept where it may pick an overload (``Literal["rb"]``) or name
#: something (``__all__``). Any other, a message or a docstring, is None: left out.
_SHORT_TEXT = 24
_NAME_TEXT = re.compile(rb"[\w.-]{1,200}")
#: No index into a tuple has more digits.
_MAX_DIGITS = 9


def text(node: Any) -> str:
    written: str = node.text.decode("utf-8", "replace")
    return written


def named(node: Any) -> list[Any]:
    return [c for c in node.named_children if c.type not in ("comment", "line_continuation")]


def path_of(node: Any) -> str | None:
    """``a`` or ``a.b.c`` as written, None for any other expression."""
    if node.type == "identifier":
        return text(node)
    if node.type == "attribute":
        head = path_of(node.child_by_field_name("object"))
        return f"{head}.{text(node.child_by_field_name('attribute'))}" if head else None
    return None


class ExpressionReader(DefinedChainReader):
    """Reads the expressions of one unit where they stand, in the state there."""

    CALL = "call"
    LINKS = frozenset({"call", "attribute", "subscript"})

    def __init__(self, unit: Unit, scope: Scope) -> None:
        self.unit = unit
        self.scope = scope
        #: ``{node id: (state before, state behind)}`` of each ``and``/``or`` read, and what
        #: :meth:`assume` made of it.
        self._read_tests: dict[int, tuple[State, State]] = {}
        self._assumed: dict[tuple[int, bool], State] = {}
        #: What the names held where the lambda being read is written.
        self._around_lambda: dict[str, Any] | None = None

    @property
    def state(self) -> State:
        return self.scope.state

    # -- Names -------------------------------------------------------------

    def name(self, name: str) -> Expr:
        """What a free *name* is here."""
        scope: Scope | None = self.scope
        in_place = True  # a class body runs as part of the scope around it
        while scope is not None:
            if name in scope.tparams:
                return scope.tparams[name]
            # The names of a class are seen from its own body alone.
            if scope.kind != "class" or (scope is self.scope and self._sees_class(name)):
                found = self._name_in(scope, name, in_place)
                if found is not None:
                    return found
            in_place = in_place and scope.kind == "class"
            scope = scope.up
        return ("global", name)

    def _name_in(self, scope: Scope, name: str, in_place: bool) -> Expr | None:
        """What *name* is by *scope* alone, None where the scope around it decides."""
        if name in scope.shared and name in scope.held:
            return ref((self._captured(scope, name),))
        if in_place and name in scope.state.names:
            if scope is self.scope and self._runs_later(name):
                return ref((self._late(name),))
            return ref(scope.state.names[name])
        where = scope.elsewhere.get(name)
        if where == "global":
            return ("global", name)
        if where is None and scope.kind == "function" and name in scope.held:
            return ref(scope.held[name] if in_place else (self._captured(scope, name),))
        return None

    def _sees_class(self, name: str) -> bool:
        """Whether *name* is not hidden from a comprehension or lambda in a class body."""
        unseen = self.scope.unseen.get(name) if self.scope.transient else None
        return unseen is None or self.state.names.get(name) != unseen

    def _runs_later(self, name: str) -> bool:
        """Whether *name* is read in a lambda that takes it from the function around."""
        around = self._around_lambda
        return (
            around is not None
            and self.scope.kind == "function"
            and name in self.scope.held
            and around.get(name) == self.state.names[name]
        )

    def _late(self, name: str) -> int:
        number = self.unit.define(ref(self.state.names[name]))
        self.scope.late.append((number, name, len(self.scope.held[name])))
        return number

    def _captured(self, scope: Scope, name: str) -> int:
        """The definition that stands for every value a captured *name* ever has."""
        if name not in scope.captured:
            scope.captured[name] = self.unit.define(None)
        return scope.captured[name]

    def bind_name(self, name: str, value: Expr) -> None:
        self.bind_def(name, self.unit.define(value))

    def bind_def(self, name: str, number: int) -> None:
        where = None if self.scope.transient else self.scope.elsewhere.get(name)
        if where == "global":
            self.assigned_global(name, number)
        elif where == "nonlocal":
            scope = self.scope.up
            while scope is not None and (scope.kind != "function" or name not in scope.held):
                scope = scope.up
            if scope is not None:
                scope.held[name].append(number)
        elif not self.scope.transient:
            self.scope.held.setdefault(name, []).append(number)
        self.state.bind(name, (number,))

    def assigned_global(self, name: str, number: int) -> None:
        raise NotImplementedError

    # -- Expressions -------------------------------------------------------

    def read(self, node: Any) -> Expr:
        if node is None or self.unit.depth >= MAX_NESTING:
            return None
        self.unit.depth += 1
        try:
            return self._form(node)
        finally:
            self.unit.depth -= 1

    def _form(self, node: Any) -> Expr:
        kind = node.type
        if kind in _WRAPPERS:
            inner = named(node)
            if len(inner) == 1:
                return self.read(inner[0])
            return ("tuple", tuple(map(self.read, inner)))
        if kind in _LITERALS:
            return self._literal(node, kind)
        if kind in _COMPREHENSIONS:
            return self._comprehension(node, _COMPREHENSIONS[kind])
        reader = getattr(self, f"_read_{kind}", None)
        if reader is not None:
            made: Expr = reader(node)
            return made
        for child in named(node):
            self.read(child)
        return None

    def _literal(self, node: Any, kind: str) -> Expr:
        if kind == "integer":
            digits = text(node)
            return ("lit", "int", int(digits)) if digits.isdecimal() and len(digits) <= _MAX_DIGITS else ("lit", "int")
        if kind in ("string", "concatenated_string"):
            children = node.named_children
            for child in children:
                if child.type in ("interpolation", "string"):
                    self.read(child)
            head = node.text[:3].lower().partition(b'"')[0].partition(b"'")[0]
            if b"b" in head:
                return ("lit", "bytes")
            if b"f" in head or kind == "concatenated_string":
                return ("lit", "str")
            body = b"".join(c.text for c in children if c.type == "string_content")
            keeps = len(body) <= _SHORT_TEXT or _NAME_TEXT.fullmatch(body)
            return ("lit", "str", body.decode("utf-8", "replace") if keeps else None)
        return ("lit", _LITERALS[kind], kind == "true") if kind != "float" else ("lit", "float")

    def _read_interpolation(self, node: Any) -> Expr:
        self.read(node.child_by_field_name("expression"))
        return None

    def _read_none(self, _node: Any) -> Expr:
        return ("none",)

    def _read_ellipsis(self, _node: Any) -> Expr:
        return ("ellipsis",)

    def _read_identifier(self, node: Any) -> Expr:
        value = self.name(text(node))
        self._handed_over(node, node, value)
        return value

    def _read_attribute(self, node: Any) -> Expr:
        value = self.attribute(node)
        if node.child_by_field_name("object").type == "identifier":
            self._handed_over(node, node.child_by_field_name("attribute"), value)
        return value

    def attribute(self, node: Any) -> Expr:
        owner, name = node.child_by_field_name("object"), node.child_by_field_name("attribute")
        held = self.read(owner)
        path = path_of(node)
        if path is not None and path in self.state.names:
            return ref(self.state.names[path])
        return ("attr", held, text(name))

    def _handed_over(self, node: Any, name: Any, value: Expr) -> None:
        parent = node.parent
        if parent is None or parent.type not in _HANDED_OVER:
            if parent is None or parent.type != "assignment":
                return
            if parent.child_by_field_name("right") != node:
                return
        if parent.type == "keyword_argument" and parent.child_by_field_name("name") == node:
            return
        self.site(name, ("handed", value))

    def site(self, name: Any, expr: Expr) -> None:
        self.unit.sites.setdefault(name.start_byte, (name.start_point[0] + 1, expr))

    def _read_call(self, node: Any) -> Expr:
        return self.chained(node)

    def one_call(self, node: Any) -> Expr:
        callee = node.child_by_field_name("function")
        written = node.child_by_field_name("arguments")
        if callee.type == "identifier":
            target = self.name(text(callee))
            self.site(callee, target)
        elif callee.type == "attribute":
            target = self.attribute(callee)
            self.site(callee.child_by_field_name("attribute"), target)
        else:
            target = self.read(callee)
        args = self._arguments(written)
        if target == ("global", "super"):
            held = self._super(args)
            if held is not None:
                return held
        return ("call", target, args)

    def _super(self, args: tuple[Any, ...]) -> Expr:
        scope: Scope | None = self.scope
        while scope is not None and (scope.receiver is None or scope.kind != "function"):
            scope = scope.up
        if scope is None or scope.receiver is None or scope.owner is None:
            return None
        if len(args) == 2:  # ``super(C, x)`` starts behind *C*, wherever it is written
            return ("super", None, args[1][1], args[0][1])
        return ("super", scope.owner, self.name(scope.receiver))

    def _arguments(self, node: Any) -> tuple[Any, ...]:
        if node.type != "argument_list":
            return ((None, self.read(node)),)
        read = []
        for arg in named(node):
            if arg.type == "keyword_argument":
                label = text(arg.child_by_field_name("name"))
                read.append((label, self.read(arg.child_by_field_name("value"))))
            elif arg.type in ("list_splat", "dictionary_splat"):
                read.append(("*" if arg.type == "list_splat" else "**", self.read(named(arg)[0])))
            else:
                read.append((None, self.read(arg)))
        return tuple(read)

    def _read_subscript(self, node: Any) -> Expr:
        value = node.child_by_field_name("value")
        held = self.read(value)
        keys = [self.type_text(k) for k in node.children_by_field_name("subscript")]
        return ("item", held, keys[0] if len(keys) == 1 else ("tuple", tuple(keys)))

    def _read_generic_type(self, node: Any) -> Expr:
        head, args = named(node)[0], named(node)[-1]
        keys = [self.type_text(k) for k in named(args)]
        return ("item", self.read(head), keys[0] if len(keys) == 1 else ("tuple", tuple(keys)))

    def _read_member_type(self, node: Any) -> Expr:
        inner = named(node)
        return ("attr", self.read(inner[0]), text(inner[-1]))

    def _read_union_type(self, node: Any) -> Expr:
        inner = named(node)
        return ("binary", "|", self.type_text(inner[0]), self.type_text(inner[-1]))

    def type_text(self, node: Any) -> Expr:
        """*node* where a type may stand, its strings read as the types they name."""
        while node.type == "type" and len(named(node)) == 1:
            node = named(node)[0]
        if node.type == "list":  # the parameters of a Callable
            return ("list", tuple(map(self.type_text, named(node))))
        if node.type == "binary_operator" and text(node.child_by_field_name("operator")) == "|":
            sides = (node.child_by_field_name("left"), node.child_by_field_name("right"))
            return ("binary", "|", *map(self.type_text, sides))
        if node.type != "string":
            return self.read(node)
        body = [c for c in node.children if c.type == "string_content"]
        written = text(body[0]).strip() if len(body) == 1 else ""
        if not _TYPE_TEXT.fullmatch(written):
            return self.read(node)
        parsed = Parser(_get_language("python")).parse(written.encode()).root_node
        inner = named(parsed)
        if parsed.has_error or [n.type for n in inner] != ["expression_statement"]:
            return self.read(node)
        # ``Literal["csv"]`` means the text, and not a type of that name.
        return ("quoted", self._quiet().type_text(named(inner[0])[0]), written)

    def _quiet(self) -> ExpressionReader:
        """A reader whose positions are not the file's, so that it records none."""
        made = ExpressionReader(_NoSites(self.unit), self.scope)
        made.assigned_global = self.assigned_global  # type: ignore[method-assign]
        return made

    def _read_slice(self, node: Any) -> Expr:
        for part in named(node):
            self.read(part)
        return ("range",)

    def _read_list(self, node: Any) -> Expr:
        return ("list", tuple(self._element(c) for c in named(node)))

    def _read_set(self, node: Any) -> Expr:
        return ("set", tuple(self._element(c) for c in named(node)))

    def _read_tuple(self, node: Any) -> Expr:
        return ("tuple", tuple(self._element(c) for c in named(node)))

    _read_expression_list = _read_tuple

    def _element(self, node: Any) -> Expr:
        if node.type in ("list_splat", "parenthesized_list_splat"):
            return ("star", self.read(named(node)[0]))
        return self.read(node)

    def _read_dictionary(self, node: Any) -> Expr:
        pairs = []
        for item in named(node):
            if item.type == "pair":
                key, value = item.child_by_field_name("key"), item.child_by_field_name("value")
                pairs.append((self.read(key), self.read(value)))
            else:
                pairs.append((None, ("star", self.read(named(item)[0]))))
        return ("dict", tuple(pairs))

    def _comprehension(self, node: Any, kind: str) -> Expr:
        body = node.child_by_field_name("body")
        clauses = [c for c in named(node) if c != body]
        # The first iterable is read outside.
        first_over = self._iterables(clauses[0])
        held, walruses = self.state, len(self.unit.walruses)
        self._enter_transient()
        for clause in clauses:
            if clause.type == "for_in_clause":
                waits = any(c.type == "async" for c in clause.children)
                over = first_over if clause is clauses[0] else self._iterables(clause)
                each = ("each", over[0] if len(over) == 1 else ("tuple", tuple(over)), waits)
                self.bind(clause.child_by_field_name("left"), each)
            elif clause.type == "if_clause":
                test = named(clause)[0]
                self.read(test)
                self.scope.state = self.assume(test, True)
        if kind == "dict":
            key, value = body.child_by_field_name("key"), body.child_by_field_name("value")
            made: Expr = ("comp", kind, self.read(key), self.read(value))
        else:
            made = ("comp", kind, self.read(body))
        self.scope.state = held
        self.scope.transient -= 1
        self.unit.keep_walruses(held, walruses)
        return made

    def _iterables(self, clause: Any) -> list[Expr]:
        return [self.read(c) for c in clause.children_by_field_name("right") if c.is_named]

    def _enter_transient(self) -> None:
        if not self.scope.transient and self.scope.kind == "class":
            self.scope.unseen = dict(self.state.names)
        self.scope.state = self.state.copy()
        self.scope.transient += 1

    def _read_lambda(self, node: Any) -> Expr:
        held, walruses = self.state, len(self.unit.walruses)
        self._enter_transient()
        params = []
        for param in named(node.child_by_field_name("parameters") or node):
            if node.child_by_field_name("parameters") is None:
                break
            name = param.child_by_field_name("name") or param
            default = self.read(param.child_by_field_name("value"))
            mode = {"list_splat_pattern": "*", "dictionary_splat_pattern": "**"}.get(name.type)
            if mode is not None:
                name = named(name)[0]
            if name.type != "identifier":
                continue
            number = self.unit.define(("given", mode, default))
            self.bind_def(text(name), number)
            params.append((text(name), mode, ref((number,))))
        outer = self._around_lambda
        self._around_lambda = held.names if outer is None else outer
        body = self.read(node.child_by_field_name("body"))
        self._around_lambda = outer
        self.scope.state = held
        self.scope.transient -= 1
        del self.unit.walruses[walruses:]
        return ("lambda", tuple(params), body)

    def _read_named_expression(self, node: Any) -> Expr:
        value = self.read(node.child_by_field_name("value"))
        name = text(node.child_by_field_name("name"))
        number = self.unit.define(value)
        # It belongs to the function around, also from inside a comprehension.
        transient, self.scope.transient = self.scope.transient, 0
        self.bind_def(name, number)
        self.scope.transient = transient
        self.unit.walruses.append((name, number))
        return ref((number,))

    def _read_await(self, node: Any) -> Expr:
        return ("await", self.read(named(node)[0]))

    def _read_yield(self, node: Any) -> Expr:
        inner = named(node)
        value = self.read(inner[0]) if inner else ("none",)
        if len(inner) > 1:
            value = ("tuple", (value, *map(self.read, inner[1:])))
        whole = any(c.type == "from" for c in node.children)
        self.scope.yields.append(("each", value, False) if whole else value)
        return None

    def _read_not_operator(self, node: Any) -> Expr:
        self.read(node.child_by_field_name("argument"))
        return ("lit", "bool")

    def _read_comparison_operator(self, node: Any) -> Expr:
        for part in named(node):
            self.read(part)
        return ("lit", "bool")

    def _read_unary_operator(self, node: Any) -> Expr:
        value = self.read(node.child_by_field_name("argument"))
        if value is not None and value[:2] == ("lit", "int") and len(value) > 2:
            return ("lit", "int", -value[2])
        return ("unary", text(node.child_by_field_name("operator")), value)

    def _read_binary_operator(self, node: Any) -> Expr:
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        op = text(node.child_by_field_name("operator"))
        if op == "|":
            return ("binary", op, self.type_text(left), self.type_text(right))
        return ("binary", op, self.read(left), self.read(right))

    def _read_boolean_operator(self, node: Any) -> Expr:
        first, second = node.child_by_field_name("left"), node.child_by_field_name("right")
        op = node.child_by_field_name("operator").type
        left = self.read(first)
        before, walruses = self.state, len(self.unit.walruses)
        self.scope.state = self.assume(first, op == "and")
        right = self.read(second)
        self._read_tests[node.id] = (before.copy(), self.scope.state)
        self.scope.state = before
        self.unit.keep_walruses(before, walruses)
        return ("bool", op, left, right)

    def _read_conditional_expression(self, node: Any) -> Expr:
        yes, test, no = named(node)
        self.read(test)
        before, walruses = self.state, len(self.unit.walruses)
        otherwise = self.assume(test, False)
        self.scope.state = self.assume(test, True)
        first = self.read(yes)
        self.scope.state = otherwise
        second = self.read(no)
        self.scope.state = before
        self.unit.keep_walruses(before, walruses)
        return ("choice", first, second)

    # -- Tests -------------------------------------------------------------

    def assume_from(self, state: State, test: Any, truth: bool) -> State:
        held, self.scope.state = self.scope.state, state
        try:
            return self.assume(test, truth)
        finally:
            self.scope.state = held

    def assume(self, test: Any, truth: bool) -> State:
        """The state behind *test*, which was read here and came out as *truth*."""
        while test.type == "parenthesized_expression":
            test = named(test)[0]
        if test.type == "not_operator":
            return self.assume(test.child_by_field_name("argument"), not truth)
        if test.type == "boolean_operator":
            return self._assume_both(test, truth).copy()
        if test.type == "call":
            return self._assume_call(test, truth)
        if test.type == "comparison_operator" and truth:
            return self._assume_exact(test)
        return self.state.copy()

    def _assume_exact(self, test: Any) -> State:
        """The state where ``type(x) is A`` holds. Where it does not, *x* may be of a
        class below ``A``."""
        after = self.state.copy()
        sides = named(test)
        sign = "".join(c.type for c in test.children if not c.is_named)
        if len(sides) != 2 or sign not in ("is", "==") or sides[0].type != "call":
            return after
        args = sides[0].child_by_field_name("arguments")
        given = named(args) if args.type == "argument_list" else []
        path = path_of(given[0]) if len(given) == 1 else None
        if path is not None and text(sides[0].child_by_field_name("function")) == "type":
            tested = ("isinstance", self.read(sides[1]))
            number = self.unit.define(("narrow", self.read(given[0]), tested, True))
            after.bind(path, (number,))
        return after

    def _assume_both(self, test: Any, truth: bool) -> State:
        """:meth:`assume` for ``and`` and ``or``, made once however often it is asked."""
        made = self._assumed.get((test.id, truth))
        if made is not None:
            return made
        if test.id not in self._read_tests:  # nested too deep to be read
            return self.state
        before, behind = self._read_tests[test.id]
        made = self.assume_from(behind, test.child_by_field_name("right"), truth)
        if (test.child_by_field_name("operator").type == "and") != truth:
            # Either side decided it: the second one only where the first did not.
            left = self.assume_from(before, test.child_by_field_name("left"), truth)
            made = self.unit.join((left, made))
        self._assumed[test.id, truth] = made
        return made

    def _assume_call(self, test: Any, truth: bool) -> State:
        after = self.state.copy()
        callee = test.child_by_field_name("function")
        args = test.child_by_field_name("arguments")
        given = named(args) if args.type == "argument_list" else []
        if not given or callee.type not in ("identifier", "attribute"):
            return after
        subject = given[0]
        if subject.type == "named_expression":
            subject = subject.child_by_field_name("name")
        path = path_of(subject)
        if path is None:
            return after
        if text(callee) in ("isinstance", "issubclass") and len(given) == 2:
            tested: Expr = (text(callee), self.read(given[1]))
        elif len(given) == 1 and callee.type == "identifier" and text(callee) != "callable":
            tested = ("guard", self.name(text(callee)))
        else:
            return after
        value = self.read(subject)
        after.bind(path, (self.unit.define(("narrow", value, tested, truth)),))
        return after

    # -- Binding -----------------------------------------------------------

    def bind(self, target: Any, value: Expr) -> None:
        """Assign *value* to *target*, which may come apart."""
        kind = target.type
        if kind == "identifier":
            self.bind_name(text(target), value)
        elif kind == "attribute":
            self._bind_attribute(target, value)
        elif kind in ("pattern_list", "tuple_pattern", "list_pattern", "tuple", "list"):
            self.bind_parts(named(target), value)
        elif kind in ("list_splat_pattern", "list_splat", "as_pattern_target") or kind == "parenthesized_expression":
            self.bind(named(target)[0], value)
        else:
            self.read(target)

    def bind_parts(self, parts: list[Any], value: Expr) -> None:
        source = value
        if len(parts) > 1 and value is not None and value[0] not in ("use", "tuple", "global"):
            source = ref((self.unit.define(value),))
        star = next((i for i, p in enumerate(parts) if p.type.startswith("list_splat")), None)
        for i, part in enumerate(parts):
            at = i if star is None or i < star else i - len(parts)
            self.bind(part, ("part", source, "*" if i == star else at, len(parts)))

    def _bind_attribute(self, target: Any, value: Expr) -> None:
        owner = target.child_by_field_name("object")
        self.read(owner)
        path = path_of(target)
        if path is not None:
            number = self.unit.define(value)
            self.assigned_attribute(owner, text(target.child_by_field_name("attribute")), number)
            self.state.bind(path, (number,))

    def assigned_attribute(self, owner: Any, name: str, number: int) -> None:
        """Hook: *name* of an object was assigned."""


class _NoSites(Unit):
    """The unit of a reader that must not record positions."""

    def __init__(self, unit: Unit) -> None:
        super().__init__()
        self.defs = unit.defs
        self.sites = {}
        self.walruses = unit.walruses

