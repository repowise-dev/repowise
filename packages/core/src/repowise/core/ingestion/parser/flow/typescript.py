"""TypeScript and JavaScript files as facts: what a module declares, and its bodies.

A function at the top of a module, a method, or a function kept in an object there is a
unit of its own. One written inside another belongs to the body around it. A header
names such a function, or an object literal, only where something other files see needs
it: the hook that hands back ``{ save, reset }``.

The names of the members a header keeps:

``foo``          what the module calls *foo*, or exports by that name (``export``)
``default``      the default export, ``export=`` for ``module.exports = x``
``foo<0>``       a function inside *foo* that its header needs
``*``            an ``export * from``
``()``, ``new``, ``[]``   in a type: its call, construct and index signatures
``...``          in an object literal: what it spreads
"""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
from typing import Any

from tree_sitter import Query, QueryCursor

from ...type_engine.facts import (
    UNREAD,
    Body,
    Bound,
    Expr,
    FlowFacts,
    Header,
    Member,
    Param,
    TypeDecl,
)
from ..grammars import _get_language
from .definitions import State
from .jsdoc import NOTHING, Doc, doc_over, read_doc
from .symbols import SymbolIds
from .typescript_assigned import AssignedReader
from .typescript_body import CLASS_DECLARATIONS, FUNCTION_DECLARATIONS, names_of
from .typescript_expr import FUNCTION_VALUES, literal_text, property_name, unwrapped
from .typescript_scope import FUNCTIONS, Assigned, Block, Function, Record, TsUnit, Var, named, text
from .typescript_types import parameter_mode, parameter_name

MODULE = "<module>"

#: Where a name is given a value after its declaration.
_ASSIGNED = """
(assignment_expression left: (identifier) @name)
(augmented_assignment_expression left: (identifier) @name)
(update_expression argument: (identifier) @name)
(assignment_expression left: [(object_pattern) (array_pattern)] @pattern)
(for_in_statement !kind left: (identifier) @name)
(variable_declaration (variable_declarator name: (_) @var))
"""
#: A function handed to one of these asks what it is called with.
_HANDED = frozenset({"argof", "elemof", "retof"})
_MAX_STEPS = 20


class _Decl:
    """A type while its file is read."""

    def __init__(self, place: str, kind: str, unit: TsUnit) -> None:
        self.place = place
        self.kind = kind
        self.unit = unit
        self.bounds: tuple[tuple[str, Expr, Expr], ...] = ()
        self.bases: list[Expr] = []
        #: How many of the bases it extends. It only promises to have what the rest have.
        self.extended = 0
        self.target: Expr = None
        self.mods: list[str] = []
        self.symbol: str | None = None
        self.line = 0
        #: ``(name, kind, value, modifiers)`` of what is no function.
        self.fields: list[tuple[str, str, Expr, tuple[str, ...]]] = []
        #: What its methods assign to ``this``.
        self.assigned: dict[str, list[tuple[TsUnit, int]]] = {}


