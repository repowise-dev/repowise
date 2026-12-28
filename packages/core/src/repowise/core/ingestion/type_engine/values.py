"""What an expression can be besides a value of some type. These never leave a body."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol

from .types import Type, union

if TYPE_CHECKING:
    from .frontend import Place
    from .index import Index, MemberInfo


class Scope(Protocol):
    """Where in a body an expression is read. What else it holds is its reader's."""

    @property
    def at(self) -> Place: ...


class Hit(NamedTuple):
    """A member found on a type."""

    member: MemberInfo
    #: The type parameters of its owner, as the receiver fixes them.
    bindings: Mapping[Any, Type]
    #: Steps from the receiver's type to the owner.
    depth: int


@dataclass(frozen=True, slots=True)
class TypeName:
    """A type's own name: static members, nested types, a construction."""

    type: Type


@dataclass(frozen=True, slots=True)
class Namespace:
    path: str


@dataclass(frozen=True, slots=True)
class Either:
    """A variable named as its type, which may be read as either (``Color Color``)."""

    type: Type


@dataclass(frozen=True, slots=True)
class Group:
    """The functions of one name."""

    name: str
    hits: tuple[Hit, ...]
    receiver: Value = None
    targs: tuple[Type, ...] = ()
    #: The receiver has bases or library members nobody has read.
    unseen: bool = False
    #: Functions of the name that cannot be called like this, or that something nobody
    #: read may hide.
    doubtful: tuple[Hit, ...] = ()


@dataclass(frozen=True, slots=True)
class Held:
    """A value called like a function, and the field or property that holds it."""

    type: Type
    member: MemberInfo | None


@dataclass(frozen=True, slots=True)
class Deferred:
    """An argument whose type comes from the parameter it goes to."""

    expr: tuple[Any, ...]
    env: Scope


@dataclass(frozen=True, slots=True)
class Several:
    """One of these, where the receiver can be several types."""

    values: tuple[Value, ...]


Value = Type | TypeName | Namespace | Either | Group | Held | Deferred | Several


def value_type(value: Value) -> Type:
    """The type of *value* read as a plain value; None for what is not one."""
    if value is None or isinstance(value, tuple):
        return value
    return value.type if isinstance(value, (Either, Held)) else None


def several(values: Iterable[Value]) -> Value:
    """What is one of *values*. One that is not known makes the whole unknown."""
    distinct: list[Value] = []
    for value in values:
        if value is None:
            return None
        distinct += [value] if value not in distinct else []
    if len(distinct) < 2:
        return distinct[0] if distinct else None
    if all(isinstance(value, tuple) for value in distinct):
        return union(value_type(value) for value in distinct)
    return Several(tuple(distinct))


def leaving(value: Value) -> Type:
    """The type of *value* where a class or a function is a value like any other."""
    if isinstance(value, TypeName):
        return ("y", value.type) if value.type is not None else None
    if isinstance(value, Group) and len(value.hits) == 1:
        receiver = value.receiver
        held = leaving(receiver) if isinstance(receiver, TypeName) else value_type(receiver)
        return ("b", value.hits[0].member.id, held, None)
    if isinstance(value, Several):
        return union(leaving(one) for one in value.values)
    return value_type(value)


def entered(value: Value, index: Index) -> Value:
    """The class or function that a type made by :func:`leaving` stands for."""
    if not isinstance(value, tuple):
        return value
    if value[0] == "y":
        return TypeName(value[1])
    if value[0] == "b" and (member := index.member(value[1])) is not None:
        receiver = entered(value[2], index)
        on = value_type(receiver.type if isinstance(receiver, TypeName) else receiver)
        seen = index.as_ancestor(on, member.owner.key) if member.owner and on else None
        fixed = index.bindings(member.owner, seen[0]) if member.owner and seen and seen[0] else {}
        return Group(member.name, (Hit(member, fixed, seen[1] if seen else 0),), receiver)
    return value
