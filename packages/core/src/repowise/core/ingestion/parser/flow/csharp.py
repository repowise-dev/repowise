"""C# declarations as type-engine facts. Bodies are read by :mod:`.csharp_body`.

Usings are not part of the facts: ``ParsedFile.imports`` and ``type_scope`` own them.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ...type_engine.facts import Body, Expr, FileFacts, Header, Member, Param, TypeDecl
from .csharp_body import BodyReader, SyntaxReader, initial_value
from .symbols import SymbolIds

_TYPE_NODES = {
    "class_declaration": "class",
    "struct_declaration": "struct",
    "interface_declaration": "interface",
    "record_declaration": "record",
    "record_struct_declaration": "record",
    "enum_declaration": "enum",
    "delegate_declaration": "delegate",
}
_NAMESPACES = ("namespace_declaration", "file_scoped_namespace_declaration")
_CONTAINERS = ("declaration_list", "ERROR")


def lower_csharp(root: Any, source: bytes, ids: SymbolIds) -> FileFacts:
    file = _File(source, ids)
    file.declarations(root.children, "", None)
    return file.facts()


class _Open:
    """A type while its members are read."""

    def __init__(self, decl: TypeDecl) -> None:
        self.decl = decl
        self.members: list[Member] = []


class _File(SyntaxReader):
    def __init__(self, source: bytes, ids: SymbolIds) -> None:
        super().__init__(source)
        self._ids = ids
        self._types: list[_Open] = []
        self._bodies: list[Body] = []
        self._statements: list[Any] = []

    def facts(self) -> FileFacts:
        script: tuple[Member, ...] = ()
        if self._statements:
            body = self._body(lambda reader: ("block", tuple(map(reader.read, self._statements))))
            script = (Member("<script>", "script", mods=("static",), body=body),)
        types = tuple(t.decl._replace(members=tuple(t.members)) for t in self._types)
        return FileFacts(Header(types, script), tuple(self._bodies))

    def _body(self, read: Callable[[BodyReader], Expr]) -> int | None:
        """The number of the body *read* makes with a fresh reader. None for no body,
        and for one nested too deeply to read."""
        reader = BodyReader(self._source)
        try:
            root = read(reader)
        except RecursionError:
            return None
        if root is None:
            return None
        self._bodies.append(Body(root, tuple(reader.sites)))
        return len(self._bodies) - 1

    # -- Declarations ------------------------------------------------------

    def declarations(self, nodes: list[Any], space: str, outer: int | None) -> None:
        for node in nodes:
            if node.type in _NAMESPACES:
                name = "".join(self.text(node.child_by_field_name("name")).split())
                full = f"{space}.{name}" if space else name
                body = node.child_by_field_name("body")
                if body is None:
                    space = full  # file-scoped: what follows is inside it
                self.declarations((body or node).children, full, None)
            elif node.type in _TYPE_NODES:
                if self._ids.keeps(node):
                    self._type(node, space, outer)
            elif node.type.startswith("preproc_") or node.type in _CONTAINERS:
                self.declarations(node.children, space, outer)
            elif outer is not None:
                if self._ids.keeps(node):
                    self._member(node, self._types[outer])
            elif node.type == "global_statement":
                self._statements.append(node)

    def _type(self, node: Any, space: str, outer: int | None) -> None:
        kind = _TYPE_NODES[node.type]
        name = self.text(node.child_by_field_name("name"))
        names, variance, bounds = self.type_parameters(node)
        mods = self.modifiers(node)
        if any(c.type == "struct" for c in node.children):
            mods += ("struct",)
        at = len(self._types)
        held = _Open(
            TypeDecl(
                name,
                kind,
                space,
                names,
                variance,
                bounds,
                outer=outer,
                mods=mods,
                symbol_id=self._ids.at(node, name),
                line=node.start_point[0] + 1,
            )
        )
        self._types.append(held)
        if kind == "delegate":
            returned = node.child_by_field_name("type") or node.child_by_field_name("returns")
            params = self.parameters(node.child_by_field_name("parameters"))
            held.members.append(Member("Invoke", "method", params, ret=self.type(returned)))
            return
        primary = next((c for c in node.children if c.type == "parameter_list"), None)
        bases = next((c for c in node.children if c.type == "base_list"), None)
        given = self._bases(held, bases) if bases is not None else None
        if primary is not None:
            self._primary_constructor(held, self.parameters(primary), given)
        for body in node.children:
            if body.type == "enum_member_declaration_list":
                self._enum_members(held, body)
            elif body.type == "declaration_list":
                self.declarations(body.children, space, at)

    def _bases(self, held: _Open, node: Any) -> Any:
        """Reads the bases; the arguments a primary constructor hands its base class."""
        bases, given = [], None
        for base in node.children:
            if base.type == "argument_list":
                given = base
                continue
            if not base.is_named or base.type == "comment":
                continue
            if base.type == "primary_constructor_base_type":
                given = next((c for c in base.children if c.type == "argument_list"), given)
                base = base.child_by_field_name("type")
            bases.append(self.type(base))
        held.decl = held.decl._replace(bases=tuple(bases))
        return given

    def _primary_constructor(self, held: _Open, params: tuple[Param, ...], given: Any) -> None:
        body = self._body(lambda r: r.constructor_call(given, given)) if given is not None else None
        held.members.append(
            Member(
                ".ctor",
                "constructor",
                params,
                mods=("primary",),
                symbol_id=held.decl.symbol_id,
                body=body,
            )
        )
        if held.decl.kind == "record":
            held.members += [Member(p.name, "property", ret=p.type) for p in params]

    def _enum_members(self, held: _Open, body: Any) -> None:
        for node in body.children:
            if node.type == "enum_member_declaration":
                name = self.text(node.child_by_field_name("name"))
                symbol = self._ids.at(node, name)
                held.members.append(
                    Member(name, "field", ret=("self",), mods=("static",), symbol_id=symbol)
                )

    # -- Members -----------------------------------------------------------

    def _member(self, node: Any, held: _Open) -> None:
        match node.type:
            case "method_declaration":
                self._method(node, held)
            case "constructor_declaration":
                self._constructor(node, held)
            case "field_declaration" | "event_field_declaration":
                self._fields(node, held)
            case "property_declaration" | "event_declaration" | "indexer_declaration":
                self._property(node, held)
            case "operator_declaration" | "conversion_operator_declaration":
                self._operator(node, held)
            case "destructor_declaration":
                body = self._body(lambda r: r.returned(node.child_by_field_name("body")))
                held.members.append(Member("~", "method", body=body))

    def _declared_name(self, node: Any, name: str) -> str:
        """*name*, with its interface in front where only that interface's callers see it."""
        written = next((c for c in node.children if c.type == "explicit_interface_specifier"), None)
        return f"{self.text(written).rstrip('.')}.{name}" if written is not None else name

    def _method(self, node: Any, held: _Open) -> None:
        field = node.child_by_field_name
        name = self.text(field("name"))
        names, _, bounds = self.type_parameters(node)
        params = self.parameters(field("parameters"))
        extends = params[0].type if params and params[0].mode == "this" else None
        held.members.append(
            Member(
                self._declared_name(node, name),
                "method",
                params,
                names,
                bounds,
                self.type(field("returns")),
                self.modifiers(node),
                extends,
                self._ids.at(node, name),
                node.start_point[0] + 1,
                self._body(lambda reader: reader.returned(field("body"))),
            )
        )

    def _constructor(self, node: Any, held: _Open) -> None:
        field = node.child_by_field_name
        mods = self.modifiers(node)
        chained = next((c for c in node.children if c.type == "constructor_initializer"), None)

        def body(reader: BodyReader) -> Expr:
            read: list[Expr] = []
            if chained is not None:
                keyword = next(c for c in chained.children if c.type in ("this", "base"))
                arguments = next((c for c in chained.children if c.type == "argument_list"), None)
                read.append(reader.constructor_call(keyword, arguments))
            read.append(reader.returned(field("body")))
            return ("block", tuple(read))

        held.members.append(
            Member(
                ".cctor" if "static" in mods else ".ctor",
                "constructor",
                self.parameters(field("parameters")),
                mods=mods,
                symbol_id=self._ids.at(node, self.text(field("name"))),
                line=node.start_point[0] + 1,
                body=self._body(body),
            )
        )

    def _fields(self, node: Any, held: _Open) -> None:
        declared = next((c for c in node.children if c.type == "variable_declaration"), None)
        if declared is None:
            return
        written, mods = self.type(declared.child_by_field_name("type")), self.modifiers(node)
        if "const" in mods:
            mods += ("static",)
        for declarator in declared.children:
            if declarator.type != "variable_declarator":
                continue
            name = self.text(declarator.child_by_field_name("name"))
            if not name:
                continue
            value = initial_value(declarator)
            held.members.append(
                Member(
                    name,
                    "field",
                    ret=written,
                    mods=mods,
                    symbol_id=self._ids.at(node, name),
                    line=node.start_point[0] + 1,
                    body=self._value(value) if value is not None else None,
                )
            )

    def _value(self, node: Any) -> int | None:
        return self._body(lambda reader: ("return", reader.read(node)))

    def _property(self, node: Any, held: _Open) -> None:
        field = node.child_by_field_name
        indexer = node.type == "indexer_declaration"
        name = "this[]" if indexer else self.text(field("name"))
        accessors, value = field("accessors"), field("value")

        def body(reader: BodyReader) -> Expr:
            read: list[Expr] = []
            for accessor in accessors.children if accessors is not None else ():
                inside = accessor.child_by_field_name("body")
                if accessor.type == "accessor_declaration" and inside is not None:
                    read.append(("block", (reader.returned(inside),)))
            if value is not None:
                read.append(("return", reader.read(value)))
            return ("block", tuple(read)) if read else None

        held.members.append(
            Member(
                self._declared_name(node, name),
                "indexer" if indexer else "property",
                self.parameters(field("parameters")) if indexer else (),
                ret=self.type(field("type")),
                mods=self.modifiers(node),
                symbol_id=None if indexer else self._ids.at(node, name),
                line=node.start_point[0] + 1,
                body=self._body(body),
            )
        )

    def _operator(self, node: Any, held: _Open) -> None:
        field = node.child_by_field_name
        if node.type == "operator_declaration":
            operator = field("operator")
            name = "op" + (self.text(operator) if operator is not None else "")
        else:
            name = "implicit" if any(c.type == "implicit" for c in node.children) else "explicit"
        held.members.append(
            Member(
                name,
                "operator",
                self.parameters(field("parameters")),
                ret=self.type(field("type")),
                mods=("static",),
                line=node.start_point[0] + 1,
                body=self._body(lambda reader: reader.returned(field("body"))),
            )
        )
