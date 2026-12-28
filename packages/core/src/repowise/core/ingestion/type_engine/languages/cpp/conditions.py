"""Whether a function template exists for the types it is called with: what the usual
``std::enable_if`` conditions on its type parameters say of them."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from ...facts import Member, TRef
from ...types import Type
from .names import bare, is_const, is_unseen

_TOKEN_RE = re.compile(
    r"(?:std::)?is_(?P<trait>\w+?)(?:_v<(?P<a>[\w:,<>]*?)>|<(?P<b>[\w:,<>]*?)>::value)(?=[|&)]|$)"
    r"|(?P<plain>\b(?:true|false)\b)|(?P<sign>&&|\|\||[!()])"
)
_BARE_RE = re.compile(r"(?:std::)?(?:decay|remove_reference|remove_cv|remove_cvref)_t<(\w+)>")
_FLOATS = frozenset({"float", "double", "long double"})

#: The kind of a type, given that its class is an ``enum`` or not.
Kind = Callable[[Type], str | None]
Truth = bool | None


def exists(decl: Member, owner: str, bindings: Mapping[Any, Type], kind: Kind) -> Truth:
    """Whether the function *decl* can be made with *bindings*, None where nobody knows.
    *owner*: the member whose type parameters they are. *kind* says what a type is."""
    result: Truth = True
    for written in conditions_of(decl):
        held = _Condition(written, owner, bindings, kind).read()
        if held is False:
            return False
        result = result and held
    return result


def conditions_of(decl: Member) -> Iterator[str]:
    """The conditions that *decl* is made on, as written, empty for one nobody can read."""
    refs = [b.type for b in decl.bounds if b.param[:1] in "=#"]
    for ref in refs:
        if ref is not None and ref[0] == "fn":
            # A macro: only its text would say what it asks.
            yield ""
        yield from _condition_in(ref)
    yield from _condition_in(decl.ret)


def _condition_in(ref: TRef) -> Iterator[str]:
    """What the ``enable_if`` that *ref* writes asks."""
    while ref is not None and ref[0] in ("const", "ref", "arr"):
        ref = ref[1]
    if ref is None or ref[0] != "n":
        return
    if ref[1] == "type" and ref[3] is not None:
        ref = ref[3]
    if ref[0] == "n" and ref[1] in ("enable_if", "enable_if_t") and ref[2]:
        yield _written(ref[2][0])


def _written(ref: TRef) -> str:
    """*ref* as the code has it, empty where it is none of the usual ones."""
    if ref is None or ref[0] not in ("n", "val", "prim"):
        return ""
    if ref[0] != "n":
        return str(ref[1])
    args = "" if ref[2] is None else f"<{','.join(map(_written, ref[2]))}>"
    return (f"{_written(ref[3])}::" if ref[3] is not None else "") + f"{ref[1]}{args}"


class _Condition:
    """``!is_a_v<T> && (is_b<T>::value || is_c_v<T>)``, read from the left."""

    def __init__(self, written: str, owner: str, bindings: Mapping[Any, Type], kind: Kind) -> None:
        self._owner, self._bindings, self._kind = owner, bindings, kind
        self._tokens = list(_TOKEN_RE.finditer(written))
        self._known = bool(written) and "".join(t[0] for t in self._tokens) == written
        self._at = 0

    def read(self) -> Truth:
        return self._any() if self._known else None

    def _next(self, *signs: str) -> bool:
        if self._at < len(self._tokens) and self._tokens[self._at]["sign"] in signs:
            self._at += 1
            return True
        return False

    def _any(self) -> Truth:
        found = [self._all()]
        while self._next("||"):
            found.append(self._all())
        return True if True in found else None if None in found else False

    def _all(self) -> Truth:
        found = [self._one()]
        while self._next("&&"):
            found.append(self._one())
        return False if False in found else None if None in found else True

    def _one(self) -> Truth:
        if self._next("!"):
            held = self._one()
            return None if held is None else not held
        if self._next("("):
            held = self._any()
            self._next(")")
            return held
        token = self._tokens[self._at] if self._at < len(self._tokens) else None
        if token is None or token["sign"]:
            return None
        self._at += 1
        if token["plain"]:
            return bool(token["plain"] == "true")
        types = [self._type(name) for name in (token["a"] or token["b"] or "").split(",")]
        return None if None in types else self._holds(token["trait"], types)

    def _type(self, name: str) -> Type:
        plain = _BARE_RE.fullmatch(name)
        t = self._bindings.get(("v", self._owner, plain[1] if plain else name))
        if t is None and name in ("int", "bool", "char", "float", "double", "void"):
            return ("x", name, ())
        return bare(t) if plain else t

    def _holds(self, trait: str, types: list[Type]) -> Truth:
        t = types[0]
        assert t is not None
        if trait == "same" and len(types) == 2:
            return None if any(self._kind(bare(one)) is None for one in types) else t == types[1]
        if len(types) != 1:
            return None
        if trait in ("lvalue_reference", "rvalue_reference", "reference"):
            how = t[2] if t[0] == "&" else ""
            return how in {"l": ("&",), "r": ("&&",)}.get(trait[0] if trait != "reference" else "", ("&", "&&"))
        if trait == "const":
            return t[0] != "&" and is_const(t)
        kind = self._kind(bare(t))
        if kind is None:
            return None
        wanted = {"integral": {"integer"}, "floating_point": {"float"}, "arithmetic": {"integer", "float"}}
        if trait not in wanted and trait not in ("enum", "class", "pointer", "void"):
            return None
        return t[0] != "&" and kind in wanted.get(trait, {trait})


def kind_of(t: Type, is_enum: Callable[[Type], bool | None], numbers: frozenset[str]) -> str | None:
    """What sort of type *t* is, in the words of the traits, None where nobody knows."""
    if t is None or t[0] in ("v", "p", "f") or is_unseen(t):
        return None
    if t[0] == "a":
        return "pointer"
    if t[0] == "c":
        enum = is_enum(t)
        return None if enum is None else "enum" if enum else "class"
    if t[0] == "x" and t[1] in numbers:
        return "float" if t[1] in _FLOATS else "integer"
    return "void" if t[0] == "x" and t[1] == "void" else None