class _File:
    def __init__(self, ids: SymbolIds, root: Any) -> None:
        self.ids = ids
        self.decls: dict[str, _Decl] = {}
        #: The functions of each type, those of the module under "".
        self.slots: dict[str, list[Member]] = {}
        self._counts: dict[tuple[str, str], int] = {}
        self._taken: dict[str, int] = {}
        self.later: list[Callable[[], None]] = []
        #: The functions of units whose members wait for them to be read.
        self.closing: list[Callable[[], None]] = []
        self.units: list[tuple[TsUnit, str, int]] = []
        #: What the module exports under another name than its own, or as a value.
        self.exports: dict[str, list[Expr]] = {}
        self.exported: set[str] = set()
        #: The name *X* of ``module.exports = X``, once that is read.
        self.whole: Any = None
        self.stars: dict[str, bool] = {}
        #: What ``export type`` shows: no value of these names leaves the module.
        self.only_types: set[str] = set()
        #: The names of the module that something else asks for.
        self.asked: set[str] = set()
        self.assigned_names: dict[str, list[tuple[TsUnit, int]]] = {}
        self.symbols: dict[str, str] = {}
        self.vars: dict[int, list[str]] = {}
        #: The namespaces of the module: one adds to a class or function of its name.
        self.namespaces: set[str] = set()
        #: The objects that hold what is assigned to a name of the module, by the name.
        self.extended: dict[str, str] = {}
        #: The functions of the module that have a prototype written.
        self.constructors: set[str] = set()
        self.assigned = Assigned(self._assignments(root))
        #: Whether comments write types: in a file that has no other way to.
        self.documented = _grammar_of(root) == _get_language("javascript")

    def _assignments(self, root: Any) -> list[Any]:
        found = QueryCursor(_query_for(_grammar_of(root))).captures(root)
        # The query keeps no order of its own.
        for target in sorted(found.get("var", ()), key=_start):
            around = target.parent
            while around is not None and around.type not in FUNCTIONS:
                around = around.parent
            start = around.start_byte if around is not None else -1
            self.vars.setdefault(start, []).extend(names_of(target))
        inner = [leaf for pattern in found.get("pattern", ()) for leaf in _leaves(pattern)]
        return sorted([*found.get("name", ()), *inner], key=_start)

    # -- Names of declarations ---------------------------------------------

    def place(self, name: str) -> str:
        """*name*, numbered where the file has it already."""
        count = self._taken.get(name, 0)
        self._taken[name] = count + 1
        return f"{name}#{count}" if count else name

    def slot(self, owner: str, name: str) -> tuple[str, int]:
        """A place among the functions of *owner* for one called *name*: the id the index
        gives it, behind the file's path, and its position."""
        held = self.slots.setdefault(owner, [])
        count = self._counts.get((owner, name), 0)
        self._counts[owner, name] = count + 1
        held.append(Member(name, "function"))
        id_ = f"|{owner}::{name}#{count}" if owner else f"::{name}#{count}"
        return id_, len(held) - 1

    def symbol(self, name: str, *nodes: Any) -> str | None:
        for node in nodes:
            if node is not None and (found := self.ids.at(node, name)) is not None:
                return found if self.ids.keeps(node) else None
        return None

    # -- What a header needs -----------------------------------------------

    def cut(self, unit: TsUnit, expr: Expr) -> Expr:
        """*expr* as a header keeps it: with the definitions it needs, and a name for each
        function and object literal in it."""
        for _ in range(_MAX_STEPS):  # most values are one definition
            if expr is None or expr[0] != "use" or len(expr[1]) != 1:
                break
            expr = unit.defs[expr[1][0]]
        if expr is None:
            return None
        held = unit.slice(expr)
        return self._named(unit, held) if unit.functions or unit.objects or unit.outer else held

    def _named(self, unit: TsUnit, expr: Any) -> Any:
        if not isinstance(expr, tuple) or not expr:
            return expr
        if len(expr) > 1 and type(expr[1]) is int:
            if expr[0] == "function":
                return ("def", self.function_id(unit, expr[1]))
            if expr[0] == "object":
                return ("object", self.object_place(unit, expr[1]))
            if expr[0] == "given":
                return ("param", self.function_id(unit, expr[1]), expr[2])
            if expr[0] == "outer":
                return unit.outer[expr[1]]
            if expr[0] == "tvar":
                return ("tvar", self.function_id(unit, expr[1]), expr[2])
        return tuple([self._named(unit, p) if isinstance(p, tuple) else p for p in expr])

    def function_id(self, unit: TsUnit, number: int) -> str:
        record = unit.functions[number]
        if record.id is None:
            name = self.place(f"{unit.place}<>")
            record.id, at = self.slot("", name)
            self.slots[""][at] = self.member(unit, record, name)
        return record.id

    def object_place(self, unit: TsUnit, number: int) -> str:
        held = unit.objects[number]
        if isinstance(held, str):
            return held
        place = self.place(f"{unit.place}{{}}")
        unit.objects[number] = place
        decl = self.decls[place] = _Decl(place, "object", unit)
        decl.fields = [(name, kind, value, ()) for name, kind, value in held]
        return place

    def member(self, unit: TsUnit, record: Record, name: str, kind: str = "function") -> Member:
        """The function *record* as a header keeps it."""
        return Member(
            name,
            kind,
            tuple(
                p._replace(type=self.cut(unit, p.type), default=self.cut(unit, p.default))
                for p in record.params
            ),
            tuple(n for n, _, _ in record.bounds),
            self.bounds(unit, record.bounds),
            self.cut(unit, record.ret),
            mods=record.mods,
            symbol_id=record.symbol,
            line=record.line,
            value=self.cut(unit, record.value),
        )

    def bounds(self, unit: TsUnit, held: tuple[tuple[str, Expr, Expr], ...]) -> tuple[Bound, ...]:
        return tuple(
            Bound(n, self.cut(unit, b), (("default", self.cut(unit, d)),) if d is not None else ())
            for n, b, d in held
        )

    # -- The whole ---------------------------------------------------------

    def read(self, root: Any) -> FlowFacts:
        unit = TsUnit("")
        self.module = unit
        fn = Function(-1)
        self.block = Block(unit, fn, None, root)
        reader = DefinitionReader(self, unit, fn, self.block)
        if self.documented:
            reader.documented_types(root)
        reader.enter(root)
        unit.closed()
        _, at = self.slot("", MODULE)
        self.units.append((unit, "", at))
        while self.later:
            self.later.pop(0)()
        for close in self.closing:
            close()
        names, types = self._names(), self._types()
        # Naming what a header needs may name more: the bodies are packed last.
        bodies = self._pack_bodies(unit)
        return FlowFacts(self._header(names, types), tuple(bodies))

    #: Whether the file imports anything, which makes it a module.
    imports = False

    def _pack_bodies(self, module: TsUnit) -> list[Body]:
        bodies: list[Body] = []
        for held, owner, at in self.units:
            slot = self.slots[owner][at]
            name = MODULE if held is module else slot.name
            self.slots[owner][at] = slot._replace(name=name, body=len(bodies))
            bodies.append(self._body(held))
        return bodies

    def _header(self, names: list[Member], types: list[TypeDecl]) -> Header:
        functions = {id(d): tuple(self.slots.get(d.name, ())) for d in types}
        literals = [d for d in types if d.kind == "object" and not functions[id(d)]]
        types = [
            d._replace(members=(*functions[id(d)], *d.members))
            for d in types
            if d.kind != "object" or functions[id(d)]
        ]
        members = self.slots[""]
        if not (self.exports or self.exported or self.stars or self.imports):  # a script
            names = [m._replace(receiver=()) for m in names]
            types = [d._replace(mods=(*d.mods, "script")) for d in types]
            members = [m if m.name == MODULE else m._replace(receiver=()) for m in members]
        # Most literals only hold values, and a type for each would be most of the index.
        objects = [
            Member(d.name, "object", value=tuple((m.name, m.kind, m.value) for m in d.members))
            for d in literals
        ]
        return Header(tuple(types), (*members, *names, *objects))

    def _body(self, unit: TsUnit) -> Body:
        starts = sorted(unit.sites, key=lambda at: (isinstance(at, tuple), at))
        functions = tuple(
            f.id
            if f.id is not None
            else (tuple(map(tuple, f.params)), f.bounds, f.ret, f.value, f.mods, f.symbol)
            for f in unit.functions
        )
        sites = tuple(unit.sites[s][1] for s in starts)
        root = (tuple(unit.defs), sites, functions, tuple(unit.objects), tuple(unit.outer))
        return Body(root, tuple((s, unit.sites[s][0]) for s in starts))

    def _names(self) -> list[Member]:
        functions = {m.name for m in self.slots[""]}
        self.slots[""] = [
            m._replace(mods=(*m.mods, "export")) if m.name in self.exported else m
            for m in self.slots[""]
        ]
        made = []
        for name, var in sorted(self.block.names.items()):
            alone = len(var.held) < 2 and name not in self.assigned_names
            if not (name in functions and alone) and (member := self._name(name, var)) is not None:
                made.append(member)
        for name, held in sorted(self.exports.items()):
            arms = [self.cut(self.module, value) for value in held]
            mods = ("type",) if name in self.only_types else ()
            made.append(Member(name, "export", mods=mods, value=("any", tuple(dict.fromkeys(arms)))))
        made += [
            Member("*", "star", mods=("type",) if only_types else (), value=("import", m, "*"))
            for m, only_types in self.stars.items()
        ]
        return made

    def _name(self, name: str, var: Var) -> Member | None:
        """The variable *name* of the module, None for one that no other unit asks for."""
        shown, symbol = name in self.exported, self.symbols.get(name)
        if var.fixed is not None:
            if shown:
                self.exports.setdefault(name, []).append(var.fixed)
            return None
        if not shown and symbol is None and name not in self.asked:
            return None
        mods = ("export",) if shown else ()
        return Member(name, "name", mods=mods, symbol_id=symbol, value=self._value_of(name, var))

    def _value_of(self, name: str, var: Var) -> Expr:
        given = [(self.module, n) for n in var.held if n != var.captured]
        given += self.assigned_names.get(name, ())
        if var.declared is not None:
            shown = ("annotated", self.cut(self.module, var.declared))
            literal = given[0][0].defs[given[0][1]] if len(given) == 1 else None
            while literal is not None and literal[0] in ("declared", "cast"):
                literal = literal[2]
            return (*shown, literal) if literal is not None and literal[0] == "object" else shown
        arms = [self.cut(unit, ("use", (n,))) for unit, n in given]
        form = "merged" if name in self.namespaces else "first" if len(arms) > 1 else "any"
        return (form, tuple(dict.fromkeys(arms)))

    def _types(self) -> list[TypeDecl]:
        made: dict[str, TypeDecl] = {}
        while len(made) < len(self.decls):  # a member may name another object literal
            for place, decl in list(self.decls.items()):
                if place not in made:
                    made[place] = self._closed(decl)
        for name in self.exported:
            if name in made:
                made[name] = made[name]._replace(mods=(*made[name].mods, "export"))
        return list(made.values())

    def _given(self, place: str, name: str, given: list[tuple[TsUnit, int]]) -> tuple[Expr, ...]:
        """What a class gives its attribute *name*: in the constructor, unless that only
        clears it. A value made of the old one says nothing new."""
        first = [(at, n) for at, n in given if at.place == f"{place}.constructor"]
        values = [(at, _value(at, n)) for at, n in first]
        if all(value == ("null",) for _, value in values):
            values = [(at, _value(at, n)) for at, n in given]
        old = ("attr", ("this", place, False), name)
        arms = (self.cut(at, value) for at, value in values)
        return tuple(dict.fromkeys(arm for arm in arms if not _mentions(arm, old)))

    def _closed(self, decl: _Decl) -> TypeDecl:
        unit = decl.unit
        fields = [
            Member(name, kind, mods=mods, value=self.cut(unit, value))
            for name, kind, value, mods in decl.fields
        ]
        # ``this.save = this.save.bind(this)`` is the method still.
        known = {f.name for f in fields if f.value is not None}
        known |= {m.name for m in self.slots.get(decl.place, ())}
        place = decl.place
        for name, given in sorted(decl.assigned.items()):
            if name not in known:
                arms = self._given(place, name, given)
                if arms:
                    fields.append(Member(name, "field", value=("any", arms)))
        return TypeDecl(
            decl.place,
            decl.kind,
            # Its type parameters are all here, for its key is its place alone.
            bounds=self.bounds(unit, decl.bounds),
            bases=tuple(self.cut(unit, base) for base in decl.bases),
            members=tuple(fields),
            mods=(*decl.mods, f"extends {decl.extended}"),
            symbol_id=decl.symbol,
            line=decl.line,
            target=self.cut(unit, decl.target),
        )


