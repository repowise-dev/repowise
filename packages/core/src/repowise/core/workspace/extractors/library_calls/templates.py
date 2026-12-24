"""Texts that are partly known, and what Python's text operations make of them."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from functools import partial
from typing import Any
from urllib.parse import quote, urljoin

from .expressions import Call, Expr, Function, Item, Text, Unread

_SLOT_RE = {
    "%": re.compile(r"%%|%(?:\((\w+)\)|(\d+)\$)?[-+ #0]*\d*(?:\.\d+)?[a-zA-Z]"),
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
    #: Only its host is used: ``urljoin`` with a rooted path drops the path of its value.
    host_only: bool = False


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
    #: ``urljoin`` puts it after a base, whose own path it may replace.
    joined: bool = False
    #: *fn* calls it: it is a function, and stands for the verb it sends.
    called: bool = False
    #: What the code does to the passed text, first to last. *unset* has it done already.
    edits: tuple[Edit, ...] = ()

    def given(self, text: Template) -> Template:
        """What stands for the parameter when its caller passes *text*."""
        for operation, args in self.edits:
            text = _EDITS[operation](text, *args)
        return or_else(text, self.unset)


#: What stands for a value with too many alternatives. A path that holds it is not known.
UNSETTLED = Hole("")

#: A text: written parts, and a hole for each part the code does not settle.
Template = tuple[str | Hole | Param, ...]
#: The name of one of :data:`_EDITS`, and its arguments after the text.
Edit = tuple[str, tuple[Any, ...]]


def merged(pieces: Iterable[str | Hole | Param]) -> Template:
    """*pieces* as one template: written parts next to each other are one, and none is empty."""
    out: list[str | Hole | Param] = []
    for piece in pieces:
        if isinstance(piece, str) and out and isinstance(out[-1], str):
            out[-1] += piece
        elif piece != "":
            out.append(piece)
    return tuple(out)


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


def _edited(piece: Hole | Param, operation: str, *args: Any) -> Template:
    """*piece* after *operation* of :data:`_EDITS`."""
    if piece == UNSETTLED:
        return (piece,)
    unset = _EDITS[operation](piece.unset, *args) if piece.unset is not None else None
    if isinstance(piece, Param):
        return _edited_param(piece, unset, (operation, args))
    return _edited_hole(piece, unset, (operation, args))


def _edited_param(piece: Param, unset: Template | None, edit: Edit) -> Template:
    """*piece*, which keeps *edit* for the text its caller passes."""
    written = all(isinstance(x, str) for a in edit[1] if isinstance(a, tuple) for x in a)
    return (replace(piece, unset=unset, edits=(*piece.edits, edit)),) if written else (UNSETTLED,)


def _edited_hole(piece: Hole, unset: Template | None, edit: Edit) -> Template:
    """*piece* after *edit*, which makes *unset* of its default.

    A setting whose path it changes is its default from here on: a deployed value
    would come without the change.
    """
    operation, args = edit
    if operation == "host":
        return (replace(piece, unset=unset, host_only=True),)
    if not is_setting(piece.name):
        return (piece,)
    same = unset is None or unset == trimmed(piece.unset or (), "rstrip", ("/",))
    if (operation == "folder" and same) or (operation in TRIMS and args == (("/",),)):
        return (replace(piece, unset=unset),)
    return unset if unset is not None else (Hole("value"),)


def quoted(template: Template, safe: str) -> Template:
    """*template* percent-encoded."""
    return merged(
        x
        for piece in template
        for x in (
            (quote(piece, safe=safe),) if isinstance(piece, str) else _edited(piece, "quote", safe)
        )
    )


def sliced(template: Template, start: int, stop: int | None) -> Template:
    """``template[start:stop]``, where the cut falls inside the written ends."""
    if len(template) == 1:
        return _sliced_piece(template[0], start, stop)
    if start and stop is not None:
        return sliced(sliced(template, start, None), 0, stop) if stop < 0 < start else (UNSETTLED,)
    if not template or not (start or stop):
        return template if stop is None else ()
    if start < 0 or (stop or 0) > 0:
        return (UNSETTLED,)
    return _without_end(template, start, stop)


def _without_end(template: Template, start: int, stop: int | None) -> Template:
    """*template* without its first *start* characters, or without its last *-stop*."""
    end = template[0 if start else -1]
    if isinstance(end, str) and len(end) < abs(start or stop or 0):
        return (UNSETTLED,)
    # An unknown end stays unknown, so ``base[:-1]`` is still a base.
    cut = _sliced_piece(end, start, stop)
    return merged((*cut, *template[1:]) if start else (*template[:-1], *cut))


def _sliced_piece(piece: str | Hole | Param, start: int, stop: int | None) -> Template:
    if isinstance(piece, str):
        return merged((piece[start:stop],))
    return _edited(piece, "slice", start, stop)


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
        if call.name == "%" and slot.group(2):  # Java's `%2$s`, the second argument
            position = int(slot.group(2)) - 1
            yield call.args[position] if 0 <= position < len(call.args) else Unread("value")
            continue
        filled = call.keywords.get(key)
        if key and call.name == "%":
            filled = Item(call.args[0], Text(key)) if call.args else None
        elif not key or key.isdigit():
            position = int(key) if key else taken
            taken += 1
            filled = call.args[position] if position < len(call.args) else None
        yield filled or Unread(key or "value")
    yield Text(text[at:])


def url_joined(base: Template, path: Template) -> Template:
    """``urljoin(base, path)``: a rooted path replaces the base's own, any other its last part."""
    if all(isinstance(piece, str) for piece in (*base, *path)):
        try:
            return merged((urljoin("".join(map(str, base)), "".join(map(str, path))),))
        except ValueError:  # an invalid host
            return (UNSETTLED,)
    match path:
        case (Param() as piece, *rest):
            return merged((*_folder(base), "/", replace(piece, joined=True), *rest))
    start = starts_with(path)
    if start.startswith("."):
        return (UNSETTLED,)
    if start.startswith("?") or not any(path):
        return merged((*base, *path))
    if re.match(r"\w+://", start):
        return path
    if start.startswith("/"):
        return merged((*_host(base), *path))
    return merged((*_folder(base), "/", *path))


