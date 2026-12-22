"""What an expression can be besides a value of some type. These never leave a body."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NamedTuple

from .types import Type

if TYPE_CHECKING:
    from .index import MemberInfo
    from .walk import Env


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


@dataclass(frozen=True, slots=True)
class Held:
    """A value called like a function, and the field or property that holds it."""

    type: Type
    member: MemberInfo | None


@dataclass(frozen=True, slots=True)
class Hint:
    """What an unread library call on a ``Repo<T>`` or ``Get<T>()`` may give. It counts
    only where ``T`` has the member that is asked for."""

    type: Type


@dataclass(frozen=True, slots=True)
class Deferred:
    """An argument whose type comes from the parameter it goes to."""

    expr: tuple[Any, ...]
    env: Env


Value = Type | TypeName | Namespace | Either | Group | Held | Hint | Deferred


def value_type(value: Value) -> Type:
    """The type of *value* read as a plain value; None for what is not one."""
    if value is None or isinstance(value, tuple):
        return value
    return value.type if isinstance(value, (Either, Held)) else None