def _value(unit: TsUnit, number: int) -> Expr:
    """What the assignment *number* gives an attribute."""
    held = unit.defs[number]
    plain = held is not None and (held[0] == "held" or held[:2] == ("declared", None))
    return held[2] if plain else held


def _mentions(expr: Any, part: Expr) -> bool:
    return expr == part or (isinstance(expr, tuple) and any(_mentions(e, part) for e in expr))


class DefinitionReader(AssignedReader):
    """Reads functions, classes, types, imports and exports."""

    def __init__(self, file: _File, unit: TsUnit, fn: Function, block: Block) -> None:
        super().__init__(unit, fn, block)
        self.file = file
        self.assigned = file.assigned
        #: What the value being read is called, for the names of what is inside it.
        self.hint = unit.place

    def enter(self, node: Any) -> None:
        """Read the statements of a function whose block is open already."""
        for name in self.file.vars.get(self.fn.start, ()):
            self.declare(name)
        self.statements(node)

    def in_module(self) -> bool:
        """Whether what is read here runs when the module loads."""
        return self.fn.start == -1

    def outer_name(self, name: str, found: Any) -> Expr:
        made = super().outer_name(name, found)
        if made is not None and made[0] == "global":
            self.file.asked.add(name)
        return made

    def named_as_type(self, name: str) -> None:
        """A variable that holds a class: ``const Base = require('./base')``."""
        var = self.file.block.names.get(name)
        held = self.module_value(var) if var is not None else None
        if var is not None and (held is None or held[0] != "class"):
            self.file.asked.add(name)

    def module_value(self, var: Var) -> Expr:
        """What the variable *var* of the module was given first."""
        return self.file.module.defs[var.held[0]] if var.held else None

    def exported_name(self) -> Any:
        return self.file.whole

    def assigned_global(self, name: str, number: int) -> None:
        self.file.assigned_names.setdefault(name, []).append((self.unit, number))

    # -- Functions ---------------------------------------------------------

    def hoist_function(self, node: Any, number: int) -> None:
        name = text(node.child_by_field_name("name"))
        symbol = self.file.symbol(name, node, node.parent)
        self.unit.defs[number] = self._function(node, self._within(name), None, None, symbol=symbol)

    def _do_function_declaration(self, _node: Any) -> None:
        """Read where its block began."""

    _do_generator_function_declaration = _do_function_signature = _do_function_declaration

    def function_value(self, node: Any, wanted: Expr) -> Expr:
        own = self.in_module() and (wanted is None or wanted[0] not in _HANDED)
        name = self.file.place(f"{self.hint}<>") if own else None
        symbol = self._argument_symbol(node)
        # Only an arrow sees the ``this`` around it.
        this = self.fn.this if node.type == "arrow_function" else None
        return self._function(node, name, wanted, this, symbol=symbol)

    def _argument_symbol(self, node: Any) -> str | None:
        """The symbol of ``const save = useCallback(() => {...})``, which is its function's."""
        call = node.parent.parent if node.parent is not None and node.parent.type == "arguments" else None
        around = call.parent if call is not None and call.type == "call_expression" else None
        if around is None or around.type != "variable_declarator" or self.in_module():
            return None
        return self.file.symbol(text(around.child_by_field_name("name")), node)

    def _function(
        self,
        node: Any,
        name: str | None,
        wanted: Expr,
        this: Expr,
        *,
        owner: str = "",
        mods: tuple[str, ...] = (),
        symbol: str | None = None,
    ) -> Expr:
        """Read a function. One with a *name* in the module, or in the type *owner*, is
        a unit of its own unless it stands inside a function."""
        mods = (*mods, *(m for m, sign in _MODIFIERS if any(c.type == sign for c in node.children)))
        line = node.start_point[0] + 1
        if name is None or not (owner or self.in_module()):
            number = len(self.unit.functions)  # those inside it come after
            self._read_function(node, Record(None, mods, symbol, line), wanted, this)
            return ("function", number)
        id_, at = self.file.slot(owner, name)
        record = Record(id_, mods, symbol, line)
        if not self.in_module():  # a method of a class inside a function
            unit = self.unit
            self._read_function(node, record, wanted, this)
            self.file.closing.append(lambda: self._keep(unit, record, owner, at, name))
        else:
            block = self.block
            self.file.later.append(
                lambda: self._own_unit(node, record, wanted, this, block, owner, at, name)
            )
        return ("def", id_)

    def _keep(self, unit: TsUnit, record: Record, owner: str, at: int, name: str) -> None:
        self.file.slots[owner][at] = self.file.member(unit, record, name)

    def _own_unit(
        self,
        node: Any,
        record: Record,
        wanted: Expr,
        this: Expr,
        block: Block,
        owner: str,
        at: int,
        name: str,
    ) -> None:
        place = f"{owner}.{name}" if owner else name
        unit = TsUnit(place)
        if this is None and not owner and name in self.file.constructors:
            this = ("this", name, False)
        reader = DefinitionReader(self.file, unit, Function(-1), block)
        if wanted is not None:
            # What it is asked for is written in the module's own body.
            unit.outer.append(self.file.cut(self.file.module, wanted))
            wanted = ("outer", 0)
        reader._read_function(node, record, wanted, this)
        unit.closed()
        self.file.units.append((unit, owner, at))
        self.file.closing.append(lambda: reader._keep(unit, record, owner, at, name))

    def _read_function(self, node: Any, record: Record, wanted: Expr, this: Expr) -> None:
        unit, number = self.unit, len(self.unit.functions)
        unit.functions.append(record)
        outer_fn, outer_block = self.fn, self.block
        names = {n: i for n, i in outer_fn.state.names.items() if "." not in n}
        fn = self.fn = Function(node.start_byte, this, State(names))
        self.block = Block(unit, fn, outer_block, node)
        record.bounds = self.type_parameters(node, record.id or number)
        doc = doc_over(node) if self.file.documented else NOTHING
        self._parameters(node, record, number, wanted, doc)
        record.ret = self.type(node.child_by_field_name("return_type") or doc.returns)
        fn.expected = record.ret or (("retof", wanted) if wanted is not None else None)
        if fn.expected is not None and "async" in record.mods:
            fn.expected = ("awaited", fn.expected)
        self._read_function_body(node.child_by_field_name("body"))
        if record.ret is None:
            returned = tuple(dict.fromkeys(fn.returns)) or (("null",),)
            record.value = ("returned", returned, tuple(dict.fromkeys(fn.yields)))
        if fn.yields:
            record.mods = (*(m for m in record.mods if m != "generator"), "generator")
        self.fn, self.block = outer_fn, outer_block

    def _read_function_body(self, body: Any) -> None:
        if body is not None and body.type == "statement_block":
            self.enter(body)
        elif body is not None:
            self.fn.returns.append(self.read(body, self.fn.expected))

    def _parameters(self, node: Any, record: Record, number: int, wanted: Expr, doc: Doc) -> None:
        single, listed = node.child_by_field_name("parameter"), node.child_by_field_name("parameters")
        held = [single] if single is not None else named(listed) if listed is not None else []
        read: list[Param] = []
        for param in held:
            pattern = param.child_by_field_name("pattern") or param
            if pattern.type == "this":
                self.fn.this = ("typed", self.type(param.child_by_field_name("type")))
                continue
            at = len(read)
            if pattern.type == "assignment_pattern":
                pattern = named(pattern)[0]
            read.append(self._parameter(param, pattern, ("ctx", wanted, at) if wanted is not None else None, doc))
            self._read_decorators(param)
            given: Expr = ("param", record.id, at) if record.id else ("given", number, at)
            self.bind_pattern(named(pattern)[0] if pattern.type == "rest_pattern" else pattern, given)
        record.params = tuple(read)

    def _parameter(self, param: Any, pattern: Any, wanted: Expr, doc: Doc) -> Param:
        """*param*, which binds *pattern*. *wanted* is the type its place gives it."""
        whole = param.child_by_field_name("pattern") or param
        for name in names_of(pattern):
            self.declare(name)
        written = self.type(param.child_by_field_name("type"))
        if written is None and pattern.type == "identifier":
            written = self.type(doc.params.get(text(pattern)))
        written = written or wanted
        mode = parameter_mode(param, whole) or ("?" if text(pattern) in doc.optional else None)
        filled = whole if whole.type == "assignment_pattern" else param
        value = filled.child_by_field_name("right" if filled is whole else "value")
        default = self.read(value, written) if value is not None else None
        return Param(parameter_name(pattern), written, mode, default)

    def _read_decorators(self, node: Any) -> None:
        for decorator in (c for c in node.children if c.type == "decorator"):
            self.read(named(decorator)[0])

    # -- What is assigned at load ------------------------------------------

    def _beside(self, name: str, var: Any, value: Expr) -> None:
        """Merge *value* into what the name *name* of the module holds."""
        var.held.append(self.unit.define(value))
        self.file.namespaces.add(name)
        self.file.asked.add(name)

    def constructor_of(self, name: str, var: Any) -> str:
        if name not in self.file.constructors:
            self.file.constructors.add(name)
            self.file.decls[name] = _Decl(name, "class", self.unit)
            self._beside(name, var, ("class", name))
        return name

    def object_of(self, name: str, var: Any) -> tuple[str, Expr]:
        held = self.unit.defs[var.held[0]] if var.held else None
        if held is not None and held[0] == "object":  # ``const app = {}``
            return held[1], held
        place = self.file.extended.get(name)
        if place is None:
            place = self.file.extended[name] = self.file.place(f"{name}{{}}")
            self.file.decls[place] = _Decl(place, "object", self.unit)
            self._beside(name, var, ("object", place))
        return place, ("global", name)

    def assigned_function(
        self, node: Any, name: str, owner: str, this: Expr, mods: tuple[str, ...] = ()
    ) -> Expr:
        function = node.child_by_field_name("right")
        symbol = self.file.symbol(name, node, function)
        this = self.fn.this if function.type == "arrow_function" else this
        unit = name if owner else self.file.place(f"{name}<>")
        return self._function(function, unit, None, this, owner=owner, mods=mods, symbol=symbol)

    def class_members(self, node: Any, place: str) -> None:
        decl = self.file.decls[place]
        decl.fields += self._object_members(node, None, ("this", place, False), place)

    def extends(self, place: str, base: Any) -> None:
        decl = self.file.decls[place]
        base = self._module_name(base) or self.read(base)
        if base is not None and not decl.extended:
            decl.bases.insert(0, ("instance", base, ()))
            decl.extended = 1

    # -- Object literals ---------------------------------------------------

    def object_value(self, node: Any, wanted: Expr) -> Expr:
        if self.in_module():
            return self._declared_object(node, wanted)
        number = len(self.unit.objects)
        self.unit.objects.append(())
        members = [
            (name, kind, value)
            for name, kind, value, _ in self._object_members(node, wanted, ("object", number), "")
        ]
        self.unit.objects[number] = tuple(members)
        return ("object", number)

    def _declared_object(self, node: Any, wanted: Expr) -> Expr:
        """An object literal of the module itself, whose functions are units."""
        place = self.file.place(f"{self.hint}{{}}")
        decl = self.file.decls[place] = _Decl(place, "object", self.unit)
        decl.line = node.start_point[0] + 1
        decl.fields = list(self._object_members(node, wanted, ("object", place), place))
        return ("object", place)

    def _object_members(self, node: Any, wanted: Expr, this: Expr, owner: str) -> list[Any]:
        """``(name, kind, value, modifiers)`` per property. A function of the declared
        object *owner* is among its functions already."""
        made = []
        before: list[str] = []
        for part in named(node):
            member = self._object_member(part, wanted, this, owner)
            if owner and member is not None and member[1] == "spread":
                member = (*member[:3], tuple(before))  # what it may replace
            if member is not None:
                made.append(member)
            before += _names_written(part)
        return made

    def _object_member(self, part: Any, wanted: Expr, this: Expr, owner: str) -> Any:
        if part.type == "spread_element":
            return ("...", "spread", self.read(named(part)[0]), ())
        if part.type == "shorthand_property_identifier":
            self.named_in(part)
            return (text(part), "name", self.name(text(part)), ())
        method = part.type == "method_definition"
        key = part.child_by_field_name("name" if method else "key")
        if key is None:
            return None
        name = self.key_of(key)
        inner = ("propof", wanted, name) if wanted is not None and name is not None else None
        value = part if method else part.child_by_field_name("value")
        kind = "name"
        if method or value.type in FUNCTION_VALUES:
            kind = _accessor(part) or kind
            held = self._object_function(part, value, name, inner, this, owner)
            if owner and name:
                return None
        else:
            outer, self.hint = self.hint, f"{self.hint}.{name}"
            held = self.read(value, inner)
            self.hint = outer
        # A computed name hides which one it is.
        return (name, kind, held, ()) if name else ("...", "computed", None, ())

    def _object_function(
        self, part: Any, value: Any, name: Any, wanted: Expr, this: Expr, owner: str
    ) -> Expr:
        accessor = _accessor(part)
        on = this if value.type != "arrow_function" else self.fn.this
        return self._function(value, name if owner else None, wanted, on, owner=owner,
                              symbol=self.file.symbol(name, part) if name else None,
                              mods=(accessor,) if accessor else ())

    # -- Classes -----------------------------------------------------------

    def hoist_class(self, node: Any) -> None:
        name = text(node.child_by_field_name("name"))
        place = self._new_type(name, "class").place
        self.block.types.setdefault(name, ("type", place)) if self.block.up else None
        self.bind(self.declare(name), ("class", place))

    def _within(self, name: str) -> str:
        around = [self.space, name] if self.in_module() else [self.unit.place, name]
        return ".".join(filter(None, around))

    #: The namespace whose statements are being read.
    space = ""

    def _new_type(self, name: str, kind: str) -> _Decl:
        """The declaration of the type *name* of this block, which may have some already."""
        place = self._within(name)
        decl = self.file.decls.get(place)
        if decl is not None and self.block.up is not None and name not in self.block.names:
            decl, place = None, self.file.place(place)
        if decl is None:
            decl = self.file.decls[place] = _Decl(place, kind, self.unit)
            self.file.place(place)
        elif kind == "class":
            decl.kind = kind
        return decl

    def _do_class_declaration(self, node: Any) -> None:
        name = text(node.child_by_field_name("name"))
        decl = self.file.decls[self._place_of(name)]
        decl.symbol = self.file.symbol(name, node, node.parent)
        self._class(node, decl)

    _do_abstract_class_declaration = _do_class_declaration

    def _place_of(self, name: str) -> str:
        """The declaration the type *name* of this block was given."""
        held = (self.unit.defs[n] for n in self.block.names[name].held)
        return next(str(value[1]) for value in held if value is not None and value[0] == "class")

    def class_value(self, node: Any) -> Expr:
        place = self.file.place(f"{self.hint or 'class'}~")
        decl = self.file.decls[place] = _Decl(place, "class", self.unit)
        self._class(node, decl)
        return ("class", place)

    def _class(self, node: Any, decl: _Decl) -> None:
        place = decl.place
        decl.line = decl.line or node.start_point[0] + 1
        if node.type == "abstract_class_declaration":
            decl.mods.append("abstract")
        for decorator in (c for c in node.children if c.type == "decorator"):
            self.read(named(decorator)[0])
        outer, self.block = self.block, Block(self.unit, self.fn, self.block, node)
        outer_hint, self.hint = self.hint, place
        self.block.types["this"] = ("tthis", place)
        decl.bounds = decl.bounds or self.type_parameters(node, f"|{place}")
        heritage = next((c for c in node.children if c.type == "class_heritage"), None)
        if heritage is not None:
            self._heritage(heritage, decl)
        this, state = self.fn.this, self.state
        self.fn.state = state.copy()
        for part in named(node.child_by_field_name("body")):
            self._class_part(part, decl)
        self.fn.this, self.fn.state = this, state
        self.block, self.hint = outer, outer_hint

    def _heritage(self, node: Any, decl: _Decl) -> None:
        clauses = named(node)
        extends = next((c for c in clauses if c.type == "extends_clause"), None)
        written = extends.child_by_field_name("value") if extends is not None else None
        if extends is None and clauses and clauses[0].type != "implements_clause":
            written = clauses[0]  # JavaScript has no clause around it
        if written is not None:
            args = self.type_arguments(extends) if extends is not None else ()
            decl.bases.insert(0, self._base(written, args))
            decl.extended = 1
        for clause in clauses:
            if clause.type == "implements_clause":
                decl.bases += map(self.type, named(clause))

    def _base(self, node: Any, args: tuple[Expr, ...]) -> Expr:
        """What a class extends, as a type by its name where it is one."""
        head = node
        while head.type == "member_expression":
            head = head.child_by_field_name("object")
        found = self.variable(text(head)) if head.type == "identifier" else None
        # A parameter or a local value (``extends B`` in a mixin) names no type.
        local = found is not None and found[0].up is not None
        if node.type in ("identifier", "member_expression") and not local:
            held = self.type(node)
            if held is not None and held[0] == "n":
                return ("n", held[1], args, held[3])
            if held is not None and held[0] == "import":
                return (*held[:3], args)
        return ("instance", self.read(node), args)

    def _class_part(self, node: Any, decl: _Decl) -> None:
        kind, place = node.type, decl.place
        if kind == "decorator":
            self.read(named(node)[0])
            return
        static = any(c.type == "static" for c in node.children)
        self.fn.this = ("this", place, static)
        if kind == "class_static_block":
            self.block_of(node.child_by_field_name("body"))
            return
        key = node.child_by_field_name("name") or node.child_by_field_name("property")
        if key is None:
            if kind == "index_signature":
                decl.fields.append(("[]", "field", ("annotated", self.annotation(node)), ()))
            return
        name = self.key_of(key)
        self._read_decorators(node)
        if name is None:
            self.read(node.child_by_field_name("value"))
            if node.child_by_field_name("body") is None:
                return
        self._class_member(node, name, decl, ("static",) if static else ())

    def _class_member(self, node: Any, name: str | None, decl: _Decl, mods: tuple[str, ...]) -> None:
        kind, place = node.type, decl.place
        if kind == "method_definition":
            if accessor := _accessor(node):
                mods = (*mods, accessor)
            if name == "constructor":
                self._constructor_fields(node, decl)
            self._function(node, name or "[?]", None, self.fn.this, owner=place, mods=mods,
                           symbol=self.file.symbol(name or "", node))
        elif kind in ("method_signature", "abstract_method_signature"):
            self._signature(node, name or "[?]", place, mods)
        elif kind in ("public_field_definition", "field_definition"):
            self._field(node, name or "[?]", decl, mods)

    def annotation(self, node: Any) -> Expr:
        written = super().annotation(node)
        return self.type(doc_over(node).type) if written is None and self.file.documented else written

    def _field(self, node: Any, name: str, decl: _Decl, mods: tuple[str, ...]) -> None:
        written, value = self.annotation(node), node.child_by_field_name("value")
        if value is not None and value.type in FUNCTION_VALUES:
            this = self.fn.this if value.type == "arrow_function" else None
            symbol = self.file.symbol(name, node)
            self._function(value, name, written, this, owner=decl.place, mods=mods, symbol=symbol)
            return
        outer, self.hint = self.hint, f"{self.hint}.{name}"
        held = self.read(value, written) if value is not None else None
        self.hint = outer
        if written is not None:
            shown: Expr = ("annotated", written)
        else:
            shown = ("any", (held,)) if value is not None else None
        if shown is not None:
            decl.fields.append((name, "field", shown, mods))

    def _constructor_fields(self, node: Any, decl: _Decl) -> None:
        """The parameters of a constructor that are fields as well."""
        for param in named(node.child_by_field_name("parameters")):
            pattern = param.child_by_field_name("pattern")
            if pattern is None or pattern.type != "identifier":
                continue
            if any(c.type in ("accessibility_modifier", "readonly", "override_modifier") for c in param.children):
                written = self.annotation(param)
                shown = ("annotated", written if written is not None else UNREAD)
                decl.fields.append((text(pattern), "field", shown, ()))

    def assigned_attribute(self, target: Any, owner: Expr, name: str, number: int) -> None:
        if owner is not None and owner[0] == "this" and not owner[2]:
            decl = self.file.decls[owner[1]]
            decl.assigned.setdefault(name, []).append((self.unit, number))
            if self.file.documented and (written := self.type(doc_over(target).type)) is not None:
                decl.fields.append((name, "field", ("annotated", written), ()))
        elif self.in_module():
            self._assigned_export(target, name, number)

    def _assigned_export(self, target: Any, name: str, number: int) -> None:
        """``module.exports = x`` and ``exports.a = x``."""
        if text(target) == "module.exports" and self.variable("module") is None:
            name = "export="
        elif not self.is_exports(target.child_by_field_name("object")):
            return
        value = target.parent.child_by_field_name("right")
        shown = self._module_name(value) if value is not None else None
        if name == "export=" and value is not None:
            self.file.whole = value if shown is not None else None
        self.file.exports.setdefault(name, []).append(shown or _value(self.unit, number))

    def _module_name(self, node: Any) -> Expr:
        """What the module calls *node*, a name of its own that may get more assigned."""
        found = self.variable(text(node)) if node.type == "identifier" else None
        return self.outer_name(text(node), found) if found is not None and found[0].up is None else None

    # -- Types -------------------------------------------------------------

    def _signature(self, node: Any, name: str, owner: str, mods: tuple[str, ...] = ()) -> None:
        """A function that is declared and has no body here."""
        id_, at = self.file.slot(owner, name)
        outer, self.block = self.block, Block(self.unit, self.fn, self.block, node)
        record = Record(id_, mods, None, node.start_point[0] + 1)
        record.bounds = self.type_parameters(node, id_)
        params = node.child_by_field_name("parameters")
        record.params = self.signature_params(params) if params is not None else ()
        returned = node.child_by_field_name("return_type") or node.child_by_field_name("type")
        record.ret = self.type(returned)
        self.block = outer
        unit = self.unit
        self.file.closing.append(
            lambda: self.file.slots[owner].__setitem__(at, self.file.member(unit, record, name, "signature"))
        )

    def type_members(self, node: Any) -> Expr:
        place = self.file.place(f"{self.hint or 'type'}{{}}")
        decl = self.file.decls[place] = _Decl(place, "interface", self.unit)
        self._members_of(node, decl)
        return ("type", place)

    def _members_of(self, node: Any, decl: _Decl) -> None:
        outer, self.hint = self.hint, decl.place
        for part in named(node):
            key = part.child_by_field_name("name")
            if part.type == "property_signature" and (name := self.key_of(key)) is not None:
                decl.fields.append((name, "field", ("annotated", self.annotation(part) or UNREAD), ()))
            elif part.type == "method_signature" and (name := self.key_of(key)) is not None:
                self._signature(part, name, decl.place, (accessor,) if (accessor := _accessor(part)) else ())
            elif part.type == "call_signature":
                self._signature(part, "()", decl.place)
            elif part.type == "construct_signature":
                self._signature(part, "new", decl.place)
            elif part.type == "index_signature":
                decl.fields.append(("[]", "field", ("annotated", self.annotation(part) or UNREAD), ()))
        self.hint = outer

    def hoist_other(self, node: Any) -> None:
        kind = node.type
        if kind == "import_statement":
            self._import(node)
        elif kind in ("interface_declaration", "type_alias_declaration"):
            name = text(node.child_by_field_name("name"))
            decl = self._new_type(name, "interface" if kind[0] == "i" else "alias of")
            if self.block.up is not None:
                self.block.types[name] = ("type", decl.place)
        elif kind == "enum_declaration":
            name = text(node.child_by_field_name("name"))
            decl = self._new_type(name, "enum")
            self.bind(self.declare(name), ("class", decl.place))
        elif kind == "function_signature":
            name = text(node.child_by_field_name("name"))
            if self.in_module():
                self.declare(name)
                self._signature(node, self._within(name), "")
        elif kind == "ambient_declaration":
            for inner in named(node):
                self.hoist(inner) if inner.type != "statement_block" else self._ambient(inner)
        elif kind in ("internal_module", "module"):
            written = node.child_by_field_name("name")
            if written.type != "string":
                place = f"{self._within(text(written))}{{}}"
                self.bind(self.declare(text(written).partition(".")[0]), ("object", place))
                if self.block.up is None:
                    self.file.namespaces.add(text(written))
        elif kind == "import_alias":
            inner = named(node)
            self.declare(text(inner[0])).fixed = self._queried(inner[1])

    def _ambient(self, node: Any) -> None:
        """``declare global { ... }``."""
        for inner in named(node):
            if inner.type in ("interface_declaration", "type_alias_declaration"):
                self.hoist(inner)
                self.statement(inner)

    def _do_ambient_declaration(self, node: Any) -> None:
        for inner in named(node):
            if inner.type not in ("statement_block", "module"):
                self.statement(inner)
            if inner.type in ("lexical_declaration", "variable_declaration"):  # another file asks
                self.file.asked.update(n for d in named(inner) for n in names_of(d.child_by_field_name("name")))

    def _do_interface_declaration(self, node: Any) -> None:
        name = text(node.child_by_field_name("name"))
        place = self.block.types[name][1] if self.block.up is not None else self._within(name)  # type: ignore[index]
        decl = self.file.decls[place]
        outer, self.block = self.block, Block(self.unit, self.fn, self.block, node)
        decl.symbol = decl.symbol or self.file.symbol(name, node, node.parent)
        decl.line = decl.line or node.start_point[0] + 1
        self.block.types["this"] = ("tthis", place)
        bounds = self.type_parameters(node, f"|{place}")
        decl.bounds = decl.bounds or bounds
        for clause in (c for c in named(node) if c.type == "extends_type_clause"):
            held = [self.type(c) for c in named(clause)]
            decl.bases[decl.extended : decl.extended] = held
            decl.extended += len(held)
        self._members_of(node.child_by_field_name("body"), decl)
        self.block = outer

    def _do_type_alias_declaration(self, node: Any) -> None:
        name = text(node.child_by_field_name("name"))
        place = self.block.types[name][1] if self.block.up is not None else self._within(name)  # type: ignore[index]
        decl = self.file.decls[place]
        outer, self.block = self.block, Block(self.unit, self.fn, self.block, node)
        outer_hint, self.hint = self.hint, place
        decl.symbol = decl.symbol or self.file.symbol(name, node, node.parent)
        decl.line = decl.line or node.start_point[0] + 1
        decl.bounds = decl.bounds or self.type_parameters(node, f"|{place}")
        value = node.child_by_field_name("value")
        plain = value.type == "object_type" and not any(
            c.type == "mapped_type_clause" for part in named(value) for c in named(part)
        )
        if plain and decl.kind == "alias of":
            decl.kind = "interface"
            self._members_of(value, decl)
        elif decl.kind == "alias of":
            decl.target = self.type(value)
        self.block, self.hint = outer, outer_hint

    def documented_types(self, root: Any) -> None:
        """The types that comments of the file declare (``@typedef``)."""
        for comment in (c for c in root.children if c.type == "comment" and b"@typedef" in c.text):
            for name, node, fields in read_doc(text(comment)).typedefs:
                if name in self.file.decls:
                    continue
                decl = self._new_type(name, "interface" if fields else "alias of")
                decl.mods.append("export")
                decl.target = self.type(node) if not fields else None
                decl.fields = [(n, "field", ("annotated", self.type(t)), ()) for n, t in fields]

    def _do_enum_declaration(self, node: Any) -> None:
        name = text(node.child_by_field_name("name"))
        decl = self.file.decls[self._place_of(name)]
        decl.symbol = decl.symbol or self.file.symbol(name, node, node.parent)
        for part in named(node.child_by_field_name("body")):
            key = part.child_by_field_name("name") if part.type == "enum_assignment" else part
            self.read(part.child_by_field_name("value") if part is not key else None)
            if (member := property_name(key)) is not None:
                decl.fields.append((member, "member", None, ()))

    # -- Modules -----------------------------------------------------------

    def _do_internal_module(self, node: Any) -> None:
        """``namespace A { ... }``: an object whose names are its exports."""
        written = node.child_by_field_name("name")
        body = node.child_by_field_name("body")
        if body is None or written.type == "string":
            return
        name = text(written)
        place = f"{self._within(name)}{{}}"
        decl = self.file.decls.setdefault(place, _Decl(place, "object", self.unit))
        outer, outer_space, outer_hint = self.block, self.space, self.hint
        self.block = Block(self.unit, self.fn, outer, body)
        self.block.place = place
        self.space = self.hint = self._within(name)
        self.statements(body)
        for one, var in self.block.names.items():
            if var.held:
                decl.fields.append((one, "name", ("use", tuple(var.held)), ()))
        for one, held in list(self.block.types.items()):
            outer.types.setdefault(f"{name}.{one}", held)
        self.block, self.space, self.hint = outer, outer_space, outer_hint

    def _do_import_statement(self, _node: Any) -> None:
        """Read where its block began."""

    _do_import_alias = _do_import_statement
    _do_module = _do_internal_module

    def _import(self, node: Any) -> None:
        self.file.imports = True
        clause = next((c for c in named(node) if c.type in ("import_clause", "import_require_clause")), None)
        source = node.child_by_field_name("source")
        if clause is None:
            return
        source = source or clause.child_by_field_name("source")
        module = literal_text(source) or ""
        for part in named(clause):
            if part.type == "identifier":
                exported = "default" if clause.type == "import_clause" else "export="
                self._imported(text(part), module, exported)
            elif part.type == "namespace_import":
                self._imported(text(named(part)[0]), module, None)
            elif part.type == "named_imports":
                for one in named(part):
                    name = one.child_by_field_name("name")
                    alias = one.child_by_field_name("alias") or name
                    self._imported(text(alias), module, property_name(name))

    def _imported(self, name: str, module: str, exported: str | None) -> None:
        held = ("import", module, exported)
        self.declare(name).fixed = held
        self.block.types[name] = held

    def _do_export_statement(self, node: Any) -> None:
        inner, source = node.child_by_field_name("declaration"), node.child_by_field_name("source")
        for decorator in (c for c in node.children if c.type == "decorator"):
            self.read(named(decorator)[0])
        default = any(c.type == "default" for c in node.children)
        if inner is not None:
            self._export_declared(node, default)
            self.statement(inner)
        elif source is not None:
            self.file.imports = True
            self._export_names(node, literal_text(source))
        elif any(c.type == "export_clause" for c in named(node)):
            self._export_names(node, None)
        else:
            self._export_value(node, default)

    def _export_declared(self, node: Any, default: bool) -> None:
        for name in _declared(node) if self.in_module() and self.block.up is None else ():
            if default:
                self.file.exports.setdefault("default", []).append(("global", name))
                self.file.asked.add(name)
            else:
                self.file.exported.add(name)

    def _export_names(self, node: Any, module: str | None) -> None:
        """``export { a, b }`` and ``export *``, of *module* where one is written."""
        exports = self.file.exports
        clause = next((c for c in named(node) if c.type in ("export_clause", "namespace_export")), None)
        # The grammar has no ``export type *``: its ``type`` is an error node.
        only_types = any(c.type == "type" or (c.type == "ERROR" and text(c) == "type") for c in node.children)
        if clause is None:
            if module is not None:
                self.file.stars[module] = only_types and self.file.stars.get(module, True)
        elif clause.type == "namespace_export":
            exports[property_name(named(clause)[0]) or ""] = [("import", module, None)]
        else:
            for one in named(clause):
                shown = self._export_name(one, module)
                if only_types or any(c.type == "type" for c in one.children):
                    self.file.only_types.add(shown)

    def _export_name(self, node: Any, module: str | None) -> str:
        name = property_name(node.child_by_field_name("name")) or ""
        alias = node.child_by_field_name("alias")
        shown = (property_name(alias) if alias is not None else name) or ""
        if module is not None:
            self.file.exports[shown] = [("import", module, name)]
        elif shown == name:
            self.file.exported.add(name)
        else:
            found = self.file.block.names.get(name)
            self.file.exports[shown] = [found.fixed if found and found.fixed else ("global", name)]
            self.file.asked.add(name)
        return shown

    def _export_value(self, node: Any, default: bool) -> None:
        """``export default x`` and ``export = x``."""
        inner = named(node)
        if not inner:
            return
        name = "default" if default else "export="
        value, outer = unwrapped(inner[-1]), self.hint
        self.hint = name
        if value.type in FUNCTION_VALUES:
            symbol = self.file.symbol(name, node, value)
            held = self._function(value, self.file.place(f"{name}<>"), None, None, symbol=symbol)
        elif value.type == "identifier":
            self.named_in(value)
            held = self.value_name(text(value))
        else:
            held = self.read(value)
        self.hint = outer
        self.file.exports.setdefault(name, []).append(held)

    # -- Variables ---------------------------------------------------------

    def declared_value(self, node: Any, target: Any, right: Any, written: Expr) -> Expr:
        if target.type != "identifier":
            return self.read(right, written)
        name = text(target)
        outer, self.hint = self.hint, self._within(name)
        top = self.in_module() and self.block.up is None
        # A symbol starts where its declarator does, or the statement around it.
        around = node.parent
        symbol = None
        if top or (right is not None and right.type in FUNCTION_VALUES):
            symbol = self.file.symbol(name, node, around, around.parent)
        if right is not None and right.type in FUNCTION_VALUES:
            this = self.fn.this if right.type == "arrow_function" else None
            held = self._function(right, name if top else self.file.place(f"{self.hint}<>"), written, this,
                                  symbol=symbol)
        else:
            held = self.read(right, written)
            if top and symbol is not None:
                self.file.symbols[name] = symbol
        self.hint = outer
        return held


