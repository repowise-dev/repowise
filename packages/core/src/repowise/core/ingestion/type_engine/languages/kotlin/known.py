"""The library types the language itself speaks of, and the packages always in scope."""

from __future__ import annotations

from typing import Any

from ...frontend import LIBRARY
from ...types import Type

_STUBS = f"{LIBRARY}|"

#: What every file imports, all of one level.
DEFAULT_SPACES = (
    "kotlin",
    "kotlin.collections",
    "kotlin.text",
    "kotlin.io",
    "kotlin.sequences",
    "kotlin.ranges",
    "kotlin.comparisons",
    "kotlin.annotation",
    "kotlin.jvm",
    "java.lang",
)


def library_key(name: str) -> str:
    return _STUBS + name


def _type(name: str) -> tuple[Any, ...]:
    return ("c", _STUBS + name, ())


ANY, NOTHING, UNIT, BOOLEAN, CHAR, STRING = map(
    _type,
    (
        "kotlin.Any",
        "kotlin.Nothing",
        "kotlin.Unit",
        "kotlin.Boolean",
        "kotlin.Char",
        "kotlin.String",
    ),
)
INT, LONG = _type("kotlin.Int"), _type("kotlin.Long")
#: From the narrowest to the widest an operator gives.
NUMBERS: dict[Type, int] = {
    _type(f"kotlin.{name}"): width
    for width, name in enumerate(("Byte", "Short", "Int", "Long", "Float", "Double"))
}
UNSIGNED: dict[Type, int] = {
    _type(f"kotlin.{name}"): width
    for width, name in enumerate(("UByte", "UShort", "UInt", "ULong"))
}
#: Library types nothing can derive from.
FINAL = frozenset(
    {
        *(t[1] for t in (*NUMBERS, *UNSIGNED) if t is not None),
        *(t[1] for t in (UNIT, BOOLEAN, CHAR, STRING, NOTHING)),
        *(
            f"{_STUBS}kotlin.{name}"
            for name in (
                *("Array`1", "ByteArray", "ShortArray", "IntArray", "LongArray", "FloatArray"),
                *("DoubleArray", "CharArray", "BooleanArray", "Pair`2", "Triple`3", "Result`1"),
            )
        ),
    }
)
RANGES: dict[Type, Type] = {
    INT: _type("kotlin.ranges.IntRange"),
    LONG: _type("kotlin.ranges.LongRange"),
    CHAR: _type("kotlin.ranges.CharRange"),
}
ITERABLE = f"{_STUBS}kotlin.collections.Iterable`1"
LIST = f"{_STUBS}kotlin.collections.List`1"
ARRAY = f"{_STUBS}kotlin.Array`1"
MAP = f"{_STUBS}kotlin.collections.Map`2"
ENTRY = f"{MAP}.Entry`2"

#: What every value has: how many arguments it takes and what it gives.
UNIVERSAL: dict[str, tuple[int, Type]] = {
    "toString": (0, STRING),
    "equals": (1, BOOLEAN),
    "hashCode": (0, INT),
}
#: The function an operator between two values calls.
OPERATORS = {
    "+": "plus",
    "-": "minus",
    "*": "times",
    "/": "div",
    "%": "rem",
    "..": "rangeTo",
    "..<": "rangeUntil",
}
