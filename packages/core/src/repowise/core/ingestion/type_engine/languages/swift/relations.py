"""Which Swift value goes where, and what that says of type parameters."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ...facts import Expr
from ...frontend import UNDECIDED
from ...relate import FREE, SAME, TO_ROOT, Bindings, Relations
from ...types import NULL, Type, mentions
from .known import (
    ANY,
    ANY_HASHABLE,
    ANY_OBJECT,
    ARRAY,
    CGFLOAT,
    COVARIANT,
    DOUBLE,
    INT,
    LITERALS,
    POINTERS,
    RAW_POINTER,
    SET,
    STATED,
    is_optional,
    is_unsure,
    stripped,
    sure,
    unsure,
)

if TYPE_CHECKING:
    from ...index import MemberInfo, TypeInfo
    from .program import Program

#: What a value of an outside protocol nobody read of the type may still go as.
_LIKELY = 8
#: A ``CGFloat`` where a ``Double`` is asked for, or the reverse: behind every function that
#: takes the value as it is, even as ``Any``.
BY_VALUE = 30
_TWO_REALS = frozenset({DOUBLE, CGFLOAT})
#: Kept for two types of which one never goes as the other.
_NEVER = -1


def converts(a: Any, p: Any, relations: Relations, program: Program) -> int | None:
    """How far an *a* is from the *p* that is wanted, None where it does not go there."""
    if a[0] == "p" or p[0] == "p":
        a, p = program.reduced(a), program.reduced(p)
        if a is None or p is None or p[0] == "p" or a == p:
            return SAME if a == p else FREE
    if p == ANY:
        return TO_ROOT
    if is_unsure(a) or is_unsure(p):
        return None if relations.converts(stripped(a), stripped(p)) is None else FREE
    if a[0] == "l":
        return _literal(a, p, relations, program)
    if is_optional(p) or is_optional(a) or a == NULL:
        return _optional(a, p, relations)
    return _whole(a, p, relations, program)


def _whole(a: Any, p: Any, relations: Relations, program: Program) -> int | None:
    """The same for an *a* and a *p* that are no literal and no optional."""
    if p[0] == "i":
        return _worst(relations.converts(a, part) for part in p[1])
    if a[0] == "i":
        scores = [relations.converts(part, p) for part in a[1]]
        return min((s for s in scores if s is not None), default=None)
    if a[0] == "y" or p[0] == "y":
        if a[0] == p[0]:
            return relations.converts(a[1], p[1])
        return FREE if p[0] in ("x", "v") or p == ANY_OBJECT else None
    if p == ANY_HASHABLE:
        return _LIKELY
    if a[0] == p[0] == "c":
        return _class(a, p, relations, program)
    if a[0] in ("v", "p") and p[0] in ("c", "x"):
        score = _parameter(a, p, relations)
        return score if score is not None else _unwritten(relations.index.info(p), False)
    return UNDECIDED


def _worst(scores: Any) -> int | None:
    found = list(scores)
    return None if None in found else max(found, default=SAME)


def _optional(a: Any, p: Any, relations: Relations) -> int | None:
    if a == NULL:
        return 1 if is_optional(p) else FREE if p[0] in ("x", "v") else None
    if is_optional(p):
        if is_optional(a):
            return relations.converts(a[2][0], p[2][0])
        score = relations.converts(a, p[2][0])
        return score if score is None or score >= FREE else score + 1
    if p[0] == "v" and p[1] not in relations.rigid:
        return FREE
    # An optional has what its value has: it is equal, hashed and coded as that is.
    info = relations.index.info(p)
    return _LIKELY if info is not None and info.library and info.kind == "protocol" else None


def _literal(a: Any, p: Any, relations: Relations, program: Program) -> int | None:
    _, base, (kind,) = a
    if is_optional(p):
        score = relations.converts(a, p[2][0])
        return score if score is None or score >= FREE else score + 1
    if kind in ("Array", "Dictionary"):
        if p[0] == "c" and p[1] in (base[1], SET):
            return _worst(map(relations.converts, base[2], p[2]))
    elif p == base:
        return SAME
    others, protocols = LITERALS[kind]
    if p in others:
        return 1
    if p[0] == "v" and p[1] not in relations.rigid:
        return FREE
    return _written_as(base, protocols, p, relations)


def _written_as(base: Any, protocols: Any, p: Any, relations: Relations) -> int | None:
    """Whether a literal can be written for the type *p*, that says so by a protocol."""
    info = relations.index.info(p)
    if info is None:
        return FREE if p[0] == "x" else None
    if info.kind == "protocol":
        return _value_as(base, p, relations)
    chain = relations.index.ancestors(p)
    if any(i is not None and i.name in protocols for _, i, _ in chain.chain):
        return 2
    return FREE if chain.unseen else None


def _value_as(base: Any, p: Any, relations: Relations) -> int | None:
    """How well the value of a literal goes as the protocol *p*. A whole number is written for
    a ``Double`` too."""
    score = relations.converts(base, p)
    return relations.converts(DOUBLE, p) if score is None and base == INT else score


def _arguments(a: Any, p: Any, relations: Relations, program: Program) -> int | None:
    """How well the type arguments of one class go for each other."""
    if a[1] in COVARIANT:
        score = _worst(map(relations.converts, a[2], p[2]))
        return score if score is None else min(score, 2)
    return _worst(_same(x, y, relations, program) for x, y in zip(a[2], p[2], strict=False))


def _keeps(found: Any, p: Any, relations: Relations, program: Program) -> bool:
    """Whether the associated types that *p* names are those of *found*."""
    pairs = [(x, y) for x, y in zip(found[2][1:], p[2][1:], strict=False) if y is not None]
    return None not in [_same(program.reduced(x), y, relations, program) for x, y in pairs]


def _class(a: Any, p: Any, relations: Relations, program: Program) -> int | None:
    if a[1] == p[1]:
        return _arguments(a, p, relations, program)
    if POINTERS.get(a[1]) == p[1]:
        return _worst([1, *(_same(x, y, relations, program) for x, y in zip(a[2], p[2], strict=False))])
    if p == RAW_POINTER and (a[1] in POINTERS or a[1] in POINTERS.values()):
        return 2
    wanted = relations.index.info(p)
    if wanted is None:
        return UNDECIDED
    held = relations.index.ancestors(a)
    for found, _, depth in held.chain:
        if found is not None and found[1] == p[1] and found[0] == p[0]:
            if wanted.kind == "protocol" and not _keeps(found, p, relations, program):
                return None
            return depth + 1
    return FREE if held.unknown else _unsaid(a, p, wanted, held.unseen, relations)


def _unsaid(a: Any, p: Any, wanted: TypeInfo, unseen: bool, relations: Relations) -> int | None:
    """The same where nothing written makes the class *a* a *p*."""
    if p == ANY_OBJECT:
        info = relations.index.info(a)
        return 5 if info is not None and info.kind in ("class", "actor") else None
    if wanted.name == "RawRepresentable" and wanted.library and not unseen:
        return 1 if _has_raw_type(a, relations) else None
    if wanted.kind != "protocol":
        return FREE if unseen and wanted.library and not _is_library(a, relations) else None
    return _unwritten(wanted, unseen)


def _unwritten(protocol: TypeInfo | None, unseen: bool) -> int | None:
    """How well a type goes as *protocol* that is not written to be one: it may be without
    saying so (``Sendable``), or the stubs leave it out. *unseen*: so may what it derives from."""
    if protocol is None or not protocol.library or protocol.kind != "protocol":
        return None
    return None if protocol.name in STATED and not unseen else _LIKELY


def _has_raw_type(a: Any, relations: Relations) -> bool:
    """An ``enum`` with a raw type is ``RawRepresentable``, any other type says so."""
    info = relations.index.info(a)
    bases = relations.index.bases(info) if info is not None and info.kind == "enum" else ()
    raw = relations.index.info(bases[0]) if bases else None
    return raw is not None and raw.kind != "protocol"


def _is_library(t: Any, relations: Relations) -> bool:
    info = relations.index.info(t)
    return info is not None and info.library


def _same(x: Type, y: Type, relations: Relations, program: Program) -> int | None:
    """A type argument goes for an equal one only."""
    x, y = program.reduced(x), program.reduced(y)
    if x is None or y is None or x == y:
        return SAME
    there, back = relations.converts(x, y), relations.converts(y, x)
    return None if there is None or back is None else SAME if x == y else FREE


def _parameter(a: Any, p: Any, relations: Relations) -> int | None:
    held = relations.index.ancestors(a)
    for found, _, depth in held.chain:
        if found is not None and found[0] == p[0] and found[1] == p[1]:
            return depth + 1
    if held.unseen or a[0] == "p":
        return FREE
    if a[1] not in relations.rigid:
        return FREE
    return None


def meets_bound(a: Any, p: Any, relations: Relations, *, extension: bool) -> bool:
    # An unwritten library conformance can keep a call viable, but cannot
    # establish that a constrained extension is available on an abstract T.
    if extension and a[0] == "v" and p[0] == "c":
        if _parameter(a, p, relations) is not None:
            return True
        return isinstance(relations, SwiftRelations) and relations.caller_meets(a, p)
    return relations.converts(a, p) is not None


class SwiftRelations(Relations):
    """The relations inside one member, with what Swift's own types bind."""

    program: Program
    caller: MemberInfo | None = None

    @property
    def bound_scope(self) -> tuple[Any, ...]:
        """A method can impose a tighter bound than its enclosing type."""
        return self.rigid, self.caller.id if self.caller else None

    def caller_meets(self, parameter: Any, protocol: Any) -> bool:
        caller = self.caller
        if caller is None or caller.place.params.get(parameter[2]) != parameter:
            return False
        local = ("v", caller.id, parameter[2])
        return any(
            t is not None and t[:2] == protocol[:2]
            for t, _, _ in self.index.ancestors(local).chain
        )

    def converts(self, a: Type, p: Type) -> int | None:
        if a is None or p is None:
            return FREE
        if a == p:
            return SAME
        if a[0] != "c" or p[0] != "c" or a[2] or p[2]:
            return super().converts(a, p)
        # The same in every body, as no type parameter is in either.
        score = self.index.answer(("sw goes", a, p), lambda: self._goes(a, p), FREE)
        return None if score == _NEVER else score

    def _goes(self, a: Type, p: Type) -> int:
        score = super().converts(a, p)
        return _NEVER if score is None else score

    def passes(self, a: Type, p: Type) -> int | None:
        """:meth:`converts` for an argument *a* itself, and not for a part of its type: a
        ``CGFloat`` goes for a ``Double``, but an array of them for no array of those."""
        score = self.converts(a, p)
        if score is not None or is_optional(a) or {sure(a), stripped(p)} != _TWO_REALS:
            return score
        return BY_VALUE + is_optional(p)

    def unify(self, p: Type, a: Type, owner: str, bound: Bindings) -> None:
        if p is None or a is None:
            return
        if a[0] == "l" and p[0] != "v":
            a = a[1]
        if p[0] == "v" and p[1] == owner:
            return self._bind(p, self._by_itself(a, p), bound)
        if p[0] == "p" or not mentions(p, owner):
            return
        if is_optional(p) and not is_optional(a):
            return self.unify(stripped(p), a, owner, bound)
        if p[0] != "y":
            super().unify(p, a, owner, bound)
        elif a is not None and a[0] == "y":
            self.unify(p[1], a[1], owner, bound)

    def _by_itself(self, a: Type, p: Any) -> Type:
        """The type an *a* has as a *p*: ``1`` is a ``Double`` where an ``Int`` does not go."""
        t = self.program.reduced(a)
        if a == t or t != INT or None not in [self.converts(t, b) for b in self.index.bounds(p)]:
            return t
        return DOUBLE

    def _bind(self, p: Any, a: Type, bound: Bindings) -> None:
        before = bound.get(p)
        if a is None or a == NULL or before == a:
            return
        if before is None or self.converts(before, a) not in (None, FREE):
            bound[p] = a


def common(relations: Relations, program: Program, arms: list[Type]) -> Type:
    """The type of a value that is one of *arms*."""
    known = [t for t in arms if t is not None and t != NULL]
    if not known:
        return None
    if len(known) == len(arms) and all(t == known[0] for t in known):
        return known[0]
    if any(map(is_unsure, known)):
        held = common(relations, program, [sure(t) for t in arms])
        return held if held is None or is_optional(held) else unsure(held)
    held = known[0]
    if None in arms:
        return None
    literals = all(t is not None and t[0] == "l" for t in known)
    for t in known[1:]:
        if relations.converts(t, held) in (None, FREE):
            if relations.converts(held, t) in (None, FREE):
                return None
            held = t
    if not literals:
        held = program.reduced(held)
    if NULL in arms and not is_optional(held):
        from .known import optional

        return optional(held)
    return held


def starts_with_dot(expr: Expr) -> bool:
    """Whether *expr* is ``.name`` or a chain that starts with one."""
    while expr is not None and expr[0] in ("member", "call", "index", "chain", "unwrap"):
        expr = expr[1]
    return expr is not None and expr[0] == "dot"


__all__ = ["ARRAY", "BY_VALUE", "SwiftRelations", "common", "converts", "starts_with_dot"]
