"""PHP files as type-engine facts.

Every body is read once in source order by :mod:`.php_body`. What another file can ask
of this one is in the header: written types and PHPDoc types with full names, and an
expression of its own (``Unit.slice``) for a property or function that writes neither.

Members have the names ``save()`` (lower case, PHP does not tell them apart), ``$title``
and ``TITLE``. The functions of a namespace are the members of one type,
:data:`~...type_engine.languages.php.names.FUNCTIONS`, that every file with one adds to.
"""

from __future__ import annotations

from typing import Any
from zlib import crc32

from ...extractors.bindings.php import php_use_clauses
from ...models import CallSite
from ...type_engine.facts import (
    REST,
    UNREAD,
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
from ...type_engine.languages.php.names import FUNCTIONS, MIXIN
from .definitions import Unit
from .php_body import BodyReader
from .php_doc import Doc, read_doc
from .php_expr import Function, named, returned, text, variable
from .php_names import Names
from .symbols import SymbolIds

_KINDS = {
    "class_declaration": "class",
    "interface_declaration": "interface",
    "trait_declaration": "trait",
    "enum_declaration": "enum",
    "anonymous_class": "class",
}
#: Written types that say too little to leave out what the body hands back.
_VAGUE: frozenset[TRef] = frozenset({None, UNREAD, ("arr", None), ("n", "Generator", (), None)})


def lower_php(root: Any, source: bytes, ids: SymbolIds) -> FlowFacts:
    file = _File(ids, source.decode("utf-8", "replace"))
    try:
        file.read(root)
    finally:
        ids.calls = [file.calls[at] for at in sorted(file.calls)]
    return file.facts()


class _Class:
    """A class while its members are read."""

    def __init__(self, decl: TypeDecl) -> None:
        self.decl = decl
        self.members: list[Member] = []
        #: Per property, the values its methods give it, each with its unit.
        self.assigned: dict[str, list[tuple[Unit, int]]] = {}
        #: Properties without a value of their own: null until one is given.
        self.bare: set[str] = set()

    def closed(self) -> TypeDecl:
        members = tuple(self._closed(member) for member in self.members)
        return self.decl._replace(members=members)

    def _closed(self, member: Member) -> Member:
        """A property without a type holds what the class itself gives it, where no other
        code can."""
        given = self.assigned.get(member.name)
        if member.kind != "property" or member.ret not in _VAGUE or not given:
            return member
        if "private" not in member.mods and "protected" not in member.mods:
            return member
        values = [
            ("null",) if member.name in self.bare else member.value,
            *(unit.slice(("use", (number,))) for unit, number in given),
        ]
        return member._replace(value=("either", tuple(dict.fromkeys(values))))


class _File:
    def __init__(self, ids: SymbolIds, source: str) -> None:
        self.ids = ids
        self.source = source
        self.names = Names()
        self.types: list[TypeDecl] = []
        self.functions: dict[str, list[Member]] = {}
        self.bodies: list[Body] = []
        self.anonymous = 0
        #: Every call, by where the called name stands.
        self.calls: dict[int, CallSite] = {}

    def read(self, root: Any) -> None:
        unit = Unit()
        FileReader(self, unit).block(root)
        self.main = Member("<main>", "function", body=self.keep(unit))

    def keep(self, unit: Unit) -> int:
        starts = sorted(unit.sites)  # type: ignore[type-var]  # none is a decorator
        sites = tuple((start, unit.sites[start][0]) for start in starts)
        root = (tuple(unit.defs), tuple(unit.sites[start][1] for start in starts))
        self.bodies.append(Body(root, sites))
        return len(self.bodies) - 1

    def symbol(self, node: Any, name: str) -> str | None:
        found = self.ids.at(node, name)
        return found if self.ids.keeps(node) else None

    def facts(self) -> FlowFacts:
        functions = [
            TypeDecl(FUNCTIONS, "functions", space, members=tuple(held))
            for space, held in self.functions.items()
        ]
        return FlowFacts(Header((*self.types, *functions), (self.main,)), tuple(self.bodies))


class DefinitionReader(BodyReader):
    """Reads the classes and functions a body declares, each function on its own."""

    def __init__(self, file: _File, unit: Unit, owner: _Class | None = None) -> None:
        super().__init__(file.names, unit, Function())
        self.file = file
        self.owner = owner

    # -- Hooks -------------------------------------------------------------

    def declaration(self, node: Any) -> None:
        if node.type != "function_definition":
            self._class(node, text(node.child_by_field_name("name")))
            return
        name = text(node.child_by_field_name("name"))
        held = self.file.functions.setdefault(self.names.space, [])
        held.append(self._function(node, name, None))

    def anonymous_class(self, node: Any) -> Expr:
        written = next((c for c in named(node) if c.type == "arguments"), None)
        given = self.arguments(written, None) if written is not None else ()
        # What it holds tells it from the one another file has at that place.
        name = f"class@{crc32(node.text):08x}:{self.file.anonymous}"
        self.file.anonymous += 1
        self._class(node, name)
        return ("new", ("class", ("own", name)), given)

    def called(self, call: Any, name: str, at: int, line: int, owner: Any) -> None:
        file, written = self.file, call.children[-1]
        receiver = None
        if owner is not None:
            receiver = text(owner).strip().lstrip("$")
            if receiver in ("self", "static"):
                receiver = "this"
        file.calls[at] = CallSite(
            name,
            receiver,
            file.ids.around(line),
            line,
            len(named(written)) if written.type == "arguments" else None,
            start_byte=at,
        )

    def _attributes(self, node: Any) -> None:
        """The arguments of the attributes in front of *node*, for the calls in them."""
        if not node.children or node.children[0].type != "attribute_list":
            return
        for group in named(node.children[0]):
            for attribute in named(group):
                written = attribute.child_by_field_name("parameters")
                if written is not None:
                    self.arguments(written, None)

    def assigned_property(self, owner: Any, name: str, number: int) -> None:
        if self.owner is not None and text(owner).lower() in ("$this", "self", "static"):
            self.owner.assigned.setdefault(name, []).append((self.unit, number))

    # -- Classes -----------------------------------------------------------

    def _class(self, node: Any, name: str) -> None:
        names = self.names
        outer = names.tparams, names.aliases, names.parent
        names.tparams, names.aliases, names.parent = frozenset(), {}, None
        self._attributes(node)
        doc = read_doc(self.comment(node), names)
        clauses = {c.type: named(c) for c in named(node)}
        parents = [self.type(c) for c in clauses.get("base_clause", ())]
        kind = _KINDS[node.type]
        if kind != "interface" and parents:
            names.parent = parents[0]
        interfaces = [self.type(c) for c in clauses.get("class_interface_clause", ())]
        traits: list[TRef] = []
        anonymous = node.type == "anonymous_class"
        decl = TypeDecl(
            name,
            kind,
            "" if anonymous else names.space,
            bounds=tuple(Bound(n, t) for n, t in doc.tparams.items()),
            mods=_mods(node),
            symbol_id=None if anonymous else self.file.symbol(node, name),
            line=node.start_point[0] + 1,
        )
        held = _Class(decl)
        body = node.child_by_field_name("body")
        for item in named(body) if body is not None else ():
            if item.type == "use_declaration":
                traits += self._traits(item, held)
            else:
                self._member(item, held)
        held.members += _documented(doc)
        bases = [_with_args(b, doc.bases) for b in (*traits, *parents, *interfaces)]
        held.decl = decl._replace(bases=tuple(dict.fromkeys(bases)))
        self.file.types.append(held.closed())
        names.tparams, names.aliases, names.parent = outer

    def _traits(self, node: Any, held: _Class) -> list[TRef]:
        doc = read_doc(self.comment(node), self.names)
        used = [self.type(c) for c in named(node) if c.type != "use_list"]
        rules = next((c for c in named(node) if c.type == "use_list"), None)
        for rule in named(rules) if rules is not None else ():
            inner = [c for c in named(rule) if c.type != "visibility_modifier"]
            owner, method = None, inner[0]
            if method.type == "class_constant_access_expression":
                owner, method = self.type(named(method)[0]), named(method)[1]
            if rule.type == "use_as_clause" and len(inner) < 2:
                continue  # another visibility
            name = inner[1] if rule.type == "use_as_clause" else method
            source: Expr = (
                "alias",
                (owner,) if owner else tuple(used),
                f"{text(method).lower()}()",
            )
            held.members.append(Member(f"{text(name).lower()}()", "alias", value=source))
        return [_with_args(t, doc.bases) for t in used]

    def _member(self, node: Any, held: _Class) -> None:
        if node.type != "method_declaration":
            self._attributes(node)
        if node.type == "method_declaration":
            name = text(node.child_by_field_name("name"))
            held.members.append(self._function(node, name, held))
        elif node.type == "property_declaration":
            self._properties(node, held)
        elif node.type == "const_declaration":
            written = node.child_by_field_name("type")
            ret = self.type(written) if written is not None else None
            for one in named(node):
                if one.type == "const_element":
                    name, value = named(one)[0], named(one)[-1]
                    held.members.append(self._valued(text(name), "const", ret, value, ()))
        elif node.type == "enum_case":
            name = text(node.child_by_field_name("name"))
            held.members.append(Member(name, "const", ret=("self",), line=node.start_point[0] + 1))

    def _valued(
        self, name: str, kind: str, ret: TRef, value: Any, mods: tuple[str, ...], line: int = 0
    ) -> Member:
        """A property or constant with the value it is declared with."""
        made: Expr = None
        if value is not None and (ret is None or ret == ("arr", None)):
            unit = Unit()
            made = unit.slice(DefinitionReader(self.file, unit, self.owner).read(value))
        return Member(name, kind, ret=ret, value=made, mods=mods, line=line)

    def _properties(self, node: Any, held: _Class) -> None:
        doc, mods = self._own_doc(node), _mods(node)
        written = node.child_by_field_name("type")
        for one in named(node):
            if one.type == "property_element":
                name = variable(one.child_by_field_name("name")) or ""
                ret = self.written_type(written, doc.var.get(name[1:]) or doc.var.get(""))
                value = one.child_by_field_name("default_value")
                line = one.start_point[0] + 1
                if value is None:
                    held.bare.add(name)
                held.members.append(self._valued(name, "property", ret, value, mods, line))
            elif one.type == "property_hook_list":
                for hook in named(one):
                    unit, name = Unit(), f"<hook {len(self.file.bodies)}>"
                    params, _ = self._read_body(hook, name, held, unit, Doc())
                    body = self.file.keep(unit)
                    held.members.append(Member(name, "function", params, body=body))

    def _own_doc(self, node: Any) -> Doc:
        return read_doc(self.comment(node), self.names)

    # -- Functions ---------------------------------------------------------

    def _function(self, node: Any, name: str, held: _Class | None) -> Member:
        names = self.names
        outer = names.tparams
        if held is None:
            names.tparams = frozenset()
        doc = self._own_doc(node)
        unit = Unit()
        params, function = self._read_body(node, f"{name.lower()}()", held, unit, doc)
        ret = self.written_type(node.child_by_field_name("return_type"), doc.ret)
        mods = (*_mods(node), "generator") if function.yields else _mods(node)
        value: Expr = None
        if node.child_by_field_name("body") is None:
            mods = (*mods, "abstract")
        elif function.yields:
            value = unit.slice(("yielded", tuple(dict.fromkeys(function.yields))))
        elif ret in _VAGUE:
            value = unit.slice(returned(function))
        names.tparams = outer
        return Member(
            f"{name.lower()}()",
            "function",
            params,
            tuple(doc.tparams),
            tuple(Bound(n, t) for n, t in doc.tparams.items() if t is not None),
            ret,
            mods=mods,
            symbol_id=self.file.symbol(node, name),
            line=node.start_point[0] + 1,
            body=self.file.keep(unit),
            value=value,
        )

    def _read_body(
        self, node: Any, called: str, held: _Class | None, unit: Unit, doc: Doc
    ) -> tuple[tuple[Param, ...], Function]:
        reader = DefinitionReader(self.file, unit, held)
        reader._attributes(node)
        params = []
        written = node.child_by_field_name("parameters")
        for i, param in enumerate(named(written) if written is not None else ()):
            reader._attributes(param)
            name = variable(param.child_by_field_name("name")) or ""
            rest = REST if param.type == "variadic_parameter" else None
            default = param.child_by_field_name("default_value")
            value = reader.read(default) if default is not None else None
            t = self.param_type(param, doc.params.get(name[1:]))
            if t is not None and value == ("null",):
                t = ("union", (t, ("null",)))
            params.append(Param(name[1:], t, rest, value))
            if param.type == "property_promotion_parameter" and held is not None:
                own = self._own_doc(param).var.get("")
                kept = self.written_type(param.child_by_field_name("type"), own) if own else t
                held.members.append(
                    Member(
                        name, "property", ret=kept, mods=_mods(param), line=param.start_point[0] + 1
                    )
                )
            reader.bind(name, ("param", called, i))
        body = node.child_by_field_name("body")
        if body is not None and body.type == "compound_statement":
            reader.block(body)
        elif body is not None:
            reader.read(body)
        return tuple(params), reader.function


class FileReader(DefinitionReader):
    """Reads the statements of the file itself."""

    def _do_namespace_definition(self, node: Any) -> None:
        name, body = node.child_by_field_name("name"), node.child_by_field_name("body")
        self.names = self.file.names = Names(text(name))
        self.block(body)

    def _do_namespace_use_declaration(self, node: Any) -> None:
        for kind in ("class", "function"):
            clauses = php_use_clauses(node, self.file.source, kind)
            self.names.use(clauses, functions=kind == "function")


def _mods(node: Any) -> tuple[str, ...]:
    return tuple(text(c).lower() for c in node.children if c.type.endswith("_modifier"))


def _with_args(base: TRef, documented: list[TRef]) -> TRef:
    """*base* as the docblock writes it, with its type arguments."""
    for one in documented:
        if one is not None and base is not None and one[:2] == base[:2]:
            return one
    return base


def _documented(doc: Doc) -> list[Member]:
    """The members a docblock says the class has."""
    made = [
        Member(f"${name}", "property", ret=t, mods=("doc",)) for name, t in doc.properties.items()
    ]
    made += [Member(MIXIN, "mixin", ret=t) for t in doc.mixins if t is not None]
    for method in doc.methods:
        params = tuple(Param(name, t) for name, t in method.params)
        mods = ("doc", "static") if method.static else ("doc",)
        made.append(
            Member(f"{method.name.lower()}()", "function", params, ret=method.ret, mods=mods)
        )
    return made
