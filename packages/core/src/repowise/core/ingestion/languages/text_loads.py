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
from collections.abc import Iterator
from dataclasses import dataclass, field

#: Page markup with a language spec. The templates no grammar reads
#: (FreeMarker, JSP, ERB) are the traverser's to name.
PAGE_SUFFIXES: tuple[str, ...] = (".html", ".htm", ".xhtml", ".cshtml", ".php")
ASCIIDOC_SUFFIXES: tuple[str, ...] = (".adoc", ".asciidoc")

#: Comment openers and their closers, Razor's ``@* *@`` among them. A
#: conditional comment (``<!--[if IE]>``) still loads its script, so it is kept.
_COMMENTS: tuple[tuple[bytes, bytes], ...] = (
    (b"<!--", b"-->"),
    (b"<#--", b"-->"),
    (b"<%--", b"--%>"),
    (b"@*", b"*@"),
)
_PROPERTIES_COMMENT_RE = re.compile(rb"^[ \t]*[#!].*$", re.MULTILINE)
#: Flask's ``url_for('static', filename='js/site.js')`` names a file in ``static/``.
_STATIC_SCRIPT_RE = re.compile(
    rb"""url_for\(\s*['"]static['"]\s*,\s*filename\s*=\s*['"]([^'"{}]+\.m?js)['"]"""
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

#: Stapler's ``<st:adjunct includes="lib.form.link"/>`` loads ``lib/form/link.js``.
_ADJUNCT_RE = re.compile(rb"""<st:adjunct\b[^>]*?\bincludes\s*=\s*["']([\w.,\s$-]+)["']""")
#: A Jakarta Faces resource, served from ``resources/[<library>/]<name>``:
#: ``<h:outputScript library="js" name="app.js"/>`` and ``#{resource['js:app.js']}``.
#: A component that names a resource so (OmniFaces' ``<o:deferredScript>``)
#: counts too. Without a ``library``, only a ``...Script`` tag's ``name`` is a
#: resource: ``<ui:param name="x.js">`` names a parameter.
#: XML allows no ``<`` in a tag, so each attempt stops at the next one.
_FACES_TAG_RE = re.compile(rb"""<[\w-]+:(\w+)\b(?:[^<>"']|"[^<"]*"|'[^<']*')*>""")
_FACES_ATTR_RE = re.compile(rb"""(?<![\w-])(library|name)\s*=\s*(?:"([^"<]*)"|'([^'<]*)')""")
_LITERAL_RESOURCE_RE = re.compile(rb"[\w./-]*")
_FACES_RESOURCE_EL_RE = re.compile(
    rb"""#\{\s*resource\s*\[\s*['"](?:([\w.-]+):)?([\w./-]+)['"]\s*\]\s*\}"""
)
#: A fully qualified class name standing alone in a config value
#: (``<bean class="org.acme.Chat"/>``, ``<filter-class>``, ``x=org.acme.Y``).
_CLASS_NAME_RE = re.compile(
    rb"""(?<=["'>=,\s])((?:[a-z_][\w]*\.)+[A-Z][\w]*)(?:\$[\w$]+)?(?=["'<,;\s]|$)""",
    re.MULTILINE,
)

#: A class a descriptor names in its own element, where the default package
#: (``<servlet-class>SessionExample</servlet-class>``) is allowed too.
_CLASS_ELEMENT_RE = re.compile(
    rb"<(?:servlet|filter|listener|tag|tei|handler|validator)-class>\s*([\w.]+?)\s*</"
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
    #: Paths of classes named in config, without extension (``org/acme/Chat``).
    classes: set[str] = field(default_factory=set)
    #: Literal path ends written after a computed part (``${base}/utils.js``):
    #: a URL, so a bare file name there still names a file.
    urls: set[str] = field(default_factory=set)


def page_loads(text: bytes) -> TextLoads:
    """The browser scripts a page or markup file names."""
    loads = TextLoads()
    if b"js" not in text and b"adjunct" not in text:
        return loads
    text = strip_comments(text)
    for match in _SCRIPT_END_RE.finditer(text):
        _add_script(loads, text[max(0, match.start() - _MAX_PATH) : match.start()], match.group())
    for match in _ADJUNCT_RE.finditer(text):
        for name in re.split(rb"[,\s]+", match.group(1)):
            if name:
                loads.paths.add(name.decode("ascii").replace(".", "/") + ".js")
    loads.paths.update(_faces_resource_scripts(text))
    loads.paths.update("static/" + m.decode("ascii").lstrip("/") for m in _STATIC_SCRIPT_RE.findall(text))
    return loads


def _faces_resource_scripts(text: bytes) -> Iterator[str]:
    """``resources/[<library>/]<name>`` of each Faces script resource *text* loads.

    The path's end matches a web root's ``resources/`` and a jar's
    ``META-INF/resources/`` alike.
    """
    pairs: list[tuple[bytes | None, bytes | None]] = []
    for tag in _FACES_TAG_RE.finditer(text):
        attrs = {
            key: double + single for key, double, single in _FACES_ATTR_RE.findall(tag.group())
        }
        if not all(map(_LITERAL_RESOURCE_RE.fullmatch, attrs.values())):
            continue  # a computed library or name: which file it is is unknown
        if b"library" in attrs or tag.group(1).endswith(b"Script"):
            pairs.append((attrs.get(b"library"), attrs.get(b"name")))
    pairs += _FACES_RESOURCE_EL_RE.findall(text)
    for library, name in pairs:
        if name and name.endswith((b".js", b".mjs")):
            folder = f"{library.decode('ascii')}/" if library else ""
            yield f"resources/{folder}{name.decode('ascii')}"


def _add_script(loads: TextLoads, before: bytes, ending: bytes) -> None:
    """Record the script whose path ends in *ending*, written after *before*."""
    head = before.rstrip(_PATH_BYTES)
    tail = before[len(head) :].decode("ascii")
    written = tail + ending.decode("ascii")
    computed = None if "/" in tail else _computed(head, written)
    if computed is not None:
        loads.computed.add(computed)
    elif tail.strip("./") and not (tail.startswith("//") and not _is_computed(head)):
        # ``//cdn.example.com/x.js`` after a scheme or a quote is another host.
        (loads.urls if _is_computed(head) else loads.paths).add(written)


def strip_comments(text: bytes) -> bytes:
    """*text* without its markup comments, in one pass whatever their shape.

    Not a comment: a conditional one (``<!--[if IE]>``, which still loads its
    script), the ``@*/`` that ends a JS ``/*@cc_on ... @*/``, or an opener
    nothing closes, whose text is kept.
    """
    out: list[bytes] = []
    at = 0
    #: Openers whose closer is not in the rest of *text*, so are never comments again.
    unclosed: set[bytes] = set()
    while True:
        starts = [
            (text.find(opening, at), opening, closing)
            for opening, closing in _COMMENTS
            if opening not in unclosed
        ]
        found = [s for s in starts if s[0] >= 0]
        if not found:
            break
        start, opening, closing = min(found)
        after = start + len(opening)
        skip = _not_a_comment(text, start, opening)
        end = -1 if skip else text.find(closing, after)
        if end < 0:
            if not skip:
                unclosed.add(opening)
            out.append(text[at:after])
            at = after
            continue
        out.append(text[at:start])
        at = end + len(closing)
    out.append(text[at:])
    return b" ".join(out)


def _not_a_comment(text: bytes, start: int, opening: bytes) -> bool:
    """Whether the *opening* at *start* opens no comment, whatever follows."""
    if opening == b"<!--":
        return text.startswith(b"[if", start + 4)
    return opening == b"@*" and text.startswith(b"/", start + 2)


def config_class_loads(text: bytes) -> TextLoads:
    """The classes an XML or properties file names by their full name, outside comments."""
    loads = TextLoads()
    text = _PROPERTIES_COMMENT_RE.sub(b"", strip_comments(text))
    for match in (*_CLASS_NAME_RE.finditer(text), *_CLASS_ELEMENT_RE.finditer(text)):
        loads.classes.add(match.group(1).decode("ascii").replace(".", "/"))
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
    section = ""
    for match in _INCLUDE_RE.finditer(text):
        anchor = match["anchor"] or match["id"]
        if anchor:
            # The extension turns the nearest section id into a package directory.
            section = anchor.decode("ascii").replace(".", "/").replace("-", "")
        elif match["code"]:
            if section:
                loads.sections.append((f"{section}/{match['code'].decode('ascii')}",))
        else:
            # ``{attribute}/`` and Antora's ``example$`` are resolved by the build.
            path = re.split(rb"[}$:]", match["path"])[-1].strip()
            loads.paths.add(path.decode("utf-8", "replace"))
    return loads
