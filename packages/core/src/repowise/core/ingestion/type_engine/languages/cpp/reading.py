"""One body, read once: what each expression is, and what each name called in it runs.

A type keeps its ``const`` and its reference (``("k", T)``, ``("&", T, "&")``), as both
choose between functions. A pointer and an array are ``("a", T)``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from pathlib import PurePosixPath
from typing import Any

from ...evaluate import MAX_DEPTH, MAX_STEPS, OUTSIDE, Answer, LimitError
from ...facts import Body, Bound, Expr, TRef
from ...frontend import Place
from ...index import Index, MemberInfo, TypeInfo
from ...reads import PAIRED
from ...types import NULL, Type, erase
from ...values import Hit
from .choosing import Argument, Choice, Chooser, is_number
from .names import (
    FUNCTIONS,
    GLOBAL,
    TYPES,
    VALUES,
    Names,
    bare,
    deduced,
    element,
    is_const,
    is_loose,
    is_unseen,
    lvalue,
    pointed,
)

#: Runs a known declaration that the graph has no node for.
_NO_SYMBOL = Answer(unknown="no_symbol", closed=True)
#: A value that is called: which function it holds is not known.
_HELD = Answer(unknown="value")
_UNKNOWN = Answer(unknown="receiver")
_NOT_FOUND = Answer(unknown="name")

BOOL: Type = ("x", "bool", ())
INT: Type = ("x", "int", ())
_TRUTH = frozenset({"==", "!=", "<", ">", "<=", ">=", "&&", "||", "and", "or"})
_ORDER = ("int", "unsigned int", "long", "unsigned long", "long long", "unsigned long long")
_ORDER += ("float", "double", "long double")
#: What GoogleMock is told a method of a mock by, written as the second argument.
_MOCKING = frozenset({"EXPECT_CALL", "ON_CALL"})
#: More steps than this through ``operator->`` and the type is given up.
_MAX_ARROWS = 8


class CppReader:
    def __init__(self, index: Index, names: Names, chooser: Chooser, member: MemberInfo | None) -> None:
        self._index = index
        self._names = names
        self._chooser = chooser
        self._member = member
        self._answers: dict[int, Answer] = {}
        #: Where each site is, as its byte and its line.
        self._sites: Sequence[tuple[int, int]] = ()
        self._scopes: list[dict[str, Any]] = [{}]
        self._this: Type = None
        #: The class whose members a macro makes the body see.
        self._fixture: Type = None
        #: What the function and each lambda around return.
        self._returned: list[list[Type]] = [[]]
        self._read_types: dict[TRef, Type] = {}
        self._steps = self._depth = 0
        self._at: Place = names.outside(member) if member is not None else Place("")

    def walk(self, body: Body) -> dict[int, Answer]:
        member = self._member
        assert member is not None
        self._sites = body.sites
        if body.root is not None:
            try:
                self._enter(member)
                self._read(body.root)
            except LimitError:
                pass
        missing = Answer(unknown="limit" if self._steps > MAX_STEPS else "not_read")
        return {site: self._answers.get(site, missing) for site in range(len(body.sites))}

    def value(self, expr: Expr, at: Place, variables: Mapping[str, Type]) -> Type:
        """What *expr* is at *at*, outside any body."""
        self._at = at
        self._scopes[0].update({name: lvalue(t) for name, t in variables.items()})
        self._this = self._object(())
        try:
            return self._read(expr)
        except LimitError:
            return None

    def _object(self, mods: tuple[str, ...]) -> Type:
        """What ``this`` is."""
        around = next(iter(self._names.classes(self._at)), None)
        if around is None:
            return None
        return ("a", ("k", around) if "const" in mods else around)

    def _enter(self, member: MemberInfo) -> None:
        params, _ = self._names.signature(member)
        for param, t in zip(member.decl.params, params, strict=True):
            if param.name:
                self._scopes[0][param.name] = lvalue(None if param.mode is not None else t)
        self._this = self._object(member.decl.mods)
        if self._this is None:
            first = self._made_part_of(member, params)
            if first is not None and first[0] == "c":
                self._fixture, self._this = first, ("a", first)
                info = self._index.info(first)
                if info is not None:
                    # What the class calls by a short name is called that here too.
                    self._at = replace(self._at, owner=info)

    def _made_part_of(self, member: MemberInfo, params: tuple[Type, ...]) -> Type:
        """The class that a macro in front of the body, as ``TEST_F(Fixture, name)``, derives
        the one around it from."""
        for bound in member.decl.bounds:
            if bound.param == "this":
                return self._names.read(bound.type, self._at)
        return bare(params[0]) if "unread" in member.decl.mods and params else None

    # -- Scopes ----------------------------------------------------------------------

    def _find(self, name: str) -> tuple[bool, Any]:
        for scope in reversed(self._scopes):
            if name in scope:
                return True, scope[name]
        return False, None

    def _bind(self, name: str, t: Any) -> None:
        self._scopes[-1][name] = t

    def _names_type(self, name: str, t: Type) -> None:
        """Let the body call *t* by *name* from here on."""
        self._at = replace(self._at, params={**self._at.params, name: t})
        self._read_types = {}

    def _type(self, ref: TRef) -> Type:
        if ref is None:
            return None
        if ref not in self._read_types:
            self._read_types[ref] = self._names.read(ref, self._at)
        return self._read_types[ref]

    # -- Reading ---------------------------------------------------------------------

    def _read(self, expr: Expr) -> Type:
        if expr is None:
            return None
        self._steps += 1
        if self._steps > MAX_STEPS:
            raise LimitError
        if self._depth >= MAX_DEPTH:
            return None
        self._depth += 1
        try:
            return _FORMS[expr[0]](self, expr)  # type: ignore[no-any-return]
        finally:
            self._depth -= 1

    def _each(self, exprs: Iterable[Expr]) -> None:
        for expr in exprs:
            self._read(expr)

    def _lit(self, expr: Any) -> Type:
        return ("x", expr[1], ())

    def _zero(self, _expr: Any) -> Type:
        return INT

    def _str(self, expr: Any) -> Type:
        return ("a", ("k", ("x", expr[1], ())))

    def _null(self, _expr: Any) -> Type:
        return NULL

    def _here(self, _expr: Any) -> Type:
        return self._this

    def _seq(self, expr: Any) -> Type:
        self._each(expr[1])
        return None

    def _last(self, expr: Any) -> Type:
        t = None
        for one in expr[1]:
            t = self._read(one)
        return t

    def _block(self, expr: Any) -> Type:
        at, types = self._at, self._read_types
        self._scopes.append({})
        t = None
        for one in expr[1]:
            t = self._read(one)
        self._scopes.pop()
        if self._at is not at:
            self._at, self._read_types = at, types
        return t

    def _pack(self, expr: Any) -> Type:
        self._read(expr[1])
        return None

    def _list(self, expr: Any) -> Type:
        self._each(expr[1])
        return None

    def _return(self, expr: Any) -> Type:
        self._returned[-1].append(bare(self._read(expr[1])))
        return None

    def _cast(self, expr: Any) -> Type:
        self._read(expr[2])
        return self._type(expr[1])

    def _cond(self, expr: Any) -> Type:
        _, arms, other = expr
        given = []
        for test, then in arms:
            self._read(test)
            given.append(self._read(then))
        t = self._read(other)
        plain = other is not None and other[0] in ("zero", "str")
        for one in reversed(given):
            t, plain = self._either(one, t, plain), False
        return t

    def _either(self, first: Type, second: Type, plain: bool) -> Type:
        """What ``x ? first : second`` is. *plain*: the second is a zero or a text."""
        if first == NULL:
            return second
        if second is None or second == NULL or bare(first) == bare(second):
            return first
        if is_number(bare(first)) and is_number(bare(second)):
            return self._arithmetic(bare(first), bare(second))
        for one, other in ((first, second), (second, first)):
            if self._leads_to(pointed(one), pointed(other)):
                return other
        return first if plain else None

    def _leads_to(self, t: Type, base: Type) -> bool:
        """Whether *base* is a class under *t*."""
        t, base = bare(t), bare(base)
        if t is None or base is None or t[0] != "c" or base[0] != "c":
            return False
        return any(a.type == base for a in self._index.ancestors(t).chain)

    def _assign(self, expr: Any) -> Type:
        target = self._read(expr[2])
        given = self._read(expr[3])
        name = f"operator{expr[1]}"
        if expr[1] != "=" and self._names.members(bare(target), name).hits:
            return self._operated(name, target, (given,))
        return target

    # -- Operators -------------------------------------------------------------------

    def _un(self, expr: Any) -> Type:
        op = expr[1]
        t = self._read(expr[2])
        if op == "&":
            return self._address(t)
        if op == "*":
            return self._target(t)
        value = bare(t)
        if op == "!" or (op == "not" and not is_unseen(value)):
            return self._truth("!", t, ())
        if is_unseen(value):
            return None
        if value is None or value[0] != "c":
            return t if op in ("++", "--") else value
        return self._operated(f"operator{op}", t, ()) or self._promoted(value)

    def _address(self, t: Type) -> Type:
        """What ``&`` in front of a *t* gives."""
        if t is None or t[0] == "f":
            return t
        if self._names.members(bare(t), "operator&").hits:
            return self._operated("operator&", t, ())
        return ("a", t[1] if t[0] == "&" else t)

    def _target(self, t: Type) -> Type:
        """What ``*`` in front of a *t* gives."""
        value = bare(t)
        if value is None:
            return None
        if is_unseen(value):
            return lvalue(value[2][0]) if value[2] else None
        if value[0] == "a":
            return lvalue(value[1])
        if value[0] == "f":
            return value
        return self._operated("operator*", t, ()) if value[0] == "c" else None

    def _bin(self, expr: Any) -> Type:
        left = self._read(expr[1])
        for op, operand in expr[2]:
            right = self._read(operand)
            left = self._result(op, left, right)
        return left

    def _result(self, op: str, left: Type, right: Type) -> Type:
        a, b = bare(left), bare(right)
        if op in _TRUTH:
            return self._truth(op, left, (right,))
        for one in (a, b):
            if one is not None and one[0] in ("v", "p"):
                # Not known before the template is used, as the operand is not.
                return one
        if (a is None or a[0] != "c") and (b is None or b[0] != "c"):
            return self._plain_result(op, a, b)
        found = self._operated(f"operator{op}", left, (right,))
        a, b = self._promoted(a), self._promoted(b)
        return found if found is not None or a is None or b is None else self._arithmetic(a, b)

    def _plain_result(self, op: str, a: Type, b: Type) -> Type:
        """The same for two operands that are no classes."""
        if a is None or b is None or is_unseen(a) or is_unseen(b):
            return None
        if a[0] == "a":
            return ("x", "long", ()) if b[0] == "a" else a
        if b[0] == "a":
            return b
        if op in ("<<", ">>"):
            return self._arithmetic(a, INT) if is_number(a) else None
        return self._arithmetic(a, b)

    def _promoted(self, t: Type) -> Type:
        """The number that *t* is in arithmetic, None where it is none: a plain ``enum``
        reads as an ``int``."""
        info = self._index.info(t) if t is not None and t[0] == "c" else None
        if info is not None and info.kind == "enum" and not {"scoped", "sized"} & set(info.mods):
            return INT
        return t if is_number(t) else None

    def _truth(self, op: str, on: Type, others: tuple[Type, ...]) -> Type:
        """What a comparison gives: ``bool``, but where the repo says otherwise."""
        op = {"and": "&&", "or": "||"}.get(op, op)
        name = f"operator{op}"
        kinds = {None if (t := bare(one)) is None or is_unseen(t) else t[0] for one in (on, *others)}
        found = self._operated(name, on, others) if "c" in kinds and kinds.isdisjoint("vp") else None
        if found is not None or kinds <= {"x", "a"}:
            return found or BOOL
        return BOOL if self._index.answer(("truth", name), lambda: self._gives_truth(name), False) else None

    def _gives_truth(self, name: str) -> bool:
        """Whether each operator *name* of the repo returns a ``bool``."""
        returned = [m.decl.ret for i in self._index.declaring(name) for m in self._index.own(i, name)]
        return all(ref == ("prim", "bool") for ref in returned)

    @staticmethod
    def _arithmetic(a: Type, b: Type) -> Type:
        if not is_number(a) or not is_number(b):
            return None
        assert a is not None and b is not None
        ranks = [_ORDER.index(t[1]) if t[1] in _ORDER else 0 for t in (a, b)]
        return ("x", _ORDER[max(ranks)], ())

    def _operated(self, name: str, on: Type, others: tuple[Type, ...]) -> Type:
        """What an operator that a class defines gives. It is no call of a name."""
        a = bare(on)
        key = ("operated", self._at.path, name, on, others)

        def compute() -> Type:
            if a is not None and a[0] == "c":
                found = self._names.members(a, name)
                if found.hits:
                    choice = self._chooser.choose(found.hits, [Argument(t) for t in others], None, on)
                    if choice.fit is not None:
                        return self._given(choice)
                    if choice.left:
                        return self._agreed(choice.left, found.hits)
            args = [Argument(t) for t in (on, *others)]
            hits = self._beside(name, args, ())
            beside = {h.member.id for h in hits}
            found = self._names.lookup(name, self._at, VALUES)
            hits += tuple(h for h in found.hits if h.member.id not in beside)
            if None not in map(self._promoted, map(bare, (on, *others))):
                # Numbers and enums have the operators of the language, too.
                hits = tuple(h for h in hits if self._chooser.takes(h, args))
            return self._given(self._chooser.choose(hits, args, None)) if hits else None

        return self._index.answer_in(self._at.path, key, compute, None)

    def _agreed(self, left: Sequence[MemberInfo], hits: Sequence[Hit]) -> Type:
        """What all functions that are left return."""
        fixed = {id(h.member): h.bindings for h in hits}
        found = {
            self._names.applied(self._names.signature(m)[1], fixed.get(id(m), {})) for m in left
        }
        plain = {bare(t) for t in found}
        if len(plain) != 1:
            return None
        return next(iter(found)) if len(found) == 1 else next(iter(plain))

    def _item(self, expr: Any) -> Type:
        t = self._read(expr[1])
        args = self._arguments(expr[2])
        value = bare(t)
        if value is None:
            return None
        if value[0] == "a":
            return lvalue(value[1])
        if value[0] == "c":
            return self._operated("operator[]", t, tuple(a.type for a in args))
        return lvalue(element(value))

    # -- Declarations ----------------------------------------------------------------

    def _var(self, expr: Any) -> Type:
        _, name, ref, init, site = expr
        written = self._type(ref) if ref is not None and not _has_auto(ref) else None
        if init is not None:
            if init[0] == "=":
                value = self._read(init[1][0])
                if ref is not None and _has_auto(ref):
                    written = deduced(ref, value)
            elif ref is not None and _has_auto(ref):
                args = self._arguments(init[1])
                written = deduced(ref, args[0].type if len(args) == 1 else None)
            else:
                self._construct(ref, written, init[1], site, init[0] == "{")
        self._bind(name, lvalue(written))
        return None

    def _bindings(self, expr: Any) -> Type:
        _, names, _, value = expr
        self._take_apart(names, self._read(value))
        return None

    def _take_apart(self, names: tuple[str, ...], value: Type) -> None:
        t = bare(value)
        held: Sequence[Type] = ()
        if t is not None and t[0] == "a":
            held = [t[1]] * len(names)
        elif t is not None and t[0] == "c":
            held = self._parts_held(t, len(names))
        if len(held) != len(names):
            held = [None] * len(names)
        for name, one in zip(names, held, strict=True):
            self._bind(name, lvalue(one))

    def _parts_held(self, t: tuple[Any, ...], count: int) -> Sequence[Type]:
        """The types of the *count* parts of an object of the class *t*, empty where it has not
        that many."""
        shape = self._names.shape(t)
        if shape is None:
            return ()
        if shape.info.library and shape.info.name == "tuple":
            given = t[2][0] if t[2] else None
            return given[1] if given is not None and given[0] == "t" else ()
        members = shape.info.fragments[0].decl.members
        fields = [m.name for m in members if m.kind == "field" and "static" not in m.mods]
        if len(fields) != count:
            return ()
        return [self._names.held(self._names.members(t, name).hits) for name in fields]

    def _range(self, expr: Any) -> Type:
        _, variable, over, body = expr
        t = self._read(over)
        element = self._element(t)
        self._scopes.append({})
        if variable is not None and variable[0] == "bindings":
            self._take_apart(variable[1], element)
        elif variable is not None:
            ref = variable[2]
            written = deduced(ref, element) if ref is not None and _has_auto(ref) else self._type(ref)
            self._bind(variable[1], lvalue(written))
        self._read(body)
        self._scopes.pop()
        return None

    def _element(self, t: Type) -> Type:
        """What a loop over *t* gives."""
        value = bare(t)
        if value is None:
            return None
        if value[0] == "a":
            return lvalue(value[1])
        if value[0] != "c":
            return lvalue(element(value)) if value[0] == "x" and len(value[2]) == 1 else None
        found = self._names.members(value, "begin")
        if not found.hits:
            return None
        begins = self._given(self._chooser.choose(found.hits, [], None, t))
        start = bare(begins)
        if start is not None and start[0] == "a":
            return lvalue(start[1])
        return self._operated("operator*", begins, ()) if start is not None else None

    def _local(self, expr: Any) -> Type:
        self._names_type(expr[1], self._names.read(expr, self._at))
        return None

    def _alias(self, expr: Any) -> Type:
        ref = expr[3]
        t = self._names.entity(ref, self._at) if ref is not None and ref[0] == "n" else self._type(ref)
        self._names_type(expr[1], t)
        return None

    def _using(self, expr: Any) -> Type:
        ref = expr[1]
        if ref is None or ref[0] != "n":
            return None
        scope = self._names.entity(ref[3], self._at) if ref[3] is not None else ("ns", GLOBAL)
        found = self._names.of_scope(scope, ref[1], self._at, VALUES)
        functions = tuple(h for h in found.hits if h.member.decl.kind in FUNCTIONS)
        if functions:
            self._bind(ref[1], ("#", functions))
            return None
        t = self._names.entity(ref, self._at)
        if t is not None:
            self._names_type(ref[1], t)
        return None

    def _usens(self, expr: Any) -> Type:
        t = self._names.entity(expr[1], self._at)
        if t is not None and t[0] == "ns":
            self._at = replace(self._at, receivers=(t, *self._at.receivers))
            self._read_types = {}
        return None

    def _init(self, expr: Any) -> Type:
        """``: Base(x)`` or ``: field_(x)``."""
        _, ref, args, braces, site = expr
        around = next(iter(self._names.classes(self._at)), None)
        if ref is not None and ref[0] == "n" and ref[3] is None and ref[2] is None and around is not None:
            hits = [h for h in self._names.members(around, ref[1]).hits if h.member.decl.kind == "field"]
            if hits:
                # The name is the field's, whatever makes its value.
                self._note(site, _HELD)
                self._arguments(args)
                return None
        t = self._type(ref)
        info = self._index.info(t) if t is not None and t[0] == "c" else None
        if self._at.params and info is not None and info.symbol_id is not None and self._alias_of(ref) is None:
            # In a template all of it waits for the use, but the name of the class.
            self._note(site, Answer((info.symbol_id,)))
            self._arguments(args)
            return None
        self._construct(ref, t, args, site, braces)
        return None

    def _lambda(self, expr: Any) -> Type:
        _, params, ret, captured, body = expr
        self._scopes.append({})
        for name, value in captured:
            self._bind(name, self._read(value))
        types = []
        for name, ref, mode, _ in params:
            t = None if ref is None or _has_auto(ref) or mode is not None else self._type(ref)
            types.append(t)
            if name:
                self._bind(name, lvalue(t))
        self._returned.append([])
        self._read(body)
        returned = self._returned.pop()
        given = self._type(ret) if ret is not None else returned[0] if len(set(returned)) == 1 else None
        self._scopes.pop()
        return ("f", tuple(types), given, False, None)

    # -- Names -----------------------------------------------------------------------

    def _name(self, expr: Any) -> Type:
        _, ref, site = expr
        if ref is None or ref[0] != "n":
            return None
        _, name, args, qualifier = ref
        if qualifier is None and args is None:
            known, t = self._find(name)
            if known:
                return self._hits_type(t[1], site) if t is not None and t[0] == "#" else t
        hits = self._meant(ref)
        if site is None:
            return self._hits_type(hits, None)
        t = self._hits_type(hits, site)
        # ``REGISTER(Widget)``: a class that a macro takes.
        info = self._index.info(self._names.entity(ref, self._at)) if not hits else None
        if info is not None and info.symbol_id is not None:
            self._answers[site] = Answer((info.symbol_id,))
        if self._member is not None and self._answers.get(site) == Answer((self._member.decl.symbol_id,)):
            # A function that only names itself is not used by that.
            self._answers[site] = _NOT_FOUND
        return t

    def _meant(self, ref: Any) -> tuple[Hit, ...]:
        """What the name *ref*, no variable of the body, can be."""
        _, name, _, qualifier = ref
        if qualifier is not None:
            scope = self._names.entity(qualifier, self._at)
            return self._names.of_scope(scope, name, self._at, VALUES).hits
        found = self._names.lookup(name, self._at, VALUES).hits
        if found and _in_class(found):
            return found
        if self._fixture is not None and (held := self._names.members(self._fixture, name).hits):
            return tuple(h for h in held if h.member.decl.kind in VALUES)
        return found

    def _hits_type(self, hits: tuple[Hit, ...], site: int | None) -> Type:
        """What a name that means *hits* is as a value."""
        if not hits:
            return None
        first = hits[0]
        kind = first.member.decl.kind
        if kind == "macro":
            macros = self._names.macros(first.member.name, self._at.path)
            self._declare(macros)
            types = {self._type(m.decl.ret) for m in macros}
            return types.pop() if len(types) == 1 else None
        if kind in ("variable", "field", "enumerator"):
            t = self._names.held(hits)
            if kind == "enumerator":
                return t
            if kind == "field" and is_const(pointed(self._this)):
                t = _within_const(t, first.member)
            return lvalue(t)
        if kind in FUNCTIONS and len(hits) == 1:
            if site is not None:
                self._answers[site] = self._run(first.member)
            params, ret = self._names.signature(first.member)
            return ("f", params, ret, False, None)
        if site is not None and kind in FUNCTIONS:
            self._answers[site] = self._undecided(tuple(h.member for h in hits))
        return None

    def _chain(self, expr: Any) -> Type:
        t = self._read(expr[1])
        for arrow, ref, site, given in expr[2]:
            t = self._field(t, arrow, ref) if given is None else self._method(t, arrow, ref, site, given)
        return t

    def _member_of(self, t: Type, arrow: bool, ref: Any) -> tuple[Type, Type, Any]:
        """The object that ``.ref`` or ``->ref`` of a *t* is asked of, its class, and what
        its class has."""
        if arrow:
            t = self._behind(t)
        value = bare(t)
        if value is None or ref is None:
            return t, None, None
        scope = value
        if ref[3] is not None:
            named = self._names.entity(ref[3], self._at)
            scope = named if named is not None and named[0] == "c" else value
        return t, value, self._names.members(scope, ref[1])

    def _behind(self, t: Type) -> Type:
        """What ``->`` leads to from *t*."""
        for _ in range(_MAX_ARROWS):
            value = bare(t)
            if value is None:
                return None
            if value[0] == "a":
                return lvalue(value[1])
            if value[0] == "x" and value[2]:
                # A smart pointer that only its name is known of.
                return lvalue(value[2][0])
            if value[0] != "c":
                return None
            found = self._names.members(value, "operator->")
            if not found.hits:
                return None
            t = self._given(self._chooser.choose(found.hits, [], None, t))
        return None

    def _field(self, t: Type, arrow: bool, ref: Any) -> Type:
        on, _, found = self._member_of(t, arrow, ref)
        if found is None or not found.hits:
            return None
        hit = found.hits[0]
        if hit.member.decl.kind == "enumerator":
            return self._names.held((hit,))
        if hit.member.decl.kind != "field":
            return None
        t = self._names.held((hit,))
        return lvalue(_within_const(t, hit.member) if is_const(on) else t)

    # -- Calls -----------------------------------------------------------------------

    def _arguments(self, exprs: Sequence[Expr]) -> list[Argument]:
        """What is given, each read once."""
        made: list[Argument] = []
        for expr in exprs:
            t = self._read(expr)
            form = expr[0] if expr is not None else ""
            if form == "zero" or form == "null":
                made.append(Argument(t if form == "zero" else None, form))
            elif form == "list":
                assert expr is not None
                made.append(Argument(None, "list", len(expr[1])))
            elif form == "lambda":
                assert t is not None
                made.append(Argument(t, "lambda", len(t[1])))
            else:
                made.append(Argument(t if t != NULL else None))
        return made

    def _counted(self, exprs: Sequence[Expr]) -> bool:
        return not any(e is not None and (e[0] == "pack" or self._is_many(e)) for e in exprs)

    def _is_many(self, expr: Expr) -> bool:
        """Whether *expr* is a macro that stands for a list of arguments."""
        if expr is None or expr[0] != "name" or expr[1] is None or expr[1][0] != "n" or expr[1][3] is not None:
            return False
        return any("many" in m.decl.mods for m in self._names.macros(expr[1][1], self._at.path))

    def _call(self, expr: Any) -> Type:
        _, callee, given = expr
        if callee is None:
            self._each(given)
            return None
        if callee[0] == "name":
            return self._call_name(callee, given)
        t = self._read(callee)
        return self._call_value(t, self._arguments(given))

    def _call_value(self, t: Type, args: list[Argument]) -> Type:
        """What calling a value of type *t* gives."""
        value = bare(t)
        if value is not None and value[0] == "a":
            value = bare(value[1])
        if value is None:
            return None
        if value[0] == "f":
            return value[2]
        if value[0] == "c":
            found = self._names.members(value, "operator()")
            if found.hits:
                return self._given(self._chooser.choose(found.hits, args, None, t))
        return None

    def _method(self, t: Type, arrow: bool, ref: Any, site: int | None, given: Sequence[Expr]) -> Type:
        on, value, found = self._member_of(t, arrow, ref)
        args = self._arguments(given)
        if value is None:
            return self._note(site, _UNKNOWN)
        if value[0] != "c":
            self._note(site, OUTSIDE if value[0] == "x" and not is_unseen(value) else _UNKNOWN)
            return self._from_unseen(value, ref)
        functions = tuple(h for h in found.hits if h.member.decl.kind in FUNCTIONS)
        if not functions:
            if found.hits:
                self._note(site, _HELD)
                return self._call_value(self._names.held(found.hits), args)
            info = self._index.info(value)
            if info is not None and info.library:
                return self._note(site, OUTSIDE)
            return self._note(site, _UNKNOWN if found.unseen else _NOT_FOUND)
        return self._chosen(site, functions, args if self._counted(given) else None, ref, on)

    @staticmethod
    def _from_unseen(value: tuple[Any, ...], ref: Any) -> Type:
        """What the usual members of a container or a pointer give that only its name is known of."""
        if value[0] != "x" or not value[2] or ref is None:
            return None
        if ref[1] in _GIVES_POINTER:
            return ("a", value[2][0])
        return lvalue(element(value)) if ref[1] in _GIVES_ELEMENT else None

    def _chosen(
        self, site: int | None, hits: tuple[Hit, ...], args: list[Argument] | None, ref: Any, on: Type = None
    ) -> Type:
        """Answer *site* with the function that runs, and say what it returns."""
        targs = tuple(map(self._given_for, ref[2])) if ref is not None and ref[2] is not None else None
        choice = self._chooser.choose(hits, args, targs, on)
        if choice.fit is None:
            if on is not None and not choice.left:
                # What is const, or not, is not always known: the object decides nothing then.
                choice = self._chooser.choose(hits, args, targs)
            if choice.fit is None:
                left = choice.left or tuple(h.member for h in hits)
                self._note(site, self._undecided(left))
                return self._agreed(choice.left, hits) if choice.left else None
        run = choice.fit.hit.member
        if "special" in run.decl.mods and run.decl.symbol_id is None:
            # ``template <> void f<int>()`` is no node: the template it is one of is.
            run = next((h.member for h in hits if h.member.decl.tparams), run)
        answer = self._run(run, choice.fit.bindings)
        if choice.guessed and self._is_around(answer):
            # ``size_t hash(const Key& k) { return ::hash(k.text()); }``: one of a library is meant.
            self._note(site, _NOT_FOUND)
            return None
        self._note(site, answer)
        return self._given(choice)

    def _is_around(self, answer: Answer) -> bool:
        """Whether *answer* is the function that is read."""
        return self._member is not None and answer.symbols == (self._member.decl.symbol_id,)

    def _given_for(self, ref: TRef) -> Type:
        """What a written template argument is: a type, or a value where a name is one's."""
        t = self._type(ref)
        if t is None and ref is not None and ref[0] == "n" and self._meant(ref):
            return ("x", f"#{ref[1]}", ())
        return t

    def _given(self, choice: Choice) -> Type:
        """What the chosen function returns."""
        fit = choice.fit
        if fit is None:
            return None
        _, ret = self._names.signature(fit.hit.member)
        if ret is None:
            return None
        both = {**fit.hit.bindings, **fit.bindings}
        t = self._names.applied(ret, both)
        return t if t is None or not fit.bindings else erase(t, fit.hit.member.id)

    def _note(self, site: int | None, answer: Answer) -> None:
        if site is not None:
            self._answers[site] = answer

    def _undecided(self, left: tuple[MemberInfo, ...]) -> Answer:
        path = self._at.path
        left = tuple(one for one in left if not self._names.strange(path, one))
        found = {m.decl.symbol_id for one in left for m in (self._names.body(one, path) or (one,))}
        if len(found) == 1 and None not in found:
            return Answer(tuple(s for s in found if s))
        return Answer(unknown="overload", candidates=tuple(sorted(s for s in found if s)), closed=True)

    def _run(self, member: MemberInfo, bindings: Mapping[Any, Type] | None = None) -> Answer:
        """The answer of a call that runs *member*, a template with *bindings*."""
        if member.library:
            return OUTSIDE
        if self._names.strange(self._at.path, member):
            return _NOT_FOUND
        bodies = self._names.body(member, self._at.path)
        if member.decl.tparams and any(not b.decl.tparams for b in bodies):
            bodies = self._specialised(member, bodies, bindings or {}) or (member,)
        if len(bodies) > 1:
            here = tuple(b for b in bodies if b.place.path == self._at.path)
            bodies = here if len(here) == 1 else bodies
        symbols = {b.decl.symbol_id for b in bodies if b.decl.symbol_id is not None}
        if len(symbols) == 1:
            return Answer((next(iter(symbols)),))
        if symbols:
            return self._one_of(member, bodies, symbols)
        if member.decl.symbol_id is not None:
            return Answer((member.decl.symbol_id,))
        return _NO_SYMBOL

    def _specialised(
        self, member: MemberInfo, bodies: tuple[MemberInfo, ...], bindings: Mapping[Any, Type]
    ) -> tuple[MemberInfo, ...]:
        """Those of *bodies* that the template *member* runs with *bindings*: the
        ``template <> int read(..)`` that has its types then, else what is written for all."""
        params, ret = self._names.signature(member)
        wanted = [bare(self._names.applied(t, bindings)) for t in (ret, *params)]
        special = tuple(b for b in bodies if not b.decl.tparams)
        if any(t is None or is_loose(t) for t in wanted):
            return () if special else bodies
        for body in special:
            given, back = self._names.signature(body)
            if [bare(t) for t in (back, *given)] == wanted:
                return (body,)
        return tuple(b for b in bodies if b.decl.tparams)

    def _one_of(self, member: MemberInfo, bodies: tuple[MemberInfo, ...], symbols: set[str]) -> Answer:
        """The answer of a call that runs one of several *bodies*: one for each platform or
        program, say."""
        self._index.log.ask(PAIRED)
        declared = member.decl.symbol_id
        linked = self._names.linked(declared) if declared else None
        left = Answer(unknown="unresolved", candidates=tuple(sorted(symbols)))
        files = {b.place.path for b in bodies}
        if len(files) == 1 or self._names.mixed(files):
            return left
        home = PurePosixPath(member.place.path).stem
        if any(b.decl.symbol_id == linked and PurePosixPath(b.place.path).stem == home for b in bodies):
            return Answer((linked,)) if linked else left
        # Two programs have one each: the declaration is what both would call.
        return replace(left, symbols=(declared,)) if declared else left

    def _call_name(self, callee: Any, given: Sequence[Expr]) -> Type:
        _, ref, site = callee
        if ref is None:
            self._each(given)
            return None
        if ref[0] != "n":
            t = self._type(ref)
            self._arguments(given)
            return t
        name = ref[1]
        args = self._arguments(given)
        if ref[3] is not None:
            return self._call_in_scope(callee, args, given)
        if name in _MOCKING:
            # ``EXPECT_CALL(mock, f(1))`` names the ``f`` of the mock, and no free function.
            self._not_called(given[1:])
        known, t = self._find(name)
        if known and (t is None or t[0] != "#"):
            self._note(site, _HELD)
            return self._call_value(t, args)
        macros = self._macros(name, site)
        if macros:
            return self._call_macro(site, macros, given)
        if not known and name in self._at.params:
            return self._call_param(callee, args, given)
        hits = tuple(filter(self._stands, t[1] if known else self._meant(ref)))
        if not _in_class(hits):
            hits += self._beside(name, args, hits)
        return self._call_hits(callee, hits, args, given)

    def _call_in_scope(self, callee: Any, args: list[Argument], given: Sequence[Expr]) -> Type:
        """A call of a name with a scope in front of it."""
        _, ref, site = callee
        _, name, _, qualifier = ref
        scope = self._names.entity(qualifier, self._at)
        if scope is not None and scope[0] == "x" and not is_unseen(scope):
            return self._note(site, OUTSIDE)
        hits = self._names.of_scope(scope, name, self._at, VALUES | TYPES, written=qualifier).hits
        if hits:
            return self._call_hits(callee, hits, args, given)
        if scope is not None and scope[0] == "ns":
            return self._note(site, OUTSIDE if scope[1].partition("::")[0] == "std" else _NOT_FOUND)
        self._note(site, _UNKNOWN)
        if is_unseen(scope) and scope[2] and name in _MAKES:
            return scope
        return self._given_by_name(ref, given)

    def _call_param(self, callee: Any, args: list[Argument], given: Sequence[Expr]) -> Type:
        """A call of a name that stands for a type here, as a type parameter does."""
        _, ref, site = callee
        t = self._at.params[ref[1]]
        # ``using std::swap;`` names functions of the library, beside those of what is given.
        beside = self._beside(ref[1], args, ()) if t is not None and t[0] == "x" else ()
        if beside:
            return self._call_hits(callee, beside, args, given)
        return self._constructed(ref, t, args, given, site, False)

    def _stands(self, hit: Hit) -> bool:
        """Whether *hit* can be meant here. A macro that is in reach and was not taken for the
        call was taken back, or comes later."""
        return hit.member.decl.kind != "macro" or not self._names.sees(self._at.path, hit.member.place.path)

    def _call_hits(
        self, callee: Any, hits: tuple[Hit, ...], args: list[Argument], given: Sequence[Expr]
    ) -> Type:
        """A call of a name that *hits* are what it can mean."""
        _, ref, site = callee
        functions = tuple(h for h in hits if h.member.decl.kind in FUNCTIONS)
        if functions and any(h.member.decl.kind in ("variable", "field") for h in hits):
            return self._note(site, _HELD)
        if functions:
            on = lvalue(pointed(self._this)) if _in_class(functions) else None
            return self._chosen(site, functions, args if self._counted(given) else None, ref, on)
        for hit in hits:
            kind = hit.member.decl.kind
            if kind == "macro":
                return self._call_macro(site, (hit.member,), given)
            if kind in ("variable", "field"):
                self._note(site, _HELD)
                return self._call_value(self._names.held((hit,)), args)
        return self._call_type(callee, args, given)

    def _call_type(self, callee: Any, args: list[Argument], given: Sequence[Expr]) -> Type:
        """A call of a name that no function has: a construction, if it is a type."""
        _, ref, site = callee
        t = self._names.entity(ref, self._at)
        if t is not None and t[0] != "ns" and not is_unseen(t):
            return self._constructed(ref, t, args, given, site, False, "call")
        around = self._member.decl.symbol_id if self._member is not None else None
        if ref[1].isupper() and around is not None:
            # A macro from elsewhere: it may make ``::dup`` of a ``dup`` in ``dup``.
            self._not_called(given, around)
        self._note(site, _NOT_FOUND)
        if t is not None and self._names.is_ahead(ref[1], self._at):
            return t
        return self._given_by_name(ref, given)

    def _given_by_name(self, ref: Any, given: Sequence[Expr]) -> Type:
        """What a function that the repo does not hold gives, where its name says it: a text of
        Qt, or a ``T`` for ``some_cast<T>(x)``, named like the casts of the language."""
        if ref[1].startswith('operator""') and (len(given) < 2 or self._names.is_declared(ref[1])):
            # Of a number or a character, or the repo's own in a header out of reach.
            return None
        if ref[1] in _QT_TEXTS:
            return self._type(("n", _QT_TEXTS[ref[1]], None, None))
        return self._type(ref[2][0]) if ref[2] and ref[1].endswith("_cast") else None

    def _macros(self, name: str, site: int | None) -> tuple[MemberInfo, ...]:
        """The macros *name* that stand where *site* is."""
        line = self._sites[site][1] if site is not None and site < len(self._sites) else None
        return self._names.macros(name, self._at.path, line)

    def _not_called(self, given: Sequence[Expr], symbol: str | None = None) -> None:
        """Take back what the free calls written as arguments run, or only that of *symbol*."""
        for arg in given:
            if arg is not None and arg[0] == "call" and arg[1][0] == "name" and arg[1][1][3] is None:
                site = arg[1][2]
                if symbol is None or self._answers.get(site, _NOT_FOUND).symbols == (symbol,):
                    self._note(site, _NOT_FOUND)

    def _macro(self, ref: TRef, site: int | None) -> bool:
        """Answer *site* where the *ref* that reads as something else is a macro."""
        if ref is None or ref[0] != "n" or ref[3] is not None:
            return False
        macros = self._macros(ref[1], site)
        if macros:
            self._call_macro(site, macros)
        return bool(macros)

    def _unread(self, expr: Any) -> Type:
        """A call in what the parser could not read: only a macro is one whatever is around."""
        if not self._macro(expr[1], expr[2]):
            self._note(expr[2], _UNKNOWN)
        return None

    def _call_macro(
        self, site: int | None, macros: tuple[MemberInfo, ...], given: Sequence[Expr] = ()
    ) -> Type:
        # ``::arg`` or ``x##arg`` in the macro: the name written here is not the one called.
        renamed = {i for m in macros if "renames" in m.decl.mods for i in m.decl.mods[1:]}
        self._not_called([arg for i, arg in enumerate(given) if str(i) in renamed])
        self._declare(macros)
        symbols = {m.decl.symbol_id for m in macros if m.decl.symbol_id}
        if len(symbols) == 1:
            return self._note(site, Answer((next(iter(symbols)),)))
        return self._note(site, Answer(unknown="unresolved", candidates=tuple(sorted(symbols))))

    def _declare(self, macros: Iterable[MemberInfo]) -> None:
        """Bind the variables that *macros* declare, and those that the macros in them do."""
        found: dict[str, set[Type]] = {}
        pending, seen = list(macros), set()
        while pending:
            macro = pending.pop()
            if macro.id in seen:
                continue
            seen.add(macro.id)
            for name, ref, _ in filter(_is_variable, macro.decl.bounds):
                if name:
                    found.setdefault(name, set()).add(self._type(ref))
                elif ref is not None:
                    pending += self._names.macros(ref[1], self._at.path)
        for name, types in found.items():
            self._bind(name, lvalue(types.pop()) if len(types) == 1 else None)

    def _beside(self, name: str, args: Sequence[Argument], known: tuple[Hit, ...]) -> tuple[Hit, ...]:
        """The functions *name* in the namespaces of what is given."""
        spaces: dict[str, None] = {}
        pending = [bare(a.type) for a in args]
        for t in pending:
            while t is not None and t[0] == "a":
                t = bare(t[1])
            if t is not None and t[0] == "c" and (info := self._index.types.get(t[1])) is not None:
                spaces[info.space.partition("@")[0]] = None
        held = {h.member.id for h in known}
        found: list[Hit] = []
        for space in spaces:
            for member in self._names.in_space(space, name, self._at.path):
                if member.decl.kind == "function" and member.id not in held:
                    held.add(member.id)
                    found.append(Hit(member, {}, 0))
        return tuple(found)

    # -- Constructions ---------------------------------------------------------------

    def _make(self, expr: Any) -> Type:
        _, ref, given, braces, site = expr
        return self._constructed(ref, self._type(ref), self._arguments(given), given, site, braces, "call")

    def _new(self, expr: Any) -> Type:
        _, ref, given, _, site = expr
        t = self._type(ref)
        if given is not None:
            self._constructed(ref, t, self._arguments(given), given, site, False, "new")
        return ("a", t)

    def _construct(
        self, ref: TRef, t: Type, given: Sequence[Expr], site: int | None, braces: bool
    ) -> Type:
        return self._constructed(ref, t, self._arguments(given), given, site, braces)

    def _constructed(
        self, ref: TRef, t: Type, args: list[Argument], given: Sequence[Expr], site: int | None,
        braces: bool, written: str = "",
    ) -> Type:  # fmt: skip
        """Answer *site* with the constructor of *t* that takes *args*. *written*: "call" for
        ``T(..)`` or ``T{..}``, "new" for ``new T(..)``, empty for a variable."""
        value = bare(t)
        if (value is None or is_unseen(value)) and self._macro(ref, site):
            return None
        if value is None or value[0] != "c":
            open_ = value is None or value[0] in ("v", "p") or is_unseen(value)
            self._note(site, _UNKNOWN if open_ else OUTSIDE)
            return t
        info = self._index.info(value)
        if info is None or info.library:
            self._note(site, OUTSIDE)
            return t
        self._note(site, self._maker(ref, value, info, args, given, braces, written))
        return t

    def _maker(
        self, ref: TRef, value: tuple[Any, ...], info: TypeInfo, args: list[Argument],
        given: Sequence[Expr], braces: bool, written: str,
    ) -> Answer:  # fmt: skip
        """What a construction of the class *value* runs."""
        called = written == "call"
        alias, itself = self._stand_ins(ref, info, called)
        # The name that is written stands for what no constructor of the repo makes.
        named = alias or itself
        if info.kind == "enum" or _is_open_class(value, args):
            return named
        if value[2]:
            # The class made for these arguments has its own constructor, which is no node.
            return named if alias or called else _NO_SYMBOL
        own = self._own_constructors(value)
        if self._copied(value, own, args):
            # The compiler makes the copy, and no name says so where a variable is made.
            return named if called or (written and not own) else _NO_SYMBOL
        if not own:
            return named
        return self._constructor(own, info, args if self._counted(given) else None, braces, itself)

    def _own_constructors(self, value: tuple[Any, ...]) -> tuple[Hit, ...]:
        """The constructors that the class *value* declares itself."""
        found = self._names.members(value, ".ctor").hits
        return tuple(h for h in found if not h.depth and h.member.owner is not None)

    def _stand_ins(self, ref: TRef, info: TypeInfo, called: bool) -> tuple[Answer | None, Answer]:
        """What stands for a constructor of *info* that is no node: the alias that *ref* names
        it by, where it is *called* so, and the class."""
        alias = self._alias_of(ref)
        if alias is not None and not called:
            return None, _NO_SYMBOL
        return alias, Answer((info.symbol_id,)) if info.symbol_id is not None else _NO_SYMBOL

    def _constructor(
        self, own: tuple[Hit, ...], info: TypeInfo, count: list[Argument] | None, braces: bool, itself: Answer
    ) -> Answer:
        """Which of the constructors *own* of a class takes these arguments."""
        listed = self._listed(own) if braces and count is not None else ()
        if listed:
            if listed[0].member.owner is not info:
                return itself
            return self._run(listed[0].member) if len(listed) == 1 else self._undecided(tuple(h.member for h in listed))
        fit, left, _ = self._chooser.choose(own, count, None)
        inherited = {h.member.id for h in own if h.member.owner is not info}
        if inherited and (fit is None or fit.hit.member.id in inherited):
            # ``using Base::Base``: the compiler makes one of each here.
            return itself
        if fit is not None:
            return self._run(fit.hit.member)
        # With nothing left it is a copy, or a constructor the compiler makes.
        return self._undecided(left) if left else _NO_SYMBOL

    def _alias_of(self, ref: TRef) -> Answer | None:
        """The alias that *ref* names, None where it names none."""
        if ref is None or ref[0] != "n" or (ref[3] is None and self._find(ref[1])[0]):
            return None
        if ref[3] is None:
            hits = self._names.lookup(ref[1], self._at, TYPES).hits
        else:
            hits = self._names.of_scope(self._names.entity(ref[3], self._at), ref[1], self._at, TYPES).hits
        if len(hits) != 1 or hits[0].member.decl.kind != "alias":
            return None
        alias = hits[0].member.decl
        # An alias template is another way to write what it stands for.
        return Answer((alias.symbol_id,)) if alias.symbol_id and not alias.tparams else _NO_SYMBOL

    def _copied(self, t: Type, own: tuple[Hit, ...], args: list[Argument]) -> bool:
        """Whether *args* is one *t* and no constructor of *own* runs for it."""
        given = bare(args[0].type) if len(args) == 1 else None
        if given == t and args[0].type is not None and args[0].type[0] != "&":
            # A value without a name is not copied, it is the object.
            return True
        if given is None or all(a.type != t for a in self._index.ancestors(given).chain):
            return False
        firsts = [self._names.signature(h.member)[0][:1] for h in own]
        return all(first and first[0] is not None and bare(first[0]) != t for first in firsts if first)

    def _listed(self, hits: tuple[Hit, ...]) -> list[Hit]:
        """The constructors that take a list of values as one."""
        found = []
        for hit in hits:
            params = self._names.signature(hit.member)[0]
            first = bare(params[0]) if params else None
            if first is not None and first[0] == "c" and first[1].endswith("initializer_list`1"):
                found.append(hit)
        return found


