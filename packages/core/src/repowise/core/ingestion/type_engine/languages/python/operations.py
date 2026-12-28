"""What can be done with a value of some type: read an attribute, call it, loop over it."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import Any

from ...definitions import NEVER, arms, join
from ...facts import Param
from ...index import MemberInfo, TypeInfo
from ...types import NULL, Type, parameters_in, substitute
from ...values import Hit
from .library_members import library_declares
from .program import Program, from_library, is_method, of_class, self_type
from .values import A_MODULE, BY_NAME, OFF_OBJECT, SOME_CLASS, builtin


class Argument:
    """What a call hands over. Its type is read when a signature asks for it: most never
    do, and ``self.x = X(self.x)`` would otherwise ask for itself."""

    __slots__ = ("_read", "_type", "constant", "gives", "label")

    def __init__(
        self,
        label: str | None,
        type_: Type = None,
        *,
        read: Callable[[], Type] | None = None,
        gives: Callable[[Sequence[Type]], Type] | None = None,
        constant: Any = None,
    ) -> None:
        #: The keyword, ``*`` or ``**``, None for a positional one.
        self.label = label
        #: For a lambda, what it gives when its parameters have these types.
        self.gives = gives
        #: The value of a string or number written out.
        self.constant = constant
        self._type = type_
        self._read = read

    @property
    def type(self) -> Type:
        if self._read is not None:
            read, self._read = self._read, None
            self._type = read()
        return self._type


#: ``(kind, value, the class that has it)`` of a member.
Found = tuple[str, Type, Type]

#: Arguments nobody knows, which fit whatever is called.
Arguments = Sequence[Argument] | None

_BINARY = {
    "+": "add",
    "-": "sub",
    "*": "mul",
    "/": "truediv",
    "//": "floordiv",
    "%": "mod",
    "**": "pow",
    "@": "matmul",
    "&": "and",
    "|": "or",
    "^": "xor",
    "<<": "lshift",
    ">>": "rshift",
}
_UNARY = {"-": "neg", "+": "pos", "~": "invert"}
#: Classes whose instances stand for the function they are given.
METHOD_KINDS = {
    "~builtins|property": "property",
    "~builtins|staticmethod": "static",
    "~builtins|classmethod": "class",
}
_ANY = builtin("builtins.object")
_NUMBERS = {"~builtins|float": ("~builtins|int",), "~builtins|complex": ("~builtins|int", "~builtins|float")}


def over(t: Type, act: Callable[[Any], Type]) -> Type:
    """*act* on each type *t* may be. None has no members, so it adds nothing."""
    return join([None if arm is None else act(arm) for arm in arms(t) if arm != NULL])


def as_class(t: Type) -> Type:
    """A tuple as the class it is an instance of."""
    if t is not None and t[0] == "t":
        return builtin("builtins.tuple", join(t[1]) if t[1] else None)
    return t


#: Values outside the repo whose attributes are whatever code gives them.
_ANYTHING = frozenset({"argparse.Namespace", "django.conf.settings", "flask.g"})
#: How many calls deep a function is read again for the arguments it is given.
_MAX_LEVEL = 2


class Operations:
    def __init__(self, program: Program, level: int = 0) -> None:
        self.program = program
        self.level = level

    # -- Attributes --------------------------------------------------------

    def attribute(self, t: Type, name: str) -> Type:
        return over(t, lambda arm: self._attribute(arm, name))

    def _attribute(self, t: Any, name: str) -> Type:
        form = t[0]
        if name == "__class__" and form in ("c", "v"):
            return ("y", t)
        if form == "m":
            return self.program.of_module(t[1], name)
        if form == "x":
            return self._outside(t, name)
        if form in ("c", "t", "v", "l"):
            return self._of_instance(t, name)
        if form == "y":
            return self._of_class(t, name)
        if form == "s":
            return self._above(t, name)
        if form == "d":
            # ``@x.setter`` gives the property itself.
            if name == "getter":
                return ("y", builtin("builtins.property"))
            return ("f", None, t, False, None) if name in ("setter", "deleter") else None
        return None

    def bound(self, t: Type) -> Type:
        """What a type variable is at least: ``Self`` is an instance of its class."""
        if t is not None and t[0] == "l":
            plain: Type = t[1]
            return plain
        if t is None or t[0] != "v":
            return t
        if t[2] == "Self":
            info = self.program.index.info(("c", t[1], ()))
            return ("c", info.key, self.program.params(info)) if info is not None else None
        return self.program.bound(t)

    def _of_instance(self, t: Type, name: str) -> Type:
        whole = as_class(self.bound(t))
        if whole is None:
            return None
        if whole[0] != "c":
            return self.attribute(whole, name) if whole[0] != "v" else None
        return self.of_instance(self.look(whole, name), t, whole, name)

    def of_instance(self, found: Found | None, t: Type, whole: Type, name: str) -> Type:
        """What reading *name* of *t* gives, where its class *whole* has *found*."""
        if found is None:
            return self._computed(whole, t, name)
        return self.read_on(found, t, whole)

    def _computed(self, whole: Type, t: Type, name: str) -> Type:
        """What ``__getattr__`` gives for a name nothing declares."""
        if name.startswith("__"):
            return None
        if self.program.open_ended(whole):
            return self._from_outside(whole, name)
        hook = self.look(whole, "__getattr__")
        return self.call(self.read_on(hook, t, whole), None) if hook is not None else None

    def _from_outside(self, whole: Type, name: str, after: str | None = None) -> Type:
        """The attribute *name* of a class with ancestors outside the repo, where only one
        of those can have it. With *after*, as :meth:`look` reads it."""
        if self.program.may_give(whole, name, after) or self._of_model(whole, name):
            return None
        outside: Type = None
        waiting = after is not None
        for above, info, _ in self.program.index.ancestors(whole).chain:
            if waiting:
                waiting = info is None or info.key != after
                continue
            if info is None:
                if above is None or above[0] != "x":
                    return None
                outside = outside or above
            elif any(self.program.own_member(info, n) for n in (name, "__getattr__")):
                return None
        return None if outside is None else ("x", f"{outside[1]}.{name}", ())

    def _of_model(self, whole: Type, name: str) -> bool:
        """Whether *name* is of the class that ``class Meta: model = X`` names: calling a
        factory gives an ``X``, and only the package knows that it does."""
        held = self.look(whole, "Meta")
        meta = held[1][1] if held is not None and held[1] is not None and held[1][0] == "y" else None
        model = self.look(meta, "model") if meta is not None else None
        made = self.program.annotation(model[1]) if model is not None else None
        return made is not None and made[0] == "c" and self.look(made, name) is not None

    def _outside(self, t: Any, name: str) -> Type:
        """The attribute *name* of a value outside the repo."""
        ours = t[2] == OFF_OBJECT and self.program.index.runs_own(name)
        if ours or t[1] in _ANYTHING or self.program.may_give(t, name):
            return None
        # What a class says of itself is as much the package's as the class.
        by_class = t[2] == BY_NAME and t[1].rpartition(".")[2][:1].isupper()
        kind = BY_NAME if t[2] == A_MODULE else () if by_class else OFF_OBJECT
        return ("x", f"{t[1]}.{name}", kind)

    def nearest(self, hits: Sequence[Hit], t: Type, name: str, unseen: bool) -> Found | None:
        """:meth:`look`, where the members *name* of *t* are known already. With a class
        among them that nobody has read, the order decides."""
        if not hits:
            return None
        info = hits[0].member.owner
        held = self.program.own_member(info, name) if info is not None and not unseen else None
        if info is None or held is None:
            return self.look(t, name)
        fixed = tuple([hits[0].bindings.get(p) for p in self.program.params(info)])
        return held[0], held[1], ("c", info.key, fixed)

    def look(self, t: Type, name: str, after: str | None = None) -> Found | None:
        """``(kind, value, the class that has it)`` of the first class of *t*'s line with
        *name*, or the first behind the class *after*. None where there is none, or a
        class nobody has read comes before it."""
        waiting = after is not None
        for above, info, _ in self.program.index.ancestors(t).chain:
            if waiting:
                waiting = info is None or info.key != after
                continue
            if info is None:
                return None
            held = self.program.own_member(info, name)
            if held is not None:
                return held[0], held[1], above
        return None

    def behind_unread(self, t: Any, name: str) -> Type:
        """The method *name* of the class *t*, or of an instance, where just one class of the
        repo in its line has the name, behind a class nobody has read that is not known to."""
        on_class = t[0] == "y"
        receiver = t[1] if on_class else t
        whole = self.bound(receiver)
        if whole is None or whole[0] != "c" or name.startswith("__"):
            return None
        found = self._one_behind_unread(whole, name)
        if found is None:
            return None
        read = self._on_class(found, receiver) if on_class else self.read_on(found, receiver, whole)
        return read if read is not None and read[0] in ("b", "f") else None

    def _one_behind_unread(self, whole: Type, name: str) -> Found | None:
        line = self.program.index.ancestors(whole).chain
        having = [
            (at, info, held)
            for at, (_, info, _) in enumerate(line)
            if info is not None and (held := self.program.own_member(info, name)) is not None
        ]
        ours = [one for one in having if not from_library(one[1].home)]
        if len(ours) != 1 or having[0] is not ours[0]:
            return None
        at, _, held = ours[0]
        unread = [(place, above) for place, (above, info, _) in enumerate(line) if info is None]
        # A base without a name may be any class of the repo.
        if any(above is None or above[0] != "x" for _, above in unread):
            return None
        first = [above[1] for place, above in unread if place < at and above is not None]
        if not first or any(library_declares(one, name) for one in first):
            return None
        return held[0], held[1], line[at].type

    def read_on(self, found: Found, receiver: Type, whole: Type) -> Type:
        """A member as an instance has it: a method bound, a property computed."""
        kind, held, above = found
        info = self.program.index.info(above)
        if held is None or info is None:
            return None
        fixed = {**self.program.fixed(info, above), self_type(info): receiver}
        value = substitute(held, fixed)
        if kind == "attribute":
            return value
        return over(value, lambda arm: self._bind(arm, receiver, whole))

    def _bind(self, value: Any, receiver: Type, whole: Type) -> Type:
        form = value[0]
        if form == "b":
            info = self.program.member(value[1])
            return ("b", value[1], receiver, value[3]) if is_method(info) else value
        if form == "f":
            return ("f", value[1] and value[1][1:], value[2], False, value[4]) if value[3] else value
        if form == "d":
            if value[1] == "property":
                return self.call(self._bind(value[2], receiver, whole), ())
            return value[2] if value[1] == "static" else self._bind(value[2], ("y", receiver), whole)
        if form == "c" and (getter := self.look(value, "__get__")) is not None:
            hook = self.read_on(getter, value, value)
            return self.call(hook, (Argument(None, receiver), Argument(None, ("y", receiver))))
        return value

    def _of_class(self, t: Any, name: str) -> Type:
        whole = self.bound(t[1])
        if whole is None or whole[0] != "c":
            return self.attribute(("y", whole), name) if whole is not None and whole[0] == "u" else None
        return self.of_class(self.look(whole, name), t[1], name)

    def of_class(self, found: Found | None, receiver: Type, name: str) -> Type:
        """What reading *name* of the class *receiver* itself gives, where it has *found*."""
        if found is None:
            return self._of_metaclass(self.bound(receiver), ("y", receiver), name)
        return self._on_class(found, receiver)

    def _on_class(self, found: Found, receiver: Type) -> Type:
        kind, held, above = found
        info = self.program.index.info(above)
        if held is None or info is None:
            return None
        fixed = {**self.program.fixed(info, above), self_type(info): receiver}
        value = substitute(held, fixed)
        if kind != "name":
            return value

        def bind(arm: Any) -> Type:
            if arm[0] == "d":
                if arm[1] == "class":
                    return self._bind(arm[2], ("y", receiver), receiver)
                return arm[2] if arm[1] == "static" else arm
            if arm[0] == "b" and of_class(self.program.member(arm[1])):
                return ("b", arm[1], ("y", receiver), arm[3])
            if arm[0] == "c" and (getter := self.look(arm, "__get__")) is not None:
                hook = self.read_on(getter, arm, arm)
                return self.call(hook, (Argument(None, NULL), Argument(None, ("y", receiver))))
            return arm

        return over(value, bind)

    def _of_metaclass(self, whole: Type, t: Type, name: str) -> Type:
        if self.program.open_ended(whole):
            return None if name.startswith("__") else self._from_outside(whole, name)
        for _, info, _ in self.program.index.ancestors(whole).chain:
            meta = self.program.metaclass(info) if info is not None else None
            if meta is not None:
                found = self.look(meta, name)
                return self.read_on(found, t, meta) if found is not None else None
        found = self.look(builtin("builtins.type"), name)
        return self.read_on(found, t, builtin("builtins.type")) if found is not None else None

    def _above(self, t: Any, name: str) -> Type:
        """``super().name``."""
        _, key, receiver = t
        on_class = receiver is not None and receiver[0] == "y"
        whole = self.bound(receiver[1] if on_class else receiver)
        if whole is None or whole[0] != "c":
            return None
        found = self.look(whole, name, after=key)
        if found is None:
            return None if name.startswith("__") else self._from_outside(whole, name, key)
        if on_class or name == "__new__":
            return self._on_class(found, receiver[1] if on_class else receiver)
        return self.read_on(found, receiver, whole)

    # -- Calls -------------------------------------------------------------

    def call(self, t: Type, args: Arguments) -> Type:
        return over(t, lambda arm: self._call(arm, args))

    def _call(self, t: Any, args: Arguments) -> Type:
        form = t[0]
        if form == "b":
            return self._run(t, args)
        if form == "f":
            return self._applied(t, args)
        if form == "y":
            return self._construct(t[1], args)
        if form in ("c", "v"):
            return self.call(self._of_instance(t, "__call__"), args)
        return None

    def _applied(self, t: Any, args: Arguments) -> Type:
        """What a function value gives, its own type variables fixed by the arguments."""
        ret: Type = t[2]
        own = _open_in(t)
        if not own:
            return ret
        solved: dict[Any, Type] = {}
        for wanted, arg in zip(t[1], args or (), strict=False):
            if arg.label is not None:
                break
            self.unify(wanted, arg.type, solved)
        return substitute(ret, {p: solved.get(p) for p in own if p[2] != "Self"})

    def _run(self, t: Any, args: Arguments) -> Type:
        _, number, receiver, gives = t
        info = self.program.member(number)
        if gives is not None:
            return self._for_receiver(info, gives, receiver)
        chosen = self._chosen(info, receiver, args)
        return join([self._result(c, receiver, args) for c in chosen]) if chosen else None

    def _for_receiver(self, info: MemberInfo, t: Type, receiver: Type) -> Type:
        return self._close(t, self._from_receiver(info, receiver))

    def _from_receiver(self, info: MemberInfo, receiver: Type) -> dict[Any, Type]:
        """The type parameters of a method's class, and ``Self``, as *receiver* has them."""
        if info.owner is None or receiver is None:
            return {}
        inner = receiver[1] if receiver[0] == "y" else receiver
        whole = as_class(self.bound(inner))
        above = self.program.as_ancestor(whole, info.owner.key) if whole is not None else None
        fixed = self.program.fixed(info.owner, above) if above is not None else {}
        return {**fixed, self_type(info.owner): inner}

    def _close(self, t: Type, fixed: dict[Any, Type]) -> Type:
        """*t* with *fixed*, and no type variable of the function left open."""
        whole = dict(fixed)
        # A function that is handed back may be generic itself.
        kept = {p for arm in arms(t) if arm is not None and arm[0] == "f" for p in _open_in(arm)}
        for parameter in parameters_in(t):
            if parameter not in whole and parameter not in kept:
                rigid = parameter[2] == "Self"
                whole[parameter] = parameter if rigid else self.program.bound(parameter)
        return substitute(t, whole)

    def _chosen(self, info: MemberInfo, receiver: Type, args: Arguments) -> list[MemberInfo]:
        """The signatures the call may run: one, or several nothing tells apart."""
        names = info.decl.overloads
        if not names:
            return [info]
        held = [self.program.member(f"{info.place.path}{name}") for name in names]
        if args is None:
            return held
        possible = []
        for one in held:
            fit = self._fits(one, receiver, args)
            if fit is None or fit:
                possible.append(one)
            if fit:
                break
        return possible

    def _skipped(self, info: MemberInfo, receiver: Type) -> int:
        return 1 if receiver is not None and is_method(info) else 0

    def _fits(self, info: MemberInfo, receiver: Type, args: Sequence[Argument]) -> bool | None:
        """Whether *info* takes *args*; None where a type that decides it is unknown."""
        decl = info.decl
        skipped = self._skipped(info, receiver)
        placed = placement(decl.params[skipped:], args)
        if placed is None:
            return False
        types = self.program.signature(info).params[skipped:]
        fixed = self._from_receiver(info, receiver)
        sure: bool | None = True
        if skipped and info.decl.params[0].type is not None:
            wanted = self.program.parameter_type(info, 0)
            sure = self.assignable(receiver, wanted)
            if sure is False:
                return False
        for arg, at in zip(args, placed, strict=True):
            if at is None:
                sure = None
                continue
            fit = self._takes(substitute(types[at], fixed), arg)
            if arg.gives is not None:
                fit = None if types[at] is None or types[at][0] == "f" else fit
            if fit is False:
                return False
            sure = None if fit is None else sure
        return sure

    def _result(self, info: MemberInfo, receiver: Type, args: Arguments) -> Type:
        ret = self.program.returned(info)
        if ret in (None, SOME_CLASS) and args is not None:
            ret = self._for_arguments(info, receiver, args) or ret
        fixed = self._from_receiver(info, receiver)
        if ret is None or next(iter(parameters_in(ret)), None) is None:
            return ret
        solved = self.solve(info, receiver, args)
        return self._close(ret, {**solved, **fixed})

    def _for_arguments(
        self, info: MemberInfo, receiver: Type, args: Sequence[Argument]
    ) -> Type:
        """What a function without annotations gives for these arguments."""
        if info.decl.ret is not None or self.level >= _MAX_LEVEL:
            return None
        skipped = self._skipped(info, receiver)
        params = info.decl.params[skipped:]
        placed = placement(params, args)
        if placed is None:
            return None
        given = {
            skipped + at: arg.type
            for arg, at in zip(args, placed, strict=True)
            if at is not None and arg.type is not None and params[at].mode not in ("*", "**")
            and self._is_open(info, skipped + at)
        }
        return self.program.returned_for(info, given, self.level + 1) if given else None

    def _is_open(self, info: MemberInfo, i: int) -> bool:
        """Whether what is handed to parameter *i* says more than its declaration."""
        written = info.decl.params[i].type
        return written is None or self.program.parameter_type(info, i) == SOME_CLASS

    def solve(self, info: MemberInfo, receiver: Type, args: Arguments) -> dict[Any, Type]:
        """The type variables the arguments of a call fix."""
        solved: dict[Any, Type] = {}
        types = self.program.signature(info).params
        skipped = self._skipped(info, receiver)
        if skipped and info.decl.params[0].type is not None:
            self.unify(types[0], receiver, solved)
        placed = placement(info.decl.params[skipped:], args) if args is not None else None
        if args is None or placed is None:
            return solved
        fixed = self._from_receiver(info, receiver)
        later = []
        for arg, at in zip(args, placed, strict=True):
            if at is None:
                continue
            wanted = substitute(types[skipped + at], fixed)
            if arg.gives is not None:
                later.append((arg, wanted))
            else:
                self.unify(wanted, arg.type, solved)
        for arg, wanted in later:
            self._solve_lambda(arg, wanted, solved)
        return solved

    def _solve_lambda(self, arg: Argument, wanted: Type, solved: dict[Any, Type]) -> None:
        """Fix type variables by what a lambda gives, its inputs being known by now."""
        if wanted is not None and wanted[0] == "u":
            wanted = next((m for m in wanted[1] if m[0] == "f"), None)
        if wanted is None or wanted[0] != "f" or arg.gives is None:
            self.unify(wanted, arg.type, solved)
            return
        inputs = [substitute(p, solved) for p in wanted[1] or ()]
        self.unify(wanted[2], arg.gives(inputs), solved)

    def _construct(self, t: Type, args: Arguments) -> Type:
        """What calling a class gives."""
        if t is not None and t[1] in METHOD_KINDS:
            function = args[0].type if args and args[0].label in (None, "fget") else None
            return ("d", METHOD_KINDS[t[1]], function) if function is not None else None
        info = self.program.index.info(t)
        if info is None or t is None:
            return t
        other = self._made_instead(info)
        if other is not None:
            return other
        if t[2] or not self.program.params(info):
            return t
        return self._construct_generic(t, info, args)

    def _made_instead(self, info: TypeInfo) -> Type:
        """What a call of the class gives where ``__new__``, or ``__call__`` of its
        metaclass, hands back an object of another class; None where it does not."""

        def compute() -> Type:
            own = self.program.index.instance(info)
            meta = self.program.metaclass(info)
            for of, name in ((meta, "__call__"), (own, "__new__")):
                found = self.look(of, name) if of is not None else None
                maker = self.program.function(found[1]) if found is not None else None
                if maker is None or from_library(maker.place.path):
                    continue
                given = self.program.returned(maker)
                known = given is not None and given[0] == "c" and not self.program.open_ended(given)
                if known and self.program.as_ancestor(given, info.key) is None:
                    return given
            return None

        return self.program.index.answer(("made", info.key), compute, None)

    def _construct_generic(self, t: Type, info: TypeInfo, args: Arguments) -> Type:
        """The class *t* with the type arguments its constructor call fixes."""
        own: Type = ("c", info.key, self.program.params(info))
        for name in ("__init__", "__new__"):
            found = self.look(own, name)
            maker = self.program.function(found[1]) if found is not None else None
            if maker is None or (maker.owner is not None and maker.owner.key == _ANY[1]):
                continue
            solved: dict[Any, Type] = {}
            for one in self._chosen(maker, own, args)[:1]:
                solved = self.solve(one, own, args)
            fixed = tuple(solved.get(p) for p in self.program.params(info))
            return ("c", info.key, fixed)
        return t

    # -- Relations ---------------------------------------------------------

    def unify(self, wanted: Type, given: Type, solved: dict[Any, Type]) -> None:
        """Fix the type variables of *wanted* so that *given* is one."""
        if wanted is None or given == NEVER:
            return
        form = wanted[0]
        if form == "v":
            held = solved.get(wanted, NEVER)
            solved[wanted] = given if held == NEVER else join([held, given])
            return
        if given is None or next(iter(parameters_in(wanted)), None) is None:
            return
        if form == "u":
            self._unify_union(wanted, given, solved)
        elif form == "y":
            if given[0] == "y":
                self.unify(wanted[1], given[1], solved)
        elif form == "f":
            self._unify_function(wanted, given, solved)
        elif form == "t":
            if given[0] == "t" and len(given[1]) == len(wanted[1]):
                for w, g in zip(wanted[1], given[1], strict=True):
                    self.unify(w, g, solved)
        elif form == "c":
            for arm in arms(given):
                self._unify_class(wanted, arm, solved)

    def _unify_union(self, wanted: Any, given: Type, solved: dict[Any, Type]) -> None:
        open_arms = [w for w in wanted[1] if next(iter(parameters_in(w)), None) is not None]
        free = [w for w in open_arms if w[0] == "v"]
        rest = []
        for arm in arms(given):
            if arm in wanted[1]:
                continue
            fitting = [w for w in open_arms if w[0] != "v" and self.assignable(arm, w)]
            if fitting:
                self.unify(fitting[0], arm, solved)
            else:
                rest.append(arm)
        if rest and free:
            self.unify(free[0], join(rest), solved)

    def _unify_function(self, wanted: Any, given: Type, solved: dict[Any, Type]) -> None:
        inputs: tuple[Type, ...] = wanted[1] or ()
        if given is not None and given[0] == "b":
            info = self.program.member(given[1])
            if not info.decl.overloads and not given[3]:
                skipped = self._skipped(info, given[2])
                for w, g in zip(inputs, self.program.signature(info).params[skipped:], strict=False):
                    self.unify(w, g, solved)
        args = [Argument(None, substitute(p, solved)) for p in inputs] if inputs else None
        self.unify(wanted[2], self.call(given, args), solved)

    def _unify_class(self, wanted: Any, given: Type, solved: dict[Any, Type]) -> None:
        whole = as_class(self.bound(given))
        if whole is None or whole[0] != "c":
            return
        above = self.program.as_ancestor(whole, wanted[1])
        if above is not None:
            for w, g in zip(wanted[2], above[2], strict=False):
                self.unify(w, g, solved)
        elif wanted[1] in _LOOPED and wanted[2]:
            self.unify(wanted[2][0], self.element(given), solved)

    def _takes(self, wanted: Type, arg: Argument) -> bool | None:
        """Whether a parameter of type *wanted* takes *arg*."""
        if wanted is None or arg.constant is None:
            return self.assignable(arg.type, wanted)

        def fits(one: Type) -> bool | None:
            if one is None or one[0] != "l":
                return self.assignable(arg.type, one)
            return arg.constant in one[2] or (None if None in one[2] else False)

        return _any(map(fits, arms(wanted)))

    def assignable(self, given: Type, wanted: Type) -> bool | None:
        """Whether a *given* can go where a *wanted* is asked for, None for not known."""
        if wanted is None or wanted == _ANY or given == wanted:
            return True
        if given is None:
            return None
        if given[0] == "u":
            return _all(self.assignable(arm, wanted) for arm in given[1])
        if wanted[0] == "u":
            return _any(self.assignable(given, arm) for arm in wanted[1])
        if wanted[0] == "v":
            return True if wanted[2] != "Self" else self.assignable(given, self.bound(wanted))
        if given == NULL or wanted == NULL:
            return False
        return self._to_form(given, wanted)

    def _to_form(self, given: Any, wanted: Any) -> bool | None:
        """The same for two single types, by the form of what is wanted."""
        if wanted[0] == "l":
            fits = self.assignable(given, wanted[1])
            return None if fits else fits
        if given[0] in ("v", "l"):
            return self.assignable(self.bound(given), wanted)
        if "x" in (given[0], wanted[0]):
            return None
        if wanted[0] == "y":
            return self.assignable(given[1], wanted[1]) if given[0] == "y" else False
        if wanted[0] == "f":
            if given[0] in ("b", "f", "y"):
                return True
            return None if given[0] == "c" and self.look(given, "__call__") else False
        if wanted[0] == "t":
            return self._to_tuple(given, wanted)
        return self._to_class(given, wanted)

    def _to_tuple(self, given: Any, wanted: Any) -> bool | None:
        if given[0] != "t":
            return None if self.program.as_ancestor(given, _TUPLE) else False
        if len(given[1]) != len(wanted[1]):
            return False
        return _all(self.assignable(g, w) for g, w in zip(given[1], wanted[1], strict=True))

    def _to_class(self, given: Any, wanted: Any) -> bool | None:
        whole = as_class(given)
        if whole is None or wanted[0] != "c":
            return None
        if whole[0] != "c":
            if whole[0] == "y" and wanted[1] == "~builtins|type":
                return True
            return None if self.is_protocol(wanted) else False
        above = self.program.as_ancestor(whole, wanted[1])
        if above is not None:
            pairs = zip(above[2], wanted[2], strict=False)
            return True if all(self.assignable(g, w) is not False for g, w in pairs) else None
        if self.program.open_ended(whole) or self.is_protocol(wanted):
            return None
        return whole[1] in _NUMBERS.get(wanted[1], ())

    def is_protocol(self, t: Type) -> bool:
        info = self.program.index.info(t)
        return info is not None and any(
            b is not None and b[1] == "~typing|Protocol" for b in self.program.bases(info)
        )

    def subclass(self, t: Type, of: Type) -> bool | None:
        """Whether every *t* is an *of*, for a test at run time."""
        whole, wanted = as_class(self.bound(t)), as_class(self.bound(of))
        if whole is None or wanted is None:
            return None
        if whole == wanted:
            return True
        if whole[0] != "c" or wanted[0] != "c":
            return None if "x" in (whole[0], wanted[0]) else False
        if self.program.as_ancestor(whole, wanted[1]) is not None:
            return True
        return None if self.program.open_ended(whole) else False

    # -- Loops, items, operators -------------------------------------------

    def element(self, t: Type, waits: bool = False) -> Type:
        """What a loop over a *t* gives, one turn at a time."""

        def of(arm: Any) -> Type:
            if arm[0] == "t":
                return join(arm[1])
            whole = as_class(self.bound(arm))
            if whole is None or whole[0] != "c":
                return None
            known = self.program.as_ancestor(whole, _ASYNC_ITERABLE if waits else _ITERABLE)
            if known is not None and known[2]:
                first: Type = known[2][0]
                return first
            start, step = ("__aiter__", "__anext__") if waits else ("__iter__", "__next__")
            turns = self.call(self.attribute(arm, start), ())
            given = self.call(self.attribute(turns, step), ())
            return self.awaited(given) if waits else given

        return over(t, of)

    def awaited(self, t: Type) -> Type:
        def of(arm: Any) -> Type:
            whole = self.program.as_ancestor(arm, _AWAITABLE) if arm[0] == "c" else None
            result: Type = whole[2][0] if whole is not None and whole[2] else None
            return result

        return over(t, of)

    def entered(self, t: Type, waits: bool) -> Type:
        """What ``with t as x`` binds."""
        given = self.call(self.attribute(t, "__aenter__" if waits else "__enter__"), ())
        return self.awaited(given) if waits else given

    def item(self, t: Type, key: Type, index: int | None) -> Type:
        def of(arm: Any) -> Type:
            if arm[0] == "t":
                if index is not None:
                    held: Type = arm[1][index] if -len(arm[1]) <= index < len(arm[1]) else None
                    return held
                return builtin("builtins.tuple", join(arm[1])) if key == _SLICE else join(arm[1])
            if arm[0] not in ("c", "v"):
                return None
            return self.call(self._of_instance(arm, "__getitem__"), (Argument(None, key),))

        return over(t, of)

    def part(self, t: Type, index: int | str, count: int) -> Type:
        """What a target gets when *t* comes apart into *count*."""

        def of(arm: Any) -> Type:
            if arm[0] == "t":
                if index == "*":
                    return builtin("builtins.list", None)
                at = int(index)
                part: Type = arm[1][at] if -len(arm[1]) <= at < len(arm[1]) else None
                return part
            each = self.element(arm)
            return builtin("builtins.list", each) if index == "*" else each

        return over(t, of)

    def binary(self, op: str, left: Type, right: Type) -> Type:
        name = _BINARY.get(op)
        if name is None:
            return None

        def of(arm: Any) -> Type:
            if arm[0] not in ("c", "v", "t"):
                return None
            given = self.call(self._of_instance(arm, f"__{name}__"), (Argument(None, right),))
            if given is None and right is not None and right[0] in ("c", "v"):
                return self.call(self._of_instance(right, f"__r{name}__"), (Argument(None, arm),))
            return given

        return over(left, of)

    def unary(self, op: str, t: Type) -> Type:
        name = _UNARY.get(op)
        return self.call(self.attribute(t, f"__{name}__"), ()) if name else None


