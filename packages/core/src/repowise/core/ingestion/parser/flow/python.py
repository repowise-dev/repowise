"""Python files as type-engine facts.

The body of each outermost function, and the module's own statements, are read once in
source order by :mod:`.python_body`. What another file can ask of this one is in the
header as expressions of their own (``Unit.slice``): a parameter's annotation, what a
function returns, what a class or module name holds, what ``self.x`` was assigned. So
the answer to such a question never opens a body.

A class is declared under its place in the file (``A.B``, ``A#1`` where redefined). It
has a member for each name of its body or attribute of its objects, holding a value, and
one for each function it defines, ``save()``. A module is alike.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from ...type_engine.facts import Body, Bound, Expr, FlowFacts, Header, Member, Param, TypeDecl
from .definitions import Unit, ref
from .python_body import BodyReader
from .python_expr import named, text
from .python_scope import Scope
from .symbols import SymbolIds

#: Methods whose first parameter is the class without a decorator saying so.
_CLASS_METHODS = frozenset({"__new__", "__init_subclass__", "__class_getitem__"})
_MODES = {"list_splat_pattern": "*", "dictionary_splat_pattern": "**"}


def lower_python(root: Any, _source: bytes, ids: SymbolIds) -> FlowFacts:
    file = _File(ids)
    file.read(root)
    return file.facts()


class _Class:
    """A class while the file is read."""

    def __init__(self, decl: TypeDecl, unit: Unit) -> None:
        self.decl = decl
        self.unit = unit
        self.names: dict[str, tuple[int, ...]] = {}
        self.declared: dict[str, Expr] = {}
        #: Per attribute, the definitions its methods assign, each with its unit.
        self.assigned: dict[str, list[tuple[Unit, int]]] = {}
        self.annotated: dict[str, tuple[Unit, Expr]] = {}
        self.bases: tuple[Expr, ...] = ()
        self.keywords: tuple[Param, ...] = ()

    def closed(self) -> TypeDecl:
        cut = self.unit.slice
        return self.decl._replace(
            bases=tuple(map(cut, self.bases)),
            bounds=tuple(b._replace(type=cut(b.type)) for b in self.decl.bounds),
            decorators=tuple((k.name, cut(k.type)) for k in self.keywords),
            members=self.members(),
        )

    def members(self) -> tuple[Member, ...]:
        made = []
        for name in sorted({*self.names, *self.declared, *self.assigned, *self.annotated}):
            if name in self.declared:
                held: Expr = ("annotated", self.unit.slice(self.declared[name]))
                kind = "declared"
                if name in self.names:
                    held = (*held, self.unit.slice(ref(self.names[name])))
            elif name in self.annotated:
                unit, written = self.annotated[name]
                held, kind = ("annotated", unit.slice(written)), "attribute"
            else:
                arms = [self.unit.slice(ref(self.names[name]))] if name in self.names else []
                arms += _given(self.assigned.get(name, ()), None, bool(arms))
                held = ("any", tuple(dict.fromkeys(arms)))
                kind = "name" if name in self.names else "attribute"
            made.append(Member(name, kind, value=held))
        return tuple(made)


class _File:
    def __init__(self, ids: SymbolIds) -> None:
        self.ids = ids
        self.classes: dict[str, _Class] = {}
        self.functions: list[Member] = []
        self.bodies: list[Body] = []
        self.stars: list[str] = []
        self.taken: dict[str, int] = {}
        #: Module names that functions assign (``global x``).
        self.assigned: dict[str, list[tuple[Unit, int]]] = {}
        #: Attributes set on an object that is not ``self``: ``.x``, and ``app.x`` as well
        #: for one with a name.
        self.set_elsewhere: set[str] = set()
        self._waiting: list[Any] = []

    def place(self, name: str) -> str:
        """*name*, numbered where the file defines it again."""
        count = self.taken.get(name, 0)
        self.taken[name] = count + 1
        return f"{name}#{count}" if count else name

    def read(self, root: Any) -> None:
        unit, scope = Unit(), Scope("module")
        reader = DefinitionReader(self, unit, scope, "")
        reader.block(root)
        reader.finish()
        self._module, self._scope = unit, scope
        self._module_body = self._keep(unit)
        while self._waiting:
            self._waiting.pop(0)()

    def later(self, read: Any) -> None:
        self._waiting.append(read)

    def split(self, place: str) -> tuple[str, str]:
        """The class a function at *place* is a member of, "" for none, and its name there."""
        owner, _, name = place.rpartition(".")
        return (owner, f"{name}()") if owner in self.classes else ("", f"{place}()")

    def id_of(self, place: str) -> str:
        """The id the index gives the function at *place*, behind the file's path."""
        owner, name = self.split(place)
        return f"|{owner}::{name}#0" if owner else f"::{name}#0"

    def _keep(self, unit: Unit) -> int:
        # Kept without a call too: whether a member has a body is seen by other files,
        # and whether it calls something is not theirs to see.
        starts = sorted(unit.sites, key=lambda at: (isinstance(at, tuple), at))
        sites = tuple((start, unit.sites[start][0]) for start in starts)
        root = (tuple(unit.defs), tuple(unit.sites[start][1] for start in starts))
        self.bodies.append(Body(root, sites))
        return len(self.bodies) - 1

    def keep_function(self, member: Member, unit: Unit) -> None:
        self.functions.append(member._replace(body=self._keep(unit)))

    def facts(self) -> FlowFacts:
        held: dict[str, list[Member]] = {}
        for function in self.functions:
            owner, name = self.split(function.name)
            held.setdefault(owner, []).append(function._replace(name=name))
        types = []
        for place, one in self.classes.items():
            decl = one.closed()
            types.append(decl._replace(members=(*decl.members, *held.get(place, ()))))
        module = Member("<module>", "function", body=self._module_body)
        members = (module, *held.get("", ()), *self._names())
        return FlowFacts(Header(tuple(types), members), tuple(self.bodies))

    def _names(self) -> Iterable[Member]:
        scope, unit = self._scope, self._module
        names = {n: ids for n, ids in scope.state.names.items() if "." not in n}
        for name in sorted({*names, *scope.declared, *self.assigned}):
            if name in scope.declared:
                value: Expr = ("annotated", unit.slice(scope.declared[name]))
            else:
                arms = [unit.slice(ref(names[name]))] if name in names else []
                arms += _given(self.assigned.get(name, ()), ("global", name), bool(arms))
                value = ("any", tuple(dict.fromkeys(arms)))
            yield Member(name, "name", value=value)
        for module in dict.fromkeys(self.stars):
            yield Member("*", "star", value=("import", module, "*"))
        for name in sorted(self.set_elsewhere):
            # The dot keeps it apart from the names the module exports.
            yield Member(name, "attribute", receiver=())


