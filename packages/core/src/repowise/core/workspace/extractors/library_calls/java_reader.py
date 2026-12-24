"""Java source -> :mod:`.expressions`."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any, NamedTuple

from .expressions import (
    Arm,
    Assigned,
    Branch,
    Call,
    Choice,
    Class,
    Each,
    Equal,
    Expr,
    Function,
    Given,
    Joined,
    Member,
    Module,
    Name,
    Text,
    This,
    Unread,
)

_TYPES = frozenset(
    {"class_declaration", "interface_declaration", "enum_declaration", "record_declaration"}
)
_LOOPS = frozenset(
    {"for_statement", "enhanced_for_statement", "while_statement", "do_statement", "catch_clause"}
)
_REPEATS = _LOOPS | {"lambda_expression", "class_body"}
_SWITCHES = frozenset({"switch_expression", "switch_statement"})
_LEAVES = frozenset({"return_statement", "throw_statement"})
_COMMENTS = frozenset({"line_comment", "block_comment"})
_NUMBERS = frozenset({"decimal_integer_literal", "true", "false"})
_ESCAPES = {"\\n": "\n", "\\t": "\t", "\\r": "\r", "\\s": " "}
_URI_BUILDER = "UriComponentsBuilder"
_TEXT_BUILDERS = frozenset({"StringBuilder", "StringBuffer"})
# What each call on a builder does to its text: puts its argument, or segments, after it, or
# nothing that changes the path. After any other the text is not known.
_PUTS, _SEGMENTS, _KEEPS = "puts", "segments", "keeps"
_KEEP_THE_PATH = frozenset(
    {"queryParam", "queryParams", "queryParamIfPresent", "query", "port", "build", "encode"}
    | {"expand", "buildAndExpand", "toUriString", "toUri", "toString"}
)
_BUILDS = {
    "text": {"append": _PUTS, "toString": _KEEPS},
    "uri": {
        "path": _PUTS,
        "pathSegment": _SEGMENTS,
        **dict.fromkeys(_KEEP_THE_PATH, _KEEPS),
    },
}
# The calls that end a builder: what they give back is a text.
_ENDS = frozenset({"toString", "toUriString", "toUri"})
_WRAPPERS = {
    ("URI", "create"),
    ("String", "valueOf"),
    (_URI_BUILDER, "fromUriString"),
    (_URI_BUILDER, "fromHttpUrl"),
    (_URI_BUILDER, "fromUri"),
}
_NUMBER_TYPES = frozenset(
    {"int", "long", "short", "byte", "double", "float"}
    | {"Integer", "Long", "Short", "Byte", "Double", "Float"}
)
_NAMES = {"startsWith": "startswith", "endsWith": "endswith"}
_NOTHING = Choice(())
# A value that is not known, and may hold a part of the path: nothing with it is shown.
_LOST = Unread("")
# A class by the way names are written, and not a constant.
_CLASS_RE = re.compile(r"[A-Z]\w*[a-z]\w*")
_PLACEHOLDER_RE = re.compile(r"\$\{([^{}:]+)(?::([^{}]*))?\}")


def read_java(path: str, source: str) -> Module | None:
    from tree_sitter import Parser

    from repowise.core.ingestion.parser.grammars import _get_language

    language = _get_language("java")
    if language is None:
        return None
    text = source.encode("utf-8", "replace")
    return _Reader(path, text).read(Parser(language).parse(text).root_node)


class _Local(NamedTuple):
    """A variable of a method, between the bytes *start* and *end* that can name it."""

    start: int
    end: int
    type: str
    #: The name it is stored under: a second one of the same name has its own.
    name: str


class _Reader:
    """Reads one file. A bare name is a local, else a field of the class it is written in."""

    def __init__(self, path: str, source: bytes) -> None:
        self._source = source
        top = Function(path, "")
        self._module = Module(path, top)
        self._package = ""
        # The class being read, the types of its fields, and the fields of those around it.
        self._cls: Class | None = None
        self._fields: dict[str, str] = {}
        self._outer: frozenset[str] = frozenset()
        self._locals: dict[str, list[_Local]] = {}
        self._in_method = False
        # The builders whose text is not known, by the name they are stored under.
        self._lost: set[str] = set()
        # Each call as it was read, by its node: a chain is read once, not once for each link.
        self._read_calls: dict[int, tuple[Call, Expr]] = {}
        self._kinds: dict[int, str] = {}

    def read(self, root: Any) -> Module:
        for node in root.named_children:
            if node.type == "package_declaration":
                self._package = self._text(node.named_children[-1])
            elif node.type == "import_declaration":
                self._import(node)
        for node in root.named_children:
            if node.type in _TYPES:
                self._class(node)
        name = self._module.path.rpartition("/")[2].removesuffix(".java")
        self._module.main = self._module.classes.get(name)
        return self._module

    # -- Declarations --------------------------------------------------------

    def _import(self, node: Any) -> None:
        if any(c.type == "asterisk" for c in node.named_children):
            return
        source, _, name = self._text(node.named_children[-1]).rpartition(".")
        if any(c.type == "static" for c in node.children):
            source, _, of = source.rpartition(".")
            value = Text(name) if of == "HttpMethod" else Member(Name(of), name)
            self._module.top.assigned[name] = [Assigned(0, value)]
            name = of
        self._module.top.imports.setdefault(name, (source, name))

    def _class(self, node: Any) -> None:
        name = self._field(node, "name")
        cls = Class(name, self._module.path)
        classes = self._module.classes
        # Two nested classes of one name: which one a name means is not known.
        classes[name] = Class(name, self._module.path) if name in classes else cls
        cls.bases = tuple(Name(self._class_name(t)) for t in self._above(node))
        body = node.child_by_field_name("body")
        members = [
            m
            for x in (body.named_children if body is not None else ())
            for m in (x.named_children if x.type == "enum_body_declarations" else [x])
        ]
        around = self._cls, self._fields, self._outer, self._locals
        fields = [m for m in members if m.type in ("field_declaration", "constant_declaration")]
        constants = [m for m in members if m.type == "enum_constant"]
        self._outer |= self._fields.keys()
        self._cls, self._locals = cls, {}
        self._fields = {self._field(c, "name"): name for c in constants} | {
            self._field(d, "name"): self._type(m) for m in fields for d in self._declarators(m)
        }
        for member in constants:
            made = Call(Name(name), self._arguments(member), {}, _lines(member))
            cls.fields[self._field(member, "name")] = [Given(None, _line(member), made)]
        for member in fields:
            self._field_values(member, cls)
        for member in members:
            if member.type in ("method_declaration", "constructor_declaration"):
                self._method(member, cls)
            elif member.type in _TYPES:
                self._class(member)
        self._cls, self._fields, self._outer, self._locals = around

    def _above(self, node: Any) -> Iterator[Any]:
        """The types that the class *node* extends, then those it implements."""
        for child in node.named_children:
            if child.type == "superclass":
                yield from child.named_children[:1]
            elif child.type in ("super_interfaces", "extends_interfaces"):
                yield from (t for types in child.named_children for t in types.named_children)

    def _class_name(self, node: Any) -> str:
        """The class that the type *node* names; one of the same package needs no import."""
        name = self._type_name(node)
        self._module.top.imports.setdefault(name, (self._package, name))
        return name

    def _field_values(self, node: Any, cls: Class) -> None:
        setting = self._setting(node)
        lost = self._type(node) in _TEXT_BUILDERS | {_URI_BUILDER}
        fields, self._fields = self._fields, {}  # an initialiser finds them through the class
        for declared in self._declarators(node):
            value = declared.child_by_field_name("value")
            given = setting or (self._expr(value) if value is not None else None)
            given = _LOST if lost else given
            if given is not None and given != _NOTHING:
                name = self._field(declared, "name")
                cls.fields.setdefault(name, []).append(Given(None, _line(node), given))
        self._fields = fields

    def _method(self, node: Any, cls: Class) -> None:
        fn = Function(
            self._module.path,
            self._field(node, "name"),
            cls,
            self._module.top,
            _line(node),
            node.end_point[0] + 1,
        )
        fn.constructs = node.type == "constructor_declaration"
        parameters = node.child_by_field_name("parameters")
        for p in parameters.named_children if parameters is not None else ():
            if p.type == "formal_parameter":
                name = self._field(p, "name")
                fn.params[name] = self._setting(p)
                declared = p.child_by_field_name("type")
                fn.types[name] = Name(self._type_name(declared))
        fn.positional = len(fn.params)
        self._module.functions.append(fn)
        cls.methods.setdefault(fn.name, fn)
        body = node.child_by_field_name("body")
        if body is None:
            return
        self._locals = {}
        for p, type_ in fn.types.items():
            name = type_.name if isinstance(type_, Name) else ""
            self._locals[p] = [_Local(node.start_byte, node.end_byte, name, p)]
        self._declare(body)
        self._kinds.clear()  # read before every type was known
        self._lost = self._lost_builders(body)
        self._in_method = True
        for statement in body.named_children:
            self._read(statement, fn)
        self._locals, self._in_method = {}, False

    def _declare(self, body: Any) -> None:
        """Note each variable that *body* declares, with where it can be named."""
        for node in _walk(body):
            names: list[Any] = [node.child_by_field_name("name")]
            scope, declared = node, node
            if node.type == "variable_declarator":
                declared = node.parent
                scope = declared.parent
            elif node.type == "lambda_expression":
                names = self._parameters(node)
            elif node.type == "formal_parameter":  # of a lambda, or of a class without a name
                scope = node.parent.parent
            elif node.type in ("resource", "catch_formal_parameter"):
                while scope.type not in ("try_with_resources_statement", "catch_clause"):
                    scope = scope.parent
            elif node.type == "instanceof_expression":
                while not scope.type.endswith(("_statement", "declaration", "block")):
                    scope = scope.parent
            elif node.type != "enhanced_for_statement":
                continue
            for name in names:
                if name is not None:
                    same = self._locals.setdefault(self._text(name), [])
                    stored = f"{self._text(name)}_{len(same)}" if same else self._text(name)
                    same.append(
                        _Local(scope.start_byte, scope.end_byte, self._type(declared), stored)
                    )

    @staticmethod
    def _parameters(node: Any) -> list[Any]:
        """The names a lambda gives what it is called with, where it writes no types."""
        parameters = node.child_by_field_name("parameters")
        if parameters is None or parameters.type == "identifier":
            return [parameters]
        return [p for p in parameters.named_children if p.type == "identifier"]

    def _local(self, node: Any) -> _Local | None:
        """The variable that the identifier *node* names, the innermost of that name."""
        found = self._locals.get(self._text(node), ())
        around = [x for x in found if x.start <= node.start_byte < x.end]
        return max(around, key=lambda x: x.start, default=None)

    # -- Builders ------------------------------------------------------------

    def _builder(self, node: Any) -> str:
        """Which of :data:`_BUILDS` makes the text of *node*, or none."""
        if node.type == "object_creation_expression":
            made = self._type_name(node.child_by_field_name("type"))
            return "text" if made in _TEXT_BUILDERS else ""
        if node.type == "identifier":
            local = self._local(node)
            if local is None:
                return ""
            return "text" if local.type in _TEXT_BUILDERS else "uri" * (local.type == _URI_BUILDER)
        if node.type != "method_invocation":
            return ""
        if node.id not in self._kinds:
            of, name = node.child_by_field_name("object"), self._field(node, "name")
            if of is not None and self._text(of) == _URI_BUILDER:
                kind = "uri"
            else:
                kind = self._builder(of) if of is not None and name not in _ENDS else ""
            self._kinds[node.id] = kind
        return self._kinds[node.id]

    def _lost_builders(self, body: Any) -> set[str]:
        """The builders of *body* whose text its statements do not give one after the other."""
        uses: dict[str, list[Any]] = {}
        for node in _walk(body):
            if node.type == "identifier" and self._builder(node):
                local = self._local(node)
                if local is not None:
                    uses.setdefault(local.name, []).append(node)
        return {
            name
            for name, nodes in uses.items()
            if any(self._loses(node, last=node is nodes[-1]) for node in nodes)
        }

    def _loses(self, node: Any, *, last: bool) -> bool:
        """Whether the text of the builder that *node* names is not known after this use."""
        kind, local, top, puts = self._builder(node), self._local(node), node, list[Any]()
        parent = top.parent
        if parent.type == "variable_declarator" and parent.child_by_field_name("name") == node:
            return False
        while parent.type == "method_invocation" and parent.child_by_field_name("object") == top:
            does = _BUILDS[kind].get(self._field(parent, "name"))
            if does is None:
                return True
            if does != _KEEPS:
                puts.append(parent)
            top, parent = parent, parent.parent
            if self._field(top, "name") in _ENDS:
                break
        if top is node:  # it is given to something else, which may change it
            read = parent.type in ("binary_expression", "return_statement")
            return not read and not (
                parent.type == "assignment_expression"
                and parent.child_by_field_name("left") == node
            )
        if not puts:
            return False
        if local is not None and self._is_repeated(node, local):
            # In a loop, what adds to a query leaves the path as it is.
            return kind == "uri" or any('"/' in self._text(p) for p in puts)
        if parent.type == "assignment_expression":
            return self._text(parent.child_by_field_name("left")) != self._text(node)
        return parent.type not in ("expression_statement", "return_statement") and not last

    @staticmethod
    def _is_repeated(node: Any, local: _Local) -> bool:
        """Whether *node* is in a loop or a lambda that *local* is declared outside of."""
        at = node.parent
        while at is not None and at.start_byte >= local.start and at.end_byte <= local.end:
            inside = at.start_byte > local.start or at.end_byte < local.end
            if at.type in _REPEATS and inside:
                return True
            at = at.parent
        return False

    @staticmethod
    def _declarators(node: Any) -> list[Any]:
        return [c for c in node.named_children if c.type == "variable_declarator"]

    def _setting(self, node: Any) -> Expr | None:
        """The value ``@Value("${stock.url:http://stock/api}")`` gives the declaration *node*."""
        modifiers = next((c for c in node.named_children if c.type == "modifiers"), None)
        for annotation in modifiers.named_children if modifiers is not None else ():
            if annotation.type == "annotation" and self._field(annotation, "name") == "Value":
                written = next((n for n in _walk(annotation) if n.type == "string_literal"), None)
                text = self._string(written) if written is not None else "#{}"
                return Unread("value") if "#{" in text else _placeholders(text)
        return None

    # -- Statements ----------------------------------------------------------

    def _read(self, node: Any, fn: Function, *, returns: bool = True) -> None:
        """Record what *node* assigns, returns and calls, in *fn*."""
        kind = node.type
        if kind == "variable_declarator":
            value = node.child_by_field_name("value")
            if value is not None:
                self._assign(node.child_by_field_name("name"), self._expr(value), fn)
        elif kind == "assignment_expression":
            self._assignment(node, fn)
        elif kind == "update_expression" and node.named_children[0].type == "identifier":
            self._assign(node.named_children[0], Unread("value"), fn)
        elif kind == "expression_statement" and node.named_children:
            self._appended(node.named_children[0], fn)
        elif kind == "enhanced_for_statement":
            source = Each(self._expr(node.child_by_field_name("value")))
            self._assign(node.child_by_field_name("name"), source, fn)
        elif kind == "return_statement" and returns and node.named_children:
            fn.returns.append(Assigned(_line(node), self._expr(node.named_children[0])))
        elif kind in ("method_invocation", "object_creation_expression"):
            fn.calls.append(self._called(node)[0])
        elif kind == "explicit_constructor_invocation":
            fn.calls.append(self._constructed(node))
        if (branch := self._branch(node)) is not None:
            fn.branches.append(branch)
        # A lambda, or a class without a name, runs by itself: what it returns is not what the
        # method does.
        returns = returns and kind not in ("lambda_expression", "class_body")
        for child in node.named_children:
            if child.type not in _COMMENTS and child.type not in _TYPES:
                self._read(child, fn, returns=returns)

    def _constructed(self, node: Any) -> Call:
        """``this(...)`` or ``super(...)``, as a call of that constructor on the same object."""
        above = self._field(node, "constructor") == "super"
        cls = self._cls
        named = cls.bases[0] if above and cls is not None and cls.bases else None
        name = named.name if isinstance(named, Name) else cls.name if cls is not None else ""
        called = Member(This(above=True), name) if above else Name(name)
        return Call(called, self._arguments(node), {}, _lines(node))

    def _assign(self, name: Any, value: Expr, fn: Function) -> None:
        """Give the variable that the identifier *name* names a *value*."""
        local = self._local(name)
        if local is not None:
            self._store(fn.assigned.setdefault(local.name, []), _line(name), value)

    @staticmethod
    def _store(given: list[Assigned], line: int, value: Expr) -> None:
        if given and given[-1].line == line:  # `if (x) u = a; else u = b;`: lines do not say
            given[-1] = Assigned(line, _LOST)
        else:
            given.append(Assigned(line, value))

    def _assignment(self, node: Any, fn: Function) -> None:
        left, right = (node.child_by_field_name(x) for x in ("left", "right"))
        target, value = self._expr(left), self._expr(right)
        operator = self._field(node, "operator")
        if operator == "+=":
            is_sum = self._sort(left) == "number"
            value = Unread("value") if is_sum else Joined((target, value))
        elif operator != "=":
            value = Unread("value")
        match target:
            case Name():
                self._assign(left, value, fn)
            case Member(of=This(), name=name):
                self._store(fn.assigned.setdefault(f".{name}", []), _line(node), value)
                if fn.owner is not None:
                    setter = fn.name.startswith("set") and (
                        isinstance(value, Name) and value.name in fn.params
                    )
                    given = Given(fn, _line(node), value, setter=setter)
                    fn.owner.fields.setdefault(name, []).append(given)

    def _appended(self, node: Any, fn: Function) -> None:
        """``b.append(x).append(y);`` gives the text that is built in the local *b* its next part."""
        root = node
        while root is not None and root.type == "method_invocation":
            root = root.child_by_field_name("object")
        if root is not None and root.type == "identifier" and self._builder(root):
            value = self._expr(node)
            if isinstance(value, Joined):
                self._assign(root, value, fn)

    def _branch(self, node: Any) -> Branch | None:
        if node.type == "if_statement":
            test, negated = node.child_by_field_name("condition"), False
            while test.type == "parenthesized_expression" and test.named_children:
                test = test.named_children[-1]
            if test.type == "unary_expression" and self._field(node=test, name="operator") == "!":
                test, negated = test.child_by_field_name("operand"), True
            arms = [node.child_by_field_name(x) for x in ("consequence", "alternative")]
            return Branch(
                tuple(self._arm(a) for a in arms if a is not None),
                arms[1] is not None,
                self._expr(test),
                negated,
            )
        if node.type in _LOOPS and (body := node.child_by_field_name("body")) is not None:
            return Branch((self._arm(body),), False)
        if node.type in _SWITCHES and (body := node.child_by_field_name("body")) is not None:
            groups = [g for g in body.named_children if g.type.startswith("switch_")]
            default = any(self._text(g).lstrip().startswith("default") for g in groups)
            return Branch(tuple(self._arm(g) for g in groups), default) if groups else None
        return None

    def _arm(self, node: Any) -> Arm:
        return Arm(_line(node), node.end_point[0] + 1, _leaves(node))

    # -- Expressions ---------------------------------------------------------

    def _expr(self, node: Any) -> Expr:
        kind = node.type
        if kind in ("string_literal", "character_literal"):
            return Text(self._string(node))
        if kind in _NUMBERS:
            return Text(self._text(node).rstrip("lL").replace("_", ""))
        if kind == "null_literal":
            return _NOTHING
        if kind == "identifier":
            return self._name(node)
        if kind == "this":
            return This()
        if kind == "field_access":
            return self._member(node)
        if kind == "parenthesized_expression" and node.named_children:
            return self._expr(node.named_children[-1])
        if kind == "cast_expression":
            return self._expr(node.child_by_field_name("value"))
        if kind == "binary_expression" and self._field(node, "operator") == "+":
            return self._added(node)
        if kind == "ternary_expression":
            yes, no, test = (
                self._expr(node.child_by_field_name(x))
                for x in ("consequence", "alternative", "condition")
            )
            return Choice((yes, no), test)
        if kind in ("method_invocation", "object_creation_expression"):
            return self._called(node)[1]
        return Unread(kind.partition("_")[0])

    def _name(self, node: Any) -> Expr:
        if (local := self._local(node)) is not None:
            return _LOST if local.name in self._lost else Name(local.name)
        name = self._text(node)
        if name in self._fields:
            return Member(This(), name)
        if _CLASS_RE.fullmatch(name):  # one of the same package needs no import
            self._module.top.imports.setdefault(name, (self._package, name))
            return Name(name)
        top = self._module.top
        known = name in top.imports or name in top.assigned or name in self._outer
        inherits = self._in_method and self._cls is not None and self._cls.bases
        return Name(name) if known or not inherits else Member(This(), name)

    def _added(self, node: Any) -> Expr:
        """``a + b + c``, read from the left: a sum up to the first text, and joined from there."""
        operands = [node]
        while (first := operands[-1]).type == "binary_expression" and (
            self._field(first, "operator") == "+"
        ):
            operands[-1:] = [first.child_by_field_name("right"), first.child_by_field_name("left")]
        sort, parts = self._sort(operands[-1]), [self._expr(operands[-1])]
        for operand in reversed(operands[:-1]):
            other = self._sort(operand)
            is_sum = sort in ("number", "char") and other in ("number", "char")
            is_sum |= sort == "number" and other != "text"
            is_sum |= sort != "text" and operand.type in _NUMBERS
            if is_sum:
                sort, parts = "number", [Unread("value")]
            else:
                sort = "text" if "text" in (sort, other) else ""
                parts.append(self._expr(operand))
        return Joined(tuple(parts)) if len(parts) > 1 else parts[0]

    def _sort(self, node: Any) -> str:
        """What ``+`` takes *node* for: a ``text``, a ``number``, a ``char``, or not known."""
        kind = node.type
        while kind == "parenthesized_expression" and node.named_children:
            node = node.named_children[-1]
            kind = node.type
        if kind == "string_literal":
            return "text"
        if kind == "character_literal":
            return "char"
        if kind.endswith("_literal") and kind != "null_literal":
            return "number"
        if kind == "binary_expression":
            if self._field(node, "operator") != "+":
                return "number"
            sides = {self._sort(node.child_by_field_name(x)) for x in ("left", "right")}
            return next((s for s in ("text", "number") if s in sides), "")
        type_ = ""
        if kind == "identifier":
            local = self._local(node)
            type_ = local.type if local else self._fields.get(self._text(node), "")
        elif kind == "field_access" and self._field(node, "object") == "this":
            type_ = self._fields.get(self._field(node, "field"), "")
        elif kind == "method_invocation" and self._field(node, "name") in ("toString", "format"):
            return "text"
        if type_ in _NUMBER_TYPES:
            return "number"
        return {"String": "text", "char": "char"}.get(type_, "")

    def _member(self, node: Any) -> Expr:
        of, name = node.child_by_field_name("object"), self._field(node, "field")
        if self._text(of).rpartition(".")[2] == "HttpMethod":
            return Text(name)
        return Member(self._expr(of), name)

    def _called(self, node: Any) -> tuple[Call, Expr]:
        """The call *node* is, and the text it gives when it is one that builds a text."""
        if node.id not in self._read_calls:
            args = self._arguments(node)
            if node.type == "object_creation_expression":
                call = Call(
                    Name(self._class_name(node.child_by_field_name("type"))), args, {}, _lines(node)
                )
                built = self._made(node, call.name, args)
            else:
                of, name = node.child_by_field_name("object"), self._field(node, "name")
                if of is None or of.type == "super":
                    on: Expr = This(above=of is not None)
                else:
                    on = self._expr(of)
                call = Call(Member(on, _NAMES.get(name, name)), args, {}, _lines(node))
                built = self._built(of, on, name, args, call.lines) if of is not None else None
            self._read_calls[node.id] = call, built or call
        return self._read_calls[node.id]

    def _made(self, node: Any, name: str, args: tuple[Expr, ...]) -> Expr | None:
        if name in _TEXT_BUILDERS:  # `new StringBuilder(16)` is given a size, and no text
            given = [a for a in self._given(node) if self._sort(a) != "number"]
            return args[0] if given else Text("")
        if name == "URL" and len(args) == 2:
            return Call(Name("urljoin"), args, {}, _lines(node))
        return args[0] if name in ("URI", "URL", "String") and len(args) == 1 else None

    def _built(
        self, of: Any, on: Expr, name: str, args: tuple[Expr, ...], lines: tuple[int, int]
    ) -> Expr | None:
        """The text a call of Java's or Spring's own builds, in the names :mod:`.values` knows."""
        on_class = self._text(of)
        if args and (on_class, name) in _WRAPPERS:
            return args[0]
        if on_class == "String" and name == "format" and args:
            return Call(Member(args[0], "%"), args[1:], {}, lines)
        if on_class == _URI_BUILDER:
            return _LOST
        if kind := self._builder(of):
            match _BUILDS[kind].get(name), args:
                case "keeps", _:
                    return on
                case "puts", (other,):
                    return _joined(on, other)
                case "segments", _:
                    return _joined(on, *(x for a in args for x in (Text("/"), a)))
            return _LOST
        match name, args:
            case "formatted", _:
                return Call(Member(on, "%"), args, {}, lines)
            case ("concat", (other,)):
                return _joined(on, other)
            case ("equals", (other,)):
                return Equal(on, other)
            case ("substring", (Text() as start,)):
                return Call(Member(on, "slice"), (start, _NOTHING), {}, lines)
            case ("substring", (Text(), Text())):
                return Call(Member(on, "slice"), args, {}, lines)
        return None

    def _given(self, node: Any) -> list[Any]:
        given = node.child_by_field_name("arguments")
        return [a for a in given.named_children if a.type not in _COMMENTS] if given else []

    def _arguments(self, node: Any) -> tuple[Expr, ...]:
        return tuple(self._expr(a) for a in self._given(node))

    # -- Text ----------------------------------------------------------------

    def _text(self, node: Any) -> str:
        if node is None:
            return ""
        return self._source[node.start_byte : node.end_byte].decode("utf-8", "replace")

    def _field(self, node: Any, name: str) -> str:
        return self._text(node.child_by_field_name(name))

    def _type(self, node: Any) -> str:
        """The type a declaration *node* writes; for ``var``, that of the builder it is given."""
        name = self._type_name(node.child_by_field_name("type"))
        if name != "var":
            return name
        for declared in self._declarators(node):
            if (value := declared.child_by_field_name("value")) is not None:
                return {"text": "StringBuilder", "uri": _URI_BUILDER}.get(self._builder(value), "")
        return ""

    def _type_name(self, node: Any) -> str:
        """``List`` of ``java.util.List<String>``."""
        return re.sub(r"<.*", "", self._text(node), flags=re.DOTALL).rpartition(".")[2].strip()

    def _string(self, node: Any) -> str:
        if node.type == "character_literal":
            return self._text(node)[1:-1]
        return "".join(
            self._text(c)
            if c.type != "escape_sequence"
            else _ESCAPES.get(self._text(c), self._text(c)[1:])
            for c in node.named_children
        )


def _joined(first: Expr, *others: Expr) -> Joined:
    """One text of all, flat: a long chain is not a deep one."""
    return Joined((*(first.parts if isinstance(first, Joined) else (first,)), *others))


def _placeholders(text: str) -> Expr:
    """*text* with each ``${key:default}`` as the setting it is, under its environment name."""
    parts: list[Expr] = []
    at = 0
    for m in _PLACEHOLDER_RE.finditer(text):
        name = re.sub(r"\W", "_", m[1].strip().replace("-", "")).upper()
        default = (Text(m[2]),) if m[2] else ()
        parts += [
            Text(text[at : m.start()]),
            Call(Name("getenv"), (Text(name), *default), {}, (0, 0)),
        ]
        at = m.end()
    if "${" in text[at:]:  # one inside another
        return Unread("value")
    parts.append(Text(text[at:]))
    kept = tuple(p for p in parts if p != Text(""))
    return kept[0] if len(kept) == 1 else Joined(kept)


def _walk(node: Any) -> Iterator[Any]:
    waiting = [node]
    while waiting:
        yield (found := waiting.pop())
        waiting += reversed(found.named_children)


def _line(node: Any) -> int:
    return node.start_point[0] + 1


def _lines(node: Any) -> tuple[int, int]:
    return _line(node), node.end_point[0] + 1


def _leaves(node: Any) -> bool:
    """Whether *node* ends in a return or an error."""
    if node.type in _LEAVES:
        return True
    if node.type == "if_statement":
        arms = [node.child_by_field_name(x) for x in ("consequence", "alternative")]
        return all(a is not None and _leaves(a) for a in arms)
    if node.type == "block" or node.type.startswith("switch_"):
        inside = [c for c in node.named_children if c.type not in _COMMENTS]
        return bool(inside) and _leaves(inside[-1])
    return False
