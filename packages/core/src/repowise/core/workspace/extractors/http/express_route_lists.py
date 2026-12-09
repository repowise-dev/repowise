"""Express routers mounted from a route list in one ``forEach``::

    const defaultRoutes = [
      { path: '/auth', route: authRoute },
      { path: '/users', route: userRoute },
    ];
    defaultRoutes.forEach((route) => {
      router.use(route.path, route.route);
    });

Each element reads as the mount ``router.use('/auth', authRoute)`` would, so
its prefix composes through the same mount keys as a written one.

Only a fully static list counts: a ``const`` declared once in the file, every
element an object literal with a string-literal ``path`` and a bare-name
``route``, and every other mention of the list the head of a ``forEach`` whose
callback is that one ``use`` call, all on one receiver. Anything else (a
spread, a computed key, a non-literal path, a ``push``, a ``let``, a second
statement in the callback) mounts nothing, which leaves the routes where an
unread mount always has.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from repowise.core.ingestion.framework_routes import match_paren

from ..strings import split_top_level

if TYPE_CHECKING:
    from ..base import ScanContext

_LIST_DECL_RE = re.compile(r"(?<![\w$.])(?P<kw>const|let|var)\s+(?P<name>[\w$]+)\s*=\s*\[")
_FOREACH_RE = re.compile(r"\s*\.\s*forEach\s*\(")
_IDENT_RE = re.compile(r"[A-Za-z_$][\w$]*")
# One `key: value` entry of an element; a spread, a shorthand, a method or a
# computed key does not match.
_ENTRY_RE = re.compile(
    r"""\s*(?P<key>[A-Za-z_$][\w$]*|'[\w$]+'|"[\w$]+")\s*:(?P<value>.*)""", re.DOTALL
)
_STRING_RE = re.compile(r"""\s*(['"])(?P<text>[^'"\\]*)\1\s*""")
# The callback: `function (p) { ... }`, `(p) => ...` or `p => ...`.
_FUNCTION_RE = re.compile(
    r"\s*function\s*[\w$]*\s*\((?P<param>[^()]*)\)\s*\{(?P<body>.*)\}\s*", re.DOTALL
)
_ARROW_RE = re.compile(r"\s*(?:\((?P<param>[^()]*)\)|(?P<bare>[\w$]+))\s*=>(?P<body>.*)", re.DOTALL)
_DESTRUCTURED_RE = re.compile(r"\s*\{\s*(?:path\s*,\s*route|route\s*,\s*path)\s*,?\s*\}\s*")
_USE_RE = re.compile(
    r"\s*(?P<recv>[A-Za-z_$][\w$]*)\s*\.\s*use\s*\("
    r"\s*(?P<path>[\w$.\s]+?)\s*,\s*(?P<route>[\w$.\s]+?)\s*\)\s*;?\s*"
)
_SPACE_RE = re.compile(r"\s+")
# What may follow the list's `]` (TypeScript's `as const` aside): a `;`, or a
# line end before a statement that does not continue the expression
# (`.slice(1)`, `|| other` on the next line).
_STATEMENT_END_RE = re.compile(
    r"[ \t]*(?:as[ \t]+const[ \t]*)?"
    r"(?:;|\r?\n(?![ \t\r\n]*[.\[(?:+\-*/%&|,=<>!]|[ \t\r\n]*as\b))"
)


def route_list_mounts(ctx: ScanContext) -> list[tuple[str, str, str, int]]:
    """``(receiver, path, router name, offset)`` for each element of a route
    list a ``forEach`` mounts; *offset* is the first ``forEach`` call's."""
    if "forEach" not in ctx.content:
        return []
    code, bare = ctx._mask(), ctx._mask(strings=True)
    if code is None or bare is None:
        return []
    decls = list(_LIST_DECL_RE.finditer(bare))
    names = [m.group("name") for m in decls]
    out: list[tuple[str, str, str, int]] = []
    for m in decls:
        if m.group("kw") == "const" and names.count(m.group("name")) == 1:
            out.extend(_list_mounts(code, bare, m))
    return out


def _list_mounts(code: str, bare: str, decl: re.Match[str]) -> list[tuple[str, str, str, int]]:
    """The mounts of the one list *decl* declares, or none when any part is unread."""
    close = match_paren(code, decl.end() - 1)
    if close == -1 or not _STATEMENT_END_RE.match(code, close + 1):
        return []  # the literal is not the whole value (`[...].slice(1)`, `[...] || x`)
    entries = _entries(code[decl.end() : close])
    if not entries:
        return []
    receivers: set[str] = set()
    sites: list[int] = []
    for use in re.finditer(rf"(?<![\w$.]){re.escape(decl.group('name'))}(?![\w$])", bare):
        if decl.start() <= use.start() < decl.end():
            continue  # the declaration's own name
        receiver = _foreach_receiver(code, use.end())
        if receiver is None:
            return []
        receivers.add(receiver)
        sites.append(use.start())
    if len(receivers) != 1:
        return []
    (receiver,) = receivers
    return [(receiver, path, router, sites[0]) for path, router in entries]


def _entries(inner: str) -> list[tuple[str, str]] | None:
    """``(path, router name)`` of each element of the list body *inner*."""
    parts = split_top_level(inner, ",")
    if parts and not parts[-1].strip():
        parts = parts[:-1]  # a trailing comma
    out: list[tuple[str, str]] = []
    for part in parts:
        entry = _entry(part.strip())
        if entry is None:
            return None
        out.append(entry)
    return out


def _entry(text: str) -> tuple[str, str] | None:
    """``(path, router name)`` of the object literal *text*, None when unread."""
    fields = _fields(text)
    if fields is None:
        return None
    path = _STRING_RE.fullmatch(fields.get("path", ""))
    route = fields.get("route", "").strip()
    if path is None or not _IDENT_RE.fullmatch(route):
        return None
    return path.group("text"), route


def _fields(text: str) -> dict[str, str] | None:
    """``key -> value source`` of the object literal *text*; None when it is
    not one or holds anything but plain ``key: value`` entries, once each."""
    if not (text.startswith("{") and text.endswith("}")):
        return None
    fields: dict[str, str] = {}
    items = split_top_level(text[1:-1], ",")
    if items and not items[-1].strip():
        items = items[:-1]  # a trailing comma
    for item in items:
        m = _ENTRY_RE.fullmatch(item)
        if m is None or m.group("key").strip("'\"") in fields:
            return None
        fields[m.group("key").strip("'\"")] = m.group("value")
    return fields


def _foreach_receiver(code: str, after: int) -> str | None:
    """The receiver of the one ``use`` call the ``.forEach(...)`` at *after* makes."""
    head = _FOREACH_RE.match(code, after)
    if head is None:
        return None
    paren = head.end() - 1
    close = match_paren(code, paren)
    return _callback_receiver(code[paren + 1 : close]) if close != -1 else None


def _callback_receiver(text: str) -> str | None:
    """``recv`` when *text* is a callback whose whole body is
    ``recv.use(<element>.path, <element>.route)``."""
    parts = _callback_parts(text)
    if parts is None:
        return None
    args = _element_args(parts[0])
    use = _USE_RE.fullmatch(parts[1])
    if use is None or args is None:
        return None
    written = (_SPACE_RE.sub("", use.group("path")), _SPACE_RE.sub("", use.group("route")))
    return use.group("recv") if written == args else None


def _callback_parts(text: str) -> tuple[str, str] | None:
    """``(parameter, body statement)`` of the function or arrow *text*."""
    fn = _FUNCTION_RE.fullmatch(text)
    if fn is not None:
        return fn.group("param"), fn.group("body")
    arrow = _ARROW_RE.fullmatch(text)
    if arrow is None:
        return None
    body = arrow.group("body").strip()
    if body.startswith("{"):
        if not body.endswith("}"):
            return None
        body = body[1:-1]
    return arrow.group("param") or arrow.group("bare") or "", body


def _element_args(param: str) -> tuple[str, str] | None:
    """What the ``use`` call must pass for the callback parameter *param*."""
    p = param.strip()
    if _IDENT_RE.fullmatch(p):
        return f"{p}.path", f"{p}.route"
    if _DESTRUCTURED_RE.fullmatch(p):
        return "path", "route"
    return None