def _host(base: Template) -> Template:
    """*base* up to its path. One that ends in a hole may be all host."""
    out: list[str | Hole | Param] = []
    for i, piece in enumerate(base):
        if not isinstance(piece, str):
            out += [piece] if i else _edited(piece, "host")
            continue
        after = piece.find("://") + 3 if "://" in piece else 0  # `${scheme}://h` too
        end = piece.find("/", after)
        out.append(piece if end < 0 else piece[:end])
        if end >= 0:
            break
    return merged(out)


def _folder(base: Template) -> Template:
    """*base* up to the last ``/`` of its path."""
    for i in range(len(base) - 1, -1, -1):
        piece = base[i]
        if isinstance(piece, str):
            after = piece.find("://") + 3 if not i and "://" in piece else 0
            if (end := piece.rfind("/", after)) >= 0:
                return merged((*base[:i], piece[:end]))
        elif not i and len(base) == 1:
            return _edited(piece, "folder")
    return base


def filled(template: Template, given: Mapping[Param, Template]) -> Template:
    """*template* with what is *given* in the place of its parameters."""
    out: Template = ()
    for piece in template:
        text = given.get(piece) if isinstance(piece, Param) else None
        if text is None or not isinstance(piece, Param):
            out = (*out, piece)
        else:
            out = url_joined(out, text) if piece.joined else (*out, *text)
    return merged(out)


def trimmed(template: Template, operation: str, what: Template) -> Template:
    """*template* after ``template.rstrip(what)`` or another of :data:`TRIMS`."""
    if operation == "strip":
        return trimmed(trimmed(template, "lstrip", what), "rstrip", what)
    if not template:
        return template
    first = operation in _AT_START
    end = template[0 if first else -1]
    rest = template[1:] if first else template[:-1]
    if not isinstance(end, str):
        cut = _edited(end, operation, what)
    elif not all(isinstance(piece, str) for piece in what):
        return (UNSETTLED,)
    else:
        cut = merged((getattr(end, operation)("".join(map(str, what))),))
        if not cut and operation in ("lstrip", "rstrip"):
            return trimmed(rest, operation, what)
    return merged((*cut, *rest) if first else (*rest, *cut))


def replaced(template: Template, old: str, new: Template) -> Template:
    """*template* with *new* for each *old* in it."""
    out: list[str | Hole | Param] = []
    for piece in template:
        if not isinstance(piece, str):
            out += _edited(piece, "replace", old, new)
            continue
        first, *rest = piece.split(old) if old else [piece]
        out.append(first)
        for part in rest:
            out += [*new, part]
    return merged(out)


#: What the code can do to a text, by name: each takes the text, then its own arguments.
_EDITS: dict[str, Callable[..., Template]] = {
    "quote": quoted,
    "slice": sliced,
    "replace": replaced,
    "host": _host,
    "folder": _folder,
    **{name: partial(lambda name, t, what: trimmed(t, name, what), name) for name in TRIMS},
}
