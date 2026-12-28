"""The value of the expressions one body, or one part of a header, is made of.

The lowering has settled which definitions reach a name, so nothing here walks
statements: a definition is evaluated when a value needs it, once.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Any

from ...definitions import NEVER, Frame, arms, join, kept
from ...evaluate import OUTSIDE, Answer, LimitError, Receiver
from ...facts import Body, Expr
from ...index import MemberInfo, TypeInfo
from ...library_values import UNCERTAIN, Given, LibraryValues, is_annotated, is_type
from ...types import NULL, Type, parameters_in, substitute
from ...values import Hit, leaving
from .loaders import loaded
from .modules import spellings
from .operations import Argument, Operations, as_class, over
from .program import Program, from_library, function_name, produced, rest_of
from .values import BY_NAME, FACTORIES, MISSING, OFF_OBJECT, SOME_CLASS, builtin, known_union

#: More functions than this and a call may run anything.
_MAX_TARGETS = 4
CAST = "~typing::cast()#0"

_FORMS = "typing."
_INTERFACES = "~typing|"
_FIRST_OF = frozenset({"Annotated", "Final", "ClassVar", "Required", "NotRequired", "ReadOnly"})
_SPECIAL_CALLS = frozenset({CAST, "~builtins|type"})


class PythonReader(LibraryValues):
    """The expressions of one body, or of one part of a header."""

    def __init__(self, program: Program, member: MemberInfo, level: int = 0) -> None:
        super().__init__(program.index, member)
        self._program = program
        self._path = member.place.path
        self._ops = Operations(program, level)

    @property
    def program(self) -> Program:
        return self._program

    def type_of(self, value: Any) -> Type:
        return leaving(value)

    def subclass(self, t: Type, of: Type) -> bool | None:
        return self._ops.subclass(t, of)

    # -- Sites -------------------------------------------------------------

    def walk(self, body: Body) -> dict[int, Answer]:
        defs, sites = body.root  # type: ignore[misc]
        env = Frame(self.member.place, defs)
        answers = {site: self._site(expr, env) for site, expr in enumerate(sites)}
        return self.with_receivers(answers, sites, env)

    def _site(self, expr: Any, env: Frame) -> Answer:
        handed = expr is not None and expr[0] == "handed"
        try:
            t = self.read(expr[1] if handed else expr, env)
        except (LimitError, RecursionError):
            return Answer(unknown="limit")
        # A callback says what fits. The function handed in, which nobody named, runs.
        run = [arm for arm in arms(t) if arm != NULL and not self._is_callback(arm)]
        each = [self._runs(arm, handed) for arm in run]
        if not run or None in each:
            return self._behind_unread(expr, env)
        targets = tuple(dict.fromkeys(symbol for one in each for symbol in one or ()))
        if targets:
            return Answer(targets) if len(targets) <= _MAX_TARGETS else Answer(unknown="dynamic")
        if len(run) < sum(arm != NULL for arm in arms(t)):
            return Answer(unknown="receiver")
        names = {_outside_names(arm) for arm in run}
        return Answer(outside=next(iter(names))) if len(names) == 1 else OUTSIDE

    def _behind_unread(self, expr: Any, env: Frame) -> Answer:
        """The answer of a call that nothing settles: a method of the repo, where a library
        class that nobody has read comes first. ``super()`` stays open, as a class mostly
        extends what the library declares."""
        unknown = Answer(unknown="receiver")
        if expr is None or expr[0] != "attr":
            return unknown
        try:
            on = [arm for arm in arms(self.read(expr[1], env)) if arm != NULL]
            if len(on) != 1 or on[0] is None or on[0][0] not in ("c", "v", "y"):
                return unknown
            symbols = self._runs(self._ops.behind_unread(on[0], expr[2]), False)
        except (LimitError, RecursionError):
            return unknown
        return Answer(symbols, past_unread=True) if symbols else unknown

    def _is_callback(self, t: Any) -> bool:
        """Whether *t* is a value of a protocol that declares its own ``__call__``."""
        if t is None or t[0] != "c" or not self._ops.is_protocol(t):
            return False
        info = self.index.info(t)
        return info is not None and bool(self.index.own(info, "__call__"))

    def _runs(self, t: Any, handed: bool) -> tuple[str, ...] | None:
        """The symbols a call of *t* runs, () for one outside the repo; None for unknown."""
        if t is None:
            return None
        form = t[0]
        if form == "b":
            function = self._program.member(t[1])
            if not from_library(function.place.path):
                return _symbol(function.decl.symbol_id)
            # A class of the repo may stand behind an interface (``Mapping``).
            behind = t[2] is not None and t[2][0] == "c" and t[2][1].startswith(_INTERFACES)
            return None if behind and self._program.may_give(t[2], function_name(function)) else ()
        if form == "f":
            return _symbol(t[4])
        if form == "y":
            inner = t[1] if t[1] is None or t[1][0] != "v" else self._ops.bound(t[1])
            if inner is not None and inner[0] == "u":
                each = [self._runs(("y", one), handed) for one in inner[1]]
                return None if None in each else tuple(s for one in each for s in one or ())
            info = self.index.info(inner)
            if info is None:
                return () if inner is not None and inner[0] == "x" else None
            return () if from_library(info.home) else _symbol(info.symbol_id)
        if form in ("c", "v") and not handed:
            called = self._ops.attribute(t, "__call__")
            if called is None or called == NEVER or called[0] in ("c", "v"):
                return None
            return self._runs(called, handed) if called[0] != "u" else None
        return () if form in ("x", "m") or handed else None

    # -- What a library made -----------------------------------------------

    def made_by(self, target: Any, new: bool) -> Receiver | None:
        if target[0] == "y" and target[1] is not None and target[1][0] == "x":
            return Receiver(target[1][1], "constructed")
        if target[0] != "x" or target[2] != BY_NAME or _NO_CLASSES.fullmatch(target[1]):
            return None
        if target[1] in FACTORIES:
            return Receiver(FACTORIES[target[1]], "returned")
        return Receiver(target[1], "constructed") if is_type(target[1]) else None

    def members_of(self, t: Any) -> Type:
        return self._ops.bound(("c", t[1], ()) if t[0] == "s" else t)

    def stands_for_another(self, name: str) -> bool:
        return _STAND_INS.fullmatch(name) is not None

    def enters_another(self, name: str) -> bool:
        return _ENTERS_ANOTHER.fullmatch(name) is not None

    def reader_of(self, path: str) -> PythonReader:
        module = self.index.member(f"{path}::<module>#0")
        assert module is not None
        return PythonReader(self._program, module)

    def given_to(self, expr: Any, env: Frame) -> Given | None:
        path, name = self._path, expr[-1]
        if expr[0] == "attr":
            t: Any = self.read(expr[1], env)
            if t is None or t[0] != "m":
                return self._given_to_attribute(t, name)
            path = t[1]
        elif expr[0] == "import":
            if name is None:
                return None
            self.index.log.ask(("import", path, expr[1]))
            path = self._program.modules.named(path, expr[1], name)[1]
        held = self.index.exported(path, name) if path is not None else ()
        return Given((path, name), path, (held[0].decl.value,)) if held and not from_library(path) else None

    def _given_to_attribute(self, t: Any, name: str) -> Given | None:
        whole = self._ops.bound(t) if t is not None and t[0] in ("c", "v") else None
        for _, info, _ in self.index.ancestors(whole).chain if whole is not None else ():
            if info is None or from_library(info.home):
                return None
            held = self.index.own(info, name)
            if not held:
                continue
            decl = held[0].decl
            if self.given_again(whole, name, info):
                return None if is_annotated(decl) else UNCERTAIN
            return self._given_in(info, decl)
        return None

    def _given_in(self, info: TypeInfo, decl: Any) -> Given | None:
        """What an instance of the class *info* is given as its member *decl*."""
        if decl.kind != "attribute":
            computed: Any = self._program.own_member(info, decl.name)
            if computed is not None and computed[1] is not None and computed[1][:2] == ("d", "property"):
                return self.returned_by(computed[1][2])
            # What a class body makes may stand for something else on an instance.
            if is_annotated(decl):
                return UNCERTAIN if _is_bare(decl.value[1]) else None
            if decl.value is None or decl.value[0] != "any" or not _is_none(decl.value[1][0]):
                return UNCERTAIN
        return Given((info.key, decl.name), info.home, (decl.value,))

    def returned_by(self, function: Any) -> Given | None:
        if function is None or function[0] != "b":
            return None
        info = self._program.member(function[1])
        if from_library(info.place.path) or info.decl.ret is not None or "generator" in info.decl.mods:
            return None
        if not _SAME_RESULT.issuperset(info.decl.mods) or self.runs_another(info):
            return UNCERTAIN
        return Given((info.id,), info.place.path, (info.decl.value,))

    # -- Names -------------------------------------------------------------

    def _annotations(self, exprs: Iterable[Expr], env: Frame) -> list[Type]:
        return [self.annotation(expr, env) for expr in exprs]

    def annotation(self, expr: Expr, env: Frame) -> Type:
        return self._program.annotation(self.read(expr, env)) if expr is not None else None

    def _read_global(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return self._program.global_name(self._path, expr[1])

    def _read_import(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return self._program.imported(self._path, expr[1], expr[2])

    def _read_starred(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        found = self._program.starred(self._path, expr[1], expr[2])
        return self.read(expr[3], env) if found == MISSING else found

    def _read_package(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return self._program.package(self._path, expr[1])

    def _read_def(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return ("b", f"{self._path}{expr[1]}", None, None)

    def _read_class(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return ("y", ("c", f"{self._path}|{expr[1]}", ()))

    def _read_self(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        own: Type = ("v", f"{self._path}|{expr[1]}", "Self")
        return ("y", own) if expr[2] else own

    def _read_super(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        if expr[1] is not None:
            return ("s", f"{self._path}|{expr[1]}", self.read(expr[2], env))
        behind = self.read(expr[3], env)
        if behind is None or behind[0] != "y" or (named := _named(behind)) is None:
            return None
        return ("s", named, self.read(expr[2], env))

    def _read_param(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        function = f"{self._path}{expr[1]}"
        if env.given is not None and env.given[0] == function and expr[2] in env.given[1]:
            return env.given[1][expr[2]]  # type: ignore[no-any-return]
        return self._program.parameter(function, expr[2])

    def _read_given(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        """A parameter of a function or lambda inside a body."""
        mode, default = expr[1], expr[2]
        t = self.annotation(expr[3], env) if len(expr) > 3 else None
        if mode in ("*", "**"):
            return rest_of(mode, t)
        if t is None and default is not None and (len(expr) < 4 or expr[3] is None):
            # Mostly there to hold on to a value of the function around: ``_x=x``.
            given = self.read(default, env)
            return None if given == NULL else given
        return t

    def _read_typevar(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        """The bound is looked up where the variable is declared."""
        return ("y", ("v", f"{self._path}{expr[1] or ''}", expr[2]))

    def _read_alias(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return ("y", self.annotation(expr[1], env))

    def _read_declared(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        """An annotated name: what it was given where that says more."""
        written = self._program.annotation(self.read(expr[1], env))
        given = self.read(expr[2], env)
        if written is None or given is None:
            return given if written is None else written
        if given[0] == "u":
            return written
        return given if self._ops.assignable(given, written) and _says_more(given) else written

    def _read_assigned(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        given = self.read(expr[2], env)
        return given if given is not None else self.read(expr[1], env)

    def _read_titled(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        """A lambda that a variable is given: a call of it runs what the variable names."""
        t = self.read(expr[1], env)
        return (*t[:4], expr[2]) if t is not None and t[0] == "f" else t

    def _read_checked(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        """A name bound under ``if TYPE_CHECKING:`` and in its ``else``: what runs, where
        that is code of the repo, and what the type checker sees elsewhere."""
        runs = self.read(expr[2], env)
        ours = [bool(self._runs(arm, False)) for arm in arms(runs)]
        return runs if all(ours) and runs != NEVER else self.read(expr[1], env)

    def _read_decorated(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        t = self.read(expr[1], env)
        for written in reversed(expr[2]):
            t = self._decorate(t, self.read(written, env))
        return t

    def _decorate(self, t: Type, decorator: Type) -> Type:
        """What *decorator* makes of *t*. One that hands back a function, or something
        unknown, leaves the function that runs."""
        if decorator is None or t is None:
            return t
        if decorator[0] == "x" and decorator[1].rpartition(".")[2] == "cached_property":
            return ("d", "property", t)
        made = self._ops.call(decorator, (Argument(None, t),))
        if made in (None, NULL, NEVER, SOME_CLASS, t):
            return t
        if made[0] == "f" and t[0] in ("b", "f"):
            if t[0] == "b":
                return ("b", t[1], t[2], made[2]) if made[2] is not None else t
            return t if made[2] is None else ("f", made[1], made[2], t[3], t[4])
        if made[0] == "b" and t[0] in ("b", "f", "y"):
            # A wrapper stands for what it wraps.
            return t
        return made

    def _read_function(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        """A function inside a body."""
        _, symbol, params, written, value, mods, owner = expr
        types = tuple(self.read(p[4], env) for p in params)
        if written is not None:
            ret = self.annotation(written, env)
            if "async" in mods and "generator" not in mods:
                ret = builtin("typing.Coroutine", None, None, ret)
        else:
            ret = produced(self.read(value, env), mods)
        receiver = owner is not None and "staticmethod" not in mods
        return ("f", types, ret, receiver, symbol)

    def _read_returned(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        parts = [known_union(join([self.read(e, env) for e in held])) for held in expr[1:]]
        return ("t", tuple(parts), ())

    def _read_lambda(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return ("f", None, self._lambda(expr, (), env), False, None)

    def _lambda(self, expr: Any, given: Sequence[Type], env: Frame) -> Type:
        """What a lambda gives when called with values of the types *given*."""
        numbers = [ref[1][0] for _, mode, ref in expr[1] if mode is None]
        fixed = {n: t for n, t in zip(numbers, given, strict=False) if t is not None}
        if not fixed:
            return self.read(expr[2], env)
        with env.trial(fixed):
            return self.read(expr[2], env)

    # -- Literals ----------------------------------------------------------

    def _read_lit(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return builtin(f"builtins.{expr[1]}")

    def _read_none(self, _expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return NULL

    def _read_range(self, _expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return builtin("builtins.slice")

    def _read_quoted(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return self.read(expr[1], env)

    def _element_of(self, held: Sequence[Expr], env: Frame) -> Type:
        read = [
            self._ops.element(self.read(e[1], env)) if e is not None and e[0] == "star" else self.read(e, env)
            for e in held
        ]
        return join(read) if read else None

    def _read_list(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return builtin("builtins.list", self._element_of(expr[1], env))

    def _read_set(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return builtin("builtins.set", self._element_of(expr[1], env))

    def _read_tuple(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        if any(e is not None and e[0] == "star" for e in expr[1]):
            return builtin("builtins.tuple", self._element_of(expr[1], env))
        return ("t", tuple([self.read(e, env) for e in expr[1]]), ())

    def _read_dict(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        keys, values = [], []
        for key, value in expr[1]:
            if value is not None and value[0] == "star":
                inner = self._program.as_ancestor(self.read(value[1], env), _MAPPING)
                keys.append(inner[2][0] if inner is not None and inner[2] else None)
                values.append(inner[2][1] if inner is not None and inner[2] else None)
            else:
                keys.append(self.read(key, env))
                values.append(self.read(value, env))
        if not keys:
            return builtin("builtins.dict", None, None)
        return builtin("builtins.dict", join(keys), join(values))

    def _read_comp(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        kind = expr[1]
        if kind == "dict":
            return builtin("builtins.dict", self.read(expr[2], env), self.read(expr[3], env))
        if kind == "generator":
            return builtin("typing.Generator", self.read(expr[2], env), None, None)
        return builtin(f"builtins.{kind}", self.read(expr[2], env))

    # -- Values made of others ---------------------------------------------

    @kept
    def _read_attr(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        t, name = self.read(expr[1], env), expr[2]
        if name != "__class__" and t not in (None, NULL, NEVER) and all(map(_of_a_class, arms(t))):
            return self.type_of(self.member_value(t, name, (), env))
        return self._ops.attribute(t, name)

    def found(
        self,
        hits: tuple[Hit, ...],
        t: Type,
        name: str,
        _targs: tuple[Type, ...],
        static: bool | None,
        unseen: bool,
        _called: bool,
    ) -> Type:
        """What reading *name* of the class *t*, or of an instance of it, gives: a method
        comes bound, a property is computed."""
        held = self._ops.nearest(hits, t, name, unseen)
        return self._ops.of_class(held, t, name) if static else self._ops.of_instance(held, t, t, name)

    @kept
    def _read_call(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        target = self.read(expr[1], env)
        if target is None:
            return None
        special = _named(target)
        if special in _SPECIAL_CALLS:
            if special == CAST and expr[2]:
                return self.annotation(expr[2][0][1], env)
            if special == "~builtins|type" and len(expr[2]) == 1:
                return over(self.read(expr[2][0][1], env), lambda t: ("y", t))
        if target == ("x", "typing.NewType", ()) and len(expr[2]) == 2:
            return self.read(expr[2][1][1], env)
        given = self._ops.call(target, [self._argument(env, *arg) for arg in expr[2]])
        return (loaded(self, target, expr[2]) or given) if given in (None, SOME_CLASS) else given

    def _argument(self, env: Frame, label: str | None, expr: Any) -> Argument:
        def read() -> Type:
            return self.read(expr, env)

        if expr is not None and expr[0] == "lambda":
            return Argument(label, read=read, gives=lambda given: self._lambda(expr, given, env))
        constant = _constant(expr) if expr is not None and expr[0] == "lit" else None
        return Argument(label, read=read, constant=constant)

    def _read_await(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return self._ops.awaited(self.read(expr[1], env))

    def _read_choice(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return join([self.read(expr[1], env), self.read(expr[2], env)])

    def _read_bool(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        _, op, left, right = expr
        if op == "and":
            return self.read(right, env)
        first = join([arm for arm in arms(self.read(left, env)) if arm != NULL])
        return join([first, self.read(right, env)])

    def _read_binary(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        _, op, left, right = expr
        first, second = self.read(left, env), self.read(right, env)
        if op == "|" and _is_type(first) and _is_type(second):
            sides = [self._program.annotation(first), self._program.annotation(second)]
            return ("y", join(sides))
        return self._ops.binary(op, first, second)

    def _read_unary(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return self._ops.unary(expr[1], self.read(expr[2], env))

    def _read_each(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return self._ops.element(self.read(expr[1], env), expr[2])

    def _read_enter(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return self._ops.entered(self.read(expr[1], env), expr[2])

    def _read_part(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return self._ops.part(self.read(expr[1], env), expr[2], expr[3])

    def _read_caught(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return join(self._classes(self.read(expr[1], env)) or [None])

    def _classes(self, t: Type) -> list[Type] | None:
        """The classes named by the second argument of ``isinstance``."""
        found: list[Type] = []
        for arm in arms(t):
            if arm is None:
                return None
            if arm[0] == "y":
                found += arms(arm[1])
            elif arm[0] == "x":
                found.append(arm)
            elif arm[0] == "t":
                for one in arm[1]:
                    inner = self._classes(one)
                    if inner is None:
                        return None
                    found += inner
            elif (whole := as_class(arm)) is not None and whole[1:] and whole[0] == "c" and whole[2]:
                inner = self._classes(whole[2][0])
                if inner is None:
                    return None
                found += inner
            else:
                return None
        return found

    # -- Narrowing ---------------------------------------------------------

    def narrowed(self, held: Type, test: Any, truth: bool, env: Frame) -> Type:
        if test[0] == "guard":
            return self._guarded(held, self.read(test[1], env), truth)
        wanted = self._classes(self.read(test[1], env))
        if test[0] == "issubclass":
            if held is not None and any(arm[0] != "y" for arm in arms(held) if arm):
                return held
            inner = None if held is None else join([arm[1] for arm in arms(held) if arm])
            found = self.tested(inner, wanted, truth)
            return None if found is None else ("y", found)
        return self.tested(held, wanted, truth)

    def _guarded(self, held: Type, function: Type, truth: bool) -> Type:
        info = self._program.function(function)
        ret = self._program.written_return(info) if info is not None else None
        if ret is None or ret[0] != "x" or not ret[2]:
            return held
        if ret[1] == f"{_FORMS}TypeIs":
            return self.tested(held, list(arms(ret[2][0])), truth)
        guarded: Type = ret[2][0]
        return guarded if truth and ret[1] == f"{_FORMS}TypeGuard" else held

    # -- Subscripts, and what they write as types --------------------------

    @kept
    def _read_item(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        _, value, key = expr
        held = self.read(value, env)
        if held is None:
            return None
        if held[0] in ("y", "x"):
            return self._written(held, key, env)
        index = _constant(key) if key is not None and key[0] == "lit" else None
        return self._ops.item(held, self.read(key, env), index)

    def _written(self, held: Any, key: Any, env: Frame) -> Type:
        """``C[X]``: a class with its type arguments, or a special form."""
        keys = key[1] if key is not None and key[0] == "tuple" else (key,)
        if held[0] == "x":
            name = held[1].rpartition(".")[2] if held[1].startswith(_FORMS) else ""
            return self._special(held, name, keys, env)
        inner = held[1]
        if inner is None:
            return held
        if inner[0] == "c":
            if inner[1] == "~builtins|tuple":
                return ("y", self._tuple(keys, env))
            if inner[1] == "~builtins|type":
                return ("y", ("y", self.annotation(keys[0], env)))
            info = self.index.info(inner)
            if info is not None and self._program.is_enum(info):
                return inner  # type: ignore[no-any-return]
            return ("y", ("c", inner[1], tuple(self._annotations(keys, env))))
        # An alias with type variables of its own.
        params = [p for p in dict.fromkeys(parameters_in(inner)) if p[2] != "Self"]
        given = {p: self.annotation(k, env) for p, k in zip(params, keys, strict=False)}
        return ("y", substitute(inner, given))

    def _tuple(self, keys: Sequence[Expr], env: Frame) -> Type:
        if len(keys) == 2 and keys[1] == ("ellipsis",):
            return builtin("builtins.tuple", self.annotation(keys[0], env))
        if keys == (("tuple", ()),):
            return ("t", (), ())
        return ("t", tuple(self._annotations(keys, env)), ())

    def _special(self, held: Any, name: str, keys: Sequence[Any], env: Frame) -> Type:
        if name == "Optional":
            return ("y", join([self.annotation(keys[0], env), NULL]))
        if name == "Union":
            return ("y", join(self._annotations(keys, env)))
        if name in _FIRST_OF:
            return ("y", self.annotation(keys[0], env))
        if name == "Literal":
            plain = join([_TEXT if key and key[0] == "quoted" else self.read(key, env) for key in keys])
            # None among them for one that was not read: it may be any.
            return ("y", ("l", plain, tuple(dict.fromkeys(map(_constant, keys)))))
        if name in ("Callable",):
            listed = keys[0] is not None and keys[0][0] == "list"
            params = tuple(self._annotations(keys[0][1], env)) if listed else None
            return ("y", ("f", params, self.annotation(keys[-1], env), False, None))
        if name in ("TypeGuard", "TypeIs"):
            return ("y", ("x", held[1], (self.annotation(keys[0], env),)))
        # A class with type arguments, or an item of a value: only its use tells.
        return None if name else ("x", held[1], OFF_OBJECT)


def _constant(key: Expr) -> Any:
    """The value an item of ``Literal[...]`` writes out."""
    return key[2] if key is not None and key[0] in ("lit", "quoted") and len(key) > 2 else None


_TEXT = builtin("builtins.str")
_MAPPING = builtin("typing.Mapping")[1]


#: Functions that are written like classes.
_NO_CLASSES = re.compile(
    r"(pydantic|sqlmodel)\.(\w+\.)*Field|typing\.(TypeVar|NewType)|tempfile\.(Named)?TemporaryFile"
    r"|multiprocessing\.(?!Process$)\w+"
    r"|fastapi\.(\w+\.)*(Depends|Security|Query|Path|Body|Header|Cookie|Form|File)"
)
#: Context managers that give something else than themselves.
_ENTERS_ANOTHER = re.compile(
    r"tempfile\.TemporaryDirectory|contextlib\.\w+"
    r"|(threading|asyncio|anyio|multiprocessing)\.(\w+\.)*(R?Lock|Condition|(Bounded)?Semaphore)"
)
#: Types whose values answer for something else: a descriptor for a column's value or another
#: row, a proxy for the object behind it, a mock for anything.
_STAND_INS = re.compile(
    r"sqlalchemy\.orm\.(\w+\.)*\w*Mapped|django\.db\.models\.(\w+\.)*(\w+Field|ForeignKey)"
    r"|werkzeug\.(\w+\.)*LocalProxy|django\.utils\.functional\.\w*LazyObject"
    r"|(celery\.local|lazy_object_proxy)\.Proxy|wrapt\.(\w+\.)*\w*Proxy|unittest\.mock\.\w+"
)


#: What may stand on a function that hands back what its body does: the last names of its
#: decorators, and ``async``. Any other decorator may give something else.
_SAME_RESULT = frozenset(
    {"async", "staticmethod", "classmethod", "property", "cached_property", "cache", "lru_cache"}
    | {"abstractmethod", "override", "final"}
)


def _is_bare(written: Any) -> bool:
    """Whether an annotation is ``Final`` or ``ClassVar`` alone, which leave the type open."""
    defs: Any = ()
    while written is not None and written[0] in ("slice", "use"):
        if written[0] == "slice":
            defs, written = written[1], written[2]
        else:
            written = defs[written[1][0]] if len(written[1]) == 1 else None
    return written is not None and written[0] != "item" and written[-1] in _FIRST_OF


def _is_none(expr: Any) -> bool:
    defs: Any = ()
    while expr is not None and expr[0] in ("slice", "use"):
        if expr[0] == "slice":
            defs, expr = expr[1], expr[2]
        else:
            return all(defs[number] == ("none",) for number in expr[1])
    return bool(expr == ("none",))


def _symbol(id_: str | None) -> tuple[str, ...] | None:
    return (id_,) if id_ is not None else None


def _outside_names(t: Any) -> tuple[str, ...]:
    """``requests.get`` for that function, the module for what a bundled one declares."""
    if t[0] == "x":
        head, _, name = t[1].partition(".")
        return tuple(f"{one}.{name}" for one in spellings(head))
    named = _named(t)
    if named is None or not from_library(named):
        return ()
    return spellings(re.split(r"::|\|", named[1:])[0])


def _named(t: Type) -> str | None:
    """The class or function *t* names."""
    if t is None:
        return None
    if t[0] == "b":
        found: str = t[1]
        return found
    return t[1][1] if t[0] == "y" and t[1] is not None and t[1][0] == "c" else None


def _of_a_class(t: Type) -> bool:
    """Whether *t* is a class this can look into, or an instance of one, or None."""
    if t is None:
        return False
    return t == NULL or t[0] == "c" or (t[0] == "y" and t[1] is not None and t[1][0] == "c")


def _is_type(t: Type) -> bool:
    return t is not None and (t == NULL or t[0] in ("y", "x") or (t[0] == "u" and all(map(_is_type, t[1]))))


def _says_more(t: Type) -> bool:
    """Whether a value's own type is worth more than the type written for its name."""
    return t is not None and t[0] in ("c", "y", "b", "f") and None not in (t[2] if t[0] == "c" else ())
