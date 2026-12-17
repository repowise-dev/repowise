"""The files a page, a markup file or an AsciiDoc document loads by path.

None of these names its file with an import a resolver reads. A server template
writes a browser URL whose start it computes
(``${url.resourcesPath}/js/login.js``, ``@{/js/app.js}``,
``<%= ctx %>/js/app.js``), so only the literal end of the path says which file
it is. An AsciiDoc page includes source files into documentation, by path
(``include::{docs-java}/cache/Config.java[]``) or, with Spring's
``include-code`` extension, by the id of the section it sits in.

This module reads what is written. Which indexed file a path means is the
caller's question.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

#: Page markup with a language spec. The templates no grammar reads
#: (FreeMarker, JSP, ERB) are the traverser's to name.
PAGE_SUFFIXES: tuple[str, ...] = (".html", ".htm", ".xhtml", ".cshtml", ".php")
ASCIIDOC_SUFFIXES: tuple[str, ...] = (".adoc", ".asciidoc")

_COMMENT_RE = re.compile(
    # A conditional comment (``<!--[if IE]>``) still loads its script.
    rb"<!--(?!\[if).*?-->|<#--.*?-->|<%--.*?--%>",
    re.DOTALL,
)
_SCRIPT_END_RE = re.compile(rb"\.m?js(?![\w-]|\.\w)")
_PATH_BYTES = b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-.@+~/"
#: How far back from ``.js`` a path may start; longer than any real one.
_MAX_PATH = 300
#: What closes a computed part of a path, and what opened it.
_COMPUTED_PARTS: tuple[tuple[bytes, tuple[bytes, ...]], ...] = (
    (b"%>", (b"<%",)),
    (b"}", (b"${", b"#{", b"{{")),
)

_INCLUDE_RE = re.compile(
    rb"^\[\[(?P<anchor>[\w.-]+)[^\]\n]*\]\]"
    rb"|^\[#(?P<id>[\w.-]+)[^\]\n]*\]"
    rb"|^include-code::(?P<code>[\w./$-]+)\["
    rb"|^include::(?P<path>[^\[\n]+)\[",
    re.MULTILINE,
)


@dataclass(frozen=True)
class ComputedLoad:
    """A script whose name is computed: a literal folder, then the name's literal ends."""

    folder: str
    prefix: str
    suffix: str


@dataclass
class TextLoads:
    """What one text loads, as written."""

    #: Literal paths or path ends: ``./cart.mjs``, ``/js/login.js``, ``cache/Config.java``.
    paths: set[str] = field(default_factory=set)
    computed: set[ComputedLoad] = field(default_factory=set)
    #: ``include-code`` paths without extension, nearest enclosing section first.
    sections: list[tuple[str, ...]] = field(default_factory=list)


def page_loads(text: bytes) -> TextLoads:
    """The browser scripts a page or markup file names."""
    loads = TextLoads()
    if b"js" not in text:
        return loads
    text = _COMMENT_RE.sub(b" ", text)
    for match in _SCRIPT_END_RE.finditer(text):
        before = text[max(0, match.start() - _MAX_PATH) : match.start()]
        head = before.rstrip(_PATH_BYTES)
        tail = before[len(head) :].decode("ascii")
        computed = None if "/" in tail else _computed(head, tail + match.group().decode("ascii"))
        if computed is not None:
            loads.computed.add(computed)
        elif tail.strip("./") and not (tail.startswith("//") and not _is_computed(head)):
            # ``//cdn.example.com/x.js`` after a scheme or a quote is another host.
            loads.paths.add(tail + match.group().decode("ascii"))
    return loads


def _is_computed(head: bytes) -> bool:
    return head.endswith(tuple(close for close, _ in _COMPUTED_PARTS))


def _computed(head: bytes, suffix: str) -> ComputedLoad | None:
    """The load in ``js/kc${key}<suffix>``, when *head* ends in a computed part after a folder."""
    for close, opens in _COMPUTED_PARTS:
        if not head.endswith(close):
            continue
        start = max(head.rfind(opening) for opening in opens)
        if start < 0:
            return None
        literal = head[:start]
        path = literal[len(literal.rstrip(_PATH_BYTES)) :].decode("ascii")
        folder, slash, prefix = path.rpartition("/")
        folder = folder.strip("/")
        return ComputedLoad(folder, prefix, suffix) if slash and folder else None
    return None


def asciidoc_loads(text: bytes) -> TextLoads:
    """The files an AsciiDoc page includes."""
    loads = TextLoads()
    if b"include" not in text:
        return loads
    ids: list[str] = []
    for match in _INCLUDE_RE.finditer(text):
        section = match["anchor"] or match["id"]
        if section:
            # The extension turns a section id into a package directory.
            ids.append(section.decode("ascii").replace(".", "/").replace("-", ""))
        elif match["code"]:
            target = match["code"].decode("ascii")
            loads.sections.append(tuple(f"{section}/{target}" for section in reversed(ids)))
        else:
            # ``{attribute}/`` and Antora's ``example$`` are resolved by the build.
            path = re.split(rb"[}$:]", match["path"])[-1].strip()
            loads.paths.add(path.decode("utf-8", "replace"))
    return loads
