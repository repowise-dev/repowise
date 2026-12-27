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


#: In the place of type arguments, on a value outside the repo: what kind of value it is.
#: Without one it is an object, made by code that nobody has read.
A_MODULE = (("m", ""),)
#: What a module there calls by that name: a class, a function or an object.
BY_NAME = (("m", "."),)
#: Read off an object. Whoever set it decides what it is, so it may have any name that
#: code of the repo has.
OFF_OBJECT = (("m", "?"),)
#: Functions of a library that make an instance of one of its classes.
FACTORIES = {
    "requests.session": "requests.Session",
    "requests.sessions.session": "requests.Session",
}
KINDS = (A_MODULE, BY_NAME, OFF_OBJECT)


def builtin(name: str, *args: Type) -> Any:
    """An instance of a class the bundled signatures declare (``typing.Generator``)."""
    module, _, last = name.partition(".")
    return ("c", f"~{module}|{last}", args)


def known_union(t: Type) -> Type:
    return None if t == NEVER else t