_ITERABLE, _ASYNC_ITERABLE, _AWAITABLE, _TUPLE, _SLICE = (
    builtin("typing.Iterable")[1],
    builtin("typing.AsyncIterable")[1],
    builtin("typing.Awaitable")[1],
    builtin("builtins.tuple")[1],
    builtin("builtins.slice"),
)
_LOOPED = frozenset(
    builtin(f"typing.{n}")[1] for n in ("Iterable", "Iterator", "Collection", "Container")
)


def _open_in(t: Any) -> set[Any]:
    """The type variables the parameters of the function type *t* mention."""
    return {p for param in t[1] or () for p in parameters_in(param)}


def _all(fits: Iterable[bool | None]) -> bool | None:
    held = list(fits)
    return False if False in held else None if None in held else True


def _any(fits: Iterable[bool | None]) -> bool | None:
    held = list(fits)
    return True if True in held else None if None in held else False


def placement(params: Sequence[Param], args: Sequence[Argument]) -> list[int | None] | None:
    """Which parameter each argument goes to, None for one that is a ``*`` or ``**``; None
    for the whole where the arguments do not fit."""
    named = {p.name: i for i, p in enumerate(params) if p.mode in (None, "key")}
    spread, rest = _collector(params, "*"), _collector(params, "**")
    placed: list[int | None] = []
    filled: set[int] = set()
    loose = False
    for arg in args:
        if arg.label in ("*", "**"):
            loose = True
            placed.append(None)
            continue
        if arg.label is None:
            at = spread if loose else _next_free(params, filled, spread)
            if at is None and not loose:
                return None
        else:
            at = named.get(arg.label, rest)
            if at is None or at in filled:
                return None
        if at is not None and at not in (spread, rest):
            filled.add(at)
        placed.append(at)
    return placed if loose or _all_filled(params, filled) else None


def _collector(params: Sequence[Param], mode: str) -> int | None:
    """Where the ``*`` or ``**`` parameter stands."""
    return next((i for i, p in enumerate(params) if p.mode == mode), None)


def _next_free(params: Sequence[Param], filled: set[int], spread: int | None) -> int | None:
    """Where the next argument without a name goes."""
    free = (i for i, p in enumerate(params) if p.mode in (None, "/") and i not in filled)
    return next(free, spread)


def _all_filled(params: Sequence[Param], filled: set[int]) -> bool:
    """Whether every parameter that must be given is."""
    return all(
        i in filled or param.default is not None or param.mode in ("*", "**")
        for i, param in enumerate(params)
    )
