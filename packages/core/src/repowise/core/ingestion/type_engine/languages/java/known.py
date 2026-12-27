"""The types the language itself speaks of, and how its primitives relate."""

from __future__ import annotations

from typing import Any

from ...frontend import LIBRARY
from ...types import Type

_STUBS = f"{LIBRARY}|"


def library(name: str, *args: Type) -> tuple[Any, ...]:
    return ("c", _STUBS + name, args)


OBJECT, STRING = library("java.lang.Object"), library("java.lang.String")
VOID, BOOLEAN = library("void"), library("boolean")
EXCEPTION = library("java.lang.Exception")
CLASS = f"{_STUBS}java.lang.Class`1"
ITERABLE = f"{_STUBS}java.lang.Iterable`1"
#: The numeric primitives, and those a value of each widens to, nearest first.
_WIDER = {
    "byte": "short int long float double",
    "short": "int long float double",
    "char": "int long float double",
    "int": "long float double",
    "long": "float double",
    "float": "double",
    "double": "",
}
WIDER: dict[Type, tuple[Type, ...]] = {
    library(name): tuple(map(library, wider.split())) for name, wider in _WIDER.items()
}
PRIMITIVES: dict[str, tuple[Any, ...]] = {
    name: library(name) for name in (*_WIDER, "boolean", "void")
}
_BOXES = {"int": "Integer", "char": "Character"}
#: The class that holds a value of each primitive, and the other way round.
BOX: dict[Type, Type] = {
    t: library(f"java.lang.{_BOXES.get(name, name.capitalize())}") for name, t in PRIMITIVES.items()
}
UNBOX: dict[Type, Type] = {box: t for t, box in BOX.items()}
#: What an array is besides an ``Object``.
OF_ARRAYS = (library("java.lang.Cloneable"), library("java.io.Serializable"))
#: Added to the score of a conversion that makes or opens a box.
BOXING = 100
#: Library classes nothing can derive from.
FINAL = frozenset({STRING[1], *(box[1] for box in UNBOX if box is not None)})


def boxed(t: Type) -> Type:
    return BOX.get(t, t)
