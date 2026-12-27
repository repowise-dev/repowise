"""Java declarations as type-engine facts. Bodies are read by :mod:`.java_body`.

An import is a member of the file under the name it gives: ``("import", full name,
whether it is static)``, the name ``*`` for ``import a.b.*``.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from ...models import Symbol
from ...return_types import declared_return_type, signature_parameters
from ...type_engine.facts import (
    REST,
    Body,
    Bound,
    Expr,
    FlowFacts,
    Header,
    Member,
    Param,
    TRef,
    TypeDecl,
)
from .java_body import OBJECT, BodyReader, is_constant, named
from .symbols import SymbolIds

_TYPE_NODES = {
    "class_declaration": "class",
    "interface_declaration": "interface",
    "enum_declaration": "enum",
    "record_declaration": "record",
    "annotation_type_declaration": "interface",
}
#: What a class of each kind derives from without a word.
_IMPLIED = {"enum": "java.lang.Enum", "record": "java.lang.Record"}
#: The modifier of a member that the language itself adds.
IMPLIED = "implied"
#: The modifier of a member that an annotation processor adds.
MADE = "made"
#: The modifier of a class that stands in a body.
LOCAL = "local"

_TOKEN = re.compile(r"[^\W\d][\w$]*|\.\.\.|\[\s*\]|[<>,.?&]")
_ANNOTATION = re.compile(r"@[\w.]+(?:\s*\([^()]*\))?|\bfinal\b")


def lower_java(root: Any, source: bytes, ids: SymbolIds) -> FlowFacts:
    file = _File(source, ids)
    file.program(root)
    return file.facts()


class _Open:
    """A type while its members are read."""

    def __init__(self, decl: TypeDecl, last_line: int) -> None:
        self.decl = decl
        self.last_line = last_line
        self.members: list[Member] = []
        #: The bodies of a class inside a body: a member's name, its place among those of
        #: that name, and what it runs. None for a class of the file.
        self.local: list[tuple[str, int, Expr]] | None = None


class _File(BodyReader):
    def __init__(self, source: bytes, ids: SymbolIds) -> None:
        super().__init__(source, ids)
        self._space = ""
        self._types: list[_Open] = []
        self._imports: list[Member] = []
        self._bodies: list[Body] = []
        #: Where the body of the members that call nothing is, once there is one.
        self._empty: int | None = None
        #: The types around the code being read, and the type parameters of the methods
        #: around it with what each may stand for.
        self._open: list[int] = []
        self._generic: list[dict[str, TRef]] = []

    def facts(self) -> FlowFacts:
        self._add_made(self.ids.synthesized())
        types = tuple(t.decl._replace(members=tuple(t.members)) for t in self._types)
        return FlowFacts(Header(types, tuple(self._imports)), tuple(self._bodies))

    def program(self, root: Any) -> None:
        for node in root.children:
            if node.type == "package_declaration":
                written = next((c for c in node.named_children if "identifier" in c.type), None)
                self._space = "".join(self.text(written).split())
            elif node.type == "import_declaration":
                self._import(node)
            elif node.type in _TYPE_NODES and self.ids.keeps(node):
                self._type(node)

    def _import(self, node: Any) -> None:
        written = next((c for c in node.named_children if "identifier" in c.type), None)
        full = "".join(self.text(written).split())
        every = any(c.type == "asterisk" for c in node.children)
        static = any(c.type == "static" for c in node.children)
        name = "*" if every else full.rpartition(".")[2]
        self._imports.append(Member(name, "import", value=("import", full, static)))

    # -- Types -------------------------------------------------------------

    def _type(self, node: Any, local: str | None = None, base: TRef = None) -> _Open:
        """The type *node* and all it holds. *local*: its name, when it stands in a body.
        *base*: what a class without a name derives from."""
        kind = _TYPE_NODES.get(node.type, "class")
        written = self.text(node.child_by_field_name("name"))
        names, bounds = self.type_parameters(node)
        own: dict[str, TRef] = dict.fromkeys(names)
        self.renamed.append(own)
        mods = self.modifiers(node)
        outer = self._open[-1] if self._open else None
        if local is not None:
            mods += (LOCAL,)
        elif outer is not None and (kind != "class" or self._types[outer].decl.kind == "interface"):
            mods += ("static",)
        held = _Open(
            TypeDecl(
                local or written,
                kind,
                self._space,
                names,
                bounds=bounds,
                bases=self._bases(node, kind, local or written) if base is None else (base,),
                outer=outer,
                mods=mods,
                symbol_id=self.ids.at(node, written) if written else None,
                line=node.start_point[0] + 1,
            ),
            node.end_point[0] + 1,
        )
        if local is not None:
            held.local = []
        self._types.append(held)
        self._open.append(len(self._types) - 1)
        if kind == "record":
            self._components(node, held)
        if kind == "enum":
            array = ("arr", ("self",))
            text = (Param("name", named("java.lang.String")),)
            held.members.append(Member("values", "method", ret=array, mods=("static", IMPLIED)))
            held.members.append(
                Member("valueOf", "method", text, ret=("self",), mods=("static", IMPLIED))
            )
        self._members(node.child_by_field_name("body") or node, held)
        self._open.pop()
        self.renamed.pop()
        return held

    def _bases(self, node: Any, kind: str, name: str) -> tuple[TRef, ...]:
        """What the type derives from: for a class its superclass first, always."""
        written: list[TRef] = []
        for part in node.children:
            if part.type == "superclass":
                written.append(self._one_type(part))
            elif part.type in ("super_interfaces", "extends_interfaces"):
                for held in part.named_children:
                    written += [
                        self.type(c) for c in held.named_children if "comment" not in c.type
                    ]
        if kind == "interface":
            return tuple(written)
        if kind in _IMPLIED:
            args = (named(name),) if kind == "enum" else ()
            return (named(_IMPLIED[kind], *args), *written)
        is_root = f"{self._space}.{name}" == "java.lang.Object" and not self._open
        has_superclass = any(c.type == "superclass" for c in node.children)
        return tuple(written) if has_superclass or is_root else (OBJECT, *written)

    def _one_type(self, node: Any) -> TRef:
        return next((t for c in node.named_children if (t := self.type(c)) is not None), None)

    def _components(self, node: Any, held: _Open) -> None:
        """The fields of a record. Its accessors and its constructor are symbols."""
        params = self.parameters(node.child_by_field_name("parameters"))
        held.members += [Member(p.name, "field", ret=p.type, mods=("private",)) for p in params]

    def _members(self, body: Any, held: _Open) -> None:
        for node in body.children:
            if node.type == "enum_body_declarations":
                self._members(node, held)
            elif node.type in _TYPE_NODES:
                if self.ids.keeps(node):
                    self._type(node)
            elif node.type in _MEMBERS and self.ids.keeps(node):
                _MEMBERS[node.type](self, node, held)

    # -- Classes inside bodies ---------------------------------------------

    def local_type(self, node: Any, base: TRef = None) -> Expr:
        written = self.text(node.child_by_field_name("name"))
        # No other type has the name, and none can be written like it.
        local = f"{written or '<anonymous>'}#{len(self._types)}"
        if written:
            self.renamed[-1][written] = named(local)
        # Its header cannot name a type parameter of the method around it.
        self.renamed.append({name: t for held in self._generic for name, t in held.items()})
        generic, self._generic = self._generic, []
        held = self._type(node, local, base)
        self._generic = generic
        self.renamed.pop()
        return ("local", local, bool(written), tuple(held.local or ()))

    # -- Members -----------------------------------------------------------

    def _add(self, held: _Open, member: Member, read: Callable[[], Expr] | None) -> None:
        """Adds *member*, whose body *read* gives."""
        if read is None:
            held.members.append(member)
            return
        if held.local is not None:
            nth = sum(m.name == member.name for m in held.members)
            held.members.append(member)
            root = read()
            if root is not None:
                held.local.append((member.name, nth, root))
            return
        at = len(held.members)
        held.members.append(member)
        self.sites = []
        root = read()
        # One that calls nothing has the empty body, so an edit of a body alone never
        # changes what other files see.
        held.members[at] = member._replace(body=self._body(root))

    def _body(self, root: Expr) -> int:
        if root is None and self._empty is not None:
            return self._empty
        self._bodies.append(Body(root, tuple(self.sites) if root is not None else ()))
        if root is None:
            self._empty = len(self._bodies) - 1
        return len(self._bodies) - 1

    def constructed(self, which: str) -> str:
        decl = self._types[self._open[-1]].decl
        base = decl.bases[0] if decl.bases else None
        if which == "this":
            return decl.name
        return str(base[1]).rpartition(".")[2] if base is not None and base[0] == "n" else ""

    def _enum_constant(self, node: Any, held: _Open) -> None:
        name = self.text(node.child_by_field_name("name"))
        written = node.child_by_field_name("arguments")
        body = node.child_by_field_name("body")

        def read() -> Expr:
            args = tuple(e for _, _, e in self.arguments(written) if e is not None)
            local = (self.local_type(body, named(held.decl.name)),) if body is not None else ()
            return ("seq", (*args, *local)) if args or local else None

        member = Member(
            name,
            "field",
            ret=("self",),
            mods=("static", "public"),
            line=node.start_point[0] + 1,
        )
        self._add(held, member, read)

    def _fields(self, node: Any, held: _Open) -> None:
        written, mods = self.type(node.child_by_field_name("type")), self.modifiers(node)
        if held.decl.kind == "interface":
            mods += ("static", "public", "final")
        for one in node.children_by_field_name("declarator"):
            name, value = (
                self.text(one.child_by_field_name("name")),
                one.child_by_field_name("value"),
            )
            member = Member(
                name,
                "field",
                ret=self.arrays(written, one.child_by_field_name("dimensions")),
                mods=mods,
                line=node.start_point[0] + 1,
                value=self.read(value) if "final" in mods and is_constant(value) else None,
            )
            self._add(held, member, (lambda v=value: ("return", self.read(v))) if value else None)

    def _method(self, node: Any, held: _Open) -> None:
        field = node.child_by_field_name
        name, mods, body = self.text(field("name")), self.modifiers(node), field("body")
        if held.decl.kind == "interface":
            if body is None and not {"default", "static"} & set(mods):
                mods += ("abstract",)
            if "private" not in mods:
                mods += ("public",)
        names, bounds = self._enter(node)
        ret = self.arrays(self.type(field("type")), field("dimensions"))
        member = Member(
            name,
            "method",
            self.parameters(field("parameters")),
            names,
            bounds,
            ret,
            mods,
            symbol_id=self.ids.at(node, name),
            line=node.start_point[0] + 1,
        )
        self._add(held, member, (lambda: self.read(body)) if body is not None else None)
        self._leave()

    def _enter(self, node: Any) -> Any:
        """Puts the type parameters of the method *node* in scope, and returns them."""
        # A bound may name another one, so the names come first.
        held = next((c for c in node.children if c.type == "type_parameters"), None)
        written = held.named_children if held is not None else ()
        self.renamed.append(
            {
                self.text(c): None
                for one in written
                for c in one.children
                if c.type == "type_identifier"
            }
        )
        names, bounds = self.type_parameters(node)
        first = {b.param: b.type for b in reversed(bounds)}
        self._generic.append({name: _outside(first.get(name, OBJECT), names) for name in names})
        return names, bounds

    def _leave(self) -> None:
        self._generic.pop()
        self.renamed.pop()

    def _constructor(self, node: Any, held: _Open) -> None:
        field = node.child_by_field_name
        name = self.text(field("name"))
        names, bounds = self._enter(node)
        mods = self.modifiers(node)
        if held.decl.kind == "enum":
            mods += ("private",)
        member = Member(
            ".ctor",
            "constructor",
            self.parameters(field("parameters")),
            names,
            bounds,
            mods=mods,
            symbol_id=self.ids.at(node, name),
            line=node.start_point[0] + 1,
        )
        self._add(held, member, lambda: self.read(field("body")))
        self._leave()

    def _compact(self, node: Any, held: _Open) -> None:
        """``R { check(a); }``, which runs before the fields are set."""
        params = tuple(Param(m.name, m.ret) for m in held.members if m.kind == "field")
        body = node.child_by_field_name("body")
        member = Member("<compact>", "method", params, line=node.start_point[0] + 1)
        self._add(held, member, lambda: self.read(body))

    def _initializer(self, node: Any, held: _Open) -> None:
        member = Member("<init>", "method", line=node.start_point[0] + 1)
        self._add(held, member, lambda: self.inside(node.children))

    # -- What an annotation processor or the compiler declares ---------------

    def _add_made(self, symbols: list[Symbol]) -> None:
        """The members and types of *symbols*, which no declaration in the file writes."""
        for symbol in (s for s in symbols if s.kind == "class"):
            held = self._holding(symbol)
            if held is not None:
                self._types.append(_Open(self._made_type(symbol, held), symbol.end_line))
        for symbol in (s for s in symbols if s.kind in ("method", "function")):
            held = self._holding(symbol)
            if held is not None:
                member = self._made_member(symbol, self._types[held].decl)
                self._types[held].members.append(member)

    def _holding(self, symbol: Symbol) -> int | None:
        """The type that *symbol* belongs to: the innermost of the name around its line,
        or the only one."""
        same = [i for i, t in enumerate(self._types) if t.decl.name == symbol.parent_name]
        line = symbol.start_line
        around = [i for i in same if self._types[i].decl.line <= line <= self._types[i].last_line]
        if around or len(same) < 2:
            return (around or same or [None])[-1]
        beside = [
            i
            for i in same
            if (outer := self._types[i].decl.outer) is not None
            and self._types[outer].decl.line <= line <= self._types[outer].last_line
        ]
        return beside[-1] if beside else None

    def _made_type(self, symbol: Symbol, outer: int) -> TypeDecl:
        bounds = _bounds_of_text(symbol.signature)
        names = tuple(b.param for b in bounds)
        above = self._types[outer].decl.bases[:1]
        base = OBJECT
        if names and above and above[0] is not None and above != (OBJECT,):
            # One with type parameters derives from the builder of the superclass.
            own = tuple(named(name) for name in names)
            base = ("n", f"{above[0][1]}Builder", own, above[0])
        return TypeDecl(
            symbol.name,
            "class",
            self._space,
            names,
            bounds=bounds,
            bases=(base,),
            outer=outer,
            mods=("static", MADE, *symbol.modifiers),
            symbol_id=symbol.id,
            line=symbol.start_line,
        )

    @staticmethod
    def _made_member(symbol: Symbol, owner: TypeDecl) -> Member:
        makes = symbol.name == owner.name
        params = []
        for text in signature_parameters(symbol.signature) or ():
            before, _, name = _ANNOTATION.sub(" ", text).strip().rpartition(" ")
            mode = REST if "..." in text else None
            params.append(Param(name, _type_of_text(before), mode))
        returned = declared_return_type(symbol.signature)
        return Member(
            ".ctor" if makes else symbol.name,
            "constructor" if makes else "method",
            tuple(params),
            ret=_type_of_text(returned) if returned and not makes else None,
            mods=(MADE, *symbol.modifiers),
            symbol_id=symbol.id,
            line=symbol.start_line,
        )


def _outside(t: TRef, names: tuple[str, ...]) -> TRef:
    """The bound *t* where none of *names* can be written: one of them reads as unknown."""
    if t is None or t[0] == "arr":
        return ("arr", _outside(t[1], names)) if t is not None else None
    if t[0] == "wild":
        return ("wild", _outside(t[1], names), t[2])
    if t[0] != "n":
        return t
    if t[1] in names and t[3] is None:
        return OBJECT
    return ("n", t[1], tuple(_outside(a, names) for a in t[2]), t[3])


def _bounds_of_text(signature: str) -> tuple[Bound, ...]:
    """The type parameters that the header ``class A<B extends C, ..>`` writes."""
    tokens = _TOKEN.findall(signature.partition("<")[2])
    bounds: list[Bound] = []
    while len(tokens) > 2 and tokens[1] == "extends":
        bound, rest = _parsed(tokens[2:])
        bounds.append(Bound(tokens[0], bound))
        tokens = rest[1:]
    return tuple(bounds)


def _type_of_text(text: str) -> TRef:
    """The type that *text* writes, as :meth:`SyntaxReader.type` gives it."""
    tokens = _TOKEN.findall(_ANNOTATION.sub(" ", text))
    return _parsed(tokens)[0] if tokens else None


def _parsed(tokens: list[str]) -> tuple[TRef, list[str]]:
    """The type at the start of *tokens*, and what is behind it."""
    first, rest = tokens[0], tokens[1:]
    if first == "?":
        if rest[:1] and rest[0] in ("extends", "super"):
            bound, left = _parsed(rest[1:])
            return ("wild", bound, rest[0]), left
        return ("wild", OBJECT, "extends"), rest
    t: TRef = ("n", first, (), None)
    while rest:
        if rest[0] == "." and len(rest) > 1:
            t, rest = ("n", rest[1], (), t), rest[2:]
        elif rest[0] == "<":
            args: list[TRef] = []
            rest = rest[1:]
            while rest and rest[0] != ">":
                if rest[0] == ",":
                    rest = rest[1:]
                    continue
                arg, rest = _parsed(rest)
                args.append(arg)
            assert t is not None
            t, rest = ("n", t[1], tuple(args), t[3]), rest[1:]
        elif rest[0].startswith("[") or rest[0] == "...":
            t, rest = ("arr", t), rest[1:]
        else:
            break
    return t, rest


_MEMBERS: dict[str, Callable[[_File, Any, _Open], None]] = {
    "enum_constant": _File._enum_constant,
    "field_declaration": _File._fields,
    "constant_declaration": _File._fields,
    "method_declaration": _File._method,
    "annotation_type_element_declaration": _File._method,
    "constructor_declaration": _File._constructor,
    "compact_constructor_declaration": _File._compact,
    "static_initializer": _File._initializer,
    "block": _File._initializer,
}
