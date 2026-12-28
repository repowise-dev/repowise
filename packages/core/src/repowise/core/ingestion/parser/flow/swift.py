"""Swift declarations as type-engine facts. Bodies are read by :mod:`.swift_body`.

What a file declares outside any type is one type of the kind ``package``, the first of
its header, and its imports are the header's members. An extension is a type of the kind
``impl`` with the type it extends as its target. A protocol has its own type parameters:
``Self``, then its associated types. The name of a parameter is its argument label. A
property whose type is not written holds the expression that says it as its ``value``.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from typing import Any

from ...lang_helpers.source_prep import SWIFT_RANGES
from ...lang_helpers.swift import arms_left_out, is_displaced
from ...models import CallSite
from ...type_engine.facts import Body, Bound, Expr, FlowFacts, Header, Member, Param, TRef, TypeDecl
from .swift_body import (
    NOT,
    TYPE_NODES,
    VOID,
    SwiftBody,
    bindings,
    child,
    library_type,
    named,
    parameters_of,
    simple,
    takes_async,
    text,
    type_in,
    type_ref,
    written_type,
)
from .symbols import SymbolIds

#: The type that holds what a file declares outside any type.
FILE = "<file>"
INIT = "init"
SUBSCRIPT = "subscript"
#: The mark of a declaration in an ``#if`` arm that a usual build does not compile.
LEFT_OUT = "left out"
#: What the mark of a body that declares types starts with. It is a modifier of the member
#: with the body, and the types have it in their space.
LOCAL = "local"
#: The mark of such a type in a block of the body: behind the block nobody sees it.
IN_BLOCK = "in block"
#: What the mark of a function of an extension that calls one of its own name starts with.
#: The labels of that call follow, then a :data:`BEHIND` for each closure behind its
#: parentheses: the type has such a one already.
TWICE = "twice "
BEHIND = "{"
#: The most different items of a literal that say what a property holds.
_MAX_ITEMS = 256
#: The modes of a parameter: ``T...``, ``inout T`` and ``@autoclosure () -> T``.
VARIADIC = "..."
INOUT = "inout"
AUTOCLOSURE = "auto"
#: Of a parameter that takes an ``async`` function.
ASYNC = "async"
#: What stands in front of the name a constraint sets equal to its type.
EQUAL = "="

_FUNCTIONS = frozenset(
    {
        "function_declaration",
        "protocol_function_declaration",
        "init_declaration",
        "deinit_declaration",
        "subscript_declaration",
    }
)
_PROPERTIES = frozenset({"property_declaration", "protocol_property_declaration"})
_WHOLE_BODY = frozenset({"statements", "function_body", "computed_property", "computed_getter"})
_TYPES = frozenset({"class_declaration", "protocol_declaration", "typealias_declaration"})
SELF: TRef = ("n", "Self", (), None)


def lower_swift(root: Any, source: bytes, ids: SymbolIds) -> FlowFacts:
    file = SwiftFile(ids, arms_left_out(source) if b"#if" in source else ())
    try:
        file.read(root)
    finally:
        ids.calls = file.calls
    return file.facts()


_DOTTED = re.compile(r"\w+(?:\.\w+)*")


def _modifiers(node: Any) -> tuple[str, ...]:
    held = child(node, "modifiers")
    parts = held.children if held is not None else ()
    # ``private(set)`` is about writing alone.
    made = [
        text(p).partition("(")[0].strip()
        for p in parts
        if p.type != "attribute" and p.is_named and not text(p).endswith("(set)")
    ]
    if "class" in made or (node.type in _FUNCTIONS and child(node, "class") is not None):
        made.append("static")
    if child(node, "async") is not None:
        made.append("async")
    return tuple(dict.fromkeys(made))


class _Open:
    """A type while its members are read."""

    def __init__(self, decl: TypeDecl, number: int) -> None:
        self.decl = decl
        self.number = number
        self.members: list[Member] = []
        #: What the initializer that nobody writes for a ``struct`` takes.
        self.stored: list[Param] = []


class SwiftFile:
    def __init__(self, ids: SymbolIds, left_out: Sequence[range] = ()) -> None:
        self.ids = ids
        self.left_out = left_out
        self.types: list[_Open] = []
        self.bodies: list[Body] = []
        self.empty: int | None = None
        self.calls: list[CallSite] = []
        self.imports: list[Member] = []
        self._extended: Counter[str] = Counter()
        #: The body whose local types are read, one inside the other, and the number of
        #: such bodies and of such types.
        self._scope = LOCAL
        self._scopes = 0
        self._locals = 0

    def facts(self) -> FlowFacts:
        types = tuple(t.decl._replace(members=tuple(t.members)) for t in self.types)
        return FlowFacts(Header(types, tuple(self.imports)), tuple(self.bodies))

    def read(self, root: Any) -> None:
        file = self._open(TypeDecl(FILE, "package"))
        statements = self._declarations(root, file)
        if statements:
            self._keep(
                file, Member("<script>", "script"), lambda r: _plain(r.statements(statements))
            )

    def _open(self, decl: TypeDecl) -> _Open:
        held = _Open(decl, len(self.types))
        self.types.append(held)
        return held

    # -- Types -------------------------------------------------------------

    def _declarations(self, node: Any, held: _Open) -> list[Any]:
        """What *node*, a file or the body of a type, declares. The rest is given back."""
        rest: list[Any] = []
        for part in node.children:
            kind = part.type
            rest += _calls_in_attributes(part)
            if kind in _FUNCTIONS:
                self._function(part, held)
            elif kind in _PROPERTIES:
                self._property(part, held)
            elif kind in _TYPES:
                self._type(part, held)
            elif kind == "enum_entry":
                self._cases(part, held)
            elif kind == "import_declaration":
                self._import(part)
            elif kind == "ERROR":
                rest += self._declarations(part, held)
            elif part.is_named and kind not in _SKIPPED:
                rest.append(part)
        return rest

    def local_type(self, node: Any, body: SwiftBody) -> None:
        """A type declared inside *body*. Its members do not see the names of the body, only
        its other types."""
        if body.scope is None:
            self._scopes += 1
            body.scope = f"{self._scope}/{self._scopes}"
        around, self._scope = self._scope, body.scope
        self._locals += 1
        self._type(node, self.types[0], f"{body.scope}#{self._locals}")
        self._scope = around

    def _type(self, node: Any, around: _Open, space: str = "") -> None:
        kind = _kind(node)
        at, name, target = self._head(node, kind)
        if name is None:
            return
        names, bounds = type_parameters(node)
        body = child(node, "class_body", "enum_class_body", "protocol_body")
        if kind == "protocol":
            names, bounds = self._associated(node, body, bounds)
        held = self._open(
            TypeDecl(
                name,
                kind,
                space or around.decl.space,
                names,
                bounds=bounds,
                bases=(target,) if kind == "typealias" else _bases(node),
                outer=around.number if around.number else None,
                mods=(*_modifiers(node), IN_BLOCK)
                if space and _in_block(node)
                else _modifiers(node),
                symbol_id=self.ids.at(node, text(at)) if at is not None else None,
                line=node.start_point[0] + 1,
                target=target,
            )
        )
        if body is None:
            return
        statements = self._declarations(body, held)
        if statements:
            self._keep(held, Member("<body>", "script"), lambda r: _plain(r.statements(statements)))
        if kind == "struct" and not any(m.name == INIT for m in held.members):
            made = Member(INIT, "constructor", tuple(held.stored), ret=SELF, mods=("memberwise",))
            held.members.append(made)

    def _head(self, node: Any, kind: str) -> tuple[Any, str | None, TRef]:
        """The node of the name of a type, the name, and what it extends or stands for."""
        if kind == "impl":
            target = type_ref(child(node, "user_type", *TYPE_NODES))
            shown = target[1] if target is not None and target[0] == "n" else "?"
            name = f"<{shown}#{self._extended[shown]}>"
            self._extended[shown] += 1
            return _last_name(child(node, "user_type")), name, target
        at = child(node, "type_identifier")
        if at is None:
            return None, None, None
        if kind != "typealias":
            return at, simple(at), None
        held = next((c for c in reversed(node.children) if c.type in TYPE_NODES), None)
        return at, simple(at), type_ref(held)

    @staticmethod
    def _associated(
        node: Any, body: Any, bounds: tuple[Bound, ...]
    ) -> tuple[tuple[str, ...], tuple[Bound, ...]]:
        """The parameters of the protocol *node*, those it writes behind its name first."""
        listed = child(node, "type_parameters")
        primary = [
            simple(child(p, "type_identifier"))
            for p in (listed.children if listed is not None else ())
            if p.type == "type_parameter"
        ]
        names, said = ["Self", *primary], list(bounds)
        for part in body.children if body is not None else ():
            if part.type != "associatedtype_declaration":
                continue
            name = simple(child(part, "type_identifier"))
            if name not in names:
                names.append(name)
            behind = False
            for held in part.children:
                behind = behind or held.type == "="
                if held.type in TYPE_NODES:
                    # What it is where nothing else says so.
                    said.append(Bound(f"?{name}" if behind else name, type_ref(held)))
            said += constraints(part)
        return tuple(names), tuple(said)

    def _import(self, node: Any) -> None:
        held = [simple(c) for c in named(child(node, "identifier") or node)]
        if held:
            mods = ("exported",) if "@_exported" in text(child(node, "modifiers")) else ()
            self.imports.append(Member(held[0], "import", mods=mods))

    # -- Members -----------------------------------------------------------

    def _keep(self, held: _Open, member: Member, read: Any) -> None:
        """Add *member* to *held* with the body that *read* reads. One that calls nothing
        has the empty body, so an edit of a body alone never changes what others see."""
        reader = SwiftBody(self)
        root = read(reader)
        if root is not None and reader.sites:
            self.bodies.append(Body(root, tuple(reader.sites)))
            member = member._replace(body=len(self.bodies) - 1)
        else:
            if self.empty is None:
                self.empty = len(self.bodies)
                self.bodies.append(Body(None))
            member = member._replace(body=self.empty)
        if reader.scope is not None:
            member = member._replace(mods=(*member.mods, reader.scope))
        if any(member.line in arm for arm in self.left_out):
            member = member._replace(mods=(*member.mods, LEFT_OUT))
        held.members.append(member)

    def function(self, node: Any) -> Member:
        """The function *node* declares, without its body."""
        names, bounds = type_parameters(node)
        params = tuple(_parameter(p, d) for p, d in parameters_of(node))
        mods = _modifiers(node)
        line = node.start_point[0] + 1
        if node.type == "init_declaration":
            made: TRef = ("opt", SELF) if child(node, "?") is not None else SELF
            return Member(
                INIT,
                "constructor",
                params,
                names,
                bounds,
                made,
                mods,
                symbol_id=self.ids.at(node, INIT),
                line=line,
            )
        returned = VOID
        behind = False
        for part in node.children:
            behind = behind or part.type == "->"
            if behind and part.type in TYPE_NODES:
                returned = type_ref(part)
                break
        if node.type == "subscript_declaration":
            symbol = self.ids.at(node, SUBSCRIPT)
            # ``subscript(at: Int)`` is called ``x[1]``: only two names make a label.
            params = tuple(
                q if _has_two_names(p) else q._replace(name="_")
                for q, (p, _) in zip(params, parameters_of(node), strict=True)
            )
            return Member(
                SUBSCRIPT, SUBSCRIPT, params, names, bounds, returned, mods, None, symbol, line
            )
        at = child(node, "simple_identifier")
        if node.type == "protocol_function_declaration":
            mods = (*mods, "abstract")
        if at is None:
            params = tuple(p._replace(name="_") for p in params)
        return Member(
            simple(at) if at is not None else _operator(node),
            "function",
            params,
            names,
            bounds,
            returned,
            mods,
            symbol_id=self.ids.at(node, text(at)) if at is not None else None,
            line=line,
        )

    def _function(self, node: Any, held: _Open) -> None:
        if node.type == "deinit_declaration":
            self._keep(
                held,
                Member("deinit", "deinit"),
                lambda r: _plain(r.body(child(node, "function_body"))),
            )
            return
        member = self.function(node)
        if held.decl.kind == "impl" and member.kind != SUBSCRIPT:
            member = member._replace(mods=(*member.mods, *_calls_alike(node, member.name)))
        self._keep(held, member, lambda r: r.function(node))
        for inside in _displaced(node):
            self._function(inside, held)

    def _property(self, node: Any, held: _Open) -> None:
        mods = _modifiers(node)
        if held.number == 0:
            mods = (*mods, "static")
        if node.type == "protocol_property_declaration":
            name = simple(child(child(node, "pattern"), "simple_identifier"))
            held.members.append(
                Member(name, "property", ret=written_type(node), mods=(*mods, "abstract"))
            )
            return
        for binding in bindings(node):
            at = child(binding[0], "simple_identifier")
            if at is None:
                self._taken_apart(binding[0], binding[2], held, mods)
            else:
                self._bound(node, simple(at), binding, held, mods)

    def _bound(
        self, node: Any, name: str, binding: Any, held: _Open, mods: tuple[str, ...]
    ) -> None:
        """One name that the property *node* declares."""
        _, written, value, block = binding
        computes = block is not None and block.type == "computed_property"
        own = (*mods, "computed") if computes else mods
        if not computes and "static" not in mods and (param := _stored(node, name, binding)):
            held.stored.append(param)
        reader = SwiftBody(self)
        read = reader.read(value)
        handed = None
        if written is None and read is None and not computes:
            written, handed = _wrapped(node, reader)
        member = Member(
            name,
            "property",
            ret=written,
            mods=own,
            line=node.start_point[0] + 1,
            value=(outline(read) or handed) if written is None else None,
        )
        parts = [("return", read)] if read is not None else []
        if block is not None:
            parts.append(reader.accessors(block))
        root = _plain(parts[0] if len(parts) == 1 else ("block", tuple(parts)))
        self._keep(held, member, _given(reader, root))

    def _taken_apart(self, pattern: Any, value: Any, held: _Open, mods: tuple[str, ...]) -> None:
        """``let (a, b) = value`` outside a body."""
        reader = SwiftBody(self)
        read = reader.read(value)
        names = [
            simple(c) for p in named(pattern) for c in p.children if c.type == "simple_identifier"
        ]
        for i, name in enumerate(names):
            part = ("member", outline(read), str(i), (), None)
            held.members.append(Member(name, "property", mods=mods, value=part))
        self._keep(held, Member("<let>", "script"), _given(reader, _plain(read)))

    def _cases(self, node: Any, held: _Open) -> None:
        """The cases of an ``enum``. A call of one runs no function."""
        name = ""
        for part in node.children:
            if part.type == "simple_identifier":
                name = simple(part)
                held.members.append(Member(name, "property", ret=SELF, mods=("static", "case")))
            elif part.type == "enum_type_parameters" and name:
                held.members[-1] = Member(
                    name, "case", _case_values(part), ret=SELF, mods=("static",)
                )


_SKIPPED = frozenset(
    {
        "comment",
        "multiline_comment",
        "directive",
        "diagnostic",
        "shebang_line",
        "modifiers",
        "associatedtype_declaration",
        "macro_declaration",
        "operator_declaration",
        "precedence_group_declaration",
        "type_parameters",
        "type_constraints",
        "inheritance_specifier",
        "simple_identifier",
        "type_identifier",
        "user_type",
    }
)


def _plain(root: Expr) -> Expr:
    """*root* as the body of something without parameters."""
    return ("func", (), (), root) if root is not None else None


def _given(reader: SwiftBody, root: Expr) -> Any:
    """What :meth:`SwiftFile._keep` asks for where *root* was read before."""

    def read(kept: SwiftBody) -> Expr:
        kept.sites, kept.scope = reader.sites, reader.scope
        return root

    return read


def _displaced(node: Any) -> Iterable[Any]:
    """The members of the type that a lost brace put inside the function *node*."""
    if not node.has_error:
        return
    for at in node.children:
        kind = at.type
        if kind in _FUNCTIONS and is_displaced(at):
            yield at
        elif kind not in _TYPES:
            yield from _displaced(at)


def _kind(node: Any) -> str:
    if node.type == "protocol_declaration":
        return "protocol"
    if node.type == "typealias_declaration":
        return "typealias"
    word = next((c.type for c in node.children if c.type in _KINDS), "class")
    return "impl" if word == "extension" else word


_KINDS = frozenset({"class", "struct", "enum", "actor", "extension"})


def _last_name(node: Any) -> Any:
    held = [c for c in node.children if c.type == "type_identifier"] if node is not None else []
    return held[-1] if held else None


def _bases(node: Any) -> tuple[TRef, ...]:
    held = (c for c in node.children if c.type == "inheritance_specifier")
    bases: list[TRef] = []
    for specifier in held:
        ref = type_ref(child(specifier, *TYPE_NODES))
        if ref is not None and ref[0] == "all":
            bases += ref[1]
        elif ref is not None and ref != ("unread",):
            bases.append(ref)
    return tuple(bases)


def type_parameters(node: Any) -> tuple[tuple[str, ...], tuple[Bound, ...]]:
    """The names and the bounds of the type parameters *node* declares."""
    names: list[str] = []
    bounds: list[Bound] = []
    declared = child(node, "type_parameters")
    for param in declared.children if declared is not None else ():
        if param.type != "type_parameter":
            continue
        at = child(param, "type_identifier")
        if at is None:
            inside = child(param, "type_parameter_pack")
            at = _last_name(child(inside, "user_type")) if inside is not None else None
        if at is None:
            continue
        names.append(simple(at))
        limit = type_ref(child(param, *TYPE_NODES))
        if limit is not None:
            bounds.append(Bound(names[-1], limit))
    return tuple(names), (*bounds, *constraints(node))


def constraints(node: Any) -> list[Bound]:
    """What the ``where`` clause of *node* says. ``T.Element == X`` is a bound of the
    parameter ``=T.Element``."""
    made: list[Bound] = []
    clause = child(node, "type_constraints")
    for part in clause.children if clause is not None else ():
        held = part.children[0] if part.type == "type_constraint" and part.children else None
        if held is None:
            continue
        names = [simple(c) for c in named(child(held, "identifier") or held)]
        path = ".".join(names[1:] if names[:1] == ["Self"] and len(names) > 1 else names)
        written = type_ref(next((c for c in reversed(held.children) if c.type in TYPE_NODES), None))
        equal = EQUAL if held.type == "equality_constraint" else ""
        made.append(Bound(equal + path, written))
    return made


def _parameter(node: Any, default: Any) -> Param:
    names = [c for c in node.children if c.type == "simple_identifier"]
    written = next((c for c in node.children if c.type in TYPE_NODES), None)
    ref = type_ref(written)
    modifiers = text(child(node, "parameter_modifiers"))
    after = node.next_sibling
    mode = None
    if any(c.type == "..." for c in node.children) or (after is not None and after.type == "..."):
        mode = VARIADIC
    elif "@autoclosure" in modifiers and ref is not None and ref[0] == "fn":
        mode, ref = AUTOCLOSURE, ref[2]
    elif "inout" in modifiers:
        mode = INOUT
    else:
        mode = _function_mode(written)
    return Param(simple(names[0]) if names else "_", ref, mode, ("null",) if default else None)


def _function_mode(written: Any) -> str | None:
    """How the closure is handed over that goes where the type *written* is asked for."""
    return ASYNC if takes_async(written) else None


def _in_block(node: Any) -> bool:
    """Whether the type *node* stands in a ``do``, a closure, a local function or the like."""
    around = node.parent
    while around is not None and around.type in _WHOLE_BODY:
        around = around.parent
    if around is None or around.type not in _FUNCTIONS | _PROPERTIES:
        return True
    return around.parent is not None and around.parent.type == "statements"


def _operator(node: Any) -> str:
    """What the function *node* is called where that is no word: ``==``."""
    held = node.children
    after = next((i for i, c in enumerate(held) if c.type == "func"), len(held)) + 1
    if after >= len(held):
        return ""
    name = text(held[after])
    return NOT if held[after].type == "bang" else SWIFT_RANGES.get(name, name)


def _has_two_names(parameter: Any) -> bool:
    return sum(c.type == "simple_identifier" for c in parameter.children) > 1


def _calls_in_attributes(node: Any) -> list[Any]:
    """The values with calls that the attributes of the declaration *node* take:
    ``@Parameter(from: Source())``."""
    modifiers = node.children[0] if node.children else None
    if modifiers is None or modifiers.type != "modifiers":
        return []
    return [
        value
        for attribute in modifiers.children
        if attribute.type == "attribute"
        for value in attribute.children
        if value.is_named and value.type != "user_type" and "(" in text(value)
    ]


def _wrapped(node: Any, reader: SwiftBody) -> tuple[TRef, Expr]:
    """The type, or the value, that the wrapper of the property *node* gives it:
    ``@Environment(Theme.self)``, and ``@Environment(\\.theme)``, which is a member of
    ``EnvironmentValues``. Other wrappers with a key path name their values the same way."""
    modifiers = child(node, "modifiers")
    for attribute in modifiers.children if modifiers is not None else ():
        held = child(attribute, "navigation_expression")
        if attribute.type != "attribute" or held is None:
            continue
        wrapper = simple(child(attribute, "user_type"))
        of, _, last = text(held).rpartition(".")
        if last == "self" and wrapper == "Environment" and _DOTTED.fullmatch(of):
            made: TRef = None
            for name in of.split("."):
                made = ("n", name, (), made)
            return made, None
        value = _in_values(wrapper, reader.read(held))
        if value is not None:
            return None, value
    return None, None


def _in_values(wrapper: str, path: Expr) -> Expr:
    """What the key path *path* of *wrapper* leads to, as members of its values."""
    if path is None or path[0] != "keypath" or path[1] is not None or not all(path[2]):
        return None
    value: Expr = ("as", None, ("n", f"{wrapper}Values", (), None), "")
    for name in path[2]:
        value = ("member", value, name, (), None)
    return value


def _may_call_itself(body: str, call: str) -> bool:
    """Whether *call* stands in *body* on its own or behind ``self.``: most do not, and
    are not looked through."""
    at = body.find(call)
    while at >= 0:
        before = body[at - 1 : at]
        if before == "." and body.endswith("self.", 0, at):
            return True
        if before != "." and before != "_" and not before.isalnum():
            return True
        at = body.find(call, at + 1)
    return False


def _calls_alike(node: Any, name: str) -> tuple[str, ...]:
    """The marks of the calls of *name* on ``self`` in the body of *node*."""
    body = child(node, "function_body")
    if not _may_call_itself(text(body), f"{name}("):
        return ()
    marks: dict[str, None] = {}
    pending = [body]
    while pending:
        at = pending.pop()
        pending += at.children
        if at.type == "call_expression" and text(at.children[0]) in (name, f"self.{name}"):
            suffix = child(at, "call_suffix")
            listed = child(suffix, "value_arguments")
            parts = (
                [c for c in listed.children if c.type == "value_argument"]
                if listed is not None
                else []
            )
            written = (child(part, "value_argument_label") for part in parts)
            labels = labels_of(simple(w) if w is not None else None for w in written)
            closures = sum(c.type == "lambda_literal" for c in suffix.children)
            marks[TWICE + labels + BEHIND * closures] = None
    return tuple(marks)


def labels_of(labels: Iterable[str | None]) -> str:
    """``_:with:``"""
    return "".join(f"{label or '_'}:" for label in labels)


def _stored(node: Any, name: str, binding: Any) -> Param | None:
    """The parameter that the initializer nobody writes has for the *name* that the property
    *node* stores, None for a ``let`` with a value."""
    pattern, written, value, _ = binding
    varies = text(child(node, "value_binding_pattern")) == "var"
    if value is not None and not varies:
        return None
    given = value is not None or _starts_with_a_value(node, written, varies)
    annotation = pattern.next_sibling
    says = type_in(annotation) if annotation is not None else None
    return Param(name, written, _function_mode(says), ("null",) if given else None)


def _starts_with_a_value(node: Any, written: Any, varies: bool) -> bool:
    """A ``T?`` that varies starts as ``nil``, and the wrapper of a property may give a value."""
    if varies and written is not None and written[0] == "opt":
        return True
    return child(child(node, "modifiers") or node, "attribute") is not None


def _case_values(node: Any) -> tuple[Param, ...]:
    made: list[Param] = []
    label = "_"
    behind = False
    for part in node.children:
        if part.type == "simple_identifier" and not behind:
            label = simple(part)
        elif part.type in TYPE_NODES:
            made.append(Param(label, type_ref(part)))
            label = "_"
        elif part.type == "=":
            behind = True
            made[-1:] = [p._replace(default=("null",)) for p in made[-1:]]
        elif part.type == ",":
            behind = False
    return tuple(made)


def outline(expr: Expr) -> Expr:
    """*expr* as other files see it: without the places of its calls, and without the
    closures it hands over, whose bodies say nothing about its type."""
    if expr is None:
        return None
    form = expr[0]
    if form in ("name", "dot"):
        return (*expr[:3], None)
    if form == "member":
        return ("member", outline(expr[1]), *expr[2:4], None)
    if form == "type":
        return expr[:2]
    if form == "call":
        args = tuple((label, mode, _handed_over(value)) for label, mode, value in expr[2])
        return ("call", outline(expr[1]), args)
    if form == "index":
        return ("index", outline(expr[1]), ())
    if form in ("unwrap", "chain", "typeof"):
        return (form, outline(expr[1]))
    if form in ("coalesce", "compare"):
        return (form, outline(expr[1]), outline(expr[2]), *expr[3:])
    if form == "op":
        return ("op", expr[1], outline(expr[2]), outline(expr[3]))
    if form == "choice":
        return ("choice", None, tuple(map(outline, expr[2])))
    if form == "as":
        return ("as", None, *expr[2:])
    if form == "typed":
        return ("typed", (), expr[2])
    if form == "str":
        return ("str", ())
    if form == "tuple":
        return ("tuple", tuple(map(outline, expr[1])), expr[2])
    if form == "items":
        return ("items", _one_of_each(map(outline, expr[1]), None))
    if form == "pairs":
        pairs = ((outline(k), outline(v)) for k, v in expr[1])
        return ("pairs", _one_of_each(pairs, (None, None)))
    if form == "lambda":
        return ("lambda", expr[1], _sites_out(expr[2]), *expr[3:])
    return expr if form in ("lit", "num", "null", "this", "base", "keypath") else None


def _one_of_each(items: Iterable[Any], unread: Any) -> tuple[Any, ...]:
    """*items* without those that say the same again, so that a table of thousands is not
    kept twice. One with too many to read ends in *unread*, and nobody knows what it holds."""
    kept: dict[Any, None] = {}
    for item in items:
        if len(kept) == _MAX_ITEMS:
            return (*kept, unread)
        kept[item] = None
    return tuple(kept)


def _handed_over(value: Expr) -> Expr:
    if value is not None and value[0] == "lambda":
        return ("lambda", value[1], None, True, False, None, None)
    return outline(value)


def _sites_out(expr: Any) -> Any:
    """*expr* with no site in it."""
    if not isinstance(expr, tuple):
        return expr
    if expr and expr[0] in ("name", "dot") and len(expr) == 4 and isinstance(expr[1], str):
        return (*expr[:3], None)
    if expr and expr[0] == "member" and len(expr) == 5:
        return ("member", _sites_out(expr[1]), *expr[2:4], None)
    if expr and expr[0] == "type" and len(expr) == 3:
        return expr[:2]
    if expr and expr[0] == "named":
        return ("named", _sites_out(expr[1]), None)
    return tuple(map(_sites_out, expr))


__all__ = [
    "ASYNC",
    "AUTOCLOSURE",
    "EQUAL",
    "FILE",
    "INIT",
    "INOUT",
    "LEFT_OUT",
    "LOCAL",
    "SELF",
    "TWICE",
    "VARIADIC",
    "labels_of",
    "library_type",
    "lower_swift",
]