#: The value a name already had, in what it is given.
_ITSELF: Expr = ("itself",)


def _given(assigned: Sequence[tuple[Unit, int]], itself: Expr, begun: bool) -> list[Expr]:
    """The values functions give a name. ``x = x or y`` gives it *y*: what *x* was, some
    other value says (*begun*: one outside *assigned* does). With no other it is unknown."""
    whole = [unit.defs[n] for unit, n in assigned]
    less = [_less_itself(unit.defs, value, itself) for (unit, _), value in zip(assigned, whole, strict=True)]
    if not begun and all(a != b for a, b in zip(whole, less, strict=True)):
        less = whole
    return [unit.slice(value) for (unit, _), value in zip(assigned, less, strict=True) if value != _ITSELF]


def _less_itself(defs: Sequence[Expr], value: Expr, itself: Expr, depth: int = 0) -> Expr:
    """*value* without the arms that are *itself*, :data:`_ITSELF` where it is no more."""
    form = value[0] if value and depth < 20 else None
    if form is not None and value == itself:
        return _ITSELF
    if form == "assigned":  # ``self.x = ...`` names what it gives
        held = _less_itself(defs, value[2], value[1], depth + 1)
        return held if held == _ITSELF else (form, value[1], held)
    if form == "use" and len(value[1]) == 1:
        held = _less_itself(defs, defs[value[1][0]], itself, depth + 1)
        return value if held == defs[value[1][0]] else held
    if form == "narrow":
        return _ITSELF if _less_itself(defs, value[1], itself, depth + 1) == _ITSELF else value
    if form == "choice" or (form == "bool" and value[1] == "or"):
        left, right = (_less_itself(defs, arm, itself, depth + 1) for arm in value[-2:])
        if _ITSELF in (left, right):
            return right if left == _ITSELF else left
        return (*value[:-2], left, right)
    return value


