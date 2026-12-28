"""Which of several functions a call runs.

Each argument is ranked against each parameter: the same type, a promotion, a conversion,
one that a class supplies, an ellipsis. A function wins where no other is better for any
argument and it is better for one. What is not known decides nothing: two that differ
there leave the call open.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from ...facts import REST, Member
from ...index import MemberInfo, TypeInfo
from ...types import Type, is_open, mentions, parts
from ...values import Hit
from .conditions import conditions_of, exists, kind_of
from .names import (
    FUNCTIONS,
    ON_OBJECT,
    Names,
    bare,
    is_const,
    is_loose,
    is_unseen,
    marked,
    unscoped,
)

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
#: The parameter of an argument that a macro takes. No type the code can name.
_PASTED: Type = ("x", "#pasted", ())

_SMALL = frozenset({"bool", "char", "signed char", "unsigned char", "short", "unsigned short"}
                   | {"char8_t", "char16_t", "char32_t", "wchar_t"})  # fmt: skip
_WHOLE = _SMALL | {"int", "unsigned int", "long", "unsigned long", "long long", "unsigned long long"}
_BROKEN = frozenset({"float", "double", "long double"})
NUMBERS = _WHOLE | _BROKEN
#: ``int64_t`` is a ``long`` here, and a ``long long`` with some compilers.
_WIDENED = frozenset({("float", "double"), ("long long", "long"), ("unsigned long long", "unsigned long")})
#: Classes of the library that no value becomes unasked but by a constructor on record.
_WHOLE_CLASSES = frozenset({"__string", "__view", "vector", "deque", "list", "forward_list"}
                           | {"map", "multimap", "unordered_map", "unordered_multimap"}
                           | {"set", "multiset", "unordered_set", "unordered_multiset"}
                           | {"shared_ptr", "unique_ptr"})  # fmt: skip
#: The texts of Qt, which are no number, and what a ``QString`` becomes unasked.
_QT_TEXTS = frozenset({"?QString", "?QLatin1String"})
_QT_VIEWS = frozenset({"?QStringView", "?QAnyStringView"})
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
    #: Whether it takes so many arguments, but seems to take no such ones.
    guessed: bool = False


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
        if len(fits) > 1:
            # A call that means a deleted one does not compile.
            fits = [f for f in fits if "deleted" not in f.hit.member.decl.mods] or fits
        if len(fits) > 1:
            fits = self._distinct(fits)
            fits = [f for f in fits if self._exists(f, args)] or fits
        if not fits:
            return self._by_count(hits, args, targs, on)
        if len(fits) == 1:
            return Choice(fits[0])
        if any(is_loose(a.type) and not self._alike_at(fits, i) for i, a in enumerate(args or ())):
            # Decided where the template around the call is used.
            return Choice(None, tuple(f.hit.member for f in fits))
        return self._best(fits)

    def _by_count(
        self, hits: Sequence[Hit], args: Sequence[Argument] | None, targs: tuple[Type, ...] | None, on: Type
    ) -> Choice:
        """The one of *hits* that takes so many arguments: what is written compiles, so it is
        meant though none seems to fit."""
        fits = [f for f in (self._fit(h, args, targs, on, False) for h in hits) if f is not None]
        fits = self._distinct(fits) if len(fits) > 1 else fits
        return Choice(fits[0] if len(fits) == 1 else None, tuple(f.hit.member for f in fits), True)

    @staticmethod
    def _alike_at(fits: list[Fit], position: int) -> bool:
        """Whether all of *fits* take the argument at *position* as the same type."""
        wanted = {f.params[position] if position < len(f.params) else None for f in fits}
        return len(wanted) == 1 and None not in wanted

    def takes(self, hit: Hit, args: Sequence[Argument]) -> bool:
        """Whether *hit* surely takes *args*."""
        fit = self._fit(hit, args, None, None)
        return fit is not None and not any(rank in _OPENS for rank in fit.ranks)

    def _exists(self, fit: Fit, args: Sequence[Argument] | None) -> bool:
        """Whether a template can be made for *args*: not where a condition says no, nor where
        what one of the library returns, a type of its argument, is none."""
        member = fit.hit.member
        if member.decl.tparams and _is_constrained(member):
            return exists(member.decl, member.id, fit.bindings, self._kind) is not False
        if not member.library or not member.decl.tparams or any(a.type is None for a in args or ()):
            return True
        ret = self._names.signature(member)[1]
        return ret is None or ret[0] != "p" or self._names.applied(ret, fit.bindings) is not None

    def _is_open(self, fit: Fit) -> bool:
        """Whether nobody can say that the template of *fit* can be made."""
        member = fit.hit.member
        if not member.decl.tparams or not _is_constrained(member):
            return False
        return exists(member.decl, member.id, fit.bindings, self._kind) is None

    def _kind(self, t: Type) -> str | None:
        def is_enum(t: Type) -> bool | None:
            info = self._index.info(t)
            return None if info is None else info.kind == "enum"

        return kind_of(t, is_enum, NUMBERS)

    def _best(self, fits: list[Fit]) -> Choice:
        first = fits[0]
        for fit in fits:
            if self._better(fit, first):
                first = fit
        if all(other is first or self._better(first, other) for other in fits):
            open_ = self._is_open(first)
            return Choice(None, tuple(f.hit.member for f in fits)) if open_ else Choice(first)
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
        bindings = _written(member, targs) if decl.kind in FUNCTIONS else None
        if bindings is None:
            return None
        params, _ = self._names.signature(member)
        if hit.bindings:
            params = tuple(self._names.applied(p, hit.bindings) for p in params)
        ranks: tuple[Rank, ...] = ()
        if on is not None and decl.kind == "method" and "static" not in decl.mods:
            rank = self._object(on, decl.mods)
            if rank is None and typed:
                return None
            ranks = (rank or _OPEN,)
        if args is None:
            return Fit(hit, (*ranks, _OPEN), (None,), bindings)
        ranked = self._ranked(args, params, member, bindings, typed)
        if ranked is None:
            return None
        self._add_defaults(hit, bindings)
        return Fit(hit, (*ranks, *ranked[0]), ranked[1], bindings)

    def _ranked(
        self, args: Sequence[Argument], params: tuple[Type, ...], member: MemberInfo,
        bindings: dict[Any, Type], typed: bool,
    ) -> tuple[tuple[Rank, ...], tuple[Type, ...]] | None:  # fmt: skip
        """How each of *args* goes with its parameter, and that parameter."""
        decl = member.decl
        pasted = self._names.pasted(member)
        if pasted is not None:
            return self._before(*pasted, args, params, member, bindings, typed)
        last = decl.params[-1].mode if decl.params else None
        many = last in (REST, ELLIPSIS)
        if len(args) < _least(decl) or (len(args) > len(params) and not many):
            return None
        owner = member.id if decl.tparams else ""
        fixed = len(params) - (1 if many else 0)
        ranks = self._rank_each(args[:fixed], params, bindings, owner, typed)
        if ranks is None:
            return None
        rest = args[fixed:]
        if not rest:
            return tuple(ranks), params[: len(ranks)]
        if last == ELLIPSIS:
            return (*ranks, *[(ANY, 0, 0)] * len(rest)), (*params[:fixed], *[None] * len(rest))
        more = self._rank_pack(rest, params[-1], bindings, owner, typed)
        return None if more is None else ((*ranks, *more), (*params[:fixed], *[params[-1]] * len(rest)))

    def _rank_each(
        self, args: Sequence[Argument], params: Sequence[Type], bindings: dict[Any, Type],
        owner: str, typed: bool,
    ) -> list[Rank] | None:  # fmt: skip
        """How each of *args* goes with the parameter at its place."""
        ranks = []
        for arg, wanted in zip(args, params, strict=False):
            rank = self._rank(arg, wanted, bindings, owner)
            if rank is None and typed:
                return None
            ranks.append(rank or _OPEN)
        return ranks

    def _rank_pack(
        self, args: Sequence[Argument], wanted: Type, bindings: dict[Any, Type], owner: str, typed: bool
    ) -> list[Rank] | None:
        """How each of *args* goes with the pack *wanted*, which stands for all of them."""
        pack = bare(wanted)
        ranks, held = [], []
        for arg in args:
            own = dict(bindings)
            rank = self._rank(arg, wanted, own, owner)
            if rank is None and typed:
                return None
            ranks.append(rank or _OPEN)
            held.append(own.get(pack))
        if pack is not None and pack[0] == "v":
            bindings.setdefault(pack, ("t", tuple(held), ()))
        return ranks

    def _before(
        self, pasted: int, least: int, args: Sequence[Argument], params: tuple[Type, ...], member: MemberInfo,
        bindings: dict[Any, Type], typed: bool,
    ) -> tuple[tuple[Rank, ...], tuple[Type, ...]] | None:  # fmt: skip
        """The same where the parameter *pasted* is a macro that stands for the rest, *least*
        of them or more."""
        if len(args) < pasted + least:
            return None
        owner = member.id if member.decl.tparams else ""
        ranks = self._rank_each(args[:pasted], params[:pasted], bindings, owner, typed)
        if ranks is None:
            return None
        rest = len(args) - pasted
        return (*ranks, *[_OPEN] * rest), (*params[:pasted], *[_PASTED] * rest)

    def _add_defaults(self, hit: Hit, bindings: dict[Any, Type]) -> None:
        """Give each type parameter that nothing fixes its default."""
        member = hit.member
        for bound in member.decl.bounds:
            if bound.param.startswith("="):
                param = ("v", member.id, bound.param[1:])
                if bindings.get(param) is None:
                    default = self._names.read(bound.type, self._names.outside(member))
                    bindings[param] = self._names.applied(default, {**hit.bindings, **bindings})

    @staticmethod
    def _object(on: Type, mods: tuple[str, ...]) -> Rank | None:
        """How a method with *mods* goes with the object *on*, None for not at all."""
        is_name = on is not None and on[0] == "&" and on[2] == "&"
        if "&&" in mods and is_name:
            return None
        if "&" in mods and not is_name and "const" not in mods:
            return None
        if "const" in mods:
            return _SAME if is_const(on) else (EXACT, 0, 1)
        return None if is_const(on) else _SAME

    # -- One argument ------------------------------------------------------------------

    def _rank(self, arg: Argument, wanted: Type, bindings: dict[Any, Type], owner: str) -> Rank | None:
        """How well *arg* goes with a *wanted*, None for not at all. *owner*: the function
        whose own type parameters are fixed in *bindings*."""
        if wanted is None:
            return _OPEN
        how = wanted[2] if wanted[0] == "&" else ""
        inner = wanted[1] if how else wanted
        target = bare(inner)
        if target is None:
            return _OPEN
        fixed = inner[0] == "k"
        if arg.form in ("list", "lambda", "zero", "null"):
            return self._rank_unnamed(arg, target, how, fixed, bindings, owner)
        if arg.type is not None:
            return self._rank_type(arg.type, target, how, fixed, bindings, owner)
        if target[0] == "v" and target[1] == owner:
            bindings.setdefault(target, None)
        return _OPEN

    def _rank_unnamed(
        self, arg: Argument, target: tuple[Any, ...], how: str, fixed: bool,
        bindings: dict[Any, Type], owner: str,
    ) -> Rank | None:  # fmt: skip
        """The same for an *arg* whose form says more than its type. No ``&`` takes it."""
        if how == "&" and not fixed and target[0] != "v":
            return None
        rank = self._formed(arg, target, bindings, owner)
        return _OPEN_CONST if rank is _OPEN and how == "&" else rank

    def _rank_type(
        self, given: tuple[Any, ...], target: tuple[Any, ...], how: str, fixed: bool,
        bindings: dict[Any, Type], owner: str,
    ) -> Rank | None:  # fmt: skip
        """How a *given* goes with a *target*, which is taken by reference where *how* says
        so, and is *fixed* where that is a ``const`` one."""
        is_name = given[0] == "&" and given[2] == "&"
        constant = is_const(given)
        value = bare(given)
        own = bool(owner) and mentions(target, owner)
        if own:
            rank = self._deduced(target, given, value, how == "&&" and not fixed, bindings, owner)
        else:
            rank = self.converts(value, target)
        if rank is None or not how:
            return rank
        free = own and target[0] == "v"
        if how == "&&":
            return self._bound_by_value(rank, is_name, free and not fixed)
        if fixed:
            return self._bound_by_const(rank, is_name, constant)
        return self._bound(rank, is_name, constant and not free)

    @staticmethod
    def _bound_by_value(rank: Rank, is_name: bool, takes_all: bool) -> Rank | None:
        """*rank* for a ``&&``: it takes no name of the type or of a class under it, but for
        the ``T&&`` of a template, which *takes_all*."""
        named = is_name and (rank[0] == EXACT or (rank[0] == CONVERTED and rank[1]))
        return None if named and not takes_all else rank

    @staticmethod
    def _bound_by_const(rank: Rank, is_name: bool, constant: bool) -> Rank:
        """*rank* for a ``const &``, which takes anything."""
        if rank is _OPEN:
            return rank if is_name else _OPEN_CONST
        # Another function may take it as it is.
        return rank if is_name and constant else (rank[0], rank[1], rank[2] + 1)

    @staticmethod
    def _bound(rank: Rank, is_name: bool, constant: bool) -> Rank | None:
        """*rank* for a ``&`` that is not ``const``: it takes a name of the type or of a
        class under it, and no *constant*."""
        if rank[0] in (PROMOTED, MADE) or (rank[0] == CONVERTED and not rank[1]):
            return None
        return None if constant or not (is_name or rank is _OPEN) else rank

    def _formed(self, arg: Argument, target: Type, bindings: dict[Any, Type], owner: str) -> Rank | None:
        assert target is not None
        if owner and target[0] == "v" and target[1] == owner:
            if arg.form == "list":
                return None
            bindings.setdefault(target, arg.type)
            return _SAME
        if arg.form == "lambda":
            return self._formed_lambda(arg.count, target)
        if arg.form == "list":
            return self._formed_list(arg.count, target)
        if target[0] in ("a", "f"):
            # ``0`` and ``nullptr``.
            return (CONVERTED, 0, 0)
        if arg.form == "zero":
            return self.converts(("x", "int", ()), target)
        return None if is_number(target) else _OPEN

    @staticmethod
    def _formed_lambda(params: int, target: tuple[Any, ...]) -> Rank | None:
        """How a lambda with so many *params* goes with a *target*."""
        if target[0] == "f":
            return None if target[1] is not None and len(target[1]) != params else (MADE, 0, 0)
        return None if target[0] == "a" or is_number(target) else _OPEN

    def _formed_list(self, count: int, target: tuple[Any, ...]) -> Rank | None:
        """How ``{..}`` with *count* values goes with a *target*."""
        if target[0] == "a" or is_number(target):
            return None if count > 1 else _OPEN
        return None if target[0] == "c" and not self._can_be_listed(target, count) else _OPEN


    def _can_be_listed(self, target: Type, count: int) -> bool:
        """Whether a class can be made of a list of *count* values."""
        shape = self._names.shape(target)
        if shape is None or shape.info.library or not count:
            return True
        made = self._names.members(target, ".ctor")
        if not made.hits:
            return True
        return any(
            (_least(h.member.decl) <= count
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
            bindings[target] = given if forwards and given[0] == "&" and given[2] == "&" else value
            return _SAME
        tried = dict(bindings)
        fits = self._names.unify(target, value, tried, owner)
        if fits is False:
            return self._deduced_by_base(target, value, bindings, owner)
        bindings.update(tried)
        return _SAME if fits else _OPEN

    def _deduced_by_base(
        self, target: tuple[Any, ...], value: Type, bindings: dict[Any, Type], owner: str
    ) -> Rank | None:
        """The same where *value* itself is no *target*, but may have a base that is."""
        if value is None or value[0] != "c":
            return _OPEN if value is not None and value[0] == "f" and target[0] in ("a", "f") else None
        chain = self._index.ancestors(value)
        for base, _, depth in chain.chain[1:]:
            tried = dict(bindings)
            if self._names.unify(target, base, tried, owner) is not False:
                bindings.update(tried)
                return (CONVERTED, depth, 0)
        return _OPEN if chain.unseen else None

    def converts(self, a: Type, p: Type) -> Rank | None:
        """How a value of type *a* becomes a *p*, None where it does not."""
        if a is None or p is None:
            return _OPEN
        if a == p:
            return _SAME
        if a[0] in ("v", "p") or p[0] in ("v", "p"):
            return _OPEN
        if p[0] == "a":
            return self._to_pointer(a, p)
        if p[0] == "c":
            return self._to_class(a, p)
        if is_number(p):
            return self._to_number(a, p)
        if p[0] == "x":
            return _to_library(a, p)
        if p[0] == "f":
            return self._to_function(a)
        return _OPEN

    @staticmethod
    def _to_function(a: Type) -> Rank | None:
        """How an *a* becomes a pointer to a function or a ``std::function``."""
        pointed_at = a is not None and a[0] == "a"
        held = bare(a[1]) if a is not None and pointed_at else a
        if held is None or is_number(held):
            return _OPEN if held is None else None
        return None if pointed_at and held[0] in ("c", "a") else _OPEN

    def _to_class(self, a: tuple[Any, ...], p: tuple[Any, ...]) -> Rank | None:
        if a[0] != "c":
            return self._made(a, p)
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
        return _OPEN if seen.unseen else self._made(a, p)

    def _to_pointer(self, a: tuple[Any, ...], p: tuple[Any, ...]) -> Rank | None:
        if a[0] == "c":
            return self._from_class(a, p)
        if a[0] == "f":
            return _OPEN if p[1] is None or p[1][0] == "f" else None
        if a[0] != "a":
            return None if is_number(a) else _OPEN
        given, wanted = bare(a[1]), bare(p[1])
        fixed = is_const(a[1])
        if a[1] is not None and p[1] is not None and fixed and not is_const(p[1]):
            return None
        if given is None or wanted is None:
            return _OPEN
        return self._to_pointee(given, wanted, 0 if fixed == is_const(p[1]) else 1)

    def _to_pointee(self, given: tuple[Any, ...], wanted: tuple[Any, ...], adds: int) -> Rank | None:
        """How a pointer to a *given* becomes one to a *wanted*. *adds*: 1 for a ``const`` more."""
        if given == wanted:
            return (EXACT, 0, adds)
        if wanted == ("x", "void", ()):
            return (CONVERTED, 50, adds)
        if given[0] == "c" and wanted[0] == "c":
            return self._to_base(given, wanted, adds)
        if is_unseen(given) or is_unseen(wanted):
            return _OPEN
        if {given[0], wanted[0]} <= {"c", "a", "f"} or is_number(given) or is_number(wanted):
            return _OPEN if is_open(given) or is_open(wanted) else None
        return _OPEN

    def _to_base(self, given: Type, wanted: tuple[Any, ...], adds: int) -> Rank | None:
        chain = self._index.ancestors(given)
        for base, _, depth in chain.chain:
            if base is not None and base[1] == wanted[1]:
                return (CONVERTED, depth, adds) if base == wanted else _OPEN
        return _OPEN if chain.unseen else None

    def _to_number(self, a: tuple[Any, ...], p: tuple[Any, ...]) -> Rank | None:
        if is_number(a):
            small = (a[1] in _SMALL and p[1] == "int") or (a[1], p[1]) in _WIDENED
            return (PROMOTED if small else CONVERTED, 0, 0)
        if a[0] in ("a", "f"):
            return (CONVERTED, 60, 0) if p[1] == "bool" else None
        if a[0] != "c":
            return None if a[0] == "x" and (a[1] == "void" or a[1] in _QT_TEXTS) else _OPEN
        info = self._index.info(a)
        is_enum = info is not None and info.kind == "enum"
        return _enum_to_number(info, p) if is_enum else self._from_class(a, p)

    def _from_class(self, a: tuple[Any, ...], p: tuple[Any, ...]) -> Rank | None:
        """By an ``operator T()`` of *a*."""
        best: Rank | None = None
        for hit in self._names.members(a, ".conv").hits:
            if "explicit" in hit.member.decl.mods:
                # Only a cast or a condition asks for it.
                continue
            _, ret = self._names.signature(hit.member)
            ret = bare(self._names.applied(ret, hit.bindings))
            if ret is None or is_open(ret) or ret[0] == "v" or is_unseen(ret):
                return _OPEN
            if _gives(ret, p):
                return (MADE, 0, 0)
            if is_number(ret) and is_number(p):
                best = (MADE, 1, 0)
        if best is not None or p[0] == "c":
            return best
        return _OPEN if self._index.ancestors(a).unseen else None

    def _made(self, a: Type, p: tuple[Any, ...]) -> Rank | None:
        """By a constructor of the class *p* that takes an *a*."""

        def compute() -> Rank | None:
            info = self._index.info(p)
            if info is None or info.kind == "enum":
                return None if info is not None else _OPEN
            if info.library and info.name == "function" and self._to_function(a) is None:
                return None
            found = self._names.members(p, ".ctor")
            best: Rank | None = None
            for hit in found.hits:
                rank, sure = self._through(hit, a, p)
                if sure:
                    return rank
                best = best or rank
            if best is None and (found.unseen or info.library) and not self._is_told(a, info):
                return _OPEN
            return best

        # ``False`` stands for no: an answer of None would be worked out again.
        made = self._index.answer(("made", a, p), lambda: compute() or False, False)
        return made or None

    def _is_told(self, a: Type, info: TypeInfo) -> bool:
        """Whether the constructors that are known say all of how an *a* makes *info*."""
        if a is None:
            return False
        if info.library:
            # A type known by its name alone may be the class itself.
            return info.name in _WHOLE_CLASSES and (a[0] != "x" or is_number(a))
        # Constructors are not inherited: only a class could still be one by its bases.
        plain = a[0] == "a" or is_number(a)
        return plain and all(m.decl.kind != "using" for m in self._index.own(info, ".ctor"))

    def _through(self, hit: Hit, a: Type, p: tuple[Any, ...]) -> tuple[Rank | None, bool]:
        """How the constructor *hit* of *p* takes an *a*, and whether that settles it."""
        decl = hit.member.decl
        if "explicit" in decl.mods or "deleted" in decl.mods or _least(decl) > 1 or not decl.params:
            return None, False
        wanted = bare(self._names.applied(self._names.signature(hit.member)[0][0], hit.bindings))
        if decl.tparams:
            return self._may_deduce(wanted, a, hit.member.id), False
        if wanted is None or wanted[0] in ("v", "p"):
            return _OPEN, False
        rank = self._as_class(a, wanted, p) if wanted[0] == "c" else self.converts(a, wanted)
        if rank is not None and rank is not _OPEN and rank[0] <= CONVERTED:
            return (MADE, 0, 0), True
        # A value is converted by one class alone.
        return None if rank is not None and rank[0] == MADE else rank, False

    def _may_deduce(self, wanted: Type, a: Type, owner: str) -> Rank | None:
        """Whether the template *owner* may take an *a* as its *wanted*: what its parameters are
        is read off *a* as it is, or off a base of it."""
        fits = a is None or wanted is None or self._deduced(wanted, a, a, False, {}, owner)
        return _OPEN if fits else None

    def _as_class(self, a: Type, wanted: tuple[Any, ...], p: tuple[Any, ...]) -> Rank | None:
        """How an *a* is the class *wanted* that a constructor of *p* takes: only as it is,
        as a value is converted by one class alone."""
        chain = self._index.ancestors(a).chain if a is not None and a[0] == "c" else ()
        bases = [b.type for b in chain if b.type is not None and b.type[1] == wanted[1]]
        if wanted[1] == p[1] or not bases:
            return None
        if wanted in bases:
            return _SAME
        # ``wstring`` makes no ``string_view``.
        unsure = is_open(wanted) or is_loose(wanted) or any(is_open(b) or is_loose(b) for b in bases)
        return _OPEN if unsure else None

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
        ahead = [f for f in kept if "declared" in f.hit.member.decl.mods] if len(kept) == 2 else []
        if len(ahead) == 1 and self._names.pasted(ahead[0].hit.member) is not None:
            # Its parameters cannot be compared: it declares the one function that is defined.
            defined = kept[kept[0] is ahead[0]]
            alike = bool(defined.hit.member.decl.tparams) == bool(ahead[0].hit.member.decl.tparams)
            return [defined] if alike and "declared" not in defined.hit.member.decl.mods else kept
        return kept

    def _is_same(self, a: Fit, b: Fit) -> bool:
        x, y = a.hit.member, b.hit.member
        if len(x.decl.params) != len(y.decl.params) or len(x.decl.tparams) != len(y.decl.tparams):
            return False
        if ("declared" in x.decl.mods) == ("declared" in y.decl.mods) == False:  # noqa: E712
            return False
        if ON_OBJECT.intersection(x.decl.mods) != ON_OBJECT.intersection(y.decl.mods):
            return False
        mine, theirs = list(conditions_of(x.decl)), list(conditions_of(y.decl))
        # A default is written once: only two conditions say that there are two functions.
        return (not mine or not theirs or mine == theirs) and self._names.takes_the_same(x, y)

    def _better(self, a: Fit, b: Fit) -> bool:
        """Whether *a* is better for one argument, or more special, and *b* for none."""
        left, right = a.ranks, b.ranks
        if len(left) != len(right):
            # A static function beside one that has an object.
            shorter = min(len(left), len(right))
            left, right = left[len(left) - shorter :], right[len(right) - shorter :]
        offset = len(left) - len(a.params)
        ahead = False
        for i, (mine, theirs) in enumerate(zip(left, right, strict=True)):
            if mine in _OPENS or theirs in _OPENS:
                wins = self._beats_open(a, b, i - offset, mine, theirs)
            else:
                wins = self._beats(a, b, i - offset, mine, theirs)
            if wins is False:
                return False
            ahead = ahead or wins is True
        return ahead or _is_more_special(a, b)

    @staticmethod
    def _beats(a: Fit, b: Fit, position: int, mine: Rank, theirs: Rank) -> bool | None:
        """Whether *a* takes the argument at *position* better than *b*, None for as well."""
        if mine == theirs:
            return None
        if mine[:2] == theirs[:2] and position >= 0:
            # Only two references differ in how they bind.
            bound = [f.params[position] for f in (a, b) if position < len(f.params)]
            if any(p is not None and p[0] != "&" for p in bound):
                return None
        return mine < theirs

    @staticmethod
    def _beats_open(a: Fit, b: Fit, position: int, mine: Rank, theirs: Rank) -> bool | None:
        """The same where one of the two is not known."""
        if 0 <= position < min(len(a.params), len(b.params)):
            if _taken_alike(a, b, position):
                return None
            both_open = mine in _OPENS and theirs in _OPENS and mine != theirs
            wanted = bare(a.params[position])
            if both_open and wanted is not None and wanted == bare(b.params[position]):
                return mine is not _OPEN_CONST
        sure = not 0 <= position < len(b.params) or not is_loose(b.params[position])
        return mine not in _OPENS and mine[0] == EXACT and (sure or not mine[2])


def _written(member: MemberInfo, targs: tuple[Type, ...] | None) -> dict[Any, Type] | None:
    """What the written *targs* fix, None where *member* does not take them."""
    if targs is None:
        return {}
    decl = member.decl
    packs, values = marked(decl.bounds, "..."), marked(decl.bounds, "#")
    if not decl.tparams or (len(targs) > len(member.params) and not packs):
        return None
    bindings: dict[Any, Type] = {}
    for param, given in zip(member.params, targs, strict=False):
        assert param is not None
        if param[2] in packs:
            bindings[param] = ("t", targs[len(bindings) :], ())
            break
        if given is not None and not is_unseen(given):
            is_value = given[0] == "x" and given[1].startswith("#")
            if is_value != (param[2] in values) and given[0] not in ("v", "p"):
                return None
        bindings[param] = given
    return bindings


def _enum_to_number(info: TypeInfo, p: tuple[Any, ...]) -> Rank | None:
    """How a value of the enum *info* becomes the number type *p*."""
    if "scoped" in info.mods:
        return None
    kept = p[1] == "int" or (p[1] == "unsigned int" and "sized" in info.mods)
    return (PROMOTED if kept else CONVERTED, 0, 0)


def _to_library(a: tuple[Any, ...], p: tuple[Any, ...]) -> Rank | None:
    """How an *a* becomes the type *p* of a library, of which only the name is known."""
    if a[0] == "x" and a[1] not in NUMBERS and is_open(a) and a[1] == p[1]:
        return _OPEN
    if a[0] == "x" and a[1] == "?QString" and p[1] in _QT_VIEWS:
        return (MADE, 0, 0)
    # Of ``nullptr`` only the word becomes one.
    return None if p[1] in ("void", "va_list", "FILE", "nullptr_t") else _OPEN


def _gives(ret: tuple[Any, ...], p: tuple[Any, ...]) -> bool:
    """Whether a conversion to *ret* gives a *p*."""
    return ret == p or (ret[0] == "a" and p[0] == "a" and bare(ret[1]) == bare(p[1]))


def _taken_alike(a: Fit, b: Fit, position: int) -> bool:
    """Whether *a* and *b* take the argument at *position* as the same type."""
    wanted, other = a.params[position], b.params[position]
    if wanted is None or (wanted != other and is_loose(wanted) and is_loose(other)):
        return _written_alike(a, b, position)
    return wanted == other


def _written_alike(a: Fit, b: Fit, position: int) -> bool:
    """Whether a parameter that nobody can read is written the same in both."""
    refs = [p[min(position, len(p) - 1)].type for p in (f.hit.member.decl.params for f in (a, b)) if p]
    return len(refs) == 2 and refs[0] is not None and unscoped(refs[0]) == unscoped(refs[1])


def _least(decl: Member) -> int:
    """How many arguments a call has to give."""
    return sum(1 for p in decl.params if p.default is None and p.mode is None)


def _is_more_special(a: Fit, b: Fit) -> bool:
    x, y = a.hit.member, b.hit.member
    if bool(x.decl.tparams) != bool(y.decl.tparams):
        return not x.decl.tparams
    if not x.decl.tparams or _is_constrained(x):
        return False
    mine, theirs = sum(map(_detail, a.params)), sum(map(_detail, b.params))
    return mine > theirs if mine != theirs else _takes_the_name(a, b)


def _takes_the_name(a: Fit, b: Fit) -> bool:
    """Whether *a* has a ``T&`` for a name that *b* takes as a ``T&&``, and never the reverse."""
    count = len(a.params)
    if not count or count != len(b.params):
        return False
    ranks = zip(a.ranks[-count:], b.ranks[-count:], strict=True)
    pairs = zip(a.params, b.params, ranks, strict=True)
    apart = {
        (p[2], q[2]) if not any(rank in _OPENS for rank in both) else None
        for p, q, both in pairs
        if p is not None and q is not None and p[0] == q[0] == "&" and p[2] != q[2]
    }
    return apart == {("&", "&&")}


def _detail(t: Type) -> int:
    """How much of a type is written out: the more, the more special a template is."""
    if t is None or t[0] == "v":
        return 0
    return 1 + sum(map(_detail, parts(t)))


def _is_constrained(member: MemberInfo) -> bool:
    """Whether a condition on its type parameters says when *member* exists."""
    if "constrained" in member.decl.mods:
        return True
    if any(
        # ``template <class T, ENABLE_IF(..)>`` reads as a function type.
        b.param[:1] == "#" and b.type is not None and b.type[0] == "fn" and str((b.type[2] or " ")[1]).isupper()
        for b in member.decl.bounds
    ):
        return True
    return any(
        b.param == "?" or (b.param[:1] in "=#" and ("enable_if" in repr(b.type) or "void_t" in repr(b.type)))
        for b in member.decl.bounds
    ) or "enable_if" in repr((member.decl.ret, member.decl.params))

