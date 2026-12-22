"""Names of the types that Python's front end asks for."""

from __future__ import annotations

from typing import Any

from ...definitions import NEVER
from ...types import Type

#: A class object, nobody knows of which class.
SOME_CLASS: Any = ("y", None)
#: Nothing of that name, which is not the same as a name of unknown type.
MISSING: Any = ("missing",)
#: Annotations that leave the type to the value.
ANY_FORMS = frozenset(("x", f"typing.{name}", ()) for name in ("Final", "ClassVar", "TypeAlias"))


def builtin(name: str, *args: Type) -> Any:
    """An instance of a class the bundled signatures declare (``typing.Generator``)."""
    module, _, last = name.partition(".")
    return ("c", f"~{module}|{last}", args)


def known_union(t: Type) -> Type:
    return None if t == NEVER else t