class DefinitionReader(BodyReader):
    """Reads functions and classes, and queues the bodies of functions."""

    def __init__(self, file: _File, unit: Unit, scope: Scope, place: str) -> None:
        super().__init__(unit, scope)
        self.file = file
        #: Where the scope is in the file: ``A.save`` or "".
        self.place = place
        self.waiting: list[Any] = []
        self.scopes: list[Scope] = [scope]

    def finish(self) -> None:
        """Read the functions inside, whose captured names are whole by now."""
        while self.waiting:
            self.waiting.pop(0)()
        for scope in self.scopes:
            for name, number in scope.captured.items():
                if name in scope.declared:
                    self.unit.defs[number] = ("declared", scope.declared[name], None)
                else:
                    self.unit.defs[number] = ref(i for i in scope.held[name] if i != number)
            for number, name, seen in scope.late:
                self.unit.defs[number] = ref((*self.unit.defs[number][1], *scope.held[name][seen:]))

    def _inside(self, scope: Scope, place: str) -> DefinitionReader:
        made = DefinitionReader(self.file, self.unit, scope, place)
        made.waiting, made.scopes = self.waiting, self.scopes
        self.scopes.append(scope)
        return made

    # -- Hooks -------------------------------------------------------------

    def assigned_global(self, name: str, number: int) -> None:
        self.file.assigned.setdefault(name, []).append((self.unit, number))

    def star_import(self, module: str) -> None:
        self.file.stars.append(module)
        for name in [n for n in self.state.names if not n.startswith("_") and "." not in n]:
            self.bind_name(name, ("starred", module, name, ref(self.state.names[name])))

    def _own_class(self, target: Any) -> _Class | None:
        """The class whose object *target* (``self.x``) is an attribute of."""
        owner = target if target.type == "identifier" else target.child_by_field_name("object")
        scope: Scope | None = self.scope
        while scope is not None and scope.receiver != text(owner):
            scope = scope.up
        if scope is None or scope.owner is None:
            return None
        return self.file.classes.get(scope.owner)

    def assigned_attribute(self, owner: Any, name: str, number: int) -> None:
        held = self._own_class(owner) if owner.type == "identifier" else None
        if held is not None:
            held.assigned.setdefault(name, []).append((self.unit, number))
        else:
            self.file.set_elsewhere.add(f".{name}")
            if owner.type == "identifier":
                self.file.set_elsewhere.add(f"{text(owner)}.{name}")

    def symbol_of(self, target: Any, name: str) -> str | None:
        return self.file.ids.at(target, name)

    def declared_attribute(self, target: Any, written: Expr) -> None:
        held = self._own_class(target)
        if held is not None:
            name = text(target.child_by_field_name("attribute"))
            held.annotated.setdefault(name, (self.unit, written))

    # -- Definitions -------------------------------------------------------

    def _do_decorated_definition(self, node: Any) -> None:
        self._define(node.child_by_field_name("definition"), node)

    def _do_function_definition(self, node: Any) -> None:
        self._define(node, node)

    _do_class_definition = _do_function_definition

    def _define(self, node: Any, whole: Any) -> None:
        name = text(node.child_by_field_name("name"))
        kept = self.file.ids.keeps(node)
        written = [named(d)[0] for d in whole.children if d.type == "decorator" and named(d)]
        decorators = tuple(map(self.read, written))
        mods = tuple(
            text(d.child_by_field_name("function") if d.type == "call" else d).rpartition(".")[2]
            for d in written
        )
        symbol = self.file.ids.at(node, name) or self.file.ids.at(whole, name)
        if not kept:
            symbol = None
        if symbol is not None:
            for one, value in zip(written, decorators, strict=True):
                self._decorator_site(symbol, one, value)
        if node.type == "class_definition":
            value = self._class(node, name, symbol, mods)
        else:
            value = self._function(node, name, symbol, mods)
        if not self.unreal or node.type == "class_definition":
            self.bind_name(name, ("decorated", value, decorators) if decorators else value)

    def _decorator_site(self, symbol: str, node: Any, value: Expr) -> None:
        """Keep what a decorator of *symbol* names, to be asked for by its name."""
        callee = node.child_by_field_name("function") if node.type == "call" else node
        name = callee.child_by_field_name("attribute") if callee.type == "attribute" else callee
        if name.type != "identifier":
            return
        if node.type == "call":
            value = self.unit.sites[name.start_byte][1]
        self.unit.sites.setdefault((symbol, text(name)), (name.start_point[0] + 1, value))

    def _within(self, name: str) -> str:
        if not self.place:
            return name
        return f"{self.place}.<locals>.{name}" if self.scope.kind == "function" else f"{self.place}.{name}"

    def _type_parameters(self, node: Any, owner: str) -> dict[str, Expr]:
        found: dict[str, Expr] = {}
        for param in named(node.child_by_field_name("type_parameters") or node):
            if node.child_by_field_name("type_parameters") is None:
                break
            while param.type in ("type", "constrained_type", "splat_type"):
                parts = named(param)
                if param.type == "constrained_type":
                    bound = self.unit.slice(self.type_text(parts[-1]))  # read again in other units
                    found[text(parts[0])] = ("typevar", owner, text(parts[0]), bound)
                    break
                param = parts[0]
            else:
                found[text(param)] = ("typevar", owner, text(param), None)
        return found

    def _class(self, node: Any, name: str, symbol: str | None, mods: tuple[str, ...]) -> Expr:
        place = self.file.place(self._within(name))
        scope = Scope("class", self.scope, owner=place)
        scope.tparams = self._type_parameters(node, f"|{place}")
        inner = self._inside(scope, place)
        bases, keywords = [], []
        # The arguments are read outside the class, where its parameters are known.
        outer, self.scope.tparams = self.scope.tparams, {**self.scope.tparams, **scope.tparams}
        for base in named(node.child_by_field_name("superclasses") or node):
            if node.child_by_field_name("superclasses") is None:
                break
            if base.type == "keyword_argument":
                value = self.read(base.child_by_field_name("value"))
                keywords.append(Param(text(base.child_by_field_name("name")), value))
            else:
                bases.append(self.type_text(base))
        self.scope.tparams = outer
        decl = TypeDecl(
            place,
            "class",
            # Its type parameters are all here, for its key is its place alone.
            bounds=tuple(Bound(n, t[3]) for n, t in scope.tparams.items() if t is not None),
            mods=mods,
            symbol_id=symbol,
            line=node.start_point[0] + 1,
        )
        held = self.file.classes[place] = _Class(decl, self.unit)
        held.bases, held.keywords = tuple(bases), tuple(keywords)
        inner.block(node.child_by_field_name("body"))
        held.names = {n: ids for n, ids in scope.state.names.items() if "." not in n}
        held.declared = scope.declared
        return ("class", place)

    def _function(self, node: Any, name: str, symbol: str | None, mods: tuple[str, ...]) -> Expr:
        place = self.file.place(self._within(name))
        owner = self.scope.owner if self.scope.kind == "class" else None
        if any(c.type == "async" for c in node.children):
            mods = (*mods, "async")
        outer = self.scope.tparams
        tparams = self._type_parameters(node, self.file.id_of(place))
        self.scope.tparams = {**outer, **tparams}
        params = self._parameters(node.child_by_field_name("parameters"))
        returned = node.child_by_field_name("return_type")
        ret = self.type_text(returned) if returned is not None else None
        self.scope.tparams = outer
        scope = Scope("function", self.scope, owner=owner)
        scope.tparams = tparams
        outermost = not self._in_function()
        member = Member(
            place,
            "function",
            params,
            tuple(tparams),
            tuple(Bound(n, t[3]) for n, t in tparams.items() if t is not None),
            ret,
            mods=mods,
            symbol_id=symbol,
            line=node.start_point[0] + 1,
        )
        if "overload" in mods:
            signatures = (*self.scope.overloads.get(name, ()), self.file.id_of(place))
            self.scope.overloads[name] = signatures
        else:
            signatures = self.scope.overloads.pop(name, ())
        member = member._replace(overloads=signatures)
        if outermost:
            unit = self.unit
            sliced = member._replace(
                params=tuple(
                    p._replace(type=unit.slice(p.type), default=unit.slice(p.default)) for p in params
                ),
                ret=unit.slice(ret),
                bounds=tuple(b._replace(type=unit.slice(b.type)) for b in member.bounds),
            )
            self.file.later(lambda: self._read_outermost(node, name, sliced, scope))
            return ("def", self.file.id_of(place))
        number = self.unit.define(None)
        self.waiting.append(lambda: self._read_nested(node, name, member, scope, number))
        return ref((number,))

    def _in_function(self) -> bool:
        scope: Scope | None = self.scope
        while scope is not None:
            if scope.kind == "function":
                return True
            scope = scope.up
        return False

    def _parameters(self, node: Any) -> tuple[Param, ...]:
        read: list[Param] = []
        rest = None
        for param in named(node):
            if param.type == "positional_separator":
                read = [p._replace(mode="/") for p in read]
                continue
            if param.type == "keyword_separator":
                rest = "key"
                continue
            written, default = param.child_by_field_name("type"), param.child_by_field_name("value")
            name = param.child_by_field_name("name") or param
            if param.type == "typed_parameter":
                name = named(param)[0]
            mode = _MODES.get(name.type, rest)
            if name.type in _MODES:
                rest = "key"
                name = named(name)[0]
            read.append(
                Param(
                    text(name),
                    self.type_text(written) if written is not None else None,
                    mode,
                    (self.read(default) or ("unread",)) if default is not None else None,
                )
            )
        return tuple(read)

    def _bind_receiver(self, member: Member, name: str, scope: Scope) -> Expr:
        """What the first parameter of a method is, None where it is an ordinary one."""
        if scope.owner is None or not member.params or "staticmethod" in member.mods:
            return None
        if member.params[0].mode not in (None, "/"):
            return None
        scope.receiver = member.params[0].name
        of_class = "classmethod" in member.mods or name in _CLASS_METHODS
        return ("self", scope.owner, of_class)

    def _read_outermost(self, node: Any, name: str, member: Member, scope: Scope) -> None:
        unit = Unit()
        reader = DefinitionReader(self.file, unit, scope, member.name)
        for i, param in enumerate(member.params):
            first = self._bind_receiver(member, name, scope) if i == 0 else None
            reader.bind_name(param.name, first or ("param", self.file.id_of(member.name), i))
        scope.shared = _assigned_inside(node)
        reader.block(node.child_by_field_name("body"))
        reader.finish()
        value = unit.slice(_returned(scope)) if member.ret is None else None
        mods = (*member.mods, "generator") if scope.yields else member.mods
        self.file.keep_function(member._replace(value=value, mods=mods), unit)

    def _read_nested(
        self, node: Any, name: str, member: Member, scope: Scope, number: int
    ) -> None:
        reader = self._inside(scope, member.name)
        params = []
        for i, param in enumerate(member.params):
            first = self._bind_receiver(member, name, scope) if i == 0 else None
            at = self.unit.define(first or ("given", param.mode, param.default, param.type))
            reader.bind_def(param.name, at)
            params.append((param.name, param.mode, param.type, param.default, ref((at,))))
        scope.shared = _assigned_inside(node)
        reader.block(node.child_by_field_name("body"))
        self.unit.defs[number] = (
            "function",
            member.symbol_id,
            tuple(params),
            member.ret,
            _returned(scope) if member.ret is None else None,
            (*member.mods, "generator") if scope.yields else member.mods,
            scope.owner if scope.receiver else None,
        )


def _assigned_inside(function: Any) -> frozenset[str]:
    """The names that functions inside *function* declare ``nonlocal``."""
    if b"nonlocal" not in function.text:
        return frozenset()
    found: set[str] = set()
    pending = [function.child_by_field_name("body")]
    while pending:
        at = pending.pop()
        if at.type == "nonlocal_statement":
            found.update(map(text, named(at)))
        pending += at.named_children
    return frozenset(found)


def _returned(scope: Scope) -> Expr:
    """What a function without a written return type hands back, and what it yields."""
    returns = [*scope.returns, *([("none",)] if scope.state.live else [])]
    return ("returned", tuple(dict.fromkeys(returns)), tuple(dict.fromkeys(scope.yields)))