def _has_auto(ref: TRef) -> bool:
    while ref is not None and ref[0] in ("const", "ref", "arr"):
        ref = ref[1]
    return ref is not None and ref[0] == "auto"


def _within_const(t: Type, member: MemberInfo) -> Type:
    """What the field *member* of type *t* is in a constant object."""
    if t is None or t[0] in ("&", "k") or not {"static", "mutable"}.isdisjoint(member.decl.mods):
        return t
    return ("k", t)


def _in_class(hits: Sequence[Hit]) -> bool:
    return any(h.member.owner is not None and h.member.owner.kind != "namespace" for h in hits)


# A class of a library that is not in the repo is known by its name alone, ``List<T>``. These
# are the members that give a ``T`` or a ``T*`` in the containers and pointers of the standard
# library and of the ones that follow it with their own names, Qt first of all.
def _is_open_class(value: tuple[Any, ...], args: Iterable[Argument]) -> bool:
    """Whether the constructor of *value* that takes *args* depends on what a template is used with."""
    return is_loose(value) or any(is_loose(a.type) for a in args)


def _is_variable(bound: Bound) -> bool:
    """Whether a macro declares *bound* in a body, itself or by a macro in it. The others are
    what it names where it stands in a class."""
    return not bound.param or bound.param.isidentifier()


