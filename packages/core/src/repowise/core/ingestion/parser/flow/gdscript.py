"""GDScript files as type-engine facts.

A script is a class without a name of its own here: its file stands for it, and the
project says which ``class_name`` that is. Its functions, variables, signals, enums and
inner classes are members. A variable that writes no type holds, as expressions, what
its own file gives it (``Unit.slice``); a name some other object's code assigns is kept
as ``.name``, for such a variable may then hold anything.

Each function is a body, and so are the initializers of a class.
"""

from __future__ import annotations

from typing import Any

from ...type_engine.facts import Body, Expr, FlowFacts, Header, Member, Param, TRef, TypeDecl
from .definitions import Unit
from .gdscript_body import BodyReader, named, parameters_of, string_text, text, written_type
from .symbols import SymbolIds

_VARIABLES = frozenset(
    {"variable_statement", "export_variable_statement", "onready_variable_statement"}
)
_FUNCTIONS = frozenset({"function_definition", "constructor_definition"})


def lower_gdscript(root: Any, _source: bytes, ids: SymbolIds) -> FlowFacts:
    file = _File(ids)
    file.script(root)
    return file.facts()


class _Class:
    """A class while its file is read."""

    def __init__(self, decl: TypeDecl) -> None:
        self.decl = decl
        self.members: list[Member] = []
        #: Per variable that writes no type, what the class's own code gives it.
        self.given: dict[str, list[Expr]] = {}

    def closed(self) -> TypeDecl:
        members = [
            m._replace(value=("any", tuple(dict.fromkeys(self.given[m.name]))))
            if m.kind == "field" and m.name in self.given
            else m
            for m in self.members
        ]
        return self.decl._replace(members=tuple(members))


