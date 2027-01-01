"""Which of the functions of one name a Swift call runs.

The labels of the arguments come first, then each argument has to convert, then the more
specific function wins. Where two still differ in something nobody could read, both stay
and the call is refused.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NamedTuple

from ....parser.flow.swift import ASYNC, EQUAL, INOUT, LEFT_OUT, VARIADIC
from ....parser.flow.swift_body import BY_REFERENCE, TRAILING
from ...facts import REST, Param
from ...index import MemberInfo
from ...relate import FREE, SAME, Bindings
from ...types import Type, agrees, erase, mentions, substitute
from ...values import Deferred, Hit
from .foreign import FOREIGN
from .known import ARRAY, VOID, is_optional, is_unsure, stripped
from .relations import BY_VALUE, SwiftRelations, starts_with_dot

if TYPE_CHECKING:
    from .program import Program
    from .reading import SwiftReader


#: With more overloads than this, a call does not look at each of them.
MANY = 32


class Given(NamedTuple):
    """One argument of a call."""

    label: str | None
    mode: str | None
    type: Type
    #: What its parameter types: a closure or a ``.name``.
    open: Deferred | None = None
    #: The functions a name handed over may mean.
    functions: tuple[Hit, ...] = ()


@dataclass(slots=True)
class Fit:
    """A function that takes the arguments."""

    hit: Hit
    #: Per argument, the type of the parameter it goes to, and how far from it it is.
    wanted: list[Type]
    scores: list[int]
    ret: Type
    #: How many parameters no argument went to, and whether one took several.
    unfilled: int
    spread: bool
    #: Whether some argument fits only as far as anybody knows.
    maybe: bool

    @property
    def member(self) -> MemberInfo:
        return self.hit.member

    @property
    def converted(self) -> int:
        """How many arguments go only as another type, a ``CGFloat`` as a ``Double``."""
        return sum(BY_VALUE <= score < FREE for score in self.scores)


#: The parameter each argument of a call goes to.
_Placed = list[tuple[Hit, list[int]]]


class Overloads(list[Hit]):
    """The functions of one name. Who keeps it for all calls of the name has them sorted
    once."""

    def __init__(self, hits: Iterable[Hit], key: tuple[Any, ...] = ()) -> None:
        super().__init__(hits)
        #: What it is kept under in the index, empty where it is not.
        self.key = key
        self.built = _built(self)
        #: Those that take arguments with the labels of a call.
        self._placed: dict[tuple[Any, ...], _Placed] = {}
        #: By the type of the repo that the first argument has to be, None for no such one.
        self.groups: dict[str | None, list[tuple[int, Hit]]] | None = None

    def placed(self, args: Sequence[Given]) -> _Placed:
        """Those of them whose labels and number of parameters fit *args*."""
        shape = tuple([(arg.label, arg.mode == TRAILING) for arg in args])
        if (held := self._placed.get(shape)) is None:
            held = self._placed[shape] = _all_placed(self.built, args)
        return held


def _all_placed(hits: Iterable[Hit], args: Sequence[Given]) -> _Placed:
    return [(h, at) for h in hits if (at := place(h.member.decl.params, args)) is not None]


def _built(hits: Sequence[Hit]) -> Sequence[Hit]:
    """*hits* without those a usual build leaves out, if others are left."""
    return [h for h in hits if LEFT_OUT not in h.member.decl.mods] or hits


class Chooser:
    def __init__(self, relations: SwiftRelations, program: Program, reader: SwiftReader) -> None:
        self._relate = relations
        self._index = relations.index
        self._program = program
        self._reader = reader

    def placed(self, member: MemberInfo, args: Sequence[Given]) -> list[int] | None:
        return place(member.decl.params, args)

    def fitting(
        self,
        hits: Sequence[Hit],
        args: Sequence[Given],
        targs: tuple[Type, ...],
        wanted: Type = None,
        made: str | None = None,
    ) -> list[Fit]:
        """Those of *hits* that take *args*. *made*: the key of the type a constructor
        makes, whose type parameters the call fixes too."""
        if not isinstance(hits, Overloads):
            hits = Overloads(hits)
        many = len(hits) > MANY
        tried = _all_placed(self._likely(hits, args), args) if many else hits.placed(args)

        def fits() -> list[Fit]:
            tests = (self._fit(hit, at, args, targs, wanted, made) for hit, at in tried)
            return [fit for fit in tests if fit is not None]

        if not tried:
            return []
        if not hits.key or targs or any(arg.open is not None or arg.functions for arg in args):
            return fits()
        # The same for every call with such arguments, where the same type parameters stand
        # for one type.
        key = ("sw fits", hits.key, tuple(args), wanted, made, self._relate.rigid)
        path = self._reader.path
        if (known := self._index.known(key)) is not None:
            held: list[Fit] = known
            return held
        for hit, _ in tried:
            # Read before: a property's value may call one of them again.
            self._index.signature(hit.member)
        return self._index.answer_in(path, key, fits, [])

    def _likely(self, hits: Overloads, args: Sequence[Given]) -> Sequence[Hit]:
        """*hits* without those whose first parameter is a type of the repo that the first
        of *args* plainly is not."""
        if hits.groups is None:
            hits.groups = {}
            for i, hit in enumerate(hits.built):
                hits.groups.setdefault(self._first_type(hit.member), []).append((i, hit))
        above: set[str] = set()
        if args:
            first = args[0].type
            line = self._index.ancestors(first) if first is not None and _is_plain(first) else None
            if line is None or line.unknown:
                return hits.built
            above = {t[1] for t, _, _ in line.chain if t is not None}
        kept = [held for key in (None, *above) for held in hits.groups.get(key, ())]
        return [hit for _, hit in sorted(kept, key=lambda held: held[0])]

    def _first_type(self, member: MemberInfo) -> str | None:
        """The key of the class of the repo that the first argument has to be."""
        params = member.decl.params
        if not params or _may_be_left_out(params[0]):
            return None
        t = self._index.signature(member).params[0]
        info = self._index.info(t) if t is not None and _is_plain(t) else None
        return None if info is None or info.library or info.kind == "protocol" else info.key

    # -- Does it take the arguments ----------------------------------------

    def _fit(
        self,
        hit: Hit,
        placed: list[int],
        args: Sequence[Given],
        targs: tuple[Type, ...],
        wanted: Type,
        made: str | None,
    ) -> Fit | None:
        member = hit.member
        params = member.decl.params
        if not self._handed_over(params, placed, args):
            return None
        fixed = hit.bindings
        types, ret = self._asked(member, fixed)
        asked = [types[i] for i in placed]
        owners = self._open(member, made)
        bound: Bindings | None = {}
        if targs and len(targs) == len(member.params):
            bound = dict(zip(member.params, targs, strict=True))
        if owners:
            bound = self._solved(hit, args, asked, (ret, wanted), owners, bound)
            if bound is None:
                return None
        elif not fixed:
            asked, ret = [self._program.reduced(t) for t in asked], self._program.reduced(ret)
        scores = self._scores(args, params, placed, asked, owners, bound)
        if owners:
            self._equate(member, fixed, owners, bound)
        if scores is None or not self._keeps_bounds(member, fixed, bound):
            return None
        unfilled = len(params) - len(set(placed))
        return Fit(
            hit,
            [self._program.reduced(substitute(t, bound)) for t in asked] if owners else asked,
            scores,
            self._closed(ret, bound, owners),
            unfilled,
            any(params[i].mode == VARIADIC for i in placed),
            FREE in scores,
        )

    def _solved(
        self,
        hit: Hit,
        args: Sequence[Given],
        asked: Sequence[Type],
        result: tuple[Type, Type],
        owners: tuple[str, ...],
        bound: Bindings,
    ) -> Bindings | None:
        """*bound* with what *args* and the *result*, given and wanted, say of the type
        parameters. None where an argument plainly does not go."""
        pairs = [*zip(args, asked, strict=True)]
        for arg, to in pairs:
            if arg.type is not None and to is not None and self._never_goes(arg, to):
                return None
        for arg, to in pairs:
            if arg.open is None and not arg.functions:
                self._unify(to, arg.type, owners, bound)
        self._equate(hit.member, hit.bindings, owners, bound)
        said: Bindings = {}
        self._unify(*result, owners, said)
        return {**said, **bound}

    def _asked(self, member: MemberInfo, fixed: Any) -> tuple[tuple[Type, ...], Type]:
        """The types of the parameters of *member* and what it gives, as its receiver sees
        them."""
        params, ret = self._index.signature(member)
        if member.decl.ret is None:
            ret = self._program.returned(member)
        if not fixed:
            return params, ret
        path = self._reader.path

        def compute() -> tuple[tuple[Type, ...], Type]:
            return tuple([self._seen(p, fixed) for p in params]), self._seen(ret, fixed)

        # The names of what is fixed are those of the owner of *member*.
        key = ("sw asked", member.id, tuple(fixed.values()), path)
        return self._index.answer_in(path, key, compute, ((None,) * len(params), None))

    def _open(self, member: MemberInfo, made: str | None) -> tuple[str, ...]:
        """The owners of the type parameters a call of *member* fixes, none for most."""
        own = (member.id,) if member.decl.tparams else ()
        info = self._index.types[made] if made is not None else None
        if info is None or (not info.params and info.kind not in ("protocol", "impl")):
            return own
        return (*own, info.key)

    def _never_goes(self, arg: Given, p: Any) -> bool:
        """Whether *arg* is plainly no *p*, asked before the type parameters are solved."""
        return _is_plain(arg.type) and _is_plain(p) and self._passes(arg, p) is None

    def _passes(self, arg: Given, p: Type) -> int | None:
        """How far *arg* is from a *p*. What goes by ``&`` is written back, so it is not
        converted."""
        if arg.mode == BY_REFERENCE:
            return self._relate.converts(arg.type, p)
        return self._relate.passes(arg.type, p)

    def refuses(self, member: MemberInfo, args: Sequence[Given]) -> bool:
        """Whether *member* certainly does not take one of *args*. What was read as an optional
        or with type arguments may have been read wrong."""
        placed = place(member.decl.params, args)
        if placed is None:
            return True
        asked = self._index.signature(member).params
        return any(self._is_refused(arg, stripped(asked[i])) for arg, i in zip(args, placed, strict=True))

    def _is_refused(self, arg: Given, p: Type) -> bool:
        if p is None or not _is_plain(p):
            return False
        if arg.open is not None:
            return arg.open.expr[0] == "lambda" and self._index.function_type(p) is None
        if not _is_certain(arg.type):
            return False
        score = self._passes(arg, p)
        if score is None or arg.type[0] != "x":
            return score is None
        return self._is_type_of_ours(p)

    def _is_type_of_ours(self, p: Type) -> bool:
        """Whether no outside type goes as *p*. One may go as a protocol of ours."""
        info = self._index.info(p)
        return info is not None and not info.library and info.kind != "protocol"

    @staticmethod
    def _handed_over(params: Sequence[Param], placed: list[int], args: Sequence[Given]) -> bool:
        """Whether just what goes to an ``inout`` parameter is written with ``&``."""
        for i, arg in zip(placed, args, strict=True):
            mode = params[i].mode
            if (mode == INOUT) == (arg.mode == BY_REFERENCE) or mode == REST:
                continue
            if arg.mode != BY_REFERENCE or "Pointer" not in str(params[i].type):
                return False
        return True

    def _seen(self, t: Type, fixed: Any) -> Type:
        return self._program.reduced(substitute(t, fixed)) if fixed else t

    def _unify(self, p: Type, a: Type, owners: tuple[str, ...], bound: Bindings) -> None:
        for owner in owners:
            self._relate.unify(p, a, owner, bound)

    def _equate(
        self, member: MemberInfo, fixed: Any, owners: tuple[str, ...], bound: Bindings
    ) -> None:
        """Bind what the ``==`` of the ``where`` clause of *member* says of its type
        parameters."""
        said = [b.param for b in member.decl.bounds if b.param.startswith(EQUAL)]
        if not said:
            return
        around = self._index.parameters(member.owner) if member.owner is not None else ()
        held = (*member.params, *around)
        for name in dict.fromkeys(said):
            first, *rest = name.removeprefix(EQUAL).split(".")
            p = next((p for p in held if p is not None and p[2] == first), None)
            left = bound.get(p) or fixed.get(p)
            for part in rest:
                left = self._program.associated(left, part)
            known = left is not None and not any(mentions(left, owner) for owner in owners)
            for right in self._index.bounds(("v", member.id, name)):
                if known:
                    self._unify(right, left, owners, bound)
                elif p is not None and not rest:
                    self._unify(p, self._closed(right, bound, owners), owners, bound)

    def _closed(self, t: Type, bound: Bindings, owners: tuple[str, ...]) -> Type:
        """*t* once the call has fixed all it does. Without *owners* that is *t* itself."""
        if not owners:
            return t
        t = substitute(t, bound)
        for owner in owners:
            t = erase(t, owner)
        return self._program.reduced(t)

    def _scores(
        self,
        args: Sequence[Given],
        params: Sequence[Param],
        placed: Sequence[int],
        asked: list[Type],
        owners: tuple[str, ...],
        bound: Bindings,
    ) -> list[int] | None:
        scores = [SAME] * len(args)
        for i, arg in enumerate(args):
            if arg.open is not None or arg.functions:
                continue
            score = self._passes(arg, self._closed(asked[i], bound, owners))
            if score is None:
                return None
            scores[i] = score
        for i, arg in enumerate(args):
            if arg.open is None and not arg.functions:
                continue
            opened = self._open_score(arg, asked[i], owners, bound)
            waits = _waits(arg, params[placed[i]])
            if opened is None or waits is None:
                return None
            scores[i] = max(opened, waits)
        return scores

    def _open_score(
        self, arg: Given, asked: Type, owners: tuple[str, ...], bound: Bindings
    ) -> int | None:
        to = stripped(self._closed(asked, bound, owners))
        function = self._index.function_type(to) if to is not None else None
        if arg.functions:
            return self._function_score(arg, asked, to, function, owners, bound)
        assert arg.open is not None
        expr = arg.open.expr
        if expr[0] not in ("lambda", "keypath"):
            return self._place_score(expr, to)
        if function is None:
            if to is None or to[0] in ("x", "v", "p") or expr[0] == "keypath":
                return FREE
            return None
        return self._closure_score(arg.open, asked, function, owners, bound)

    def _closure_score(
        self, held: Deferred, asked: Type, function: Any, owners: tuple[str, ...], bound: Bindings
    ) -> int | None:
        """How well the closure or the key path *held* goes as *function*."""
        expr = held.expr
        names = expr[1] if expr[0] == "lambda" else (("$0", None),)
        if not takes_names(function, len(names)):
            return None
        written = stripped(asked)
        result = self._index.function_type(substitute(written, bound)) if written else None
        if function[1] is not None and len(function[1]) != len(names):
            return SAME + 1
        if result is None or result[2] is None:
            return SAME
        if any(mentions(result[2], owner) for owner in owners):
            self._unify(result[2], self._reader.trial(held, function), owners, bound)
            return SAME
        if result[2] != VOID or expr[0] != "lambda" or expr[3]:
            return SAME
        # One expression goes for no value too, but for its value first.
        return SAME if self._reader.trial(held, function) in (None, VOID) else 3

    def _function_score(
        self,
        arg: Given,
        asked: Type,
        to: Type,
        function: Any,
        owners: tuple[str, ...],
        bound: Bindings,
    ) -> int | None:
        """How well one of the functions of a name goes where *asked* is wanted."""
        if function is None:
            return FREE if to is None or to[0] in ("x", "v", "p") else None
        for hit in arg.functions:
            t = self._reader.function_value(hit)
            if t is not None and (function[1] is None or len(t[1]) == len(function[1])):
                self._unify(stripped(asked), t, owners, bound)
                return SAME
        return None

    def _place_score(self, expr: Any, to: Type) -> int | None:
        """Whether a *to* can be what ``.name`` or ``[.name]`` stands for."""
        if to is None:
            return FREE
        if expr[0] == "items" and to[0] == "c":
            # A literal is an array first, whatever else can be written as one.
            if to[1] != ARRAY:
                return SAME + 1
            first = expr[1][0] if expr[1] else None
            inside = first is not None and (first[0] == "items" or starts_with_dot(first))
            return self._place_score(first, stripped(to[2][0])) if inside else SAME
        if not starts_with_dot(expr):
            return FREE
        root, called = expr, False
        while root[0] != "dot":
            root, called = root[1], root[0] == "call"
        found = self._reader.has_static(to, root[1], called=called)
        return FREE if found is None else SAME if found else None

    def _keeps_bounds(self, member: MemberInfo, fixed: Any, bound: Bindings) -> bool:
        owner, asks = member.owner, member.decl.bounds
        if asks and not self._program.satisfied(
            member.id, asks, {**fixed, **bound}, self._relate
        ):
            return False
        if owner is None or owner.kind != "impl":
            return True
        asks = owner.fragments[0].decl.bounds
        if not asks:
            return True
        # The same for all members of the extension.
        path, key = self._reader.path, owner.key
        return self._index.answer_in(
            path,
            ("sw extends", key, tuple(fixed.values()), self._relate.rigid, path),
            lambda: self._program.satisfied(key, asks, fixed, self._relate),
            True,
        )

    # -- Which is better ---------------------------------------------------

    def best(self, fits: list[Fit], args: Sequence[Given], *, waits: bool) -> list[Fit]:
        """Those of *fits* no other one is better than."""
        if len(fits) < 2:
            return fits
        fits = self.not_overridden(fits)
        left = [f for f in fits if not any(o is not f and self._better(o, f, args) for o in fits)]
        left = left or fits
        if len(left) > 1:
            left = [f for f in left if ("async" in f.member.decl.mods) == waits] or left
        return left

    @staticmethod
    def not_overridden(fits: list[Fit]) -> list[Fit]:
        """*fits* without a member that a nearer one with the same parameters stands for."""
        kept: list[Fit] = []
        for fit in sorted(fits, key=lambda f: f.hit.depth):
            names = [p.name for p in fit.member.decl.params]
            if not any(
                fit.hit.depth > k.hit.depth
                and names == [p.name for p in k.member.decl.params]
                and all(map(agrees, k.wanted, fit.wanted))
                and ("async" in k.member.decl.mods) == ("async" in fit.member.decl.mods)
                for k in kept
            ):
                kept.append(fit)
        return kept

    def _better(self, a: Fit, b: Fit, args: Sequence[Given]) -> bool:
        if _is_foreign(a) != _is_foreign(b):
            return _is_foreign(b)
        one, two = a.member.decl, b.member.decl
        # A viable preferred candidate can beat an exact match. An unread value
        # or deferred closure may still make that candidate inapplicable.
        if ("_disfavoredOverload" in one.mods) != ("_disfavoredOverload" in two.mods) and all(
            (arg.type is not None and not is_unsure(arg.type))
            or (arg.open is not None and arg.open.expr[0] == "dot")
            for arg in args
        ):
            return "_disfavoredOverload" in two.mods
        won = False
        for i, arg in enumerate(args):
            way = self._nearer(a, b, i, arg)
            if way < 0:
                return False
            won = won or way > 0
        if won:
            return True
        if bool(one.tparams) != bool(two.tparams):
            return not one.tparams
        general = [self._is_of_protocol(f.member) for f in (a, b)]
        if general[0] != general[1]:
            return general[1]
        if a.spread != b.spread:
            return not a.spread
        if a.unfilled != b.unfilled:
            return a.unfilled < b.unfilled
        if len(one.bounds) != len(two.bounds):
            return len(one.bounds) > len(two.bounds)
        limits = self._constraints(a.member), self._constraints(b.member)
        if limits[0] != limits[1]:
            return limits[0] > limits[1]
        return a.hit.depth < b.hit.depth

    def _is_of_protocol(self, member: MemberInfo) -> bool:
        return member.owner is not None and self._program.protocol_of(member.owner.key) is not None

    @staticmethod
    def _constraints(member: MemberInfo) -> int:
        """How much the extension around *member* asks for."""
        owner = member.owner
        return len(owner.fragments[0].decl.bounds) if owner is not None else 0

    def _nearer(self, a: Fit, b: Fit, i: int, arg: Given) -> int:
        """1 where *a* asks for a more specific type of the argument *i*, -1 where it does
        not or nobody can tell."""
        p, q = a.wanted[i], b.wanted[i]
        if p == q:
            return 0
        if p is None or q is None:
            return 0 if arg.type is None else -1
        if agrees(p, q):
            return 0
        if arg.open is not None or arg.functions:
            return (a.scores[i] < b.scores[i]) - (a.scores[i] > b.scores[i])
        if arg.type is None or is_unsure(arg.type):
            return -1
        near, far = a.scores[i], b.scores[i]
        if SAME in (near, far) and near != far:
            return 1 if near == SAME else -1
        up, down = (self._relate.converts(*pair) is not None for pair in ((p, q), (q, p)))
        if up != down:
            return 1 if up else -1
        return (near < far) - (near > far)


def _is_plain(t: Any) -> bool:
    return bool(t[0] == "c" and not t[2])


def _is_certain(t: Any) -> bool:
    """Whether *t* is a literal, or a type without type arguments."""
    return t is not None and not is_unsure(t) and (t[0] in ("l", "x") or _is_plain(t))


def unconverted(fits: Iterable[Fit]) -> list[Fit]:
    return [fit for fit in fits if not fit.converted]


def _is_foreign(fit: Fit) -> bool:
    """Whether another language declares it, so that nobody knows what it takes."""
    return fit.member.place.path.startswith(FOREIGN)


def takes_names(function: Any, count: int) -> bool:
    """Whether a closure with *count* parameters goes as *function*. A tuple may be taken
    apart."""
    params = function[1]
    if params is None or len(params) == count:
        return True
    if len(params) == 1:
        only = params[0]
        return only is None or only[0] in ("v", "p", "x") or (only[0] == "t" and len(only[1]) == count)
    return params == () and count == 0


def _waits(arg: Given, param: Param) -> int | None:
    """How well the closure *arg* goes to *param* as one that waits, or as one that does
    not: that goes for an ``async`` function too, but for a plain one first."""
    if arg.open is None or arg.open.expr[0] != "lambda":
        return SAME
    if not arg.open.expr[4]:
        return SAME + 1 if param.mode == ASYNC else SAME
    ref = param.type
    while ref is not None and ref[0] == "opt":
        ref = ref[1]
    return None if ref is not None and ref[0] == "fn" and param.mode != ASYNC else SAME


def _is_closure(param: Param, named_apart: bool) -> bool:
    """Whether *param* may take a closure behind the parentheses: a type that is only
    named may be an alias of a function. *named_apart*: so may ``Other.Name``, which more
    often is not."""
    ref = param.type
    while ref is not None and ref[0] == "opt":
        ref = ref[1]
    if ref is None or ref[0] == "fn":
        return True
    return ref[0] == "n" and (named_apart or ref[3] is None) and ref[1] not in _NO_CLOSURE


_NO_CLOSURE = frozenset(
    {"Int", "String", "Bool", "Double", "Float", "Character", "Data", "URL", "Substring"}
    | {f"{sign}Int{size}" for sign in ("", "U") for size in ("8", "16", "32", "64")}
)


#: The modes of a parameter that takes any number of arguments.
_SEVERAL = (VARIADIC, REST)


def place(params: Sequence[Param], args: Sequence[Given]) -> list[int] | None:
    """The parameter each argument goes to, None where a label or the count does not fit.
    Arguments stand in the order of the parameters."""
    if len(params) == len(args) and _is_one_by_one(params, args):
        return [*range(len(args))]
    if params and params[0].mode == REST:
        return [0] * len(args)
    listed = [arg for arg in args if arg.mode != TRAILING]
    placed = _place_listed(params, listed)
    if placed is None:
        return None
    at = placed[-1] + 1 if placed else 0
    closures = args[len(listed) :]
    if not closures:
        return placed if all(map(_may_be_left_out, params[at:])) else None
    behind = _place_closures(params, at, closures)
    return placed + behind if behind is not None else None


def _is_one_by_one(params: Sequence[Param], args: Sequence[Given]) -> bool:
    """Whether each of *args* plainly goes to the parameter at its own place."""
    for param, arg in zip(params, args, strict=True):
        if param.name != (arg.label or "_") or param.mode in _SEVERAL or arg.mode == TRAILING:
            return False
    return True


def _place_listed(params: Sequence[Param], listed: Sequence[Given]) -> list[int] | None:
    """The parameters of the arguments between the parentheses."""
    placed: list[int] = []
    at = 0
    for arg in listed:
        if arg.label is None and placed and params[placed[-1]].mode == VARIADIC:
            placed.append(placed[-1])
            continue
        found = _next_named(params, at, arg.label)
        if found is None:
            return None
        placed.append(found)
        at = found + 1
    return placed


def _next_named(params: Sequence[Param], at: int, label: str | None) -> int | None:
    """The first parameter *label* from *at* on, if all before it may be left out."""
    for i in range(at, len(params)):
        if params[i].name == (label or "_"):
            return i
        if not _may_be_left_out(params[i]):
            return None
    return None


def _place_closures(params: Sequence[Param], at: int, closures: Sequence[Given]) -> list[int] | None:
    """The parameters of the *closures* behind the parentheses: the first one goes to the
    first that takes a closure, the others by their labels."""
    for named_apart in (False, True):
        for first in range(at, len(params)):
            if _is_closure(params[first], named_apart):
                placed = _place_labelled(params, first, closures[1:])
                if placed is not None:
                    return placed
            if not _may_be_left_out(params[first]):
                break
    return None


def _place_labelled(params: Sequence[Param], first: int, others: Sequence[Given]) -> list[int] | None:
    placed = [first]
    for other in others:
        found = _next_named(params, placed[-1] + 1, other.label)
        if found is None:
            return None
        placed.append(found)
    return placed if all(map(_may_be_left_out, params[placed[-1] + 1 :])) else None


def _may_be_left_out(param: Param) -> bool:
    return param.default is not None or param.mode == VARIADIC


__all__ = ["MANY", "VOID", "Chooser", "Fit", "Given", "Overloads", "is_optional", "place", "unconverted"]
