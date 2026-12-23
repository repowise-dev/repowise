"""Texts that are partly known, and what Python's text operations make of them."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import urljoin

from .expressions import Call, Expr, Function, Text, Unread

_SLOT_RE = {"%": re.compile(r"%[sdr]"), "format": re.compile(r"\{[^{}]*\}")}
#: Text operations with holes to fill: ``"/users/%s" % x`` and ``"/users/{}".format(x)``.
FORMATS = frozenset(_SLOT_RE)
_AT_START = frozenset({"lstrip", "removeprefix"})
#: Text operations that cut something off one end.
TRIMS = _AT_START | {"strip", "rstrip", "removesuffix"}


@dataclass(frozen=True)
class Hole:
    """A part only known at run time."""

    name: str


@dataclass(frozen=True)
class Param:
    """What *fn*'s caller passes as *name*."""

    fn: Function
    name: str


#: What stands for a value with too many alternatives. A path that holds it is not known.
UNSETTLED = Hole("")

#: A text: written parts, and a hole for each part the code does not settle.
Template = tuple[str | Hole | Param, ...]


def starts_with(template: Template) -> str:
    """The written text *template* opens with, empty when that is a hole."""
    return template[0] if template and isinstance(template[0], str) else ""


def slots(call: Call, text: str) -> Iterator[Expr]:
    """*text*, the receiver of the format *call*, cut at its slots, each with what fills it."""
    at = taken = 0
    for slot in _SLOT_RE[call.name].finditer(text):
        key = "" if call.name == "%" else re.split(r"[:!.\[]", slot.group()[1:-1])[0]
        filled = call.keywords.get(key)
        if not key or key.isdigit():
            position = int(key) if key else taken
            taken += 1
            filled = call.args[position] if position < len(call.args) else None
        yield Text(text[at : slot.start()])
        yield filled or Unread(key or "value")
        at = slot.end()
    yield Text(text[at:])


def _host_and_path(url: str) -> tuple[str, str]:
    """*url* cut after its host: ``http://h/a`` is ``http://h`` and ``/a``."""
    end = url.find("/", url.find("://") + 3) if "://" in url else 0
    return (url[:end], url[end:]) if end >= 0 else (url, "")


def url_joined(base: Template, path: Template) -> Template:
    """``urljoin(base, path)``: a rooted path replaces the base's own, any other its last part."""
    if all(isinstance(piece, str) for piece in (*base, *path)):
        try:
            return (urljoin("".join(map(str, base)), "".join(map(str, path))),)
        except ValueError:  # an invalid host
            return (UNSETTLED,)
    start = starts_with(path)
    if start.startswith("."):
        return (UNSETTLED,)
    if start.startswith("?") or not any(path):
        return (*base, *path)
    if re.match(r"\w+://", start):
        return path
    last = base[-1] if base else None
    if start.startswith("/"):
        return (*_host(base), *path)
    if not isinstance(last, str):
        return (*base, "/", *path)
    host, own = _host_and_path(last) if len(base) == 1 else ("", last)
    return (*base[:-1], host + (own[: own.rfind("/") + 1] or "/"), *path)


def _host(base: Template) -> Template:
    """*base* up to its path. One that ends in a hole may be all host."""
    if not base or not isinstance(base[-1], str):
        return base
    host, own = _host_and_path(starts_with(base))
    if own or len(base) == 1:
        return (host,)
    return base[: 2 if host else 1]


def trimmed(template: Template, operation: str, what: Template) -> Template:
    """*template* after ``template.rstrip(what)`` or another of :data:`TRIMS`."""
    if operation == "strip":
        return trimmed(trimmed(template, "lstrip", what), "rstrip", what)
    if not template:
        return template
    first = operation in _AT_START
    end = template[0 if first else -1]
    if not isinstance(end, str):
        return template
    if not all(isinstance(piece, str) for piece in what):
        return (UNSETTLED,)
    cut: str = getattr(end, operation)("".join(map(str, what)))
    return (cut, *template[1:]) if first else (*template[:-1], cut)


def replaced(template: Template, old: str, new: Template) -> Template:
    """*template* with *new* for each *old* in its written parts."""
    out: list[str | Hole | Param] = []
    for piece in template:
        first, *rest = piece.split(old) if old and isinstance(piece, str) else [piece]
        out.append(first)
        for part in rest:
            out += [*new, part]
    return tuple(out)
