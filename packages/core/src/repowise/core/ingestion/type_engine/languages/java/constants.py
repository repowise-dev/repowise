"""The numbers that constant expressions of Java stand for.

One that fits in a ``char`` takes that type beside another ``char``, so the overload that
``f(b ? 'a' : K)`` runs may hang on the value of ``K``.
"""

from __future__ import annotations

import operator
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Final

from ...evaluate import Evaluator
from ...index import MemberInfo
from ...types import Type
from ...values import TypeName
from ...walk import Env, _Function
from .known import BOX, STRING, library

if TYPE_CHECKING:
    from .reading import JavaReader

#: What an expression is that is surely no constant one. None: nobody could tell.
NOT_CONSTANT: Final = ("not constant", 0)
#: A number, and which of the primitive types it is of. A ``boolean`` is 0 or 1.
Number = tuple[str, int]

_BITS = {"byte": 8, "short": 16, "char": 16, "int": 32, "long": 64}
_NAMES = {library(name): name for name in (*_BITS, "boolean")}
_COMPARED: dict[str, Callable[[int, int], bool | int]] = {
    "==": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}
_OF_BOOLEANS: dict[str, Callable[[int, int], bool | int]] = {
    "&&": operator.and_,
    "||": operator.or_,
    "&": operator.and_,
    "|": operator.or_,
    "^": operator.xor,
    "==": operator.eq,
    "!=": operator.ne,
}
#: How many constants in a row are followed, each written with the next.
_FOLLOWED = 40


class Constants:
    def __init__(self, reader: JavaReader) -> None:
        self._reader = reader
        #: The ``final`` variables of the body, by the scope that has them.
        self._variables: dict[tuple[Env, str], Number | None] = {}
        self._fields: dict[str, Number | None] = {}
        self._deep = 0

    def keep(self, name: str, env: Env, value: Any) -> None:
        """Notes the ``final`` variable *name*, declared in *env* as the constant *value*."""
        held = self.fold(value, env)
        self._variables[env, name] = _as_declared(held, env.names[name])

    def fold(self, expr: Any, env: Env) -> Number | None:
        """The number *expr* is, :data:`NOT_CONSTANT`, or None where that is not told."""
        if expr is None:
            return None
        form = expr[0]
        if form == "lit":
            name = expr[1][1]
            if name == "java.lang.Class":
                return NOT_CONSTANT
            return (name, expr[2]) if len(expr) > 2 else None
        if form == "name":
            return self._named(expr[1], env)
        if form == "member":
            return self._member(expr, env)
        if form == "cast":
            t = self._reader.index.resolve(expr[1], env.at)
            return _as_declared(self.fold(expr[2], env), t)
        if form == "unary":
            return _signed(expr[1], self.fold(expr[2], env))
        if form == "ops":
            held = self.fold(expr[1], env)
            for op, written in expr[2]:
                held = _calculated(op, held, self.fold(written, env))
            return held
        if form == "choice":
            return _chosen(*(self.fold(e, env) for e in (expr[1], *expr[2])))
        return NOT_CONSTANT

    def _named(self, name: str, env: Env) -> Number | None:
        """What the plain *name* stands for: the variable or the field nearest to it."""
        at: Env | None = env
        while at is not None:
            if name in at.names:
                return self._variables.get((at, name), NOT_CONSTANT)
            at = at.up
        hit = self._reader.field_named(name, env)
        return self._field(hit.member) if hit is not None else None

    def _member(self, expr: Any, env: Env) -> Number | None:
        """``Type.NAME``; a field of a value is no constant."""
        on = self._reader.read(expr[1], env)
        if not isinstance(on, TypeName):
            return NOT_CONSTANT if Evaluator.type_of(self._reader, on) is not None else None
        found = self._reader.index.members(on.type, expr[2]).hits
        return next((self._field(h.member) for h in found if h.member.is_value), None)

    def _field(self, member: MemberInfo) -> Number | None:
        if member.library or not member.place.path.endswith(".java"):
            return None
        if "final" not in member.decl.mods or member.decl.value is None:
            return NOT_CONSTANT
        if member.id not in self._fields:
            # One written with itself has no value.
            self._fields[member.id] = None
            if self._deep >= _FOLLOWED:
                return None
            self._deep += 1
            at = Env(member.place, _Function(None, ()))
            held = self.fold(member.decl.value, at)
            self._deep -= 1
            t = self._reader.index.signature(member).ret
            self._fields[member.id] = _as_declared(held, t)
        return self._fields[member.id]


