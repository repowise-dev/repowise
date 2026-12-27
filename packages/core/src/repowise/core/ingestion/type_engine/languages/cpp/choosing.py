"""Which of several functions a call runs.

Each argument is ranked against each parameter: the same type, a promotion, a conversion,
one that a class supplies, an ellipsis. A function wins where no other is better for any
argument and it is better for one. What is not known decides nothing: two that differ
there leave the call open.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from ...facts import REST
from ...index import MemberInfo
from ...types import Type, is_open, mentions, parts
from ...values import Hit
from .names import FUNCTIONS, Names, bare, is_const, is_loose

ELLIPSIS = "ellipsis"

#: How well an argument goes with a parameter: a category, steps to a base, and whether a
#: better binding of a reference was possible.
Rank = tuple[int, int, int]
EXACT, PROMOTED, CONVERTED, MADE, ANY = range(5)
_SAME: Rank = (EXACT, 0, 0)
#: Fits or not, nobody knows.
_OPEN: Rank = (9, 0, 0)
#: The same for a value without a name that a ``const &`` would take: ``&&`` goes first.
_OPEN_CONST: Rank = (9, 0, 1)
_OPENS = (_OPEN, _OPEN_CONST)

_SMALL = frozenset({"bool", "char", "signed char", "unsigned char", "short", "unsigned short"}
                   | {"char8_t", "char16_t", "char32_t", "wchar_t"})  # fmt: skip
_WHOLE = _SMALL | {"int", "unsigned int", "long", "unsigned long", "long long", "unsigned long long"}
_BROKEN = frozenset({"float", "double", "long double"})
NUMBERS = _WHOLE | _BROKEN
#: From this many functions of one name, those that take just what is given go first.
_MANY = 12
#: More that are left are not weighed against each other.
_TOO_MANY = 100


class Argument(NamedTuple):
    type: Type
    #: What it is written as, where that says more than its type: ``zero``, ``null``,
    #: ``list``, ``lambda``.
    form: str = ""
    #: The values of a list, the parameter count of a lambda.
    count: int = 0


class Fit(NamedTuple):
    hit: Hit
    ranks: tuple[Rank, ...]
    #: The parameter each argument goes to, as written.
    params: tuple[Type, ...]
    bindings: Mapping[Any, Type]


class Choice(NamedTuple):
    fit: Fit | None
    #: What is left where nothing decides.
    left: tuple[MemberInfo, ...] = ()


def is_number(t: Type) -> bool:
    return t is not None and t[0] == "x" and t[1] in NUMBERS


class Chooser:
    def __init__(self, names: Names) -> None:
        self._names = names
        self._index = names.index

    def choose(
        self, hits: Sequence[Hit], args: Sequence[Argument] | None, targs: tuple[Type, ...] | None,
        on: Type = None,
    ) -> Choice:  # fmt: skip
        """The function of *hits* that runs with *args*, None for a number nobody knows.
        *on* is the object it is called on."""
        if len(hits) >= _MANY and args is not None:
            if not args and not any(h.bindings for h in hits):
                key = ("chosen", tuple(h.member.id for h in hits), targs, on)
                return self._index.answer(key, lambda: self._choose(hits, args, targs, on), Choice(None))
            if exact := self._taking(hits, args):
                choice = self._choose(exact, args, targs, on)
                if choice.fit is not None and all(rank[0] == EXACT for rank in choice.fit.ranks):
                    return choice
        return self._choose(hits, args, targs, on)

    def _taking(self, hits: Sequence[Hit], args: Sequence[Argument]) -> list[Hit]:
        """Those of *hits* whose parameters have the types of *args*."""

        def compute() -> dict[tuple[Type, ...], list[Hit]]:
            found: dict[tuple[Type, ...], list[Hit]] = {}
            for hit in hits:
                if not hit.member.decl.tparams and not hit.bindings:
                    params = self._names.signature(hit.member)[0]
                    found.setdefault(tuple(map(bare, params)), []).append(hit)
            return found

        given = tuple(bare(a.type) for a in args)
        if None in given or any(a.form for a in args):
            return []
        key = ("taking", tuple(h.member.id for h in hits))
        return self._index.answer(key, compute, {}).get(given, [])

    def _choose(
        self, hits: Sequence[Hit], args: Sequence[Argument] | None, targs: tuple[Type, ...] | None, on: Type
    ) -> Choice:
        fits = [f for f in (self._fit(h, args, targs, on) for h in hits) if f is not None]
        if args is not None and any(is_loose(a.type) for a in args) and len(fits) > 1:
            # Decided where the template around the call is used.
            fits = self._distinct(fits)
            return Choice(fits[0]) if len(fits) == 1 else Choice(None, tuple(f.hit.member for f in fits))
        if len(fits) > 1:
            fits = self._distinct(fits)
        if len(fits) == 1:
            return Choice(fits[0])
        if not fits:
            # What is written compiles: the one function that takes so many is meant.
            counted = [f for f in (self._fit(h, args, targs, on, False) for h in hits) if f is not None]
            counted = self._distinct(counted) if len(counted) > 1 else counted
            return Choice(counted[0] if len(counted) == 1 else None, tuple(f.hit.member for f in counted))
        first = fits[0]
        for fit in fits:
            if self._better(fit, first):
                first = fit
        if all(other is first or self._better(first, other) for other in fits):
            return Choice(first)
        if len(fits) > _TOO_MANY:
            return Choice(None, tuple(f.hit.member for f in fits))
        best = [f for f in fits if not any(o is not f and self._better(o, f) for o in fits)]
        return Choice(None, tuple(f.hit.member for f in best or fits))

    # -- One function ------------------------------------------------------------------

    def _fit(
        self, hit: Hit, args: Sequence[Argument] | None, targs: tuple[Type, ...] | None, on: Type,
        typed: bool = True,
    ) -> Fit | None:  # fmt: skip
        """How *hit* takes *args*, None where it does not. Only their number counts
        where it is not *typed*."""
        member = hit.member
        decl = member.decl
        if decl.kind not in FUNCTIONS or (targs is not None and not decl.tparams):
            return None
        written, _ = self._names.signature(member)
        params = tuple(self._names.applied(p, hit.bindings) for p in written) if hit.bindings else written
        bindings: dict[Any, Type] = {}
        packs = {b.param[3:] for b in decl.bounds if b.param.startswith("...")}
        for param, given in zip(member.params, targs or (), strict=False):
            assert param is not None
            if param[2] in packs:
                bindings[param] = ("t", (targs or ())[len(bindings) :], ())
                break
            bindings[param] = given
        if targs is not None and len(targs) > len(member.params) and not packs:
            return None
        ranks: list[Rank] = []
        if on is not None and decl.kind == "method" and "static" not in decl.mods:
            rank = self._object(on, decl.mods)
            if rank is None and typed:
                return None
            ranks.append(rank or _OPEN)
        if args is None:
            return Fit(hit, (*ranks, _OPEN), (None,), bindings)
        last = decl.params[-1].mode if decl.params else None
        many = last in (REST, ELLIPSIS)
        least = sum(1 for p in decl.params if p.default is None and p.mode is None)
        if len(args) < least or (len(args) > len(params) and not many):
            return None
        used: list[Type] = []
        fixed = len(params) - (1 if many else 0)
        rest: list[Type] = []
        for i, arg in enumerate(args):
            if i >= fixed and last == ELLIPSIS:
                ranks.append((ANY, 0, 0))
                used.append(None)
                continue
            wanted = params[min(i, len(params) - 1)]
            own = dict(bindings) if i >= fixed else bindings
            rank = self._rank(arg, wanted, own, member.id if decl.tparams else "")
            if rank is None:
                if typed:
                    return None
                rank = _OPEN
            if i >= fixed:
                pack = bare(wanted)
                rest.append(own.get(pack) if pack is not None and pack[0] == "v" else None)
            ranks.append(rank)
            used.append(wanted)
        if last == REST and rest and (pack := bare(params[-1])) is not None and pack[0] == "v":
            bindings.setdefault(pack, ("t", tuple(rest), ()))
        for bound in decl.bounds:
            # A parameter nothing fixes has its default.
            if bound.param.startswith("="):
                own_param = ("v", member.id, bound.param[1:])
                if bindings.get(own_param) is None:
                    default = self._names.read(bound.type, self._names.outside(member))
                    bindings[own_param] = self._names.applied(default, {**hit.bindings, **bindings})
        return Fit(hit, tuple(ranks), tuple(used), bindings)

    @staticmethod
    def _object(on: Type, mods: tuple[str, ...]) -> Rank | None:
        """How a method with *mods* goes with the object *on*, None for not at all."""
        if "const" in mods:
            return _SAME if is_const(on) else (EXACT, 0, 1)
        return None if is_const(on) else _SAME

    # -- One argument ------------------------------------------------------------------

    def _rank(self, arg: Argument, wanted: Type, bindings: dict[Any, Type], owner: str) -> Rank | None:
        """How well *arg* goes with a *wanted*, None for not at all. *owner*: the function
        whose own type parameters are fixed in *bindings*."""
        if wanted is None:
            return _OPEN
        how = wanted[2] if wanted[0] == "r" else ""
        inner = wanted[1] if how else wanted
        fixed = inner is not None and inner[0] == "k"
        target = bare(inner)
        if target is None:
            return _OPEN
        if arg.form in ("list", "lambda", "zero", "null"):
            if how == "&" and not fixed and target[0] != "v":
                return None
            rank = self._formed(arg, target, bindings, owner)
            return _OPEN_CONST if rank is _OPEN and how == "&" else rank
        given = arg.type
        if given is None:
            if target[0] == "v" and target[1] == owner:
                bindings.setdefault(target, None)
            return _OPEN
        is_name = given[0] == "r" and given[2] == "&"
        constant = is_const(given)
        value = bare(given)
        own = owner and mentions(target, owner)
        if own:
            rank = self._deduced(target, given, value, how == "&&" and not fixed, bindings, owner)
        else:
            rank = self.converts(value, target)
        if rank is None:
            return None
        if how == "&" and not fixed:
            if rank[0] in (PROMOTED, MADE) or (rank[0] == CONVERTED and not rank[1]):
                return None
            if constant and not (own and target[0] == "v"):
                return None
            if not is_name and rank is not _OPEN:
                return None
        elif how == "&" and rank is _OPEN and not is_name:
            return _OPEN_CONST
        elif how == "&&" and not (own and target[0] == "v"):
            if is_name and (rank[0] == EXACT or (rank[0] == CONVERTED and rank[1])):
                return None
        elif how == "&" and rank is not _OPEN and not (is_name and constant):
            # Another function may take it as it is.
            rank = (rank[0], rank[1], rank[2] + 1)
        return rank

    def _formed(self, arg: Argument, target: Type, bindings: dict[Any, Type], owner: str) -> Rank | None:
        assert target is not None
        if owner and target[0] == "v" and target[1] == owner:
            if arg.form == "list":
                return None
            bindings.setdefault(target, arg.type)
            return _SAME
        if arg.form == "null":
            return (CONVERTED, 0, 0) if target[0] in ("a", "f") else self._takes_pointer(target)
        if arg.form == "zero":
            if target[0] in ("a", "f"):
                return (CONVERTED, 0, 0)
            return self.converts(("x", "int", ()), target)
        if arg.form == "lambda":
            if target[0] in ("a", "x") and (target[0] == "a" or target[1] in NUMBERS):
                return None
            if target[0] == "f" and target[1] is not None and len(target[1]) != arg.count:
                return None
            return (MADE, 0, 0) if target[0] == "f" else _OPEN
        if target[0] == "a" or is_number(target):
            return None if arg.count > 1 else _OPEN
        if target[0] == "c" and not self._can_be_listed(target, arg.count):
            return None
        return _OPEN

    @staticmethod
    def _takes_pointer(target: tuple[Any, ...]) -> Rank | None:
        return None if is_number(target) else _OPEN

    def _can_be_listed(self, target: Type, count: int) -> bool:
        """Whether a class can be made of a list of *count* values."""
        shape = self._names.shape(target)
        if shape is None or shape.info.library or not count:
            return True
        made = self._names.members(target, ".ctor")
        if not made.hits:
            return True
        return any(
            (sum(1 for p in h.member.decl.params if p.default is None and p.mode is None) <= count
            and (count <= len(h.member.decl.params) or any(p.mode for p in h.member.decl.params)))
            or any("initializer_list" in repr(p.type) for p in h.member.decl.params)
            for h in made.hits
        )

    def _deduced(
        self, target: Type, given: Type, value: Type, forwards: bool, bindings: dict[Any, Type], owner: str
    ) -> Rank | None:
        assert target is not None and given is not None
        if target[0] == "v":
            if bindings.get(target) is not None:
                same = bindings[target] == value or bare(bindings[target]) == value
                return _SAME if same else self.converts(value, bare(bindings[target]))
            bindings[target] = given if forwards and given[0] == "r" and given[2] == "&" else value
            return _SAME
        tried = dict(bindings)
        fits = self._names.unify(target, value, tried, owner)
        if fits is not False:
            bindings.update(tried)
            return _SAME if fits else _OPEN
        if value is not None and value[0] == "c":
            chain = self._index.ancestors(value)
            for base, _, depth in chain.chain[1:]:
                tried = dict(bindings)
                if self._names.unify(target, base, tried, owner) is not False:
                    bindings.update(tried)
                    return (CONVERTED, depth, 0)
            return _OPEN if chain.unseen else None
        if value is not None and value[0] == "f" and target[0] in ("a", "f"):
            return _OPEN
        return None

    def converts(self, a: Type, p: Type) -> Rank | None:
        """How a value of type *a* becomes a *p*, None where it does not."""
        if a is None or p is None:
            return _OPEN
        if a == p:
            return _SAME
        if p[0] == "v" or a[0] in ("v", "p") or p[0] == "p":
            return _OPEN
        if p[0] == "a":
            return self._to_pointer(a, p)
        if is_number(p):
            return self._to_number(a, p)
        if p[0] == "x":
            if a[0] == "x" and a[1] not in NUMBERS and is_open(a) and a[1] == p[1]:
                return _OPEN
            return None if p[1] in ("void", "va_list", "FILE") else _OPEN
        if p[0] == "f":
            return _OPEN if a[0] in ("f", "c", "x", "a") and not is_number(a) else None
        if p[0] != "c":
            return _OPEN
        if a[0] == "c":
            seen = self._index.ancestors(a)
            for base, _, depth in seen.chain:
                if base is not None and base[1] == p[1]:
                    if base == p:
                        return (CONVERTED, depth, 0) if depth else _SAME
                    if is_open(base) or is_open(p) or is_loose(base) or is_loose(p):
                        return _OPEN
                    break
            by_class = self._from_class(a, p)
            if by_class is not None:
                return by_class
            if seen.unseen:
                return _OPEN
        return self._made(a, p)

    def _to_pointer(self, a: tuple[Any, ...], p: tuple[Any, ...]) -> Rank | None:
        if a[0] == "c":
            return self._from_class(a, p)
        if a[0] == "f":
            return _OPEN if p[1] is None or p[1][0] == "f" else None
        if a[0] != "a":
            return None if is_number(a) else _OPEN
        given, wanted = a[1], p[1]
        if given is None or wanted is None:
            return _OPEN
        loses = is_const(given) and not is_const(wanted)
        adds = 0 if is_const(given) == is_const(wanted) else 1
        given, wanted = bare(given), bare(wanted)
        if loses or given is None or wanted is None:
            return None if loses else _OPEN
        if given == wanted:
            return (EXACT, 0, adds)
        if wanted == ("x", "void", ()):
            return (CONVERTED, 50, adds)
        if given[0] == "c" and wanted[0] == "c":
            chain = self._index.ancestors(given)
            for base, _, depth in chain.chain:
                if base is not None and base[1] == wanted[1]:
                    return (CONVERTED, depth, adds) if base == wanted else _OPEN
            return _OPEN if chain.unseen else None
        if {given[0], wanted[0]} <= {"c", "a", "f"} or is_number(given) or is_number(wanted):
            return _OPEN if is_open(given) or is_open(wanted) else None
        return _OPEN

    def _to_number(self, a: tuple[Any, ...], p: tuple[Any, ...]) -> Rank | None:
        if is_number(a):
            if (a[1] in _SMALL and p[1] == "int") or (a[1], p[1]) == ("float", "double"):
                return (PROMOTED, 0, 0)
            return (CONVERTED, 0, 0)
        if a[0] in ("a", "f"):
            return (CONVERTED, 60, 0) if p[1] == "bool" else None
        if a[0] == "c":
            info = self._index.info(a)
            if info is not None and info.kind == "enum":
                if "scoped" in info.mods:
                    return None
                return (PROMOTED if p[1] in ("int", "unsigned int") else CONVERTED, 0, 0)
            return self._from_class(a, p)
        return None if a == ("x", "void", ()) else _OPEN

    def _from_class(self, a: tuple[Any, ...], p: tuple[Any, ...]) -> Rank | None:
        """By an ``operator T()`` of *a*."""
        found = self._names.members(a, ".conv")
        for hit in found.hits:
            _, ret = self._names.signature(hit.member)
            ret = bare(self._names.applied(ret, hit.bindings))
            if ret is None or is_open(ret) or ret[0] == "v":
                return _OPEN
            if ret == p or (is_number(ret) and is_number(p)) or (ret[0] == "a" and p[0] == "a" and bare(ret[1]) == bare(p[1])):
                return (MADE, 0, 0)
        if p[0] == "c":
            return None
        return _OPEN if self._index.ancestors(a).unseen else None

    def _made(self, a: Type, p: tuple[Any, ...]) -> Rank | None:
        """By a constructor of the class *p* that takes an *a*."""

        def compute() -> Rank | None:
            info = self._index.info(p)
            if info is None or info.kind == "enum":
                return None if info is not None else _OPEN
            found = self._names.members(p, ".ctor")
            best: Rank | None = None
            for hit in found.hits:
                decl = hit.member.decl
                least = sum(1 for d in decl.params if d.default is None and d.mode is None)
                if "explicit" in decl.mods or "deleted" in decl.mods or least > 1 or not decl.params:
                    continue
                if decl.tparams:
                    best = best or _OPEN
                    continue
                wanted = bare(self._names.applied(self._names.signature(hit.member)[0][0], hit.bindings))
                if wanted is None or wanted[0] in ("v", "p"):
                    best = best or _OPEN
                    continue
                if wanted[0] == "c":
                    chain = self._index.ancestors(a).chain if a is not None and a[0] == "c" else ()
                    if wanted[1] != p[1] and any(b.type is not None and b.type[1] == wanted[1] for b in chain):
                        return (MADE, 0, 0)
                    continue
                rank = self.converts(a, wanted)
                if rank is not None and rank is not _OPEN and rank[0] <= CONVERTED:
                    return (MADE, 0, 0)
                best = best or rank
            if best is None and (found.unseen or info.library):
                return _OPEN
            return best

        # ``False`` stands for no: an answer of None would be worked out again.
        made = self._index.answer(("made", a, p), lambda: compute() or False, False)
        return made or None

    # -- Two functions -------------------------------------------------------------------

    def _distinct(self, fits: list[Fit]) -> list[Fit]:
        """*fits* without a declaration of a function another of them is."""
        if len(fits) < _MANY:
            return self._apart(fits)
        # Asked again for each call with an argument nobody can type.
        key = ("distinct", tuple(f.hit.member.id for f in fits))
        apart = self._index.answer(key, lambda: {f.hit.member.id for f in self._apart(fits)}, set())
        return [f for f in fits if f.hit.member.id in apart]

    def _apart(self, fits: list[Fit]) -> list[Fit]:
        kept: list[Fit] = []
        for fit in fits:
            for i, other in enumerate(kept):
                if self._is_same(fit, other):
                    if "declared" in other.hit.member.decl.mods:
                        kept[i] = fit
                    break
            else:
                kept.append(fit)
        return kept

    def _is_same(self, a: Fit, b: Fit) -> bool:
        x, y = a.hit.member, b.hit.member
        if len(x.decl.params) != len(y.decl.params) or len(x.decl.tparams) != len(y.decl.tparams):
            return False
        if ("declared" in x.decl.mods) == ("declared" in y.decl.mods) == False:  # noqa: E712
            return False
        if ("const" in x.decl.mods) != ("const" in y.decl.mods):
            return False
        return self._names.takes_the_same(x, y)

    def _better(self, a: Fit, b: Fit) -> bool:
        ahead = False
        if len(a.ranks) != len(b.ranks):
            # A static function beside one that has an object.
            shorter = min(len(a.ranks), len(b.ranks))
            left, right = a.ranks[-shorter:] if shorter else (), b.ranks[-shorter:] if shorter else ()
        else:
            left, right = a.ranks, b.ranks
        offset = len(left) - len(a.params)
        for i, (mine, theirs) in enumerate(zip(left, right, strict=True)):
            if mine == theirs and mine not in _OPENS:
                continue
            position = i - offset
            if mine not in _OPENS and theirs not in _OPENS and mine[:2] == theirs[:2] and position >= 0:
                # Only two references differ in how they bind.
                bound = [f.params[position] for f in (a, b) if position < len(f.params)]
                if any(p is not None and p[0] != "r" for p in bound):
                    continue
            if mine in _OPENS or theirs in _OPENS:
                same = (
                    0 <= position < min(len(a.params), len(b.params))
                    and a.params[position] is not None
                    and a.params[position] == b.params[position]
                )
                if same:
                    continue
                if mine in _OPENS and theirs in _OPENS and mine != theirs:
                    left_, right_ = a.params[position], b.params[position]
                    if bare(left_) is not None and bare(left_) == bare(right_):
                        if mine is _OPEN_CONST:
                            return False
                        ahead = True
                        continue
                sure = position >= len(b.params) or not is_loose(b.params[position])
                if mine not in _OPENS and mine[0] == EXACT and (sure or not mine[2]):
                    ahead = True
                    continue
                return False
            if mine > theirs:
                return False
            ahead = True
        if ahead:
            return True
        x, y = a.hit.member, b.hit.member
        if bool(x.decl.tparams) != bool(y.decl.tparams):
            return not x.decl.tparams
        if x.decl.tparams:
            if _is_constrained(x) or _is_constrained(y):
                return False
            mine_, theirs_ = (sum(map(_detail, f.params)) for f in (a, b))
            return mine_ > theirs_
        return False


def _detail(t: Type) -> int:
    """How much of a type is written out: the more, the more special a template is."""
    if t is None or t[0] == "v":
        return 0
    return 1 + sum(map(_detail, parts(t)))


def _is_constrained(member: MemberInfo) -> bool:
    """Whether a condition on its type parameters says when *member* exists."""
    if "constrained" in member.decl.mods:
        return True
    return any(
        b.param == "?" or (b.param[:1] in "=#" and ("enable_if" in repr(b.type) or "void_t" in repr(b.type)))
        for b in member.decl.bounds
    ) or "enable_if" in repr((member.decl.ret, member.decl.params))

