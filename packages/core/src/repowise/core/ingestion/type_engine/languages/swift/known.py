"""The types of Swift's library that the language itself uses."""

from __future__ import annotations

from ...frontend import LIBRARY
from ...types import Type


def library_key(name: str, arity: int = 0) -> str:
    return f"{LIBRARY}|{name}" + (f"`{arity}" if arity else "")


def _plain(name: str) -> Type:
    return ("c", library_key(name), ())


ANY = _plain("Any")
ANY_OBJECT = _plain("AnyObject")
ANY_HASHABLE = _plain("AnyHashable")
BOOL = _plain("Bool")
INT = _plain("Int")
DOUBLE = _plain("Double")
STRING = _plain("String")
CHARACTER = _plain("Character")
ERROR: Type = ("c", library_key("Error", 1), (None,))
VOID: Type = ("t", (), ())

OPTIONAL = library_key("Optional", 1)
ARRAY = library_key("Array", 1)
SET = library_key("Set", 1)
DICTIONARY = library_key("Dictionary", 2)
RANGE = library_key("Range", 1)
CLOSED_RANGE = library_key("ClosedRange", 1)
FROM = library_key("PartialRangeFrom", 1)
UP_TO = library_key("PartialRangeUpTo", 1)
THROUGH = library_key("PartialRangeThrough", 1)

RAW_POINTER = _plain("UnsafeRawPointer")
#: The pointers that go as one that writes less, by their names.
POINTERS = {
    library_key("UnsafeMutablePointer", 1): library_key("UnsafePointer", 1),
    library_key("UnsafeMutableRawPointer"): library_key("UnsafeRawPointer"),
    library_key("UnsafeMutableBufferPointer", 1): library_key("UnsafeBufferPointer", 1),
    library_key("UnsafeMutableRawBufferPointer"): library_key("UnsafeRawBufferPointer"),
}

#: The types whose values go where those of a wider element are wanted.
COVARIANT = frozenset({ARRAY, SET, DICTIONARY, OPTIONAL})

WHOLE = frozenset(
    _plain(f"{sign}Int{size}") for sign in ("", "U") for size in ("", "8", "16", "32", "64")
)
REAL = frozenset({DOUBLE, _plain("Float"), _plain("CGFloat")})
_TEXT = frozenset(map(_plain, ("Character", "Substring", "StaticString", "Unicode.Scalar")))

#: What a literal of each kind goes as besides its own type, and the protocols of the
#: other types that take one.
LITERALS: dict[str, tuple[frozenset[Type], tuple[str, ...]]] = {
    "Int": (WHOLE | REAL, ("ExpressibleByIntegerLiteral", "ExpressibleByFloatLiteral")),
    "Double": (REAL, ("ExpressibleByFloatLiteral",)),
    "String": (
        _TEXT,
        (
            "ExpressibleByStringLiteral",
            "ExpressibleByStringInterpolation",
            "ExpressibleByUnicodeScalarLiteral",
            "ExpressibleByExtendedGraphemeClusterLiteral",
        ),
    ),
    "Array": (frozenset(), ("ExpressibleByArrayLiteral",)),
    "Dictionary": (frozenset(), ("ExpressibleByDictionaryLiteral",)),
}


def optional(t: Type) -> Type:
    """A *t* that may be missing."""
    return t if is_optional(t) else ("c", OPTIONAL, (t,))


def is_optional(t: Type) -> bool:
    return t is not None and t[0] == "c" and t[1] == OPTIONAL


def stripped(t: Type) -> Type:
    """*t* without every ``?`` on it."""
    while t is not None and is_optional(t):
        t = t[2][0]
    return t


def literal(name: str, t: Type) -> Type:
    """A value of the type *t* that is written out as the literal *name*."""
    return ("l", t, (name,))
