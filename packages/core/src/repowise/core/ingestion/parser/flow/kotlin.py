"""Kotlin declarations as type-engine facts. Bodies are read by :mod:`.kotlin_body`.

What a file declares outside any class is one type of the kind ``package``, the first of
its header. Its imports are the header's members, by the name they give, ``*`` for all
that a package or a type holds. A member whose type is not written holds the expression
that says it as its ``value``. A class inside a body is a type of the header too, but its
bodies stay in the body around it, whose names they see.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ...models import CallSite
from ...type_engine.facts import Body, Expr, FlowFacts, Header, Member, Param, TRef, TypeDecl
from .kotlin_body import (
    BOOLEAN,
    INT,
    STRING,
    UNIT,
    KotlinBody,
    child,
    initial_value,
    library_type,
    named,
    parameters,
    receiver_type,
    returned_type,
    simple,
    text,
    type_parameters,
    type_ref,
)
from .symbols import SymbolIds

#: The type that holds what a file declares outside any class.
FILE = "<file>"
#: The member that runs what a class does when it is made.
INIT = "<init>"
CONSTRUCTOR = ".ctor"

_TYPE_NODES = frozenset(
    {"class_declaration", "object_declaration", "companion_object", "object_literal"}
)
_TYPE_FORMS = (
    "user_type",
    "nullable_type",
    "function_type",
    "parenthesized_type",
    "non_nullable_type",
)


def lower_kotlin(root: Any, _source: bytes, ids: SymbolIds) -> FlowFacts:
    file = KotlinFile(ids)
    try:
        file.read(root)
    finally:
        ids.calls = file.calls
    return file.facts()


def _modifiers(node: Any) -> tuple[str, ...]:
    """The keywords in front of a declaration, ``fun`` for a ``fun interface`` too."""
    held = child(node, "modifiers")
    words = [
        text(c) for c in (held.children if held is not None else ()) if c.type.endswith("modifier")
    ]
    if node.type == "class_declaration" and child(node, "fun") is not None:
        words.append("fun")
    return tuple(words)


class _Open:
    """A type while its members are read."""

    def __init__(self, decl: TypeDecl, number: int, reader: KotlinBody | None) -> None:
        self.decl = decl
        self.number = number
        self.members: list[Member] = []
        #: The body around a local type, which reads the bodies of its members too.
        self.reader = reader
        #: Those bodies: ``(name, place among the members of that name, body, value)``.
        self.parts: list[tuple[str, int, Expr, Expr]] = []


class KotlinFile:
    def __init__(self, ids: SymbolIds) -> None:
        self.ids = ids
        self.space = ""
        self.types: list[_Open] = []
        self.bodies: list[Body] = []
        self.empty: int | None = None
        self.calls: list[CallSite] = []
        self.imports: list[Member] = []
        #: The type a broken file declared last, and the column it starts in.
        self.last: tuple[_Open, int] | None = None

    def facts(self) -> FlowFacts:
        types = tuple(t.decl._replace(members=tuple(t.members)) for t in self.types)
        return FlowFacts(Header(types, tuple(self.imports)), tuple(self.bodies))

    def read(self, root: Any) -> None:
        header = child(root, "package_header")
        if header is not None:
            self.space = _path(child(header, "qualified_identifier", "identifier"))
        file = self._open(TypeDecl(FILE, "package", self.space), None)
        statements: list[Any] = []
        self._declarations(root, file, statements)
        if statements:
            self._keep(file, Member("<script>", "script"), lambda r: r._statements(statements))

    # -- Types -------------------------------------------------------------

    def _open(self, decl: TypeDecl, reader: KotlinBody | None) -> _Open:
        held = _Open(decl, len(self.types), reader)
        self.types.append(held)
        return held

    def _declarations(self, node: Any, held: _Open, statements: list[Any]) -> None:
        """What *node*, a file or the body of a class, declares; the rest is a statement."""
        for part in node.children:
            match part.type:
                case "function_declaration":
                    self._function(part, self._holder(part, held))
                case "property_declaration":
                    self._property(part, held)
                case "class_declaration" | "object_declaration" | "companion_object":
                    made = self._type(part, held, None, held.reader)
                    if held.number == 0 and node.has_error:
                        self.last = (made, part.start_point[1])
                case "secondary_constructor":
                    self._constructor(part, held)
                case "anonymous_initializer":
                    statements.append(child(part, "block"))
                case "enum_entry":
                    self._enum_entry(part, held)
                case "type_alias":
                    self._alias(part, held)
                case "import":
                    self._import(part)
                case "ERROR":
                    self._declarations(part, held, statements)
                case "class" | "interface" | "object":
                    held = self._unread_type(part, held)
                case "package_header" | "import_list" | "getter" | "setter" | "shebang":
                    pass
                case _:
                    if part.is_named and part.type != "file_annotation":
                        statements.append(part)

    def _holder(self, function: Any, held: _Open) -> _Open:
        """What declares *function*. Where the grammar closed a class too early, the rest of
        its functions stand in the file, still indented behind it."""
        if held.number != 0 or self.last is None:
            return held
        around, column = self.last
        if function.start_point[1] > column:
            return around
        self.last = None
        return held

    def _type(
        self, node: Any, around: _Open, given: str | None, reader: KotlinBody | None
    ) -> _Open:
        """The type *node* declares inside *around*, called *given* where it has no name."""
        at = child(node, "identifier")
        mods = _modifiers(node)
        kind = _kind(node, mods)
        name = given or (simple(at) if at is not None else "Companion")
        names, ways, bounds = type_parameters(node)
        top = around.number == 0 and reader is None
        held = self._open(
            TypeDecl(
                name,
                kind,
                self.space,
                names,
                ways,
                bounds,
                outer=None if top else around.number,
                mods=(*mods, "local") if reader is not None else mods,
                symbol_id=self.ids.at(node, text(at)) if at is not None else None,
                line=node.start_point[0] + 1,
            ),
            reader,
        )
        self._inside(node, held, kind, mods)
        if reader is not None and given is None:
            around.parts.append((name, -1, ("local", name, None, tuple(held.parts)), None))
        return held

    def _inside(self, node: Any, held: _Open, kind: str, mods: tuple[str, ...]) -> None:
        """What the type *node* declares, added to *held*."""
        primary = child(node, "primary_constructor")
        written = child(primary, "class_parameters") if primary is not None else None
        body = child(node, "class_body", "enum_class_body")
        if kind in ("class", "enum") and not self._has_own_constructor(primary, body):
            self._primary(held, primary, written)
        statements: list[Any] = []
        if body is not None:
            self._declarations(body, held, statements)
        if kind == "enum" or (kind == "class" and "data" in mods):
            self._generated(node, held)
        self._initializer(node, held, written, statements)

    def _unread_type(self, keyword: Any, around: _Open) -> _Open:
        """The type whose *keyword* stands alone, as the grammar gave up inside it: what
        follows is its own, and its unread base says that there may be more."""
        at = keyword.next_named_sibling
        if at is None or at.type != "identifier":
            return around
        outer = None if around.number == 0 else around.number
        decl = TypeDecl(simple(at), keyword.type, self.space, bases=(None,), outer=outer)
        return self._open(decl._replace(line=at.start_point[0] + 1), around.reader)

    @staticmethod
    def _has_own_constructor(primary: Any, body: Any) -> bool:
        """Whether a class writes constructors and none of them in its header."""
        if primary is not None or body is None:
            return False
        return child(body, "secondary_constructor") is not None

    def _primary(self, held: _Open, primary: Any, written: Any) -> None:
        held.members.append(
            Member(
                CONSTRUCTOR,
                "constructor",
                parameters(written),
                mods=("primary", *(_modifiers(primary) if primary is not None else ())),
                symbol_id=held.decl.symbol_id,
                line=held.decl.line,
            )
        )
        for part in written.children if written is not None else ():
            if part.type == "class_parameter" and child(part, "val", "var") is not None:
                held.members.append(
                    Member(
                        simple(child(part, "identifier")),
                        "property",
                        ret=type_ref(child(part, *_TYPE_FORMS)),
                        mods=_modifiers(part),
                    )
                )

    def _generated(self, node: Any, held: _Open) -> None:
        """The functions the compiler writes for a ``data`` or an ``enum class``."""
        own: TRef = ("self",)
        made: list[tuple[str, tuple[Param, ...], TRef]]
        if held.decl.kind == "enum":
            name = Param("value", STRING)
            made = [("values", (), ("n", "kotlin.Array", (own,), None)), ("valueOf", (name,), own)]
        else:
            params = held.members[0].params
            copied = tuple(p._replace(default=("null",)) for p in params)
            made = [("copy", copied, own)]
            made += [(f"component{i + 1}", (), p.type) for i, p in enumerate(params)]
            made += [("toString", (), STRING), ("hashCode", (), INT)]
            made.append(("equals", (Param("other", library_type("Any")),), BOOLEAN))
        written = {member.name for member in held.members}
        mods = ("static",) if held.decl.kind == "enum" else ("operator",)
        held.members += [
            Member(name, "function", given, ret=ret, mods=mods, symbol_id=self.ids.at(node, name))
            for name, given, ret in made
            if name not in written
        ]

    def _initializer(self, node: Any, held: _Open, written: Any, statements: list[Any]) -> None:
        """The bases, and the member that runs what stands outside every other one."""
        specifiers = child(node, "delegation_specifiers")
        bases: list[TRef] = []
        made: list[tuple[Any, Any]] = []
        delegates: list[Any] = []
        for part in specifiers.children if specifiers is not None else ():
            if part.type != "delegation_specifier" or not part.children:
                continue
            base = next((c for c in part.children if c.is_named), None)
            if base is None:
                continue
            if base.type == "constructor_invocation":
                args, base = child(base, "value_arguments"), child(base, *_TYPE_FORMS)
                if base is not None:
                    made.append((base, args))
            elif base.type == "explicit_delegation":
                delegates += [c for c in named(base) if c.type not in _TYPE_FORMS]
                base = child(base, *_TYPE_FORMS)
            bases.append(type_ref(base))
        if held.decl.kind == "enum":
            bases.append(library_type("Enum"))
        held.decl = held.decl._replace(bases=tuple(bases))

        def body(reader: KotlinBody) -> Expr:
            read = list(self.defaults(written, reader))
            for base, args in made:
                name = next((c for c in reversed(base.children) if c.type == "identifier"), base)
                site = reader.site(name, text(name), None, len(named(args)) if args else 0)
                read.append(("super", type_ref(base), reader.arguments(args, ""), site))
            read += [reader.read(c) for c in (*delegates, *statements)]
            return ("block", tuple(read)) if read else None

        self._keep(held, Member(INIT, "init", mods=("init",)), body)

    def _enum_entry(self, node: Any, held: _Open) -> None:
        name = simple(child(node, "identifier"))
        args, body = child(node, "value_arguments"), child(node, "class_body")
        entry = Member(name, "property", ret=("self",), mods=("static", "entry"))
        if args is None:
            held.members.append(entry)
        else:
            # The entry makes one of its own class, which is no call worth an edge.
            self._keep(held, entry, lambda r: ("own", r.arguments(args, ""), None))
        if body is not None:
            decl = TypeDecl(f"<{name}>", "object", self.space, bases=(("self",),))
            decl = decl._replace(outer=held.number, line=node.start_point[0] + 1)
            inside, statements = self._open(decl, held.reader), []
            self._declarations(body, inside, statements)
            if statements:
                self._keep(
                    inside,
                    Member(INIT, "init"),
                    lambda r: r._statements(statements),
                )

    def _alias(self, node: Any, held: _Open) -> None:
        at = child(node, "identifier")
        names, ways, _ = type_parameters(node)
        behind = [c for c in node.children if c.type in _TYPE_FORMS]
        self._open(
            TypeDecl(
                simple(at),
                "typealias",
                self.space,
                names,
                ways,
                outer=None if held.number == 0 else held.number,
                mods=_modifiers(node),
                symbol_id=self.ids.at(node, text(at)),
                line=node.start_point[0] + 1,
                target=type_ref(behind[-1]) if behind else None,
            ),
            None,
        )

    def _import(self, node: Any) -> None:
        full = _path(child(node, "qualified_identifier"))
        if not full:
            return
        if child(node, "*") is not None:
            name = "*"
        else:
            other = child(node, "identifier")
            name = simple(other) if other is not None else full.rpartition(".")[2]
        self.imports.append(Member(name, "import", value=("import", full)))

    # -- Members -----------------------------------------------------------

    def _keep(self, held: _Open, member: Member, read: Callable[[KotlinBody], Expr]) -> None:
        """Add *member* to *held* with the body that *read* reads."""
        reader, root = self._read(held, read)
        self._place(held, member, root, reader)

    def _read(self, held: _Open, read: Callable[[KotlinBody], Expr]) -> tuple[KotlinBody, Expr]:
        reader = held.reader or KotlinBody(self, held.number)
        around, reader.owner = reader.owner, held.number
        root = read(reader)
        reader.owner = around
        return reader, root

    def _no_calls(self) -> int:
        """The body of every member of the file that calls nothing."""
        if self.empty is None:
            self.empty = len(self.bodies)
            self.bodies.append(Body(None))
        return self.empty

    def _place(self, held: _Open, member: Member, root: Expr, reader: KotlinBody) -> None:
        """Add *member*, whose body *root* was read by *reader*. One that calls nothing
        has the empty body, so an edit of a body alone never changes what other files see."""
        if held.reader is not None:
            if root is not None:
                place = sum(m.name == member.name for m in held.members)
                held.parts.append((member.name, place, root, member.value))
            if member.value is not None:
                member = member._replace(value=("captured",))
        elif root is not None and reader.sites:
            self.bodies.append(Body(root, tuple(reader.sites)))
            member = member._replace(body=len(self.bodies) - 1)
        else:
            member = member._replace(body=self._no_calls())
        held.members.append(member)

    def function(self, node: Any) -> Member:
        """The function *node* declares, without its body."""
        at = child(node, "identifier")
        written = child(node, "function_value_parameters")
        names, _, bounds = type_parameters(node)
        params, extended = parameters(written), receiver_type(node, at)
        if extended is not None:
            params = (Param("this", extended, "this"), *params)
        returned = returned_type(node)
        body, mods = child(node, "function_body"), _modifiers(node)
        if returned is None and (body is None or child(body, "=") is None):
            returned = UNIT
        if body is None and "abstract" not in mods:
            mods = (*mods, "abstract")
        return Member(
            simple(at),
            "function",
            params,
            names,
            bounds,
            returned,
            mods,
            extended,
            self.ids.at(node, text(at)),
            node.start_point[0] + 1,
        )

    def _function(self, node: Any, held: _Open) -> None:
        if child(node, "identifier") is None:
            return
        member = self.function(node)
        written, block = child(node, "function_value_parameters"), child(node, "function_body")

        def body(reader: KotlinBody) -> Expr:
            nonlocal member
            defaults = self.defaults(written, reader)
            read = reader.body(block)
            if member.ret is None:
                member = member._replace(value=read)
            return ("block", (*defaults, read)) if defaults else read

        reader, root = self._read(held, body)
        self._place(held, member, root, reader)

    @staticmethod
    def defaults(written: Any, reader: KotlinBody) -> tuple[Expr, ...]:
        """The defaults of parameters, each as a name that holds its value."""
        read: list[Expr] = []
        last: TRef = None
        for part in written.children if written is not None else ():
            if part.type == "class_parameter":
                value = initial_value(part)
                if value is not None:
                    last = type_ref(child(part, *_TYPE_FORMS))
                    read.append(("bind", "_", last, reader.read(value)))
            elif part.type == "parameter":
                last = type_ref(child(part, *_TYPE_FORMS))
            elif part.is_named and part.prev_sibling is not None and part.prev_sibling.type == "=":
                read.append(("bind", "_", last, reader.read(part)))
        return tuple(read)

    def _constructor(self, node: Any, held: _Open) -> None:
        written = child(node, "function_value_parameters")
        chained, block = child(node, "constructor_delegation_call"), child(node, "block")
        base = held.decl.bases[0] if held.decl.bases else None
        called = held.decl.name.partition("<")[0]

        def body(reader: KotlinBody) -> Expr:
            read = list(self.defaults(written, reader))
            if chained is not None:
                at = chained.children[0]
                args = child(chained, "value_arguments")
                own = at.type == "this"
                name = held.decl.name if own or base is None else str(base[1])
                site = reader.site(at, name, None, len(named(args)) if args else 0)
                given = reader.arguments(args, "")
                read.append(("own", given, site) if own else ("super", None, given, site))
            if block is not None:
                read.append(reader.read(block))
            return ("block", tuple(read)) if read else None

        made = Member(
            CONSTRUCTOR,
            "constructor",
            parameters(written),
            ret=UNIT,
            mods=_modifiers(node),
            symbol_id=self.ids.at(node, called) or self.ids.at(node, f"`{called}`"),
            line=node.start_point[0] + 1,
        )
        self._keep(held, made, body)

    def _property(self, node: Any, held: _Open) -> None:
        names = child(node, "variable_declaration")
        at = child(names, "identifier") if names is not None else None
        if at is None:
            # ``val (a, b) = pair`` in a script.
            self._keep(held, Member("<script>", "script"), lambda r: r.read(node))
            return
        returned = type_ref(child(names, *_TYPE_FORMS))
        extended = receiver_type(node, names)
        start, delegate = initial_value(node), child(node, "property_delegate")
        getter = child(node, "getter")
        if returned is None and getter is not None:
            returned = type_ref(child(getter, *_TYPE_FORMS))
        mods = _modifiers(node)
        if start is not None or delegate is not None:
            mods = (*mods, "init")
        member = Member(
            simple(at),
            "property",
            (Param("this", extended, "this"),) if extended is not None else (),
            type_parameters(node)[0],
            type_parameters(node)[2],
            returned,
            mods,
            extended,
            self.ids.at(node, text(at)),
            node.start_point[0] + 1,
        )
        value: Expr = None

        def body(reader: KotlinBody) -> Expr:
            nonlocal value
            read: list[Expr] = []
            if start is not None:
                value = reader.read(start)
                read.append(("return", value, None))
            elif delegate is not None:
                inside = named(delegate)
                value = ("delegate", reader.read(inside[0]) if inside else None)
                read.append(value)
            for accessor in node.children:
                if accessor.type in ("getter", "setter"):
                    made = _accessor(accessor, reader)
                    if made is not None:
                        read.append(made)
                        if value is None and accessor.type == "getter":
                            value = made[2]
            return ("block", tuple(read)) if read else None

        reader, root = self._read(held, body)
        if returned is None:
            member = member._replace(value=value)
        self._place(held, member, root, reader)

    # -- Types inside a body -----------------------------------------------

    def local_type(self, node: Any, name: str | None, reader: KotlinBody) -> Expr:
        """The class or the object *node* declares inside the body *reader* reads."""
        given = f"{name or ''}<{len(self.types)}>"
        held = self._type(node, self.types[reader.owner], given, reader)
        return ("local", given, name, tuple(held.parts))


def _accessor(node: Any, reader: KotlinBody) -> Any:
    """What a getter or a setter runs, with the names it has besides the property's."""
    inside = reader.body(child(node, "function_body"))
    if inside is None:
        return None
    bound = ["field"]
    if node.type == "setter":
        given = child(node, "identifier", "parameter", "parameter_with_optional_type")
        given = (child(given, "identifier") or given) if given is not None else None
        bound.append(simple(given) if given is not None else "value")
    return ("accessor", tuple(bound), inside)


def _kind(node: Any, mods: tuple[str, ...]) -> str:
    if node.type == "companion_object":
        return "companion"
    if node.type != "class_declaration":
        return "object"
    if child(node, "interface") is not None:
        return "interface"
    return "enum" if "enum" in mods else "class"


def _path(node: Any) -> str:
    """``a.b.C`` as a package or an import writes it."""
    return "".join(text(node).split()).replace("`", "") if node is not None else ""
