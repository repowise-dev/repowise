"""The value of the expressions one body, or one part of a header, is made of."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, NamedTuple

from ...definitions import Frame, arms, join, kept
from ...evaluate import OUTSIDE, Answer, LimitError, Receiver
from ...facts import Body, Expr, Param
from ...frontend import LIBRARY
from ...index import MemberInfo
from ...library_values import UNCERTAIN, Given, is_annotated
from ...types import NO_IMPORT, NULL, Type
from .operations import Argument, Operations, Shape
from .program import Program, from_library, is_static, produced
from .values import (
    ARRAY,
    BOOLEAN,
    FACTORIES,
    GLOBALS,
    IS,
    MISSING,
    NUMBER,
    PRIMITIVES,
    STRING,
    THIS,
    array,
    merged,
    promise,
)
from .written import WrittenTypes

#: More functions than this and a call may run anything.
_MAX_TARGETS = 4
_CONTEXTUAL = frozenset({"function", "def", "object"})
_EMPTY: Expr = ("array", ())
_ARRAY = ("c", ARRAY)
_TYPEOF = {"string": STRING, "number": NUMBER, "boolean": BOOLEAN}


class Tables(NamedTuple):
    """The functions and object literals of a body, by number."""

    functions: tuple[Any, ...]
    objects: tuple[Any, ...]
    outer: tuple[Expr, ...]


class TypeScriptReader(WrittenTypes):
    """The expressions of one body, or of one part of a header."""

    def __init__(self, program: Program, member: MemberInfo) -> None:
        super().__init__(program.index, member)
        self._program = program
        self._path = member.place.path
        self._ops: Operations = program.operations
        self._env = Frame(member.place)

    def type_of(self, value: Any) -> Type:
        return value

    def subclass(self, t: Type, of: Type) -> bool | None:
        return self._ops.subclass(t, of)

    # -- Sites -------------------------------------------------------------

    def walk(self, body: Body) -> dict[int, Answer]:
        defs, sites, *tables = body.root
        env = self._env = Frame(self.member.place, defs, Tables(*tables))
        self._ops = Operations(self._program, self)
        try:
            answers = {site: self._site(expr, env) for site, expr in enumerate(sites)}
            return self.with_receivers(answers, sites, env)
        finally:
            # The two hold each other, and with them a body that is read once.
            self._ops = self._program.operations

    def _named(self, expr: Any, env: Frame) -> Answer:
        """The symbol a name stands for where it is read, not what a call of it runs."""
        symbol = self._program.holder_of(self._path, expr)
        if symbol is None and expr is not None and expr[0] == "attr":
            symbol = self._ops.getter(self.read(expr[1], env), expr[2])
        if symbol is not None:
            return Answer((symbol,))
        each = [self._runs(arm) for arm in arms(self.read(expr, env)) if arm != NULL]
        known = tuple(dict.fromkeys(s for one in each for s in one or ())) if None not in each else ()
        return Answer(known) if len(known) == 1 else Answer(unknown="receiver")

    def _site(self, expr: Any, env: Frame) -> Answer:
        try:
            form = expr[0] if expr is not None else None
            if form == "named":
                return self._named(expr[1], env)
            if form == "called":
                return self._called(expr[2], expr[1], env)
            if form == "superclass":
                t: Any = self.read(expr, env)
                return self._constructor(t[1] if t is not None else None)
            return self._called(expr, self._followed(expr, env), env)
        except (LimitError, RecursionError):
            return Answer(unknown="limit")

    def _called(self, expr: Any, name: Any, env: Frame) -> Answer:
        """What a call on *expr* runs, which the file reads by *name*."""
        written = self._in_literal(expr, env)
        if written is not None:
            return written
        t: Any = self.read(expr, env)
        run = [arm for arm in arms(t) if arm != NULL]
        each = [self._runs(arm) for arm in run]
        known = run and None not in each
        targets = tuple(dict.fromkeys(s for one in each for s in one or ()))
        if targets and known:
            few = len(targets) <= _MAX_TARGETS
            return Answer(targets) if few else Answer(unknown="dynamic", candidates=targets)
        # A constant that holds something nobody can look into runs by its own name.
        holder = self._program.holder_of(self._path, name)
        if holder is not None:
            return Answer((holder,))
        if not known:
            return Answer(unknown="receiver", candidates=targets)
        names = {_outside_names(arm) for arm in run}
        return Answer(outside=next(iter(names))) if len(names) == 1 else OUTSIDE

    def _in_literal(self, expr: Any, env: Frame) -> Answer | None:
        """What a call on *expr* runs as the property of an object literal, None where it
        is not a function of one."""
        literal = self._literal(expr[1], env) if expr is not None and expr[0] == "attr" else None
        if literal is None:
            return None
        own = self._runs(self._of_literal(literal, expr[2]))
        if own:
            return Answer(own)
        replaced = self._runs(self._ops.written(literal, expr[2])) if own is None else None
        return Answer(unknown="receiver", candidates=replaced) if replaced else None

    def _literal(self, expr: Any, env: Frame) -> Type:
        """The object literal that *expr* names, which the type written for it hides."""
        expr = self._followed(expr, env)
        while expr is not None and expr[0] in ("declared", "cast", "nonnull"):
            expr = self._followed(expr[-1], env)
        if expr is None:
            return None
        if expr[0] == "object":
            return self.read(expr, env)
        if expr[0] in ("global", "import"):
            return self._program.literal_of(self._path, expr)
        if expr[0] != "attr":
            return None
        around: Any = self._literal(expr[1], env)
        if around is None:  # ``space.name``, of a module
            return self._program.literal_of(self._path, expr)
        held: Any = self._of_literal(around, expr[2])
        return held if self._ops.is_literal(held) else None

    def _of_literal(self, literal: Type, name: str) -> Type:
        found = self._ops.member(literal, name) if literal is not None else None
        return None if found == MISSING else found

    def _followed(self, expr: Any, env: Frame) -> Any:
        for _ in range(8):
            if expr is None or expr[0] != "use" or len(expr[1]) != 1:
                break
            expr = env.defs[expr[1][0]]
        return expr

    def _constructor(self, base: Type) -> Answer:
        """What ``super(...)`` runs: the constructor written nearest, or the class."""
        for above, info, _ in self.index.ancestors(base).chain if base is not None else ():
            if above is None:
                break
            if info is None or from_library(info.home):
                return OUTSIDE
            held = self.index.own(info, "constructor")
            symbol = self._program.run(held[0]).decl.symbol_id if held else None
            if symbol is not None:
                return Answer((symbol,))
        own = self.index.info(base)
        return Answer((own.symbol_id,)) if own and own.symbol_id else Answer(unknown="receiver")

    def _runs(self, t: Any) -> tuple[str, ...] | None:
        """The symbols a call of *t* runs, () for one outside the repo; None for unknown."""
        if t is None:
            return None
        form = t[0]
        if form == "b":
            function = self._program.run(self._program.member(t[1]))
            if from_library(function.place.path):
                return ()
            return _symbol(function.decl.symbol_id)
        if form == "g":
            held = self._env.given.functions[t[1]]
            return _symbol(held[5]) if not isinstance(held, str) else None
        if form == "y":
            return self._made(t[1])
        if form == "x":
            return ()
        if form == "i":
            return next((held for part in t[1] if (held := self._runs(part)) is not None), None)
        if form == "v":
            return self._runs(self._ops.bound(t))
        if form == "c" and from_library(t[1]):
            return ()
        return None

    def _made(self, t: Any) -> tuple[str, ...] | None:
        """What making a *t* runs."""
        inner = self._ops.bound(t)
        if inner is None:
            return None
        info = self.index.info(inner)
        if info is None:
            return () if inner[0] == "x" else None
        return () if from_library(info.home) else _symbol(info.symbol_id)

    # -- What a library made -----------------------------------------------

    def made_by(self, target: Any, new: bool) -> Receiver | None:
        if target[0] == "y" and target[1] is not None and target[1][0] == "x":
            target = target[1]
        if target[0] != "x" or target[1].startswith(NO_IMPORT):
            return None
        if new:
            return Receiver(target[1], "constructed")
        made = FACTORIES.get(target[1].replace(".default", ""))
        return Receiver(made, "returned") if made is not None else None

    def members_of(self, t: Any) -> Type:
        return self._ops.whole(t[1] if t[0] == "s" else t)

    def reader_of(self, path: str) -> TypeScriptReader:
        module = self.index.member(f"{path}::<module>#0")
        assert module is not None
        return TypeScriptReader(self._program, module)

    def given_to(self, expr: Any, env: Frame) -> Given | None:
        found = self._program.declaration_of(self._path, expr)
        if found is not None:
            return Given((found.id,), found.place.path, (found.decl.value,))
        t: Any = self.read(expr[1], env) if expr[0] == "attr" else None
        held = self._declared_as(t, expr[2]) if t is not None else ()
        if held and "get" in held[0].decl.mods:
            return self.returned_by(("b", held[0].id))
        if len(held) != 1 or held[0].decl.kind != "field":
            return None
        if not is_static(held[0]) and not is_annotated(held[0].decl) and self.runs_another(held[0]):
            return UNCERTAIN
        return Given((held[0].id,), held[0].place.path, (held[0].decl.value,))

    def _declared_as(self, t: Any, name: str) -> Sequence[MemberInfo]:
        """What the nearest class of *t* that declares *name* declares as it, none where a
        class nobody read may."""
        static = t[0] == "y"
        whole = self._ops.whole(t[1] if static else t)
        for _, info, _ in self.index.ancestors(whole).chain if whole and whole[0] == "c" else ():
            if info is None or from_library(info.home):
                return ()
            held = [m for m in self.index.own(info, name) if is_static(m) == static]
            if held:
                return held
        return ()

    def returned_by(self, function: Any) -> Given | None:
        if function is None or function[0] != "b":
            return None
        info = self._program.run(self._program.member(function[1]))
        if from_library(info.place.path) or info.decl.ret is not None or "generator" in info.decl.mods:
            return None
        # Ceiling: the facts do not name a method's decorators, so one that hands back
        # something else goes unseen. Recording them needs a new parser schema.
        if not is_static(info) and self.runs_another(info):
            return UNCERTAIN
        return Given((info.id,), info.place.path, (info.decl.value,))

    # -- Functions and objects of the body ---------------------------------

    def owner(self, owner: str | int, env: Frame) -> str:
        if isinstance(owner, int):
            held = env.given.functions[owner] if env.given is not None else None
            return f"{self._path}{held}" if isinstance(held, str) else f"{self.member.id}<{owner}>"
        return f"{self._path}{owner}"

    def _read_def(self, expr: Any, _env: Frame, _wanted: Type = None) -> Type:
        return ("b", f"{self._path}{expr[1]}", None, None)

    def _read_function(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        held = env.given.functions[expr[1]]
        return ("b", f"{self._path}{held}", None, None) if isinstance(held, str) else ("g", expr[1])

    def local_shape(self, t: Any) -> Shape | None:
        env, number = self._env, t[1]
        params, bounds, ret, value, mods, _ = env.given.functions[number]

        def returned() -> Type:
            if ret is not None:
                return self.written(ret, env)
            key = ("ret", number)
            if key in env.known[0]:
                return env.known[0][key]
            if number in self._returning:
                return None
            self._returning.add(number)
            try:
                t = produced(self.read(value, env), mods, self._program.awaited)
            finally:
                self._returning.discard(number)
            env.known[0][key] = t
            return t

        own = tuple(("v", self.owner(number, env), b[0]) for b in bounds)
        named = tuple(Param(*p) for p in params)
        return Shape(named, lambda i: self._given(number, i, env), returned, {}, own)

    @property
    def _returning(self) -> set[int]:
        held: set[int] = self.__dict__.setdefault("_open_returns", set())
        return held

    def _given(self, number: int, i: int, env: Frame) -> Type:
        held = env.given.functions[number]
        if isinstance(held, str):
            return self._program.parameter(f"{self._path}{held}", i)
        _, written, _, default = held[0][i]
        if written is not None:
            return self.written(written, env)
        return self.read(default, env) if default is not None else None

    def _read_given(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return self._given(expr[1], expr[2], env)

    def _read_param(self, expr: Any, _env: Frame, _wanted: Type = None) -> Type:
        return self._program.parameter(f"{self._path}{expr[1]}", expr[2])

    def _read_object(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        place = expr[1] if isinstance(expr[1], str) else env.given.objects[expr[1]]
        return self._program.literal(self._path, place) if isinstance(place, str) else ("r", expr[1])

    def local_member(self, t: Any, name: str) -> Type:
        """The member *name* of an object literal that only this body sees."""
        env = self._env
        key = ("member", t[1], name)
        if key in env.known[0]:
            return env.known[0][key]
        env.known[0][key] = None  # while it needs itself
        found = env.known[0][key] = self._ops.property_in(
            env.given.objects[t[1]], name, lambda value: self.read(value, env)
        )
        return found

    def local_names(self, t: Any) -> tuple[str, ...]:
        return tuple(dict.fromkeys(name for name, _, _ in self._env.given.objects[t[1]]))

    def _read_returned(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        parts = []
        for held in expr[1:]:
            read = [self.read(e, env) for e in held]
            some = [t for t in read if t != NULL]
            parts.append(join(some) if some or not read else NULL)
        return ("t", tuple(parts), ())

    # -- Names -------------------------------------------------------------

    def _read_global(self, expr: Any, _env: Frame, _wanted: Type = None) -> Type:
        return self._program.global_value(self._path, expr[1])

    def _read_import(self, expr: Any, _env: Frame, _wanted: Type = None) -> Type:
        found = self._program.imported_value(self._path, expr[1], expr[2])
        return None if found == ("missing",) else found

    def _read_class(self, expr: Any, _env: Frame, _wanted: Type = None) -> Type:
        return ("y", ("c", f"{self._path}|{expr[1]}", ()))

    def _read_this(self, expr: Any, _env: Frame, _wanted: Type = None) -> Type:
        own: Type = ("v", f"{self._path}|{expr[1]}", THIS)
        return ("y", own) if expr[2] else own

    def _read_superclass(self, expr: Any, _env: Frame, _wanted: Type = None) -> Type:
        base = self._program.base_class(f"{self._path}|{expr[1]}") if expr[1] is not None else None
        return ("y", base) if base is not None else None

    def _read_super(self, expr: Any, _env: Frame, _wanted: Type = None) -> Type:
        key = f"{self._path}|{expr[1]}"
        return ("s", self._program.base_class(key), ("v", key, THIS), expr[2])

    def _read_annotated(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        """What a header says a name holds, as written there."""
        return self.written(expr[1], env)

    def _read_any(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        """What a header says a name holds, by all it is given."""
        given = [self.read(arm, env) for arm in expr[1]]
        return join([t for t in given if t != NULL] or [NULL])

    def _read_first(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        """What a header says a variable holds that starts with a value: that is its type,
        whatever is assigned later. ``null`` and ``[]`` say nothing about the rest."""
        first: Any = self.read(expr[1][0], env)
        return self._read_any(expr, env) if first in (NULL, array(None)) else first

    def _read_merged(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        """A namespace, and the class or function it adds to."""
        return merged(self.read(arm, env) for arm in expr[1])

    def _read_typed(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return self.written(expr[1], env)

    def _read_declared(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        """A variable with a type: the parts of it that what it is given can be."""
        if expr[1] is None:
            return self.read(expr[2], env)
        return self._assigned(self.written(expr[1], env), expr[2], env)

    def _read_held(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        """An attribute that was just assigned."""
        written: Any = self.read(expr[1], env)
        return self._assigned(written, expr[2], env) if written is not None else self.read(expr[2], env)

    def _assigned(self, written: Type, value: Expr, env: Frame) -> Type:
        if written is None or written[0] != "u":
            return written
        given: Any = self.read(value, env)
        if given is None or given == NULL:
            return written
        kept_ = [arm for arm in written[1] if self._ops.assignable(given, arm)]
        return join(kept_) if kept_ else written

    # -- Literals ----------------------------------------------------------

    def _read_lit(self, expr: Any, _env: Frame, _wanted: Type = None) -> Type:
        return PRIMITIVES[expr[1]]

    def _read_null(self, _expr: Any, _env: Frame, _wanted: Type = None) -> Type:
        return NULL

    def _read_jsx(self, _expr: Any, _env: Frame, _wanted: Type = None) -> Type:
        return ("x", "react.JSX.Element", ())

    def _read_array(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        held = []
        for part in expr[1]:
            if part is not None and part[0] == "spread":
                held.append(self._ops.element(self.read(part[1], env)))
            else:
                held.append(self.read(part, env))
        if 1 < len(held) <= 3 and not any(p is not None and p[0] == "spread" for p in expr[1]):
            return ("t", tuple(held), ())  # ``return [state, setState] as const``
        return array(join(held) if held else None)

    # -- Values made of others ---------------------------------------------

    @kept
    def _read_attr(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return self._ops.attribute(self.read(expr[1], env), expr[2])

    @kept
    def _read_item(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        key = expr[2]
        digits = key[2] if key is not None and key[:2] == ("lit", "number") and len(key) > 2 else ""
        position = int(digits) if digits.isdecimal() and len(digits) < 9 else None
        return self._ops.item(self.read(expr[1], env), self.read(key, env), position)

    def arguments(self, given: Any, env: Frame) -> list[Argument]:
        return [self._argument(expr, env) for expr in given]

    def _argument(self, expr: Any, env: Frame) -> Argument:
        spread = expr is not None and expr[0] == "spread"
        inner = expr[1] if spread else expr
        constant = inner[2] if inner is not None and inner[:2] == ("lit", "string") and len(inner) > 2 else None
        return Argument(
            lambda: self.read(inner, env),
            spread=spread,
            contextual=inner is not None and inner[0] in _CONTEXTUAL,
            constant=constant,
        )

    @kept
    def _read_call(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        target: Any = self.read(expr[1], env)
        if target is None:
            return None
        targs = tuple([self.written(t, env) for t in expr[3]])
        return self._ops.call(target, self.arguments(expr[2], env), targs)

    @kept
    def _read_new(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        target: Any = self.read(expr[1], env)
        if target is None:
            return None
        targs = tuple([self.written(t, env) for t in expr[3]])
        return self._ops.construct(target, self.arguments(expr[2], env), targs)

    def _read_await(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return self._ops.awaited(self.read(expr[1], env))

    def _read_promised(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return promise(self.read(expr[1], env))

    def _read_cast(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return self.written(expr[1], env)

    def _read_nonnull(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        t: Any = self.read(expr[1], env)
        return join([arm for arm in arms(t) if arm != NULL]) if t is not None else None

    def _read_choice(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return join([self.read(expr[1], env), self.read(expr[2], env)])

    def _read_logic(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        _, operator, left, right = expr
        second: Any = self.read(right, env)
        if operator == "&&":  # what is falsy has no members to call
            return second
        first: Any = self.read(left, env)
        some = [arm for arm in arms(first) if arm != NULL]
        if right == _EMPTY and some and all(arm is not None and arm[:2] == _ARRAY for arm in some):
            return join(some)  # ``xs || []`` has the elements of ``xs``
        return join([*some, second])

    def _read_default(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        first: Any = self.read(expr[1], env)
        some = [arm for arm in arms(first) if arm != NULL]
        return join(some) if first is not None and some else self.read(expr[2], env)

    def _read_binary(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        if expr[1] != "+":
            return NUMBER
        sides = {self.read(expr[2], env), self.read(expr[3], env)}
        if STRING in sides:
            return STRING
        return NUMBER if sides == {NUMBER} else None

    def _read_each(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return self._ops.element(self.read(expr[1], env), expr[2])

    def _read_part(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return self._ops.part(self.read(expr[1], env), expr[2], expr[3])

    def _read_rest(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return self.read(expr[1], env)

    # -- Narrowing ---------------------------------------------------------

    def narrowed(self, held: Type, test: Any, truth: bool, env: Frame) -> Type:
        form = test[0]
        if form == "instanceof":
            return self._instance_of(held, self.read(test[1], env), truth)
        if form == "guard":
            return self._guarded(held, self.read(test[1], env), truth)
        if form == "asked":
            each = {self._claimed(self._ops.attribute(arm, test[1])) for arm in arms(held) if arm != NULL}
            wanted = next(iter(each)) if len(each) == 1 else None
            return self.tested(held, [wanted], truth) if wanted is not None else held
        if held is None or held[0] != "u":
            return self._typeof(held, test[1]) if form == "typeof" and truth and held is None else held
        fits = {"typeof": self._is_kind, "has": self._has, "tagged": self._tagged}[form]
        some = [arm for arm in held[1] if fits(arm, test) in (None, truth)]
        return join(some) if some else held

    def _instance_of(self, held: Type, value: Any, truth: bool) -> Type:
        if value is None or value[0] not in ("y", "x"):
            return self.tested(held, None, truth)
        return self.tested(held, [self._ops.bound(value[1] if value[0] == "y" else value)], truth)

    @staticmethod
    def _typeof(held: Type, kind: str) -> Type:
        return _TYPEOF.get(kind, held)

    def _is_kind(self, t: Any, test: Any) -> bool | None:
        """Whether ``typeof`` gives *test* for a *t*."""
        kind, base = test[1], self._ops.bound(t)
        if base is None:
            return None
        if base == NULL:
            return kind == "undefined"
        if base in _TYPEOF.values() or kind in _TYPEOF:
            return bool(_TYPEOF.get(kind) == base) if base[0] != "x" else None
        if base[0] in ("b", "f", "g", "y"):
            return bool(kind == "function")
        return None if base[0] != "t" else kind == "object"

    def _has(self, t: Any, test: Any) -> bool | None:
        found = self._ops.member(t, test[1]) if t != NULL else ("missing",)
        return False if found == ("missing",) else True if found is not None else None

    def _tagged(self, t: Any, test: Any) -> bool | None:
        """Whether the property that tells the arms of a union apart has that text."""
        tag = self._ops.attribute(t, test[1]) if t != NULL else None
        if tag is None or tag[0] != "l":
            return None
        return (len(tag[2]) == 1 or None) if test[2] in tag[2] else False

    def _guarded(self, held: Type, function: Any, truth: bool) -> Type:
        """What *held* is behind ``isUser(x)``."""
        ret = self._ops.call(function, None) if function is not None else None
        if ret is None or ret[:2] != ("c", IS):
            return held
        wanted = ret[2][0]
        return self.tested(held, list(arms(wanted)) if wanted is not None else None, truth)

    def _claimed(self, function: Any) -> Type:
        """What an object is whose method *function* says so: ``isUser(): this is User``."""
        ret: Any = self._ops.call(function, ()) if function is not None else None
        return ret[2][0] if ret is not None and ret[:2] == ("c", IS) else None


def _symbol(id_: str | None) -> tuple[str, ...] | None:
    return (id_,) if id_ is not None else None


def _outside_names(t: Any) -> tuple[str, ...]:
    """``react.useState`` for that function, and the module for what a bundled file has."""
    if t[0] == "y" and t[1] is not None and t[1][0] == "x":
        t = t[1]
    if t[0] == "x":
        return (t[1],)
    key = t[1] if t[0] in ("b", "c") else t[1][1] if t[0] == "y" and t[1] is not None else None
    if not isinstance(key, str) or not key.startswith(LIBRARY) or key.startswith(GLOBALS):
        return ()
    module, _, name = key[len(LIBRARY) :].partition("|")
    module, _, function = module.partition("::")
    return (f"{module}.{(name or function).partition('#')[0].replace('::', '.')}",)