#: The class of a text that Qt makes.
_QT_TEXTS = {
    **dict.fromkeys(("QString", "QStringLiteral", "tr", "qtTrId", 'operator""_s'), "QString"),
    **dict.fromkeys(("QLatin1String", "QLatin1StringView"), "QLatin1String"),
    'operator""_L1': "QLatin1String",
}
#: What makes a ``Pointer<T>`` as its static member.
_MAKES = frozenset({"create", "make"})
_GIVES_POINTER = frozenset({"data", "get"})
_GIVES_ELEMENT = frozenset({"at", "back", "constFirst", "constLast", "first", "front", "last"}
                           | {"takeAt", "takeFirst", "takeLast", "value"})  # fmt: skip

_FORMS: dict[str, Any] = {
    "lit": CppReader._lit,
    "zero": CppReader._zero,
    "str": CppReader._str,
    "null": CppReader._null,
    "this": CppReader._here,
    "seq": CppReader._seq,
    "last": CppReader._last,
    "block": CppReader._block,
    "pack": CppReader._pack,
    "list": CppReader._list,
    "return": CppReader._return,
    "cast": CppReader._cast,
    "cond": CppReader._cond,
    "assign": CppReader._assign,
    "un": CppReader._un,
    "bin": CppReader._bin,
    "item": CppReader._item,
    "var": CppReader._var,
    "bindings": CppReader._bindings,
    "range": CppReader._range,
    "local": CppReader._local,
    "alias": CppReader._alias,
    "using": CppReader._using,
    "usens": CppReader._usens,
    "init": CppReader._init,
    "lambda": CppReader._lambda,
    "name": CppReader._name,
    "chain": CppReader._chain,
    "call": CppReader._call,
    "make": CppReader._make,
    "new": CppReader._new,
    "unread": CppReader._unread,
}
