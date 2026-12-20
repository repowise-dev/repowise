"""The base names of decorator and annotation tokens, shared by every reader."""

from __future__ import annotations

import re
from collections.abc import Iterable

# Python decorators that make a function an attribute read, not a call.
PROPERTY_DECORATORS = frozenset({"property", "cached_property"})
_PROPERTY_ACCESSOR_SUFFIXES = (".setter", ".getter", ".deleter")
#: Quoted literals, blanked before splitting on ``@`` so an argument such as
#: ``"/deprecated"`` or ``"@x"`` never becomes a token of its own.
QUOTED_STRING_RE: re.Pattern[str] = re.compile(r'"[^"]*"')


def decorator_base(raw: str) -> str:
    """``@app.route("/x")`` -> ``app.route``; ``"Deprecated\n public"`` -> ``Deprecated``.

    Strips a leading ``@`` and any call-argument tail. Without a tail only the
    first word is kept, so visibility keywords trailing a Java/Kotlin modifier
    blob fragment are dropped. Handles ONE token: callers holding a
    multi-annotation blob split on ``@`` first.
    """
    base = raw.lstrip("@").strip()
    paren = base.find("(")
    if paren >= 0:
        return base[:paren].strip()
    parts = base.split()
    return parts[0] if parts else base


def decorator_bases(decorators: Iterable[str]) -> list[str]:
    """The base name of every annotation in *decorators*, one per ``@`` token."""
    return [
        decorator_base(token)
        for blob in decorators
        for token in QUOTED_STRING_RE.sub('""', str(blob)).split("@")
        if token.strip()
    ]


def is_property_getter(decorators: Iterable[str]) -> bool:
    """A ``@property`` or ``@cached_property`` getter, qualified or not."""
    return any(decorator_base(d).rpartition(".")[2] in PROPERTY_DECORATORS for d in decorators)


def is_property_accessor(decorators: Iterable[str]) -> bool:
    """A property getter, or a ``@name.setter`` / ``.getter`` / ``.deleter`` beside it."""
    return is_property_getter(decorators) or any(
        decorator_base(d).endswith(_PROPERTY_ACCESSOR_SUFFIXES) for d in decorators
    )


def property_mutator_role(decorators: Iterable[str]) -> str | None:
    """``"setter"`` or ``"deleter"`` for a ``@name.setter`` / ``@name.deleter`` def, else None."""
    for d in decorators:
        prop, dot, role = decorator_base(d).rpartition(".")
        if prop and dot and role in ("setter", "deleter"):
            return role
    return None
