"""The PHP types that need a name of their own.

A class is ``src/a.php|space.name``, one of the bundled signatures ``~|space.name``, and
``src/a.php|class@..`` an anonymous one: two files may declare one full name. What nobody has read is ``("x", full name, args)``, a
scalar too, and an intersection is ``("x", "&", members)``. ``static`` is a type
parameter of the class whose code says it: the receiver of a call fixes it.
"""

from __future__ import annotations

from typing import Any

from ...types import Type

SCALARS = frozenset({"int", "float", "bool", "string"})
#: Nothing of that name, which is not the same as a name of unknown type.
MISSING: Any = ("missing",)
BOTH = "&"
EMPTY: Type = ("t", (), ())


def scalar(name: str) -> Type:
    return ("x", name, ())


def is_scalar(t: Type) -> bool:
    return t is not None and t[0] == "x" and t[1] in SCALARS


def is_array(t: Type) -> bool:
    return t is not None and t[0] in ("a", "t")


def is_object(t: Type) -> bool:
    return t is not None and t[0] in ("c", "x", "v", "f") and not is_scalar(t)


def is_class(t: Type) -> bool:
    """Whether *t* is a class that was read."""
    return t is not None and t[0] == "c"


def static_of(key: str) -> Type:
    return ("v", key, "static")


def is_static(t: Type) -> bool:
    return t is not None and t[0] == "v" and t[2] == "static"


def is_both(t: Type) -> bool:
    """Whether *t* is an object that is all of several types."""
    return t is not None and t[0] == "x" and t[1] == BOTH


def vague(t: Type) -> bool:
    """Whether *t* says no more than that something is there."""
    return t is None or t == ("a", None)


def full_name(key: str) -> str:
    """The full name of the class a key names."""
    return key.rpartition("|")[2].replace(".", "\\")
