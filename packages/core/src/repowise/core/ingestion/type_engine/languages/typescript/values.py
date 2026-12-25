"""Names of the types that TypeScript's front end asks for."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ...types import NULL, Type

#: The bundled file of what every program has.
GLOBALS = "~es"
#: Nothing of that name, which is not the same as a name of unknown type.
MISSING: Any = ("missing",)
#: In the place of type arguments, on what lies outside the repo: a module.
A_MODULE = (("m", ""),)
#: Functions of a package that make an instance of one of its types, a default import's
#: ``default`` left out.
FACTORIES = {
    "axios.create": "axios.AxiosInstance",
    "got.extend": "got.Got",
    "ky.create": "ky.KyInstance",
    "ky.extend": "ky.KyInstance",
}
#: The type of ``this`` in the members of a class, whatever extends it.
THIS = "this"


def builtin(name: str, *args: Type) -> Any:
    """An instance of a type the bundled files declare for every program."""
    return ("c", f"{GLOBALS}|{name}", args)


STRING, NUMBER, BOOLEAN = builtin("String"), builtin("Number"), builtin("Boolean")
#: What ``string``, ``void`` and the like are. ``any`` and ``unknown`` say nothing.
PRIMITIVES: dict[str, Type] = {
    "string": STRING,
    "number": NUMBER,
    "boolean": BOOLEAN,
    "bigint": builtin("BigInt"),
    "symbol": builtin("Symbol"),
    "RegExp": builtin("RegExp"),
    "object": builtin("Object"),
    "void": NULL,
    "undefined": NULL,
    "null": NULL,
    "never": ("u", ()),
}
#: The types whose values are no objects: one of them is never another.
PLAIN = frozenset(t[1] for t in PRIMITIVES.values() if t is not None and t[0] == "c") - {
    f"{GLOBALS}|RegExp",
    f"{GLOBALS}|Object",
}
#: What a function gives that tells what its argument is (``x is T``).
IS = f"{GLOBALS}|Is"
RECORD = f"{GLOBALS}|Record"
#: The last parameter of a function type that takes any number: around the list of them.
REST_OF = f"{GLOBALS}|Rest"
ARRAY, PROMISE = f"{GLOBALS}|Array", f"{GLOBALS}|Promise"


def array(elem: Type) -> Type:
    return ("c", ARRAY, (elem,))


def promise(t: Type) -> Type:
    return ("c", PROMISE, (t,))


def merged(parts: Iterable[Any]) -> Type:
    """What has the members of all of *parts* at once."""
    flat: dict[Any, None] = {}
    for part in parts:
        flat.update(dict.fromkeys(part[1] if part is not None and part[0] == "i" else (part,)))
    return next(iter(flat)) if len(flat) == 1 else ("i", tuple(flat))