def _wrapped(name: str, value: int) -> Number:
    """*value* as the type *name* holds it."""
    if name == "boolean":
        return name, value
    bits = _BITS[name]
    value &= (1 << bits) - 1
    if name != "char" and value >> (bits - 1):
        value -= 1 << bits
    return name, value


def _as_declared(held: Number | None, t: Type) -> Number | None:
    """The constant *held* as the type *t*: a variable or a cast of any type but the
    primitives and ``String`` is no constant."""
    if t is not None and t not in BOX and t != STRING:
        return NOT_CONSTANT
    if held is None or held is NOT_CONSTANT or t is None:
        return held
    if t not in _NAMES or (_NAMES[t] == "boolean") != (held[0] == "boolean"):
        return None
    return _wrapped(_NAMES[t], held[1])


def _chosen(test: Number | None, yes: Number | None, no: Number | None) -> Number | None:
    """What the constant ``test ? yes : no`` is."""
    if NOT_CONSTANT in (test, yes, no):
        return NOT_CONSTANT
    if test is None or yes is None or no is None:
        return None
    value = (yes if test[1] else no)[1]
    names = {yes[0], no[0]}
    if len(names) == 1:
        return yes[0], value
    if "boolean" in names:
        return None
    if names == {"byte", "short"}:
        return "short", value
    if "int" in names and "long" not in names:
        # An ``int`` that fits takes the type of the other.
        whole, small = (yes, no) if yes[0] == "int" else (no, yes)
        if _wrapped(small[0], whole[1])[1] == whole[1]:
            return small[0], value
    return "long" if "long" in names else "int", value


def _signed(op: str, held: Number | None) -> Number | None:
    if held is None or held is NOT_CONSTANT:
        return held
    if held[0] == "boolean":
        return ("boolean", 1 - held[1]) if op == "!" else None
    name = "long" if held[0] == "long" else "int"
    value = held[1]
    signed = {"-": -value, "+": value, "~": ~value}.get(op)
    return _wrapped(name, signed) if signed is not None else None


def _tested(op: str, a: Number, b: Number) -> Number | None:
    """What an operator of two booleans, or one that compares, gives."""
    truth = _OF_BOOLEANS if a[0] == b[0] == "boolean" else _COMPARED
    if op not in truth or (a[0] == "boolean") != (b[0] == "boolean"):
        return None
    return "boolean", int(truth[op](a[1], b[1]))


def _shifted(op: str, name: str, x: int, y: int) -> Number:
    y &= _BITS[name] - 1
    if op == ">>>":
        x &= (1 << _BITS[name]) - 1
    return _wrapped(name, x << y if op == "<<" else x >> y)


def _calculated(op: str, a: Number | None, b: Number | None) -> Number | None:
    if NOT_CONSTANT in (a, b):
        return NOT_CONSTANT
    if a is None or b is None:
        return None
    x, y = a[1], b[1]
    if op in _COMPARED or "boolean" in (a[0], b[0]):
        return _tested(op, a, b)
    if op in ("<<", ">>", ">>>"):
        return _shifted(op, "long" if a[0] == "long" else "int", x, y)
    name = "long" if "long" in (a[0], b[0]) else "int"
    if op in ("/", "%"):
        if y == 0:
            return NOT_CONSTANT
        whole = abs(x) // abs(y) * (1 if (x < 0) == (y < 0) else -1)
        return _wrapped(name, whole if op == "/" else x - whole * y)
    made = {"+": x + y, "-": x - y, "*": x * y, "&": x & y, "|": x | y, "^": x ^ y}.get(op)
    return _wrapped(name, made) if made is not None else None
