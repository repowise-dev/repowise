"""Texts that are partly known, and what Python's text operations make of them."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from urllib.parse import quote, urljoin

from .expressions import Call, Expr, Function, Item, Text, Unread

_SLOT_RE = {
    "%": re.compile(r"%%|%(?:\((\w+)\))?[-+ #0]*\d*(?:\.\d+)?[a-zA-Z]"),
    "format": re.compile(r"\{\{|\}\}|\{([^{}!:.\[]*)[^{}]*\}"),
}
#: Text operations with holes to fill: ``"/users/%s" % x`` and ``"/users/{}".format(x)``.
FORMATS = frozenset(_SLOT_RE)
_AT_START = frozenset({"lstrip", "removeprefix"})
#: Text operations that cut something off one end.
TRIMS = _AT_START | {"strip", "rstrip", "removesuffix"}


@dataclass(frozen=True, slots=True)
class Hole:
    """A part only known at run time, and the text the code puts where none is given."""

    name: str
    unset: Template | None = None


@dataclass(frozen=True, slots=True)
class Param:
    """What *fn*'s caller passes as *name*, and the text *fn* puts for one that is not set.

    With *own* it is the attribute *name* of the object *fn* is called on, which
    neither its class nor a base of it gives a value, or that a subclass gives another.
    """

    fn: Function
    name: str
    unset: Template | None = None
    own: bool = False
    #: What ``urljoin`` makes of it: ``base`` keeps its host, ``path`` may replace the base's own.
    joined: str = ""


#: What stands for a value with too many alternatives. A path that holds it is not known.
UNSETTLED = Hole("")

#: A text: written parts, and a hole for each part the code does not settle.
Template = tuple[str | Hole | Param, ...]


def starts_with(template: Template) -> str:
    """The written text *template* opens with, empty when that is a hole."""
    return template[0] if template and isinstance(template[0], str) else ""


def is_setting(name: str) -> bool:
    """Whether *name* is written as a setting's: ``API_URL``."""
    return re.fullmatch(r"[A-Z][A-Z0-9_]{2,}", name) is not None


def is_unknown(template: Template) -> bool:
    """Whether *template* is a hole the code puts nothing in, or nothing at all."""
    match template:
        case (Hole(unset=None),):
            return True
    return not any(template)


def or_else(template: Template, unset: Template | None) -> Template:
    """``template or unset``.

    A parameter keeps *unset* until its caller is read, and a setting until the
    deployment is: it may give another value.
    """
    match template:
        case _ if unset is None or template == (UNSETTLED,):
            return template
        case (Param(unset=None) as piece,):
            return (replace(piece, unset=unset),)
        case (Hole(name=name, unset=None) as piece,) if is_setting(name):
            return (replace(piece, unset=unset),)
    return unset if is_unknown(template) else template


def written_out(template: Template) -> Template:
    """*template* with the text the code puts in each part that is not given."""
    return tuple(
        x
        for piece in template
        for x in (
            (piece,) if isinstance(piece, str) or piece.unset is None else written_out(piece.unset)
        )
    )


def quoted(template: Template, safe: str) -> Template:
    """*template* with its written parts percent-encoded."""
    return tuple(quote(p, safe=safe) if isinstance(p, str) else p for p in template)


def sliced(template: Template, start: int, stop: int | None) -> Template:
    """``template[start:stop]``, where the cut falls inside the written ends."""
    match template:
        case (Hole(unset=tuple() as unset) | Param(unset=tuple() as unset),):
            return (replace(template[0], unset=sliced(unset, start, stop)),)
    if len(template) == 1 and isinstance(template[0], str):
        return (template[0][start:stop],)
    return _cut(template, start, stop)


def _cut(template: Template, start: int, stop: int | None) -> Template:
    first, last = starts_with(template), template[-1] if template else ""
    if start >= 0 and stop is None and len(first) > start:
        return (first[start:], *template[1:])
    if not start and stop is not None and stop < 0 and isinstance(last, str) and len(last) >= -stop:
        return (*template[:-1], last[:stop])
    # An unknown end stays unknown, so ``base[:-1]`` is still a base.
    known = first if start else isinstance(last, str)
    return (UNSETTLED,) if known else template


def slots(call: Call, text: str) -> Iterator[Expr]:
    """*text*, the receiver of the format *call*, cut at its slots, each with what fills it."""
    at = taken = 0
    for slot in _SLOT_RE[call.name].finditer(text):
        yield Text(text[at : slot.start()])
        at = slot.end()
        if slot.group() in ("%%", "{{", "}}"):
            yield Text(slot.group()[0])
            continue
        key = slot.group(1) or ""
        filled = call.keywords.get(key)
        if key and call.name == "%":
            filled = Item(call.args[0], Text(key)) if call.args else None
        elif not key or key.isdigit():
            position = int(key) if key else taken
            taken += 1
            filled = call.args[position] if position < len(call.args) else None
        yield filled or Unread(key or "value")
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
    match path:
        case (Param() as piece, *rest):
            return (*_folder(base), "/", replace(piece, joined="path"), *rest)
    start = starts_with(path)
    if start.startswith("."):
        return (UNSETTLED,)
    if start.startswith("?") or not any(path):
        return (*base, *path)
    if re.match(r"\w+://", start):
        return path
    if start.startswith("/"):
        return (*_host(base), *path)
    return (*_folder(base), "/", *path)


def _host(base: Template) -> Template:
    """*base* up to its path. One that ends in a hole may be all host."""
    match base:
        case (Hole(unset=tuple() as unset) as setting,):
            return (replace(setting, unset=_host(unset)),)
        case (Param() as piece,):
            return (replace(piece, joined="base"),)
    if not base or not isinstance(base[-1], str):
        return base
    host, own = _host_and_path(starts_with(base))
    if own or len(base) == 1:
        return (host,)
    return base[: 2 if host else 1]


def filled(template: Template, given: Mapping[Param, Template]) -> Template:
    """*template* with what is *given* in the place of its parameters."""
    out: Template = ()
    for piece in template:
        text = given.get(piece) if isinstance(piece, Param) else None
        if text is None or not isinstance(piece, Param):
            out = (*out, piece)
        elif piece.joined == "path":
            out = url_joined(out, text)
        else:
            out = (*out, *(_host(text) if piece.joined else text))
    return out


def _folder(base: Template) -> Template:
    """*base* up to the last ``/`` of its path."""
    match base:
        case (Hole(unset=tuple() as unset) as setting,):
            return (replace(setting, unset=_folder(unset)),)
        case (*before, str() as last):
            host, own = _host_and_path(last) if not before else ("", last)
            return (*before, host + own[: max(own.rfind("/"), 0)])
    return base


def trimmed(template: Template, operation: str, what: Template) -> Template:
    """*template* after ``template.rstrip(what)`` or another of :data:`TRIMS`."""
    if operation == "strip":
        return trimmed(trimmed(template, "lstrip", what), "rstrip", what)
    if not template:
        return template
    first = operation in _AT_START
    end = template[0 if first else -1]
    if not isinstance(end, str) and end.unset:
        end = replace(end, unset=trimmed(end.unset, operation, what))
        return (end, *template[1:]) if first else (*template[:-1], end)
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