class _File:
    def __init__(self, ids: SymbolIds) -> None:
        self.ids = ids
        self.classes: list[_Class] = []
        self.bodies: list[Body] = []
        #: Names of members assigned on an object of a class this file does not name.
        self.elsewhere: set[str] = set()

    def facts(self) -> FlowFacts:
        # The dot keeps them apart from the names a file declares.
        members = tuple(
            Member(f".{name}", "assigned", receiver=()) for name in sorted(self.elsewhere)
        )
        return FlowFacts(
            Header(tuple(c.closed() for c in self.classes), members), tuple(self.bodies)
        )

    def keep(self, unit: Unit) -> int:
        starts = sorted(unit.sites)  # type: ignore[type-var]
        root = (tuple(unit.defs), tuple(unit.sites[start][1] for start in starts))
        self.bodies.append(Body(root, tuple((s, unit.sites[s][0]) for s in starts)))
        return len(self.bodies) - 1

    # -- Classes -----------------------------------------------------------

    def script(self, root: Any) -> None:
        symbol, extends = None, None
        for child in named(root):
            if child.type == "class_name_statement":
                symbol = self.ids.at(child, text(child.child_by_field_name("name")))
                extends = extends or child.child_by_field_name("extends")
            elif child.type == "extends_statement":
                extends = child
        self._class(root, "", symbol, extends, None)

    def _class(
        self, body: Any, name: str, symbol: str | None, extends: Any, outer: int | None
    ) -> None:
        base = _base(extends) if extends is not None else None
        decl = TypeDecl(
            name,
            "class",
            bases=(base,) if base is not None else (),
            outer=outer,
            symbol_id=symbol,
            line=body.start_point[0] + 1,
        )
        place = len(self.classes)
        held = _Class(decl)
        self.classes.append(held)
        statements = named(body)
        for statement in statements:
            if statement.type in _VARIABLES and statement.child_by_field_name("type") is None:
                held.given[text(statement.child_by_field_name("name"))] = []
        reader = _Reader(self, held, Unit())
        for statement in statements:
            if statement.type in _VARIABLES:
                self._variable(held, reader, statement)
            elif statement.type == "const_statement":
                self._constant(held, reader, statement)
            elif statement.type == "signal_statement":
                name_ = text(statement.child_by_field_name("name"))
                held.members.append(Member(name_, "signal", mods=("static",)))
            elif statement.type == "enum_definition":
                self._enum(held, reader, statement)
            elif statement.type in _FUNCTIONS:
                self._function(held, statement)
            elif statement.type == "class_definition":
                self._inner(statement, place)
            elif statement.type not in ("extends_statement", "class_name_statement"):
                reader.read(statement)
        initial = Member("<members>", "initial", body=self.keep(reader.unit))
        held.members.append(initial)

    def _inner(self, node: Any, outer: int) -> None:
        name, body = text(node.child_by_field_name("name")), node.child_by_field_name("body")
        extends = node.child_by_field_name("extends") or next(
            (c for c in named(body) if c.type == "extends_statement"), None
        )
        self._class(body, name, self.ids.at(node, name), extends, outer)

    # -- Members -----------------------------------------------------------

    def _variable(self, held: _Class, reader: BodyReader, node: Any) -> None:
        name, value = text(node.child_by_field_name("name")), node.child_by_field_name("value")
        written = node.child_by_field_name("type")
        given = reader.stored(value) if value is not None else None
        mods = _marks(node)
        ret: TRef = None
        if written is None:
            # The scene or an instance gives an exported one its value.
            held.given[name].append(None if "export" in mods else given if value else ("null",))
        elif written.type == "inferred_type":
            mods = (*mods, "inferred")
        else:
            ret = written_type(written)
        shown = given if "inferred" in mods else None
        held.members.append(
            Member(name, "field", ret=ret, mods=mods, value=shown, line=node.start_point[0] + 1)
        )
        accessors = node.child_by_field_name("setget")
        for part in named(accessors) if accessors is not None else ():
            self._accessor(held, name, ret, part)

    def _accessor(self, held: _Class, variable: str, ret: TRef, node: Any) -> None:
        """``set(value):`` and ``get:``, or the functions that ``set = f, get = g`` name."""
        unit = Unit()
        reader = _Reader(self, held, unit)
        body = node.child_by_field_name("body")
        if body is None:
            for name in [node] if node.type in ("setter", "getter") else named(node):
                reader.site(name, ("handed", ("free", text(name))))
        else:
            param = _set_parameter(node)
            if param is not None:
                reader.bind(text(param), ("type", ret) if ret is not None else None)
            reader.block(body)
        held.members.append(Member(f"<{variable}>", "accessor", body=self.keep(unit)))

    def _constant(self, held: _Class, reader: BodyReader, node: Any) -> None:
        name = text(node.child_by_field_name("name"))
        value = reader.read(node.child_by_field_name("value"))
        written = node.child_by_field_name("type")
        ret = written_type(written) if written is not None and written.type == "type" else None
        held.members.append(Member(name, "constant", ret=ret, mods=("static",), value=value))

    def _enum(self, held: _Class, reader: BodyReader, node: Any) -> None:
        name = node.child_by_field_name("name")
        if name is not None:
            held.members.append(Member(text(name), "enum", mods=("static",)))
        for one in named(node.child_by_field_name("body")):
            if name is None and one.type == "enumerator":
                left = text(one.child_by_field_name("left"))
                held.members.append(Member(left, "enum", mods=("static",)))
            reader.read(one.child_by_field_name("right"))

    def _function(self, held: _Class, node: Any) -> None:
        at = node.child_by_field_name("name")
        name = text(at) if at is not None else "_init"
        returned = node.child_by_field_name("return_type")
        params = tuple(
            Param(p, written_type(t) if t is not None and t.type == "type" else None)
            for p, t, _ in parameters_of(node.child_by_field_name("parameters"))
        )
        unit = Unit()
        reader = _Reader(self, held, unit)
        reader.function = name
        reader.parameters(node.child_by_field_name("parameters"))
        reader.block(node.child_by_field_name("body"))
        held.members.append(
            Member(
                name,
                "function",
                params,
                ret=written_type(returned),
                mods=("static",) if any(c.type == "static_keyword" for c in node.children) else (),
                symbol_id=self.ids.at(node, name) if self.ids.keeps(node) else None,
                line=node.start_point[0] + 1,
                body=self.keep(unit),
            )
        )


class _Reader(BodyReader):
    """Reads code of one class, and tells the class what it assigns."""

    def __init__(self, file: _File, held: _Class, unit: Unit) -> None:
        super().__init__(unit)
        self._file = file
        self._class = held

    def assigned_member(self, name: str, number: int) -> None:
        given = self._class.given.get(name)
        if given is not None:
            given.append(self.unit.slice(self.unit.defs[number]))
        else:
            # Its own that writes a type, one of a base, or one of the class around.
            self._file.elsewhere.add(name)

    def assigned_elsewhere(self, name: str) -> None:
        self._file.elsewhere.add(name)


def _base(node: Any) -> TRef:
    """What ``extends`` names: a type, or a script by its path."""
    inner = named(node)
    if len(inner) != 1:
        return ("unread",)
    if inner[0].type == "string":
        return ("script", string_text(inner[0]))
    return written_type(inner[0])


def _marks(node: Any) -> tuple[str, ...]:
    """``static`` and ``export`` where *node* is marked so."""
    marks = []
    if any(c.type == "static_keyword" for c in node.children):
        marks.append("static")
    exports = node.type == "export_variable_statement"
    for child in node.children:
        if child.type == "annotations":
            exports = exports or any(text(a).startswith("@export") for a in named(child))
    return (*marks, "export") if exports else tuple(marks)


def _set_parameter(accessor: Any) -> Any:
    """The name ``set(value):`` gives the new value, None for ``get:``."""
    for child in named(accessor):
        if child.type == "identifier":
            return child
        if child.type in ("parameters", "typed_parameter"):
            return next(iter(named(child)), None)
    return None