def _start(node: Any) -> int:
    return int(node.start_byte)


_MODIFIERS = (("async", "async"), ("generator", "*"))


def _names_written(part: Any) -> list[str]:
    """The name one part of an object literal gives a property, none for a spread."""
    if part.type == "shorthand_property_identifier":
        return [text(part)]
    key = part.child_by_field_name("key") or part.child_by_field_name("name")
    name = property_name(key) if key is not None else None
    return [name] if name else []


def _accessor(node: Any) -> str | None:
    """``get`` or ``set`` where *node* writes one."""
    return next((c.type for c in node.children if c.type in ("get", "set") and not c.is_named), None)


def _declared(export: Any) -> list[str]:
    """The names an ``export`` in front of a declaration shows."""
    inner = export.child_by_field_name("declaration")
    if inner is not None and inner.type == "ambient_declaration":
        inner = named(inner)[0]
    if inner is None:
        return []
    if inner.type in ("lexical_declaration", "variable_declaration"):
        return [n for d in named(inner) for n in names_of(d.child_by_field_name("name"))]
    name = inner.child_by_field_name("name")
    return [text(name).partition(".")[0]] if name is not None and name.type != "string" else []


def _leaves(pattern: Any) -> list[Any]:
    """The plain names an assignment to *pattern* gives a value."""
    if pattern.type in ("identifier", "shorthand_property_identifier_pattern"):
        return [pattern]
    if pattern.type == "pair_pattern":
        return _leaves(pattern.child_by_field_name("value"))
    if pattern.type in ("assignment_pattern", "object_assignment_pattern"):
        return _leaves(pattern.child_by_field_name("left"))
    if pattern.type not in ("object_pattern", "array_pattern", "rest_pattern"):
        return []
    return [leaf for part in named(pattern) for leaf in _leaves(part)]


@lru_cache
def _query_for(language: Any) -> Query:
    return Query(language, _ASSIGNED)


def _grammar_of(root: Any) -> Any:
    """The grammar *root* was read with: each numbers its nodes its own way."""
    for tag in ("typescript", "tsx", "javascript"):
        language = _get_language(tag)
        if language is not None and language.id_for_node_kind(root.type, True) == root.kind_id:
            return language
    raise ValueError(f"no grammar of a {root.type}")


def lower_typescript(root: Any, _source: bytes, ids: SymbolIds) -> FlowFacts:
    return _File(ids, root).read(root)


__all__ = ["CLASS_DECLARATIONS", "FUNCTION_DECLARATIONS", "MODULE", "lower_typescript"]
