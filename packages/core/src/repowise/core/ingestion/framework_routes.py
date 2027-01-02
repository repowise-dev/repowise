"""One recognition of a framework's route-registration syntax, two consumers.

``ingestion.framework_edges`` turns a route into a file-to-file graph edge, from
the handler expression; ``workspace.extractors.http`` turns the same route into
an HTTP contract, from the method and path. Each was matching the construct with
its own regex and carrying its own bug history, so a fix landed on one side only
(``MapGroup`` was missing from both, and ``[Route(...)]`` prefixes from one).

The shared thing is the *match*, not the result: a :class:`RouteMatch` carries
every part either consumer reads, and each builds its own output from the parts
it cares about. Argument semantics stay with the consumer — Express middleware
chains name several handlers, ASP.NET minimal APIs name at most one.

Placed under ``ingestion`` because the workspace layer imports from it and never
the other way round.
"""

from __future__ import annotations

import io
import re
import tokenize
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from functools import lru_cache
from itertools import chain, takewhile
from typing import NamedTuple

#: Verbs the contract layer records as an HTTP method. A consumer that sees a
#: wider verb set (Express ``use``/``all``) filters against this.
HTTP_METHODS = frozenset({"GET", "POST", "PUT", "DELETE", "PATCH"})


@dataclass(frozen=True)
class RouteMatch:
    """One route-registration call site."""

    verb: str  # upper-cased as written; not necessarily an HTTP method
    path: str | None  # raw route text, None when the call carries no literal
    receiver: str | None  # variable the call hangs off, for group-prefix lookup
    handler: str | None  # handler argument, when the shape names one identifier
    offset: int  # match start, for line and nearest-prefix lookups
    paren_offset: int  # the '(' opening the call, for an argument scan
    #: The handler expression is itself invoked (``api.RequireSession(h)``), so
    #: it names a wrapper. The graph consumer still wants the edge to it; the
    #: contract consumer must not bind a route to its middleware.
    handler_call: bool = False
    #: Where *handler* starts, for a reader of what that call wraps.
    handler_offset: int | None = None
    #: The prefix of the ``Group`` calls between *receiver* and this call on one
    #: chain (``r.Group("/z").POST``); ``None`` when one of them cannot be read.
    chain_prefix: str | None = ""
    #: The method of the class *handler* that serves the route, when the call says it.
    action: str | None = None
    #: Index of the path argument in the call (0 for path-first, 1 for method-first).
    path_arg_index: int = 0


@dataclass(frozen=True)
class GroupMatch:
    """One router-group binding — ``var v1 = api.MapGroup("/v1")``.

    ``prefix`` is ``None`` when the call declares one this cannot read, which is
    not the same as declaring none: a consumer must refuse the routes under such
    a group rather than serve them at the group's own prefix.
    """

    var: str
    parent: str | None
    prefix: str | None


def _opt(value: str | None) -> str | None:
    return value or None


def _groups(pattern: re.Pattern[str], content: str) -> Iterator[GroupMatch]:
    """Every ``var``/``parent``/``prefix`` match of *pattern* in *content*."""
    for m in pattern.finditer(content):
        yield GroupMatch(
            var=m.group("var"), parent=_opt(m.group("parent")), prefix=m.group("prefix")
        )


# ---------------------------------------------------------------------------
# ASP.NET
# ---------------------------------------------------------------------------

def _cs_str(name: str) -> str:
    """A C# string-literal argument, capturing its body as *name*.

    The optional verbatim (``@``) / interpolated (``$``) prefix is taken from
    ``extractors.http.csharp_http`` — the only one of this tree's three C# route
    matchers that handled either. Single quotes stay accepted because both
    matchers this replaces took them, and narrowing would be a reduction.
    """
    return rf"\$?@?(?P<{name}_q>['\"])(?P<{name}>[^'\"]*)(?P={name}_q)"


# app.MapGet("/users", GetUsers). The receiver may be empty for a fluent chain
# (`.MapGroup("/api").MapGet(...)`). The handler must be followed by `,` or `)`:
# without that a lambda's own parameter is captured as the handler name —
# `MapPut("/z", async ctx => ...)` yields `async`, which the graph side merely
# failed to resolve but which the contract side would persist and bind by.
_ASPNET_MAP_RE = re.compile(
    r"(?<!\w)(?P<receiver>\w*)(?<!\s)\s*\.\s*Map(?P<verb>Get|Post|Put|Delete|Patch)\s*(?P<paren>\()"
    rf"\s*{_cs_str('path')}"
    r"(?:\s*,\s*(?P<handler>[A-Za-z_]\w*(?:\s*\.\s*[A-Za-z_]\w*)*)\s*(?=[,)]))?",
    re.IGNORECASE,
)

# var admin = app.MapGroup("/admin") — groups nest, so the parent is captured for
# transitive composition by `mounts.group_prefixes`.
_ASPNET_GROUP_RE = re.compile(
    rf"(?<!\w)(?P<var>\w+)\s*=\s*+(?P<parent>\w*)\s*\.\s*MapGroup\s*\(\s*{_cs_str('prefix')}",
    re.IGNORECASE,
)


def aspnet_routes(content: str) -> Iterator[RouteMatch]:
    """Minimal-API ``.MapGet("/path", Handler)`` calls in *content*."""
    for m in _ASPNET_MAP_RE.finditer(content):
        handler = m.group("handler")
        yield RouteMatch(
            verb=m.group("verb").upper(),
            path=m.group("path"),
            receiver=_opt(m.group("receiver")),
            handler=re.sub(r"\s+", "", handler) if handler else None,
            offset=m.start(),
            paren_offset=m.start("paren"),
        )


def aspnet_groups(content: str) -> Iterator[GroupMatch]:
    """``MapGroup`` prefix bindings in *content*."""
    return _groups(_ASPNET_GROUP_RE, content)


# ---------------------------------------------------------------------------
# Express / Node
# ---------------------------------------------------------------------------

# `use` and `all` are here because the graph consumer scans them for handler
# functions; the contract consumer drops them via HTTP_METHODS. `del` is
# koa-router's (and Express 3's) DELETE.
_EXPRESS_VERBS = "get|post|put|delete|del|patch|options|head|all|use"

# router.get('/path', handler). The path literal is optional — `app.use(router)`
# carries none. The lookbehind excludes a word character as well as `@`, which
# neither copy did: `\b` alone admits `@app.get` (a FastAPI/NestJS decorator, not
# an Express route), and `(?<!@)` alone lets the engine restart inside the name
# and match `pp.get` there instead.
# A TypeScript type argument may sit between the verb and its call
# (Fastify's `app.get<{Params: P}>('/x', h)`); it holds no parenthesis.
_EXPRESS_ROUTE_RE = re.compile(
    rf"(?<![\w@])(?P<receiver>\w+)\s*\.\s*(?P<verb>{_EXPRESS_VERBS})\s*"
    r"(?:<[^()<>]*(?:<[^()<>]*>[^()<>]*)*>\s*)?(?P<paren>\()"
    r"""\s*(?:(?P<q>['"])(?P<path>[^'"]*)(?P=q))?""",
    re.IGNORECASE,
)


# What binds a variable to a router object, per framework. Hono, Fastify, Koa
# and Elysia all serve routes through Express's ``<var>.get('/path', handler)``
# DSL, so ``express_routes`` already matches their call sites; only the binding
# ever told them apart, and each consumer spelled that out for Express alone
# (``_EXPRESS_RECEIVER_RE`` graph-side, ``_ROUTER_BIND_RE`` contract-side, with
# different reach). One table, so a route is attributed to the framework that
# serves it rather than to whichever recogniser claimed the variable first.
_JS_ROUTER_CTORS: tuple[tuple[str, str], ...] = (
    # express(), express.Router(), require('express').Router(), bare Router().
    # The dotted prefix is `[\w$.]*` so a router built off a nested namespace
    # (`services.http.Router()`) still binds, as it did before this table.
    ("express", r"(?:[\w$.]*\s*\.\s*)?Router\s*\(|express\s*\("),
    ("hono", r"new\s+Hono\s*[(<]"),
    ("fastify", r"[Ff]astify\s*\(|require\s*\(\s*['\"]fastify['\"]\s*\)\s*\("),
    ("koa", r"new\s+[Kk]oa\s*\("),
    ("elysia", r"new\s+Elysia\s*[(<]"),
)

_JS_ROUTER_BIND_RE = re.compile(
    r"(?<![\w$])(?P<var>[\w$]+)\s*(?::[^=;\n]+)?=\s*(?:"
    + "|".join(f"(?P<{name}>{alt})" for name, alt in _JS_ROUTER_CTORS)
    + r")"
)

#: Names conventionally holding a router where no binding is in scope, because
#: the framework instance is created in another file.
JS_DEFAULT_ROUTER_NAMES = frozenset({"app", "router"})


def js_router_bindings(content: str) -> dict[str, str]:
    """Every variable bound to a router in *content*, mapped to its framework."""
    out: dict[str, str] = {}
    for m in _JS_ROUTER_BIND_RE.finditer(content):
        for name, _alt in _JS_ROUTER_CTORS:
            if m.group(name) is not None:
                out[m.group("var")] = name
                break
    return out


def _is_express_setting_read(
    content: str, paren_offset: int, arg_end: int, path: str
) -> bool:
    """True when ``.get('...')`` takes one non-path string argument (an Express setting lookup)."""
    if path.startswith(("/", "*", ":")) and not any(ch.isspace() for ch in path):
        return False
    close = match_paren(content, paren_offset)
    if close == -1:
        return False
    saw_comma = False
    for i, ch, _depth in scan_code(content, arg_end):
        if i >= close:
            break
        if ch.isspace():
            continue
        if ch == "," and not saw_comma:
            saw_comma = True
            continue
        return False
    return True


def express_routes(content: str) -> Iterator[RouteMatch]:
    """Router/app route registrations in *content*.

    ``handler`` is always None: an Express call takes a middleware chain, so
    naming one identifier would be a guess. The graph consumer scans the
    argument list itself from ``paren_offset``.
    """
    for m in _EXPRESS_ROUTE_RE.finditer(content):
        verb = m.group("verb").upper()
        path = m.group("path")
        paren_offset = m.start("paren")
        if verb == "GET" and path is not None and _is_express_setting_read(
            content, paren_offset, m.end(), path
        ):
            continue
        yield RouteMatch(
            verb=verb,
            path=path,
            receiver=m.group("receiver"),
            handler=None,
            offset=m.start(),
            paren_offset=paren_offset,
        )


# router.route('/users/:id') — exactly one string literal, then the closing
# paren. A second argument is Hono's `app.route('/x', sub)` mount and an object
# is Fastify's `instance.route({...})`; neither matches.
_EXPRESS_ROUTE_HEAD_RE = re.compile(
    r"""(?<![\w@])(?P<receiver>\w+)\s*\.\s*route\s*\(\s*(?P<q>['"])(?P<path>[^'"]*)(?P=q)\s*(?P<close>\))"""
)
# One `.name(` link of the chain hanging off it.
_EXPRESS_CHAIN_LINK_RE = re.compile(r"\s*(?P<dot>\.)\s*(?P<name>[A-Za-z_$][\w$]*)\s*(?P<paren>\()")
# Express's Route methods; the contract consumer drops `all`, `options` and
# `head` through HTTP_METHODS, as it does for `router.all('/x', ...)`.
_EXPRESS_CHAIN_VERBS = frozenset(
    {"get", "post", "put", "delete", "patch", "options", "head", "all"}
)


def express_route_chains(content: str) -> Iterator[RouteMatch]:
    """``router.route('/path').get(h).post(h2)`` chains in *content*, one match per verb.

    ``offset`` and ``paren_offset`` are the chained verb call's, so its line is
    the route's and its argument list holds only the middleware chain (the
    path is the head's). Any other link is stepped over; the chain stops at
    anything that is not a ``.name(...)`` call with balanced parens, including
    a comment between links. A head inside a string or a comment is not a
    route. ``handler`` is None as for :func:`express_routes`.
    """
    heads = list(_EXPRESS_ROUTE_HEAD_RE.finditer(content))
    if not heads:
        return
    code = {i for i, _c, _d in scan_code(content)}
    for m in heads:
        if m.start() not in code:
            continue
        end = m.end("close")
        while (link := _EXPRESS_CHAIN_LINK_RE.match(content, end)) is not None:
            paren = link.start("paren")
            close = match_paren(content, paren)
            if close == -1:
                break
            if link.group("name") in _EXPRESS_CHAIN_VERBS:
                yield RouteMatch(
                    verb=link.group("name").upper(),
                    path=m.group("path"),
                    receiver=m.group("receiver"),
                    handler=None,
                    offset=link.start("dot"),
                    paren_offset=paren,
                )
            end = close + 1


# ---------------------------------------------------------------------------
# Shared scanning
# ---------------------------------------------------------------------------


def scan_code(
    text: str,
    start: int = 0,
    *,
    quotes: str = "\"'`",
    hash_comments: bool = False,
    text_blocks: bool = False,
) -> Iterator[tuple[int, str, int]]:
    """``(index, char, paren_depth)`` over *text*, skipping strings and comments.

    Route calls run across lines and carry commented-out arguments, so a scanner
    that reads a comment as code is worse than one that reads a line: an
    apostrophe in ``// won't work`` opens a string that never closes.

    *quotes* is what opens a string literal — Rust must pass ``'"'``, because its
    ``'`` is a lifetime. *hash_comments* adds PHP's ``#``, excluding the ``#[``
    of an attribute. *text_blocks* adds Java's ``\"\"\"``, which pairwise quote
    matching otherwise reads as an empty string followed by an unterminated one,
    swallowing the rest of the file at the first quote inside the block.
    """
    depth = 0
    i, n = start, len(text)
    while i < n:
        c = text[i]
        if text_blocks and text[i : i + 3] == '"""':
            end = text.find('"""', i + 3)
            i = n if end == -1 else end + 3
            continue
        if c in quotes:
            i += 1
            while i < n and text[i] != c:
                i += 2 if text[i] == "\\" else 1
            i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            i = text.find("\n", i)
            if i == -1:
                return
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end == -1:
                return
            i = end + 2
            continue
        if hash_comments and c == "#" and text[i + 1 : i + 2] != "[":
            i = text.find("\n", i)
            if i == -1:
                return
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        yield i, c, depth
        i += 1


def match_paren(
    text: str, open_idx: int, *, quotes: str = "\"'`", hash_comments: bool = False
) -> int:
    """Index of the bracket closing the ``(``, ``[`` or ``{`` at *open_idx*, or -1."""
    scan = scan_code(text, open_idx, quotes=quotes, hash_comments=hash_comments)
    return _closing(text[open_idx], scan)


def _closing(opener: str, scan: Iterable[tuple[int, str, int]]) -> int:
    """Index of the bracket closing *opener*, the first character *scan* yields."""
    closer = _CLOSERS.get(opener, ")")
    nest = 0
    for i, c, _depth in scan:
        if c == opener:
            nest += 1
        elif c == closer:
            nest -= 1
            if nest == 0:
                return i
    return -1


_CLOSERS = {"(": ")", "[": "]", "{": "}"}


def _jvm_code(text: str, start: int = 0) -> Iterator[tuple[int, str, int]]:
    """:func:`scan_code` for Java and Kotlin.

    ``'`` opens a char literal there, and one holding a quote (``'"'``) read
    as a string start masks the rest of the file. Text blocks and Kotlin raw
    strings are both ``\"\"\"``.
    """
    return scan_code(text, start, quotes="\"'", text_blocks=True)


def _jvm_match_paren(text: str, open_idx: int) -> int:
    """:func:`match_paren` over :func:`_jvm_code`."""
    return _closing(text[open_idx], _jvm_code(text, open_idx))


# ---------------------------------------------------------------------------
# Go — gin / echo routers and stdlib net/http. chi and fiber's title-case verbs
# are in `framework_routes_chi`, gorilla/mux route chains in
# `framework_routes_gorilla`; both build on the pieces here.
# ---------------------------------------------------------------------------

# `HandleFunc` precedes `Handle` so the longer name wins the alternation.
_GO_VERBS = "GET|POST|PUT|DELETE|PATCH|OPTIONS|HEAD|Any|HandleFunc|Handle"

# Registration selectors that carry no verb of their own.
GO_VERBLESS = frozenset({"HANDLE", "HANDLEFUNC"})

#: A string-literal path argument, its body captured as ``path``. A literal
#: something is appended to (`"/api" + v`) is only the path's head, not a path.
GO_PATH_LITERAL = r"""(?P<q>["'`])(?P<path>[^"'`]*)(?P=q)(?!\s*\+)"""

# `base + "/x"`: a path stitched onto a name. `path` stays None and a consumer
# resolves the argument from `paren_offset` against the file's constants. A
# handler argument must follow, so a one-argument `log.Handle(p + "/x")` is not
# a route.
_GO_PATH_CONCAT = r"""[A-Za-z_][\w.]*\s*\+\s*["`][^"`]*["`](?=\s*,)"""


def go_route_pattern(verbs: str, path: str) -> re.Pattern[str]:
    """``recv.Verb(path, handler)`` for the *verbs* alternation and *path* fragment.

    The receiver may be empty on an inline chain. The handler may be wrapped
    (``api.RequireSession(h)``) or a composite literal (``healthHandler{}``). The
    two keywords that can open one are excluded: they name no symbol, and
    ``r.GET("/x", func(c *gin.Context) {...})`` otherwise yields the handler
    ``func``.
    """
    return re.compile(
        rf"(?<!\w)(?P<receiver>\w*)(?<!\s)\s*\.\s*(?P<verb>{verbs})\s*(?P<paren>\()\s*(?:{path})"
        r"(?:\s*,\s*(?P<handler>(?!(?:func|struct)\b)[A-Za-z_][\w.]*)\s*(?P<after>[,)({]))?"
    )


_GO_ROUTE_RE = go_route_pattern(_GO_VERBS, f"{GO_PATH_LITERAL}|{_GO_PATH_CONCAT}")

_GO_HTTP_METHODS = frozenset(
    {"GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD", "CONNECT", "TRACE"}
)
_GO_METHOD_ARG = (
    r"""(?:http\.Method(?P<method_const>\w+)|(?P<mq>["'`])(?P<method_lit>[A-Za-z]+)(?P=mq))"""
)
_GO_METHOD_ARG_ROUTE_RE = re.compile(
    rf"(?<!\w)(?P<receiver>\w*)\s*\.\s*(?P<verb>Handle|MethodFunc|Method|Add)\s*(?P<paren>\()\s*"
    rf"{_GO_METHOD_ARG}\s*,\s*(?:{GO_PATH_LITERAL}|{_GO_PATH_CONCAT})"
    r"\s*,(?!\s*\))\s*(?:(?P<handler>(?!(?:func|struct)\b)[A-Za-z_][\w.]*)\s*(?P<after>[,)({]))?"
)

# api := r.Group("/v1") — groups nest, so the parent is captured for transitive
# composition by `mounts.group_prefixes`.
_GO_GROUP_RE = re.compile(
    r"""(?P<var>\w+)\s*:?=\s*(?P<parent>\w+)\s*\.\s*Group\s*\(\s*["'](?P<prefix>[^"']+)["']"""
)
# r := g.Use(mw) — gin's Use returns the group it is called on, so routes on
# `r` serve under `g`'s prefix.
_GO_USE_RE = re.compile(r"(?P<var>\w+)\s*:?=\s*(?P<parent>\w+)\s*\.\s*Use\s*\(")

# Go 1.22 net/http patterns: `"GET /items/{id}"`, `"POST api.example.com/x"`.
_GO_METHOD_PATTERN_RE = re.compile(
    r"(?P<method>GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS|CONNECT|TRACE)\s+[^/\s]*(?P<path>/\S*)"
)
# `{name...}` matches the rest of the path; `{$}` only anchors the end.
_GO_WILDCARD_RE = re.compile(r"\{(\w+)\.\.\.\}")

# `.Methods(http.MethodGet, "POST")`, gorilla/mux's verb restriction on a route.
_GO_METHODS_CHAIN_RE = re.compile(r"\s*\.\s*Methods\s*\(")
_GO_METHOD_ARG_RE = re.compile(r"""^(?:http\.Method(?P<const>\w+)|["'`](?P<lit>\w+)["'`])$""")


def go_match_paren(content: str, open_idx: int) -> int:
    """:func:`match_paren` for Go, where ``'`` opens a rune and `` ` `` a raw string."""
    return match_paren(content, open_idx, quotes="\"'`")


def go_methods(content: str, open_paren: int) -> tuple[str, ...] | None:
    """The upper-cased verbs a ``Methods(`` call at *open_paren* names.

    ``None`` when an argument is not a verb literal or ``http.Method*``
    constant: the restriction exists but this cannot read it.
    """
    close = go_match_paren(content, open_paren)
    if close < 0:
        return None
    out: list[str] = []
    for arg in content[open_paren + 1 : close].split(","):
        m = _GO_METHOD_ARG_RE.match(arg.strip())
        if m is None:
            return None
        out.append((m.group("const") or m.group("lit")).upper())
    return tuple(out) or None


def _trailing_methods(content: str, paren: int) -> tuple[str, ...] | None:
    """The verbs of a ``.Methods(...)`` chained onto the call opened at *paren*."""
    close = go_match_paren(content, paren)
    if close < 0:
        return None
    m = _GO_METHODS_CHAIN_RE.match(content, close + 1)
    return go_methods(content, m.end() - 1) if m else None


def _go_pattern(verb: str, path: str) -> tuple[str, str]:
    """``(verb, path)`` for a verbless registration's path, reading a Go 1.22 pattern."""
    m = _GO_METHOD_PATTERN_RE.fullmatch(path)
    if m is not None:
        verb, path = m.group("method"), m.group("path")
    return verb, _GO_WILDCARD_RE.sub(r"{\1}", path).replace("{$}", "")


# The links a route chain is read through: what returns the router it is called
# on (gin's `Use`, chi's `With`, a registration) or a `Group` under it.
_GO_LINK = (
    rf"\s*\.\s*(?P<link>Group|Route|Use|With|{_GO_VERBS}|MethodFunc|Method|Add|Get|Post|Put|Delete|Patch|Head|Options)"
    r"\s*(?P<paren>\()"
)
_GO_CHAIN_HEAD_RE = re.compile(rf"(?<!\w)(?P<root>\w+){_GO_LINK}")
_GO_CHAIN_LINK_RE = re.compile(_GO_LINK)
_GO_GROUP_ARG_RE = re.compile(r"""\s*(?:(?P<q>["`])(?P<prefix>[^"`]*)(?P=q)\s*[,)]|func\b|\))""")


def compose_chain(prefix: str, segment: str) -> str:
    """*segment* under *prefix*; either may be empty."""
    return prefix.rstrip("/") + "/" + segment.lstrip("/") if segment else prefix


def go_chains(content: str) -> dict[int, tuple[str, str | None]]:
    """``(receiver, prefix)`` of every call further along a router chain, keyed
    by the offset of its ``(``. ``Group`` and ``Route`` add to the prefix."""
    out: dict[int, tuple[str, str | None]] = {}
    for head in _GO_CHAIN_HEAD_RE.finditer(content):
        link: re.Match[str] | None = head
        prefix: str | None = ""
        while link is not None:
            paren = link.start("paren")
            if link is not head:
                out[paren] = (head.group("root"), prefix)
            close = go_match_paren(content, paren)
            if close < 0:
                break
            following = _GO_CHAIN_LINK_RE.match(content, close + 1)
            if following is not None and link.group("link") in ("Group", "Route") and prefix is not None:
                arg = _GO_GROUP_ARG_RE.match(content, paren + 1)
                prefix = None if arg is None else compose_chain(prefix, arg.group("prefix") or "")
            link = following
    return out


def go_route_matches(pattern: re.Pattern[str], content: str) -> Iterator[RouteMatch]:
    """The :class:`RouteMatch` rows of a :func:`go_route_pattern` over *content*.

    A verbless registration (``HandleFunc``) reads a Go 1.22 method pattern
    from its path, and a gorilla/mux ``.Methods(...)`` chained after it, one
    row per verb.
    """
    chained = "Methods(" in content
    chains = go_chains(content)
    for m in pattern.finditer(content):
        verb, path = m.group("verb").upper(), m.group("path")
        verbs: tuple[str, ...] = (verb,)
        if verb in GO_VERBLESS:
            if verb == "HANDLE" and path is not None and path.upper() in _GO_HTTP_METHODS:
                continue
            if path is not None:
                verb, path = _go_pattern(verb, path)
                verbs = (verb,)
            if verb in GO_VERBLESS and chained:
                verbs = _trailing_methods(content, m.start("paren")) or verbs
        receiver, chain_prefix = _opt(m.group("receiver")), ""
        if receiver is None:
            receiver, chain_prefix = chains.get(m.start("paren"), (None, ""))
        for one in verbs:
            yield RouteMatch(
                verb=one,
                path=path,
                receiver=receiver,
                chain_prefix=chain_prefix,
                handler=m.group("handler"),
                offset=m.start(),
                paren_offset=m.start("paren"),
                handler_call=m.group("after") == "(",
                handler_offset=m.start("handler") if m.group("handler") else None,
            )


def _go_method_arg_routes(content: str) -> Iterator[RouteMatch]:
    chains = go_chains(content)
    for m in _GO_METHOD_ARG_ROUTE_RE.finditer(content):
        verb = (m.group("method_const") or m.group("method_lit")).upper()
        if verb not in _GO_HTTP_METHODS:
            continue
        receiver, chain_prefix = _opt(m.group("receiver")), ""
        if receiver is None:
            receiver, chain_prefix = chains.get(m.start("paren"), (None, ""))
        yield RouteMatch(
            verb=verb,
            path=m.group("path"),
            receiver=receiver,
            chain_prefix=chain_prefix,
            handler=m.group("handler"),
            offset=m.start(),
            paren_offset=m.start("paren"),
            handler_call=m.group("after") == "(",
            handler_offset=m.start("handler") if m.group("handler") else None,
            path_arg_index=1,
        )


def go_routes(content: str) -> Iterator[RouteMatch]:
    """Router and ``net/http`` handler registrations in *content*."""
    yield from go_route_matches(_GO_ROUTE_RE, content)
    yield from _go_method_arg_routes(content)


def go_groups(content: str) -> Iterator[GroupMatch]:
    """``Group`` prefix bindings in *content*, and ``Use`` bindings with no prefix of their own."""
    groups = list(_groups(_GO_GROUP_RE, content))
    yield from groups
    bound = {g.var for g in groups}
    uses = [(m.group("var"), m.group("parent")) for m in _GO_USE_RE.finditer(content)]
    names = Counter(var for var, _parent in uses)
    for var, parent in uses:
        # Bindings are file-wide by name: `v1 = v1.Use(mw)` would erase v1's own
        # Group binding, and a name two functions bind from Use is neither's.
        if var != parent and var not in bound and names[var] == 1:
            yield GroupMatch(var=var, parent=parent, prefix="")


# ---------------------------------------------------------------------------
# Laravel
# ---------------------------------------------------------------------------

# A `Route::` call and the fluent chain hanging off it: `Route::prefix('v1')
# ->middleware('auth')->group(function () { ... })`, `Route::middleware('x')
# ->get(...)`, `Route::apiResource(...)->only([...])`.
_LARAVEL_HEAD_RE = re.compile(r"\bRoute::(?P<name>\w+)\s*(?P<paren>\()")
# Comments may sit between the links of a chain.
_LARAVEL_LINK_RE = re.compile(
    r"(?:\s|//[^\n]*|\#(?!\[)[^\n]*|/\*[\s\S]*?\*/)*->\s*(?P<name>\w+)\s*(?P<paren>\()"
)
# What may come before the verb or `group` of a chain: the route registrar's
# attributes. Anything else (`Route::getRoutes()->get('GET')`) is not a route.
_LARAVEL_REGISTRAR = frozenset({
    "as", "can", "controller", "domain", "middleware", "missing", "name", "namespace",
    "prefix", "scopebindings", "where", "withoutmiddleware", "withoutscopedbindings",
})  # fmt: skip

# PHP method names are case-insensitive, so chain names are compared lower-cased.
# `any` names no single verb and `match` lists its own; the contract consumer
# keeps only HTTP_METHODS, the graph consumer wants every controller.
_LARAVEL_VERBS = frozenset({"get", "post", "put", "patch", "delete", "options", "any", "match"})
_LARAVEL_RESOURCES = frozenset({"resource", "apiresource", "resources", "apiresources"})

# What `Route::resource` registers, in Laravel's order: (action, verbs, suffix,
# on the member). `apiResource` drops the two HTML-form actions.
_RESOURCE_ACTIONS: tuple[tuple[str, tuple[str, ...], str, bool], ...] = (
    ("index", ("GET",), "", False),
    ("create", ("GET",), "/create", False),
    ("store", ("POST",), "", False),
    ("show", ("GET",), "", True),
    ("edit", ("GET",), "/edit", True),
    ("update", ("PUT", "PATCH"), "", True),
    ("destroy", ("DELETE",), "", True),
)
_FORM_ACTIONS = frozenset({"create", "edit"})

# The path literal, when the first argument is one. It often is not:
# `Route::post('/hook/'.config('x'), ...)` truncates to the literal head, which
# is what the matcher this replaces recorded too.
_LARAVEL_LITERAL_RE = re.compile(r"""\s*(?P<q>["'])(?P<text>[^"']*)(?P=q)\s*""")
_LARAVEL_CLASS_RE = re.compile(r"\s*(?P<cls>[\w\\]+)\s*::\s*class\s*")
_LARAVEL_WORD_RE = re.compile(r"""["'](\w+)["']""")
# One `'key' => value` entry of an attribute array.
_LARAVEL_ENTRY_RE = re.compile(r"""\s*["'](?P<key>[\w.-]+)["']\s*=>\s*(?P<value>.*)""", re.DOTALL)
_LARAVEL_CLOSURE_RE = re.compile(r"\s*(?:static\s+)?(?:function|fn)\b")
# A route file named in an expression (`base_path('routes/api.php')`,
# `__DIR__.'/../routes/api.php'`), by basename.
_LARAVEL_FILE_RE = re.compile(r"""["'][^"']*?(?P<name>[\w.-]+\.php)["']""")
_LARAVEL_REQUIRE_RE = re.compile(
    r"""\b(?:require|include)(?:_once)?\b[^;]*?["'][^"']*?(?P<name>[\w.-]+\.php)["']"""
)
_LARAVEL_WITH_ROUTING_RE = re.compile(r"->\s*withRouting\s*(?P<paren>\()")
_LARAVEL_NAMED_ARG_RE = re.compile(r"(?P<key>\w+)\s*:(?!:)\s*(?P<value>.*)", re.DOTALL)

# Three handler spellings co-exist: the array form, the legacy
# 'Controller@method' string, and the bare `Controller::class` of a resource
# route. The array branch is first so `[C::class, 'm']` is not read as bare.
_LARAVEL_HANDLER_RE = re.compile(
    r"\[\s*(?P<array>[\w\\]+)\s*::\s*class"
    r"""|["'](?P<legacy>[\w\\]+)@\w+["']"""
    r"|(?P<cls>[\w\\]+)\s*::\s*class"
)
# The whole handler argument, when it is `[C::class, 'method']` or `C::class`.
_LARAVEL_ACTION_RE = re.compile(
    r"""\s*(?:\[\s*[\w\\]+\s*::\s*class\s*,\s*["'](?P<method>\w+)["']\s*,?\s*\]"""
    r"|[\w\\]+\s*::\s*class)\s*,?\s*"
)


@dataclass(frozen=True, slots=True)
class _Call:
    """One call of a `Route::` chain, by lower-cased name and its paren span."""

    name: str
    paren: int
    close: int


@dataclass(frozen=True, slots=True)
class _Group:
    """A closure group: the span its routes sit in, and what it adds to them.

    ``prefix`` is ``None`` when the group declares one this cannot read, which
    refuses every route inside rather than serving it at the outer prefix.
    """

    start: int
    end: int
    prefix: str | None
    controller: str | None


def _php_args(text: str, max_split: int = -1) -> list[tuple[int, int]]:
    """``(start, end)`` of each top-level argument of a PHP argument list.

    Commas inside strings, comments, parens and array literals do not split.
    After *max_split* commas the rest is one span, unscanned: a closure body
    need not be walked to read the arguments before it.
    """
    spans: list[tuple[int, int]] = []
    start, nest = 0, 0
    for i, c, depth in scan_code(text, hash_comments=True):
        if c in "[{":
            nest += 1
        elif c in "]}":
            nest -= 1
        elif c == "," and depth == 0 and nest == 0:
            spans.append((start, i))
            start = i + 1
            if len(spans) == max_split:
                break
    if text[start:].strip() or spans:
        spans.append((start, len(text)))
    return spans


def _literal(text: str) -> str | None:
    """The body of *text* when it is exactly one string literal.

    A double-quoted body with a ``$`` interpolates, so it is not one.
    """
    m = _LARAVEL_LITERAL_RE.fullmatch(text)
    if m is None or (m.group("q") == '"' and "$" in m.group("text")):
        return None
    return m.group("text")


def _class_ref(text: str) -> str | None:
    """``Foo\\Bar`` when *text* is exactly ``Foo\\Bar::class``."""
    m = _LARAVEL_CLASS_RE.fullmatch(text)
    return m.group("cls") if m else None


def _join_segments(segments: Iterable[str | None]) -> str | None:
    """Slash-joined non-empty *segments*, or ``None`` when any is unreadable."""
    parts: list[str] = []
    for s in segments:
        if s is None:
            return None
        if s.strip("/"):
            parts.append(s.strip("/"))
    return "/".join(parts)


def _chain(content: str, head: re.Match[str]) -> list[_Call]:
    calls: list[_Call] = []
    name, paren = head.group("name"), head.start("paren")
    while True:
        close = match_paren(content, paren, hash_comments=True)
        if close == -1:
            return calls
        calls.append(_Call(name.lower(), paren, close))
        link = _LARAVEL_LINK_RE.match(content, close + 1)
        if link is None:
            return calls
        name, paren = link.group("name"), link.start("paren")


def _entries(text: str) -> dict[str, str]:
    """``key -> value source`` of the attribute array *text* (``['prefix' => 'x']``)."""
    body = text.strip()
    if not (body.startswith("[") and body.endswith("]")):
        return {}
    body = body[1:-1]
    out: dict[str, str] = {}
    for a, b in _php_args(body):
        m = _LARAVEL_ENTRY_RE.fullmatch(body[a:b])
        if m:
            out[m.group("key")] = m.group("value").strip()
    return out


def _apply_attrs(
    attrs: dict[str, str], prefix: str | None, controller: str | None
) -> tuple[str | None, str | None]:
    if "prefix" in attrs:
        prefix = _join_segments([prefix, _literal(attrs["prefix"])])
    if "controller" in attrs:
        controller = _class_ref(attrs["controller"]) or controller
    return prefix, controller


def _chain_attrs(content: str, calls: Iterable[_Call]) -> tuple[str | None, str | None]:
    """The ``(prefix, controller)`` the modifier *calls* declare."""
    prefix: str | None = ""
    controller: str | None = None
    for call in calls:
        args = content[call.paren + 1 : call.close]
        if call.name == "prefix":
            prefix = _join_segments([prefix, _literal(args)])
        elif call.name == "controller":
            controller = _class_ref(args) or controller
        elif call.name == "group":
            # `Route::group(['prefix' => 'x'], ...)`: the attribute array.
            spans = _php_args(args, max_split=1)
            if len(spans) > 1:
                a, b = spans[0]
                prefix, controller = _apply_attrs(_entries(args[a:b]), prefix, controller)
    return prefix, controller


@dataclass
class _LaravelScan:
    """Every route chain, closure group and loaded route file in one file."""

    routes: list[tuple[int, list[_Call], int]]  # (head offset, chain, verb index)
    groups: list[_Group]
    files: list[tuple[int, str, str | None]]  # (offset, route file, own prefix)

    def enclosing(self, offset: int) -> list[_Group]:
        """The groups around *offset*, outermost first."""
        return [g for g in self.groups if g.start < offset < g.end]


def _laravel_scan(content: str) -> _LaravelScan:
    scan = _LaravelScan([], [], [])
    if "Route::" not in content:
        return scan  # a substring test is far cheaper than the head regex
    for head in _LARAVEL_HEAD_RE.finditer(content):
        calls = _chain(content, head)
        at = next((i for i, c in enumerate(calls) if c.name not in _LARAVEL_REGISTRAR), None)
        if at is None:
            continue
        if calls[at].name in _LARAVEL_VERBS or calls[at].name in _LARAVEL_RESOURCES:
            scan.routes.append((head.start(), calls, at))
            continue
        if calls[at].name != "group":
            continue
        group = calls[at]
        prefix, controller = _chain_attrs(content, calls[: at + 1])
        args = content[group.paren + 1 : group.close]
        spans = _php_args(args, max_split=1)  # `group` takes at most two arguments
        if not spans:
            continue
        a, b = spans[-1]
        body = args[a:b]
        if _LARAVEL_CLOSURE_RE.match(body):
            scan.groups.append(_Group(group.paren, group.close, prefix, controller))
        elif file := _LARAVEL_FILE_RE.search(body):
            scan.files.append((head.start(), file.group("name"), prefix))
    return scan


def _resource_paths(name: str, shallow: bool) -> tuple[str, str]:
    """``(collection, member)`` paths of resource *name* (``photos.comments``).

    Parameter names are the naive singular; path normalization erases them.
    """
    *parents, last = name.strip("/").split(".")
    nested = "".join(f"/{p}/{{{_singular(p)}}}" for p in parents)
    collection = f"{nested}/{last}"
    member_base = f"/{last}" if shallow and parents else collection
    return collection, f"{member_base}/{{{_singular(last)}}}"


def _singular(segment: str) -> str:
    word = segment.rsplit("/", 1)[-1]
    return word[:-1] if word.endswith("s") else word


def _resource_routes(
    content: str,
    calls: list[_Call],
    at: int,
    segments: list[str | None],
    controller: str | None,
    offset: int,
) -> Iterator[RouteMatch]:
    call = calls[at]
    args = content[call.paren + 1 : call.close]
    spans = [args[a:b] for a, b in _php_args(args)]
    declared: list[tuple[str | None, str | None]]  # (resource name, controller)
    if call.name in ("resources", "apiresources"):
        declared = [
            (k, _class_ref(v)) for k, v in (_entries(spans[0]) if spans else {}).items()
        ]
        options: dict[str, str] = {}
    else:
        declared = [
            (
                _literal(spans[0]) if spans else None,
                _class_ref(spans[1]) if len(spans) > 1 else None,
            )
        ]
        options = _entries(spans[2]) if len(spans) > 2 else {}
    only = _LARAVEL_WORD_RE.findall(options["only"]) if "only" in options else None
    excluded = set(_LARAVEL_WORD_RE.findall(options.get("except", "")))
    shallow = False
    for mod in calls[at + 1 :]:
        mod_args = content[mod.paren + 1 : mod.close]
        if mod.name == "only":
            only = _LARAVEL_WORD_RE.findall(mod_args)
        elif mod.name == "except":
            excluded |= set(_LARAVEL_WORD_RE.findall(mod_args))
        elif mod.name == "shallow":
            shallow = True
    actions = [
        a
        for a in _RESOURCE_ACTIONS
        if not (call.name.startswith("api") and a[0] in _FORM_ACTIONS)
        and (only is None or a[0] in only)
        and a[0] not in excluded
    ]
    for name, cls in declared:
        handler = cls or controller
        if not name:
            # A computed name still names its controller for the graph.
            yield RouteMatch("RESOURCE", None, None, handler, offset, call.paren)
            continue
        collection, member = _resource_paths(name, shallow)
        for action, verbs, suffix, on_member in actions:
            path = _join_segments([*segments, (member if on_member else collection) + suffix])
            for verb in verbs:
                yield RouteMatch(
                    verb,
                    None if path is None else f"/{path}",
                    None,
                    handler,
                    offset,
                    call.paren,
                    # A group's `controller(...)` never serves a resource.
                    action=action if cls else None,
                )


def _verb_routes(
    content: str,
    calls: list[_Call],
    at: int,
    segments: list[str | None],
    controller: str | None,
    offset: int,
) -> Iterator[RouteMatch]:
    call = calls[at]
    args = content[call.paren + 1 : call.close]
    spans = _php_args(args, max_split=2 if call.name == "match" else 1)
    if call.name == "match":
        verbs = [w.upper() for w in _LARAVEL_WORD_RE.findall(args[slice(*spans[0])])] if spans else []
        spans = spans[1:]
    else:
        verbs = [call.name.upper()]
    head = _LARAVEL_LITERAL_RE.match(args, spans[0][0]) if spans else None
    raw = head.group("text") if head else None
    if raw is None or None in segments:
        path = None
    elif not any(segments):
        path = raw or None  # no prefix in scope: the literal as written
    else:
        joined = _join_segments([*segments, raw])
        path = None if joined is None else f"/{joined}"
    # Only past the path argument: it can itself contain `X::class` or a quoted
    # 'word@word', neither of which is the handler
    # (`Route::get(trans('Contact@us'), [PageController::class, ...])`).
    handler = action = None
    if len(spans) > 1:
        m = _LARAVEL_HANDLER_RE.search(args, spans[1][0])
        if m:
            handler = m.group("array") or m.group("legacy") or m.group("cls")
            if whole := _LARAVEL_ACTION_RE.fullmatch(args, spans[1][0]):
                action = whole.group("method") or "__invoke"
        elif _literal(args[slice(*spans[1])]) is not None:
            handler = controller  # a bare method name, inside `controller(...)`
    for verb in verbs:
        yield RouteMatch(verb, path, None, handler, offset, call.paren, action=action)


def laravel_routes(content: str, prefix: str = "") -> Iterator[RouteMatch]:
    """Route registrations in *content*, served under *prefix*.

    Reads `Route::verb(...)`, the chained `Route::middleware(...)->verb(...)`,
    `Route::match`, and expands `resource` / `apiResource` / `resources` into
    the routes they register (honouring `only`, `except` and `shallow`). Paths
    carry every enclosing group prefix (`Route::prefix('x')->group`,
    `Route::group(['prefix' => 'x'], ...)`, nested), and a bare method name
    inside `Route::controller(C::class)->group` takes that controller. *prefix*
    is where the file itself is served (``api`` for ``routes/api.php``, see
    :func:`laravel_route_prefix`).

    The arguments are delimited by the call's own parens: a route's path is
    routinely a concatenation containing a call of its own, which a scan to the
    next comma reads wrongly and a scan to the next paren stops short of.

    ``handler`` is the controller class, which the graph consumer links to.
    ``action`` is its method: the one the array form names, ``__invoke`` for a
    bare class, and the resource action a route stands for.
    """
    scan = _laravel_scan(content)
    for offset, calls, at in scan.routes:
        enclosing = scan.enclosing(offset)
        chain_prefix, chain_controller = _chain_attrs(content, calls[:at])
        segments = [prefix, *(g.prefix for g in enclosing), chain_prefix]
        controller = chain_controller or next(
            (g.controller for g in reversed(enclosing) if g.controller), None
        )
        expand = _resource_routes if calls[at].name in _LARAVEL_RESOURCES else _verb_routes
        yield from expand(content, calls, at, segments, controller, offset)


def laravel_route_file_prefixes(content: str) -> dict[str, str | None]:
    """``route file basename -> prefix`` for each route file *content* loads.

    Three registrations: `withRouting(api: ..., apiPrefix: ...)` in
    ``bootstrap/app.php``; a group given a file (`Route::prefix('api')
    ->group(base_path('routes/api.php'))`); and a file required inside a
    closure group. A prefix this cannot read maps to ``None``.

    Deliberate ceiling: a file loaded from inside another route file does not
    inherit that file's own prefix, and files are keyed by basename, so two
    route files of one name share a key (the merge drops them when they
    disagree).
    """
    out: dict[str, str | None] = {}
    if ".php" not in content:
        return out
    routing = _LARAVEL_WITH_ROUTING_RE.search(content) if "withRouting" in content else None
    if routing:
        close = match_paren(content, routing.start("paren"), hash_comments=True)
        args = content[routing.end() : close] if close != -1 else ""
        named = {
            m.group("key"): m.group("value")
            for a, b in _php_args(args)
            if (m := _LARAVEL_NAMED_ARG_RE.fullmatch(args[a:b].strip()))
        }
        api_prefix = _literal(named["apiPrefix"]) if "apiPrefix" in named else "api"
        for key, prefix in (("web", ""), ("api", api_prefix)):
            for f in _LARAVEL_FILE_RE.finditer(named.get(key, "")):
                out[f.group("name")] = prefix
    if "Route::" not in content or ("group" not in content and "require" not in content):
        return out  # nothing here can load a route file
    scan = _laravel_scan(content)
    for offset, name, own in scan.files:
        out[name] = _join_segments([*(g.prefix for g in scan.enclosing(offset)), own])
    for m in _LARAVEL_REQUIRE_RE.finditer(content):
        enclosing = scan.enclosing(m.start())
        if enclosing:
            out[m.group("name")] = _join_segments(g.prefix for g in enclosing)
    return out


#: A scheduled job, `Schedule::job(new X, 'queue')` or `$schedule->job(...)`,
#: up to its `(`: the graph links the job class, contracts read its queue.
LARAVEL_SCHEDULED_JOB = r"(?:\bSchedule::|->\s*)job"


def laravel_route_file(rel_path: str) -> bool:
    """Whether *rel_path* is a route file: a PHP file under a ``routes`` directory.

    Case-insensitive, as module packages spell it ``Routes``.
    """
    return rel_path.endswith(".php") and "routes" in rel_path.lower().split("/")[:-1]


def laravel_route_prefix(rel_path: str, declared: Mapping[str, str | None]) -> str | None:
    """The prefix Laravel serves the route file at *rel_path* under.

    *declared* is :func:`laravel_route_file_prefixes` merged over the repo, by
    basename; declarations that disagree were dropped by the merge, so the
    default applies. Undeclared, ``routes/api.php`` is served under ``api``
    (the framework default) and every other route file at the root. ``None``
    refuses the file.
    """
    if not laravel_route_file(rel_path):
        return ""
    folder, _, name = rel_path.rpartition("/")
    if name in declared:
        return declared[name]
    return "api" if name == "api.php" and folder.rpartition("/")[2].lower() == "routes" else ""


# ---------------------------------------------------------------------------
# Rust — axum and actix
# ---------------------------------------------------------------------------

# The head of `.route("/path", <method router>)`, axum's and actix's alike.
_RUST_ROUTE_HEAD_RE = re.compile(
    r"""\.\s*route\s*(?P<paren>\()\s*(?P<q>["'])(?P<path>[^"']*)(?P=q)\s*,"""
)

# One named function as a call's only argument: `list`, `users::list::<Store>`. A
# closure matches with no `handler`.
_RUST_HANDLER = r"\s*(?:(?P<handler>(?:::)?\w+(?:::\w+)*)(?:::<[^()]*>)?\s*,?\s*\))?"

# A verb inside the method-router argument. `on` names no literal verb
# (`on(MethodFilter::GET, h)`); the contract consumer drops it. A verb called
# with nothing is actix's builder (`web::get().to(h)`), which axum has no use for.
_AXUM_METHOD_RE = re.compile(
    rf"\b(?P<verb>get|post|put|delete|patch|head|options|trace|on)\s*\((?!\s*\)){_RUST_HANDLER}"
)
_ACTIX_METHOD_RE = re.compile(r"\b(?P<verb>get|post|put|delete|patch|head|trace)\s*\(\s*\)")
# `web::resource("/path").route(web::get().to(h))`: the path stands in the resource.
_ACTIX_RESOURCE_ROUTE_RE = re.compile(
    rf"\.\s*route\s*(?P<paren>\()(?=\s*(?:web\s*::\s*)?{_ACTIX_METHOD_RE.pattern})"
)
_ACTIX_TO_RE = re.compile(rf"\.\s*to\s*\({_RUST_HANDLER}")


def _rust_route_calls(
    content: str, head_re: re.Pattern[str] = _RUST_ROUTE_HEAD_RE
) -> Iterator[tuple[re.Match[str], str]]:
    """Each ``.route("/path", ...)`` head, with the text of the arguments after the path."""
    for head in head_re.finditer(content):
        close = match_paren(content, head.start("paren"), quotes='"')
        if close != -1:  # truncated call; scanning to EOF would credit it every verb
            yield head, content[head.end() : close]


def _rust_route(
    head: re.Match[str], verb: str, call: re.Match[str] | None
) -> RouteMatch:
    """The route of *head*, served by the ``handler`` that *call*, a match in the text
    after *head*, names."""
    handler = call.group("handler") if call else None
    return RouteMatch(
        verb=verb.upper(),
        path=head.groupdict().get("path"),
        receiver=None,
        handler=handler,
        offset=head.start(),
        paren_offset=head.start("paren"),
        handler_offset=head.end() + call.start("handler") if call and handler else None,
    )


def axum_routes(content: str) -> Iterator[RouteMatch]:
    """Axum ``.route(...)`` registrations in *content*, one per verb.

    A method router chains verbs (``get(list).post(create)``), so one call site
    yields several matches sharing a path and an offset. The verb scan is bounded
    by the route call's own parens, so a multi-line route is still read.
    """
    for head, region in _rust_route_calls(content):
        # Only verbs the method router itself chains. A verb nested in another
        # call's arguments is not one: `get(h).with_state(state.options())`
        # would otherwise fabricate an OPTIONS route.
        for i, _c, depth in scan_code(region, quotes='"'):
            if depth != 0:
                continue
            m = _AXUM_METHOD_RE.match(region, i)
            if m is None:
                continue
            yield _rust_route(head, m.group("verb"), m)


def actix_routes(content: str) -> Iterator[RouteMatch]:
    """Actix ``.route("/path", web::get().to(handler))`` registrations in *content*, and
    a resource's ``.route(web::get().to(handler))``, whose ``path`` is None."""
    calls = chain(_rust_route_calls(content), _rust_route_calls(content, _ACTIX_RESOURCE_ROUTE_RE))
    for head, region in calls:
        verb = to = None
        for i, _c, depth in scan_code(region, quotes='"'):
            if depth != 0:
                continue
            if verb is None:
                verb = _ACTIX_METHOD_RE.match(region, i)
            elif to := _ACTIX_TO_RE.match(region, i):
                break
        if verb is not None:
            yield _rust_route(head, verb.group("verb"), to)


# ---------------------------------------------------------------------------
# Django — urls.py
# ---------------------------------------------------------------------------

# path("users/<int:pk>/", views.detail) / re_path(r"^users/$", View.as_view()) /
# path("api/", include("api.urls")) — one call shape, split by the handler below.
# A URLconf entry names no verb (the view chooses), so every match is `*`.
_DJANGO_ENTRY_RE = re.compile(
    r"(?<![\w.])(?P<verb>re_path|path|url)\s*(?P<paren>\()"
    r"""\s*(?:r|rb|b)?(?P<q>['"])(?P<path>[^'"]*)(?P=q)\s*,\s*"""
    r"(?P<handler>[\w.]+)\s*(?P<after>[,)(])"
)

# `include("app.urls")`, `include(router.urls)`, and either as the first item of
# an `(urlconf, app_name)` pair: `include(("app.urls", "app"))`.
_DJANGO_INCLUDE_ARG_RE = re.compile(
    r"""\s*(?:\(\s*)?(?:(?P<q>['"])(?P<mod>[^'"]+)(?P=q)|(?P<expr>[\w.]+))"""
)


def _django_path(raw: str, verb: str) -> str:
    """A URLconf pattern as a path.

    Both spellings of a capture become ``{name}``: ``path()``'s
    ``<converter:name>``, which is Flask's rule and shares its rewrite, and
    ``re_path()``'s ``(?P<name>...)``, whose anchors go with it.
    ``normalize_http_path`` reads neither, so a path left as written would carry
    the converter into the contract id.
    """
    if verb == "path":
        return flask_path(raw)
    raw = re.sub(r"\(\?P<(\w+)>[^)]*\)", r"{\1}", raw)
    return raw.strip("^$")


def django_routes(content: str) -> Iterator[RouteMatch]:
    """URLconf entries in *content* that name a view.

    ``verb`` is always ``*``; ``handler`` is the view expression as written. An
    ``include(...)`` entry is not a route — see :func:`django_includes`.
    """
    for m in _DJANGO_ENTRY_RE.finditer(content):
        handler = m.group("handler")
        if handler == "include":
            continue
        yield RouteMatch(
            verb="*",
            path=_django_path(m.group("path"), m.group("verb")),
            receiver=None,
            handler=handler,
            offset=m.start(),
            paren_offset=m.start("paren"),
            # `path("x/", login_required(view))` names a decorator, not the view.
            handler_call=m.group("after") == "(",
        )


def django_includes(content: str) -> Iterator[tuple[str, str]]:
    """``(prefix, module)`` per ``include(...)`` entry — dotted as written."""
    for site in django_include_sites(content):
        yield site.path, site.module


#: The mount of a module an ``include()`` serves under a prefix no path names
#: (a regex matching many paths, ``i18n_patterns``): its routes are refused.
DJANGO_UNSERVED = "\x00unserved"


class DjangoInclude(NamedTuple):
    """One ``include(...)`` entry naming a module or an expression."""

    offset: int
    #: The pattern as :func:`django_includes` reads it.
    path: str
    #: :func:`django_mount`'s reading: None for a regex matching many paths
    #: or a pattern not ending in ``/``.
    prefix: str | None
    module: str


def django_include_sites(content: str) -> Iterator[DjangoInclude]:
    """:func:`django_includes` with each entry's offset, for the lists around it."""
    for m in _DJANGO_ENTRY_RE.finditer(content):
        if m.group("handler") != "include":
            continue
        arg = _DJANGO_INCLUDE_ARG_RE.match(content, m.end("after"))
        module = (arg.group("mod") or arg.group("expr")) if arg else None
        if module:
            raw, verb = m.group("path"), m.group("verb")
            yield DjangoInclude(m.start(), _django_path(raw, verb), django_mount(raw, verb), module)


#: What a ``re_path`` prefix may hold besides literal text and ``{name}``
#: captures: anything here is a pattern, not one path.
_REGEX_SYNTAX_RE = re.compile(r"[\\.*+?()\[\]|^$]")
_PY_NAME_RE = re.compile(r"[A-Za-z_]\w*")


def django_prefix(raw: str, verb: str) -> str | None:
    """A URLconf entry's pattern as a path prefix, or None when it is a regex
    that matches more than one path (``^v(\\d+)/``, ``^.*``)."""
    path = _django_path(raw, verb)
    if verb != "path" and (_REGEX_SYNTAX_RE.search(path) or _REGEX_COUNT_RE.search(path)):
        return None  # `^a{2}/` counts characters too
    return path


def django_mount(raw: str, verb: str) -> str | None:
    """:func:`django_prefix` for an ``include()``'s pattern, also None when it
    does not end in ``/``: Django joins the included patterns onto it as text,
    so ``path("v1", include(...))`` serves ``v1items/``, not ``v1/items/``."""
    path = django_prefix(raw, verb)
    return path if path is not None and (not path or path.endswith("/")) else None


def is_literal_path(path: str) -> bool:
    """Whether a :func:`django_routes` path holds no regex syntax (a
    ``re_path`` pattern matching many paths keeps some, a ``{2}`` count too)."""
    return _REGEX_SYNTAX_RE.search(path) is None and _REGEX_COUNT_RE.search(path) is None


_REGEX_COUNT_RE = re.compile(r"\{[\d,\s]+\}")


def django_url_lists(content: str) -> list[tuple[int, int, str | None]]:
    """``(start, end, prefix)`` of each URL list an ``include(...)`` in *content*
    mounts: written inline (``include([...])``, ``include(([...], "ns"))``) or a
    module-level name bound once to a list and otherwise only included
    (``api = [...]`` ... ``include(api)``), once per include. *prefix* is
    :func:`django_mount`'s, None for one this cannot read as a path.

    Every entry in such a list is served under the prefix (and under the
    prefixes of the lists around it), which is where a URLconf's own entries
    are read from. A name used in any other place may be served elsewhere too,
    and one included inside another list is served under that list's prefix as
    well: both are returned with a None prefix, so their entries publish none.
    """
    out: list[tuple[int, int, str | None]] = []
    named: list[tuple[int, int]] = []  # (index in out, include site)
    commented: list[tuple[int, int]] = []
    for m in _DJANGO_ENTRY_RE.finditer(content):
        if m.group("handler") != "include":
            continue
        found = _url_list_at(content, _skip_space(content, m.end("after")))
        if found is None:
            continue
        start, end, followed, is_named = found
        prefix = django_mount(m.group("path"), m.group("verb")) if followed else None
        if django_inert(content, m.start()):
            commented.append((start, end))
            continue
        if is_named:
            named.append((len(out), m.start()))
        out.append((start, end, prefix))
    # `i18n_patterns(...)` serves its entries under the active language's code
    # (`/de/...`), a prefix no path names; with `prefix_default_language=False`
    # the default language is served unprefixed, as written.
    for m in _I18N_PATTERNS_RE.finditer(content):
        close = match_paren(content, m.end() - 1, quotes="'\"", hash_comments=True)
        if close != -1:
            unprefixed = _I18N_UNPREFIXED_RE.search(content, m.end(), close) is not None
            out.append((m.end() - 1, close, "" if unprefixed else None))
    _refuse_commented(out, commented)
    _refuse_nested(out, named)
    return out


def _refuse_commented(
    out: list[tuple[int, int, str | None]], commented: list[tuple[int, int]]
) -> None:
    """A list only a comment includes is served nowhere it says."""
    live = {(s, e) for s, e, _ in out}
    out.extend((s, e, None) for s, e in dict.fromkeys(commented) if (s, e) not in live)


def _refuse_nested(out: list[tuple[int, int, str | None]], named: list[tuple[int, int]]) -> None:
    """A named list included inside another list is served under that list's
    prefix too, which its own span does not hold: none is published."""
    for i, site in named:
        start, end, _ = out[i]
        if any(s < site < e for s, e, _ in out):
            out[i] = (start, end, None)


_I18N_PATTERNS_RE = re.compile(r"(?<![\w.])i18n_patterns\s*\(")
_I18N_UNPREFIXED_RE = re.compile(r"\bprefix_default_language\s*=\s*False\b")


def _skip_space(content: str, i: int) -> int:
    while i < len(content) and content[i].isspace():
        i += 1
    return i


def django_inert(content: str, offset: int) -> bool:
    """Whether *offset* falls in a ``#`` comment or a string literal, as
    Python's tokenizer reads *content*: no code there runs. False for a file
    it cannot read."""
    starts, ends = _inert_spans(content)
    i = bisect_right(starts, offset) - 1
    return i >= 0 and offset < ends[i]


#: Tokens whose text never runs: comments, strings, f-string text.
_INERT_TOKENS = frozenset(
    t for t in (tokenize.COMMENT, tokenize.STRING, getattr(tokenize, "FSTRING_MIDDLE", None)) if t
)


@lru_cache(maxsize=8)
def _inert_spans(content: str) -> tuple[list[int], list[int]]:
    """Start and end offsets of each comment and string in *content*, in order."""
    line_starts = [0]
    line_starts += (m.end() for m in re.finditer("\n", content))
    starts: list[int] = []
    ends: list[int] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(content).readline):
            if tok.type in _INERT_TOKENS:
                starts.append(line_starts[tok.start[0] - 1] + tok.start[1])
                ends.append(line_starts[tok.end[0] - 1] + tok.end[1])
    except (tokenize.TokenError, SyntaxError):
        return [], []
    return starts, ends


def _url_list_at(content: str, i: int) -> tuple[int, int, bool, bool] | None:
    """``(start, end, followed, named)`` of the URL list ``include(`` takes at
    *i*, or None when it takes none.

    A list written inline is followed. A module-level name bound once to a
    list and otherwise only included (as often as it is: each include serves
    the whole list under its own prefix) is followed too; one named anywhere
    else may be served elsewhere as well, so its span is returned unfollowed
    and its entries publish no route.
    """
    if content.startswith("(", i):  # include(([...], "app_name"))
        i = _skip_space(content, i + 1)
    if content.startswith("[", i):
        close = match_paren(content, i, quotes="'\"", hash_comments=True)
        return (i, close, True, False) if close != -1 else None
    name = _PY_NAME_RE.match(content, i)
    after = _skip_space(content, name.end()) if name else -1
    if name is None or not content.startswith((")", ","), after) or name.group() == "urlpatterns":
        return None
    binding = re.search(rf"^{name.group()}[ \t]*(?::[^=\n]*)?=[ \t]*\[", content, re.MULTILINE)
    if binding is None:
        return None
    close = match_paren(content, binding.end() - 1, quotes="'\"", hash_comments=True)
    if close == -1:
        return None
    uses = _live(content, rf"(?<![\w.]){name.group()}\b")
    included = _live(content, rf"(?<![\w.])include\s*\(\s*\(?\s*{name.group()}\s*[,)]")
    return binding.end() - 1, close, uses == included + 1, True


def _live(content: str, pattern: str) -> int:
    """How many matches of *pattern* sit outside a comment."""
    return sum(1 for m in re.finditer(pattern, content) if not django_inert(content, m.start()))


def django_nestings(
    lists: Iterable[tuple[int, int, str | None]], offset: int
) -> list[list[str]] | None:
    """The prefixes of the :func:`django_url_lists` around *offset*, outermost
    first, once per way the entry is served (a list included under several
    prefixes serves it under each); None when one of them is a regex this
    cannot read as a path."""
    spans: dict[tuple[int, int], list[str | None]] = {}
    for s, e, p in lists:
        if s < offset < e:
            spans.setdefault((s, e), []).append(p)
    chains: list[list[str]] = [[]]
    for span in sorted(spans):
        prefixes = list(dict.fromkeys(spans[span]))
        if None in prefixes:
            return None
        chains = [[*chain, p] for chain in chains for p in prefixes if p is not None]
    return chains


def django_nesting(lists: Iterable[tuple[int, int, str | None]], offset: int) -> list[str] | None:
    """The one chain of :func:`django_nestings` around *offset*, or None when
    it is served under a regex or under more than one prefix."""
    chains = django_nestings(lists, offset)
    return chains[0] if chains is not None and len(chains) == 1 else None


# ---------------------------------------------------------------------------
# JAX-RS — Jakarta EE, Quarkus, Jersey, RESTEasy, Dropwizard
# ---------------------------------------------------------------------------

# A JAX-RS route is two annotations: @GET names the verb, an optional @Path
# names the sub-path, and the class's own @Path is the prefix. The graph side
# recognised these as substrings only, to stamp a role; nothing read the paths.
_JAXRS_VERBS = "GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS"

# `@PathParam` is not a match: the `(` is required.
_JAXRS_PATH_RE = re.compile(r"""@Path\s*\(\s*(?:value\s*=\s*)?["'](?P<path>[^"']*)["']""")

_JAXRS_VERB_RE = re.compile(rf"@(?P<verb>{_JAXRS_VERBS})\b")

# Any `@Path(...)`, literal or not.
_JAXRS_PATH_OPEN_RE = re.compile(r"@Path\s*\(")

# Annotations in a row, their arguments left out.
_ANNOTATION_RUN_RE = re.compile(r"(?:@[\w.]+|[\s()])*")

# A MicroProfile REST client: a JAX-RS interface whose routes are calls out.
_MICROPROFILE_CLIENT_RE = re.compile(r"@RegisterRestClient\b")

_JAXRS_TYPE_RE = re.compile(
    r"^[^\S\n]*(?:(?:public|final|abstract|open|internal|sealed|data)\s*)*"
    r"(?:class|interface)\s+\w+",
    re.MULTILINE,
)


def _jaxrs_decl_end(content: str, start: int) -> int:
    """End of the declaration annotated at *start* — its ``{`` or ``;``.

    Scanned rather than matched: an annotation run carries parens of its own
    (``@Produces(MediaType.APPLICATION_JSON)``) and swagger nests them several
    deep, so anything that stops at the first paren stops inside the run.
    """
    for i, c, depth in _jvm_code(content, start):
        if depth == 0 and c in ";{":
            return i
    return len(content)


def jaxrs_class_paths(content: str) -> list[tuple[int, str]]:
    """``(offset, prefix)`` per type-level ``@Path``, ascending.

    A class and its methods share the annotation, so the only thing separating a
    prefix from a sub-path is which declaration the annotation run reaches.
    """
    types = [m.start() for m in _JAXRS_TYPE_RE.finditer(content)]
    out: list[tuple[int, str]] = []
    for m in _JAXRS_PATH_RE.finditer(content):
        end = _jaxrs_decl_end(content, m.start())
        if any(m.start() < t < end for t in types):
            out.append((m.start(), m.group("path").rstrip("/")))
    return out


def _only_annotations(content: str, start: int, end: int) -> bool:
    """Whether *content* holds nothing but annotations and comments from *start* to *end*."""
    code = takewhile(lambda at: at[0] < end, _jvm_code(content, start))
    return _ANNOTATION_RUN_RE.fullmatch("".join(c for _, c, depth in code if depth == 0)) is not None


def jaxrs_routes(content: str) -> Iterator[RouteMatch]:
    """Verb-annotated resource methods in *content*.

    ``path`` is the method's own ``@Path``, ``""`` when it has none and
    ``None`` when it names one this cannot read (a constant); the class prefix
    is stitched on by the consumer, the only side that knows how to compose one.
    """
    annotations = micronaut_annotations(content)
    paths = [m for m in _JAXRS_PATH_OPEN_RE.finditer(content) if m.start() in annotations]
    for m in _JAXRS_VERB_RE.finditer(content):
        end = _jaxrs_decl_end(content, m.start())
        above = next((p.start() for p in reversed(paths) if p.start() < m.start()), None)
        if (
            above is not None
            and _jaxrs_decl_end(content, above) == end
            and _only_annotations(content, above, m.start())
        ):
            sub = _JAXRS_PATH_RE.match(content, above)
            path = sub.group("path") if sub else None
        elif (sub := _JAXRS_PATH_RE.search(content, m.end(), end)) is None and (
            _JAXRS_PATH_OPEN_RE.search(content, m.end(), end)
        ):
            path = None
        else:
            path = sub.group("path") if sub else ""
        yield RouteMatch(
            verb=m.group("verb").upper(),
            path=path,
            receiver=None,
            handler=None,
            offset=m.start(),
            paren_offset=m.start(),
        )


# ---------------------------------------------------------------------------
# Apex REST (Salesforce)
# ---------------------------------------------------------------------------

# `@RestResource(urlMapping=...)` names the path and `@HttpGet` and siblings the
# verbs. Apex annotations are case-insensitive and `'` is its only quote.
_APEX_REST_RESOURCE_RE = re.compile(r"@RestResource\b", re.IGNORECASE)
_APEX_URL_MAPPING_RE = re.compile(
    r"\s*\(\s*urlMapping\s*=\s*'(?P<path>[^'\\\n]*)'\s*\)", re.IGNORECASE
)
_APEX_REST_VERB_RE = re.compile(r"@Http(?P<verb>Get|Post|Put|Patch|Delete)\b", re.IGNORECASE)


def _blank_outside(text: str, code: Iterable[tuple[int, str, int]]) -> str:
    """*text* with every character that *code* (a :func:`scan_code` run) skips blanked."""
    out = [c if c == "\n" else " " for c in text]
    for i, c, _depth in code:
        out[i] = c
    return "".join(out)


def apex_code(content: str) -> str:
    """*content* with Apex comments and string literals blanked, offsets and newlines kept."""
    return _blank_outside(content, scan_code(content, quotes="'"))


def apex_rest_routes(content: str, code: str | None = None) -> Iterator[RouteMatch]:
    """Verb-annotated methods under the file's ``@RestResource`` class.

    ``path`` is the class's raw ``urlMapping``, or ``None`` when it is not one
    literal. The platform allows the annotation on one top-level class per
    file, so there is one mapping. A file whose ``@RestResource`` sits only in
    a comment or a string serves nothing. *code* is :func:`apex_code` of
    *content*, for a caller that already has it.
    """
    if "restresource" not in content.lower():
        return
    code = apex_code(content) if code is None else code
    resource = _APEX_REST_RESOURCE_RE.search(code)
    if resource is None:
        return
    mapping = _APEX_URL_MAPPING_RE.match(content, resource.end())
    path = mapping.group("path") if mapping else None
    for m in _APEX_REST_VERB_RE.finditer(code):
        yield RouteMatch(
            verb=m.group("verb").upper(),
            path=path,
            receiver=None,
            handler=None,
            offset=m.start(),
            paren_offset=m.start(),
        )


# ---------------------------------------------------------------------------
# Next.js App Router
# ---------------------------------------------------------------------------

#: App Router files loaded by filesystem convention rather than by import.
NEXT_APP_ROUTER_BASENAMES: frozenset[str] = frozenset({
    "page", "layout", "route", "middleware", "template", "default",
    "error", "loading", "not-found", "global-error", "forbidden",
    "unauthorized", "instrumentation",
})
NEXT_APP_ROUTER_EXTS: tuple[str, ...] = (".ts", ".tsx", ".js", ".jsx", ".mjs")

_NEXT_APP_DIR_RE = re.compile(r"(?:^|/)app/")

# Segments naming no URL segment: route group `(marketing)`, parallel route
# `@modal`, private folder `_lib`.
_NEXT_INERT_SEG_RE = re.compile(r"\(.*\)|@.*|_.*")

# `[id]`, `[...slug]`, `[[...slug]]` -> `{id}` / `{slug}`.
_NEXT_DYNAMIC_SEG_RE = re.compile(r"^\[+\.{0,3}(?P<name>[^\]]+)\]+$")

# A named export opening its own line. Only whitespace may precede it, so a
# commented-out handler declares nothing. Shared with Remix, which reads the
# same declaration for a different set of names.
_EXPORT_HEAD = r"^[^\S\n]*(?P<export>export)\s+(?:async\s+)?(?:function\s+|const\s+|let\s+|var\s+)"


def _exported_names(content: str, pattern: re.Pattern[str]) -> list[tuple[str, int]]:
    """``(name, offset)`` per exported handler, first declaration of each.

    *offset* is the ``export`` keyword, which is where the declaration starts
    and so the line a contract binds to.
    """
    out: list[tuple[str, int]] = []
    seen: set[str] = set()
    for m in pattern.finditer(content):
        name = m.group("name")
        if name not in seen:
            seen.add(name)
            out.append((name, m.start("export")))
    return out


# The App Router takes the verb from the exported name and the path from the
# file's location, so a route handler's text holds no path literal at all.
_NEXT_VERBS = r"GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS"
_NEXT_HANDLER_RE = re.compile(_EXPORT_HEAD + rf"(?P<name>{_NEXT_VERBS})\b", re.MULTILINE)

# The same handlers exported from a brace list: destructured from a library's
# handler object (`export const { GET, POST } = handlers`) or named in an export
# list (`export { handler as GET }`, `export { GET } from "./auth"`).
_NEXT_HANDLER_LIST_RE = re.compile(
    r"^[^\S\n]*(?P<export>export)\s+(?:(?:const|let|var)\s+)?\{(?P<body>[^}]*)\}",
    re.MULTILINE,
)
# A verb the list binds under its own name. One followed by `:` is a key the
# destructuring renames, one followed by `as` is exported under another name,
# and one after an inline `type` modifier exports only a type.
_NEXT_LISTED_VERB_RE = re.compile(
    rf"(?<![\w$.])(?P<type>type\s+)?(?P<name>{_NEXT_VERBS})\b(?!\s*(?::|as\b))"
)


def next_app_router_file(rel_path: str) -> bool:
    """True when *rel_path* is loaded by App Router filesystem convention."""
    if not _NEXT_APP_DIR_RE.search(rel_path):
        return False
    name = rel_path.rsplit("/", 1)[-1]
    for ext in NEXT_APP_ROUTER_EXTS:
        if name.endswith(ext) and name[: -len(ext)] in NEXT_APP_ROUTER_BASENAMES:
            return True
    return False


def next_route_path(rel_path: str) -> str | None:
    """The URL an ``app/**/route.ts`` handler serves, else None.

    Only ``route.*`` is an endpoint; ``page``/``layout`` and the rest render UI
    and publish no API surface.
    """
    if not next_app_router_file(rel_path):
        return None
    parts = rel_path.split("/")
    if parts[-1].rsplit(".", 1)[0] != "route":
        return None
    app_at = len(parts) - 2 - parts[-2::-1].index("app")  # the nearest `app/`
    segments: list[str] = []
    for seg in parts[app_at + 1 : -1]:
        if _NEXT_INERT_SEG_RE.fullmatch(seg):
            continue
        dyn = _NEXT_DYNAMIC_SEG_RE.match(seg)
        segments.append("{" + dyn.group("name") + "}" if dyn else seg)
    return "/" + "/".join(segments)


def next_route_verbs(content: str) -> list[tuple[str, int]]:
    """``(verb, offset)`` per exported handler, in declaration order."""
    found = _exported_names(content, _NEXT_HANDLER_RE)
    for m in _NEXT_HANDLER_LIST_RE.finditer(content):
        listed = _NEXT_LISTED_VERB_RE.finditer(m.group("body"))
        found += [(v.group("name"), m.start("export")) for v in listed if not v.group("type")]
    seen: set[str] = set()
    out: list[tuple[str, int]] = []
    for verb, offset in sorted(found, key=lambda pair: pair[1]):
        if verb not in seen:
            seen.add(verb)
            out.append((verb, offset))
    return out


# One entry of an export list: `GET`, or `handler as GET`.
_NEXT_LIST_ENTRY_RE = re.compile(rf"(?:(?P<local>[\w$]+)\s+as\s+)?(?P<verb>{_NEXT_VERBS})")
_NEXT_LIST_HEAD_RE = re.compile(r"export\s*\{")
# Comments may sit between an export list and its `from`.
_FROM_RE = re.compile(r"(?:\s|/\*.*?\*/|//[^\n]*)*from\b", re.DOTALL)
# `export const PUT = PATCH;`: a verb exported as another name of the module.
_NEXT_ALIAS_RE = re.compile(
    rf"^[^\S\n]*(?P<export>export)\s+(?:const|let|var)\s+(?P<verb>{_NEXT_VERBS})"
    r"\s*=\s*(?P<local>[\w$]+)\s*;?[^\S\n]*$",
    re.MULTILINE,
)


def next_listed_handlers(content: str) -> list[tuple[str, str, int]]:
    """``(verb, local name, offset)`` per verb exported as a name of this
    module: through an ``export { ... }`` list (``export { handler as GET,
    POST }``) or as an alias (``export const PUT = PATCH;``).

    *offset* is the ``export``, as in :func:`next_route_verbs`. A list
    re-exporting another module (``export { GET } from "./x"``) or
    destructuring a value (``export const { GET } = handlers``) names no local,
    and gives nothing.
    """
    out = [
        (m.group("verb"), m.group("local"), m.start("export"))
        for m in _NEXT_ALIAS_RE.finditer(content)
    ]
    for m in _NEXT_HANDLER_LIST_RE.finditer(content):
        head = _NEXT_LIST_HEAD_RE.match(content, m.start("export"))
        if head is None or _FROM_RE.match(content, m.end()):
            continue
        for part in m.group("body").split(","):
            entry = _NEXT_LIST_ENTRY_RE.fullmatch(part.strip())
            if entry is not None:
                local = entry.group("local") or entry.group("verb")
                out.append((entry.group("verb"), local, m.start("export")))
    return out


# ---------------------------------------------------------------------------
# Flask
# ---------------------------------------------------------------------------

# @app.route("/users/<int:id>", methods=["GET", "POST"]) plus Flask 2's
# verb-named shortcuts. `route` carries its verbs in the call rather than in the
# decorator name, so the verb is read from the argument text for that spelling.
# The decorator must open its own line: only whitespace may precede it, so a
# commented-out route and one written in a trailing comment are both inert.
_FLASK_ROUTE_RE = re.compile(
    r"^[^\S\n]*(?P<at>@)(?P<receiver>\w+)\s*\.\s*"
    r"(?P<verb>route|get|post|put|patch|delete)\s*(?P<paren>\()"
    r"""\s*(?:r|rb|b)?(?P<q>['"])(?P<path>[^'"]*)(?P=q)""",
    re.MULTILINE,
)

# `methods=["GET", "POST"]`, in either bracket style Flask accepts. A verb may
# also be the standard library's enum member (`HTTPMethod.GET`, Python 3.11),
# which Flask reads as the string it equals.
_FLASK_METHODS_RE = re.compile(r"methods\s*=\s*[\[(](?P<verbs>[^\])]*)[\])]")
_FLASK_METHOD_LITERAL_RE = re.compile(r"""['"](\w+)['"]|\bHTTPMethod\.([A-Z]+)\b""")

# The keyword itself, whatever its value. Seeing one the literal pattern above
# could not read means the route serves verbs this file does not spell.
_FLASK_METHODS_KW_RE = re.compile(r"\bmethods\s*=")

# app.register_blueprint(bp, url_prefix="/users"). The receiver is captured
# because Flask 2 lets a blueprint register another blueprint under itself.
_FLASK_REGISTER_RE = re.compile(
    r"(?:(?P<parent>\w+)\s*\.\s*)?register_blueprint\s*(?P<paren>\()\s*(?P<var>\w[\w.]*)"
)
_FLASK_URL_PREFIX_RE = re.compile(r"""url_prefix\s*=\s*['"](?P<prefix>[^'"]*)['"]""")

# The keyword itself, whatever its value: one the literal pattern above could
# not read mounts the blueprint somewhere this file does not spell.
_FLASK_URL_PREFIX_KW_RE = re.compile(r"\burl_prefix\s*=")

# A converter, with or without arguments: `<int:id>`, `<id>`, `<path:rest>`,
# `<string(minlength=2):code>`.
_FLASK_CONVERTER_RE = re.compile(r"<(?:[^<>]*:)?(\w+)>")

# The decorated function. Only further decorators, comments and blank lines may
# sit between the route call and it; anything else means the decorator was not
# on a function, and the next `def` in the file belongs to somebody else.
_FLASK_DEF_RE = re.compile(r"^[^\S\n]*(?:async[^\S\n]+)?def[^\S\n]+(?P<name>\w+)", re.MULTILINE)
_FLASK_BETWEEN_RE = re.compile(r"(?:[^\S\n]*(?:@[^\n]*|#[^\n]*)?\n)*[^\S\n]*")

# A docstring, so a route in a usage example is not read as a route. Flask's own
# helpers document themselves with `@app.route("/uploads/<path:name>")` blocks,
# and those endpoints do not exist anywhere.
_TRIPLE_QUOTE_RE = re.compile(r'"""|\'\'\'')


def _docstring_spans(content: str) -> list[tuple[int, int]]:
    """``(start, end)`` of every triple-quoted string in *content*, in order.

    A span is closed by its own delimiter, so a ``'''`` written inside a
    ``\"\"\"`` block does not end it. An unterminated opener ends the walk rather
    than swallowing the rest of the file.
    """
    spans: list[tuple[int, int]] = []
    pos = 0
    while (m := _TRIPLE_QUOTE_RE.search(content, pos)) is not None:
        close = content.find(m.group(), m.end())
        if close == -1:
            break
        pos = close + 3
        spans.append((m.start(), pos))
    return spans


def flask_path(raw: str) -> str:
    """A Flask rule as a path: every converter spelling becomes ``{name}``.

    ``normalize_http_path`` reads ``<...>`` as ordinary text and would carry the
    converter into the contract id, so the rewrite happens here, as it does for
    Django's ``<converter:name>``.
    """
    return _FLASK_CONVERTER_RE.sub(r"{\1}", raw)


def _flask_handler(content: str, after: int) -> str | None:
    """The name of the function decorated by a route call ending at *after*."""
    m = _FLASK_DEF_RE.search(content, after)
    if m is None or not _FLASK_BETWEEN_RE.fullmatch(content, after, m.start()):
        return None
    return m.group("name")


def _flask_verbs(args: str, verb: str) -> list[str]:
    """The methods a route decorator declares, in the order written.

    Empty when the call names its methods through a variable
    (``methods=HTTP_METHODS``): the route serves verbs the file does not spell,
    and defaulting to GET would publish one of them as the whole endpoint.
    """
    if verb != "route":
        return [verb.upper()]
    m = _FLASK_METHODS_RE.search(args)
    if m is None:
        # Flask serves GET when `methods=` is absent.
        return [] if _FLASK_METHODS_KW_RE.search(args) else ["GET"]
    return [(q or e).upper() for q, e in _FLASK_METHOD_LITERAL_RE.findall(m.group("verbs"))]


def _flask_call_end(content: str, paren_offset: int) -> int:
    """Index just past the call opened at *paren_offset*, or the text's end."""
    close = match_paren(content, paren_offset, quotes="\"'", hash_comments=True)
    return len(content) if close == -1 else close + 1


def flask_routes(content: str) -> Iterator[RouteMatch]:
    """Route decorators in *content*, one match per declared method.

    ``receiver`` is the decorated variable as written; whether it holds an app or
    a blueprint is the consumer's question, because the answer needs the file's
    bindings. ``handler`` is the function directly below. A decorator inside a
    docstring is documentation, not a route.
    """
    matches = list(_FLASK_ROUTE_RE.finditer(content))
    # Paid for only once a candidate exists, and walked alongside the matches:
    # both are in ascending offset order, so neither is rescanned.
    spans = _docstring_spans(content) if matches else []
    span = 0
    for m in matches:
        at = m.start("at")
        while span < len(spans) and spans[span][1] <= at:
            span += 1
        if span < len(spans) and spans[span][0] < at:
            continue
        paren_offset = m.start("paren")
        end = _flask_call_end(content, paren_offset)
        handler = _flask_handler(content, end)
        path = flask_path(m.group("path"))
        for verb in _flask_verbs(content[paren_offset:end], m.group("verb").lower()):
            yield RouteMatch(
                verb=verb,
                path=path,
                receiver=m.group("receiver"),
                handler=handler,
                offset=at,
                paren_offset=paren_offset,
            )


def flask_blueprints(content: str) -> Iterator[GroupMatch]:
    """``register_blueprint(...)`` mounts in *content*.

    ``var`` is the registered expression as written, dotted where the call names
    one (``views.bp``): the graph consumer resolves its head against the file's
    imports, the contract consumer keys the prefix on its final segment.
    ``prefix`` is empty when the call carries no ``url_prefix=`` and ``None``
    when it carries one this cannot read (``url_prefix=PREFIX``), which is where
    the blueprint is mounted and the routes on it are not served.
    """
    if "register_blueprint" not in content:
        return
    for m in _FLASK_REGISTER_RE.finditer(content):
        paren_offset = m.start("paren")
        args = content[paren_offset : _flask_call_end(content, paren_offset)]
        pm = _FLASK_URL_PREFIX_RE.search(args)
        if pm is None and _FLASK_URL_PREFIX_KW_RE.search(args):
            prefix: str | None = None
        else:
            prefix = pm.group("prefix") if pm else ""
        yield GroupMatch(
            var=m.group("var"),
            parent=_opt(m.group("parent")),
            prefix=prefix,
        )


# ---------------------------------------------------------------------------
# Micronaut
# ---------------------------------------------------------------------------

# `@Controller("/users")` names the class prefix and `@Get("/{id}")` the
# sub-path: the two-level shape JAX-RS spells with two annotations, written
# with the verb in the annotation's own name. The graph side recognised
# `@Controller` as a substring only, to stamp a role; nothing read the paths.
_MICRONAUT_VERBS = "Get|Post|Put|Delete|Patch|Head|Options"

_MICRONAUT_VERB_RE = re.compile(rf"@(?P<verb>{_MICRONAUT_VERBS})\b")
_MICRONAUT_CONTROLLER_RE = re.compile(r"@Controller\b")

# A declarative HTTP client, written with the same verb annotations as a
# controller: its routes are calls out, not endpoints served.
_MICRONAUT_CLIENT_RE = re.compile(r"@Client\b")

# An argument list follows, or the annotation stands alone.
_MICRONAUT_OPEN_RE = re.compile(r"\s*\(")

# The path argument: positional, or named `uri =` (Micronaut's spelling) or
# `value =` (its alias).
_MICRONAUT_ARG_RE = re.compile(r"""\s*\(\s*(?:(?:uri|value)\s*=\s*)?["'](?P<path>[^"']*)["']""")

# The first argument's keyword, when it has one. An annotation whose arguments
# are all named and none of them a path key carries no path at all, so
# `@Get(produces = ...)` serves the class prefix exactly as a bare `@Get` does.
_MICRONAUT_NAMED_ARG_RE = re.compile(r"\(\s*\w+\s*=")

# A keyword that does name the path: seeing one this could not read means the
# route has a path and it is not the class prefix.
_MICRONAUT_PATH_KEY_RE = re.compile(r"\b(?:uri|uris|value)\s*=")

# A type declaration, unanchored because a Micronaut controller is routinely
# written on one line (`@Controller("/hi") public class Hi {}`), which a
# line-anchored match reads as no declaration at all. Java's `record` and `enum`
# count: both carry controller annotations, and a spelling left out here is a
# controller the graph reads as an ordinary file.
_JVM_TYPE_RE = re.compile(r"\b(?:class|interface|object|record|enum)\s+\w+")

# An RFC 6570 query or fragment expansion. Micronaut route templates carry
# their query parameters in the path string (`/list{?args*}`), where
# `normalize_http_path` reads them as a path parameter rather than dropping
# them the way it drops a plain `?query`.
_MICRONAUT_QUERY_EXPANSION_RE = re.compile(r"\{[?#&][^}]*\}")

# The annotated method's name: the first identifier opening a parameter list
# that is not itself an annotation, so an annotation run carrying calls of its
# own (`@Produces(...)`, a nested `@Schema(...)`) is stepped over.
_MICRONAUT_METHOD_RE = re.compile(r"(?<![@\w])(?P<name>\w+)\s*\(")


def micronaut_annotations(content: str) -> set[int]:
    """Offsets of every ``@`` written as code in *content*.

    An annotation quoted in a doc comment or a string is documentation, not a
    route: the guides ship whole controllers inside asciidoc snippets, and the
    routes in them are served by nothing.

    The scan reads the whole file, so a consumer wanting more than one of the
    three readers below computes this once and hands it to each of them.
    """
    return {i for i, c, _ in _jvm_code(content) if c == "@"}


def micronaut_path(raw: str) -> str:
    """A Micronaut route template as a path, without its query expansion."""
    return _MICRONAUT_QUERY_EXPANSION_RE.sub("", raw)


def _micronaut_annotation_path(content: str, at: int) -> str | None:
    """The path the annotation ending at *at* declares.

    ``""`` when it names no path, which Micronaut serves at the class prefix:
    a bare ``@Get``, and equally ``@Get(produces = ...)``, whose arguments are
    all named and none of them the path. ``None`` when it does name one this
    cannot read: ``uris = {…}`` names several and a constant names none, and in
    neither case is the class prefix on its own the route.
    """
    opened = _MICRONAUT_OPEN_RE.match(content, at)
    if opened is None:
        return ""
    m = _MICRONAUT_ARG_RE.match(content, at)
    if m is not None:
        return m.group("path")
    close = _jvm_match_paren(content, opened.end() - 1)
    args = content[opened.end() - 1 : len(content) if close == -1 else close]
    if _MICRONAUT_PATH_KEY_RE.search(args) or not _MICRONAUT_NAMED_ARG_RE.match(args):
        return None
    return ""


def _micronaut_annotated_types(
    content: str, pattern: re.Pattern[str], annotations: set[int] | None = None
) -> Iterator[tuple[int, str | None]]:
    """``(offset, path)`` per type-level match of *pattern*, ascending.

    The declaration scan is JAX-RS's: an annotation run reaching a type is the
    same shape in both. ``path`` is ``None`` when the annotation carries an
    argument this cannot read.
    """
    code = micronaut_annotations(content) if annotations is None else annotations
    for m in pattern.finditer(content):
        if m.start() not in code:
            continue
        end = _jaxrs_decl_end(content, m.start())
        if not _JVM_TYPE_RE.search(content, m.end(), end):
            continue
        yield m.start(), _micronaut_annotation_path(content, m.end())


def micronaut_class_paths(
    content: str, annotations: set[int] | None = None
) -> list[tuple[int, str | None]]:
    """``(offset, prefix)`` per type-level ``@Controller``, ascending.

    A controller whose prefix is a constant keeps its entry with a ``None``
    prefix. It is still a controller, which is what the graph reads, and the
    routes under it are refused by the contract consumer rather than published
    at a path nothing serves.
    """
    if "@Controller" not in content:
        return []
    return [
        (offset, None if path is None else micronaut_path(path).rstrip("/"))
        for offset, path in _micronaut_annotated_types(
            content, _MICRONAUT_CONTROLLER_RE, annotations
        )
    ]


def micronaut_client_types(content: str, annotations: set[int] | None = None) -> list[int]:
    """Offsets of every type-level ``@Client``, ascending.

    A declarative client declares the endpoints it calls with the annotations a
    controller declares the ones it serves with, so the two are told apart only
    by which of them the verb annotation sits under.
    """
    if "@Client" not in content:
        return []
    return [
        offset
        for offset, _path in _micronaut_annotated_types(content, _MICRONAUT_CLIENT_RE, annotations)
    ]


def _micronaut_route_path(content: str, at: int) -> str | None:
    """The sub-path an annotation ending at *at* declares, as a path."""
    raw = _micronaut_annotation_path(content, at)
    return None if raw is None else micronaut_path(raw)


def micronaut_routes(content: str, annotations: set[int] | None = None) -> Iterator[RouteMatch]:
    """Verb-annotated controller methods in *content*.

    ``path`` is the method's own sub-path, ``""`` when the annotation carries
    none and the class prefix is the whole route; the prefix is stitched on by
    the consumer, the only side that knows how to compose one. ``handler`` is
    the method the annotation is written above.
    """
    code = micronaut_annotations(content) if annotations is None else annotations
    for m in _MICRONAUT_VERB_RE.finditer(content):
        if m.start() not in code:
            continue
        end = _jaxrs_decl_end(content, m.start())
        name = _MICRONAUT_METHOD_RE.search(content, m.end(), end)
        yield RouteMatch(
            verb=m.group("verb").upper(),
            path=_micronaut_route_path(content, m.end()),
            receiver=None,
            handler=name.group("name") if name is not None else None,
            offset=m.start(),
            paren_offset=m.start(),
        )


# ---------------------------------------------------------------------------
# Spring MVC / WebFlux
# ---------------------------------------------------------------------------

# `@GetMapping("/{id}")` on a method names the verb and the sub-path. The
# `@RequestMapping` spelling names neither: on a type it is the prefix, on a
# method a route whose verbs sit in `method = ...`, every verb when absent.
_SPRING_MAPPING_RE = re.compile(r"@(?P<verb>Get|Post|Put|Delete|Patch|Request)Mapping\b")
_SPRING_CLASS_RE = re.compile(r"@RequestMapping\b")

# A declarative HTTP client written with the controller's annotations: its
# mappings are calls out, not endpoints served.
_SPRING_CLIENT_RE = re.compile(r"@FeignClient\b")

_SPRING_OPEN_RE = re.compile(r"\s*\(")
_JVM_STRING_RE = re.compile(r'"(?:[^"\\\n]|\\.)*"')

# Where an argument's value starts, matched with string bodies blanked so text
# inside a literal is never a key. The path is positional, `value =` or `path =`.
_SPRING_PATH_KEY_RE = re.compile(r"[(,]\s*(?:value|path)\s*=\s*")
_SPRING_POSITIONAL_RE = re.compile(r"\(\s*(?![\w.]+\s*=)(?=[^\s)])")
_SPRING_METHOD_KEY_RE = re.compile(r"[(,]\s*method\s*=\s*")

# One literal, or an array of them: Java `{...}`, Kotlin `[...]` or `arrayOf(...)`.
_SPRING_VALUE_RE = re.compile(r'"(?P<one>[^"]*)"|(?:arrayOf\s*)?(?P<open>[{\[(])')
_SPRING_ARRAY_REST_RE = re.compile(r'"\s*"|[\s,]')
_SPRING_VERB_WORD_RE = re.compile(r"\b(GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS|TRACE)\b")


@dataclass(frozen=True)
class SpringMappingFamily:
    """One annotation family that maps a Java or Kotlin method to an HTTP route.

    ``method`` matches the method-level annotation with a ``verb`` group, whose
    ``generic`` spelling names its verbs in ``method = ...`` instead; ``type_``
    matches the type-level annotation whose path is the prefix; ``path_key``
    is where a named path argument starts; ``marker`` is a substring every
    method annotation in the family holds and ``type_marker`` one the type
    annotation holds, the cheap gates.
    """

    method: re.Pattern[str]
    type_: re.Pattern[str]
    path_key: re.Pattern[str]
    generic: str
    marker: str
    type_marker: str


#: Spring MVC / WebFlux: ``@RequestMapping`` and its verb shortcuts.
SPRING_MVC = SpringMappingFamily(
    method=_SPRING_MAPPING_RE,
    type_=_SPRING_CLASS_RE,
    path_key=_SPRING_PATH_KEY_RE,
    generic="Request",
    marker="Mapping",
    type_marker="@RequestMapping",
)

#: Spring 6 HTTP interfaces: ``@HttpExchange`` and its verb shortcuts. A client
#: declaration, so every route it reads is a call out. The path is ``value``
#: or ``url`` and the verb is a string, ``method = "GET"``.
SPRING_EXCHANGE = SpringMappingFamily(
    method=re.compile(r"@(?P<verb>Get|Post|Put|Delete|Patch|Http)Exchange\b"),
    type_=re.compile(r"@HttpExchange\b"),
    path_key=re.compile(r"[(,]\s*(?:value|url)\s*=\s*"),
    generic="Http",
    marker="Exchange",
    type_marker="@HttpExchange",
)


def _blank_strings(text: str) -> str:
    """*text* with every string literal's body blanked, offsets kept."""
    return _JVM_STRING_RE.sub(lambda m: '"' + " " * (len(m.group()) - 2) + '"', text)


def _spring_args(content: str, at: int) -> str:
    """The parenthesised argument list of the annotation named up to *at*, or ``""``."""
    opened = _SPRING_OPEN_RE.match(content, at)
    if opened is None:
        return ""
    close = _jvm_match_paren(content, opened.end() - 1)
    return content[opened.end() - 1 : len(content) if close == -1 else close + 1]


def _spring_paths(args: str, path_key: re.Pattern[str] = _SPRING_PATH_KEY_RE) -> tuple[str, ...] | None:
    """The paths a mapping's *args* declare.

    ``("",)`` when they name none, which Spring serves at the type prefix.
    ``None`` when they name one this cannot read: a constant or a concatenation
    is a path, just not this file's to know.
    """
    masked = _blank_strings(args)
    key = path_key.search(masked) or _SPRING_POSITIONAL_RE.match(masked)
    if key is None:
        return ("",)
    read = _spring_literals(args, masked, key.end())
    if read is None or not masked[read[1] :].lstrip().startswith((",", ")")):
        return None
    return read[0] or ("",)


@lru_cache(maxsize=8)
def java_code(text: str) -> str:
    """*text* of a Java or Kotlin file with comments, string and char literals blanked.

    Offsets and newlines are kept, as :func:`apex_code` keeps them. The last few texts are
    kept, so call it with a whole file that is read again, and never with a piece of one.
    """
    return _blank_outside(text, _jvm_code(text))


def _spring_literals(args: str, masked: str, at: int) -> tuple[tuple[str, ...], int] | None:
    """``(literals, end)`` of the value at *at*, or ``None`` when it is not literals alone."""
    m = _SPRING_VALUE_RE.match(args, at)
    if m is None:
        return None
    if m.group("one") is not None:
        return (m.group("one"),), m.end()
    close = _jvm_match_paren(masked, m.start("open"))
    if close == -1 or _SPRING_ARRAY_REST_RE.sub("", masked[m.end() : close]):
        return None
    return tuple(s.group()[1:-1] for s in _JVM_STRING_RE.finditer(args, m.end(), close)), close + 1


def _spring_verbs(verb: str, args: str, generic: str = "Request") -> tuple[str, ...]:
    """The verbs a mapping serves; ``ALL`` for a *generic* mapping naming none."""
    if verb != generic:
        return (verb.upper(),)
    masked = _blank_strings(args)
    key = _SPRING_METHOD_KEY_RE.search(masked)
    if key is None:
        return ("ALL",)
    # The value's extent is read with strings blanked, its words from the text:
    # `RequestMethod.GET` and `"GET"` both name the verb.
    if masked.startswith(("{", "["), key.end()):
        value = args[key.end() : _jvm_match_paren(masked, key.end()) + 1]
    else:
        end = re.search(r"[,)]", masked[key.end() :])
        value = args[key.end() : key.end() + end.start()] if end else args[key.end() :]
    return tuple(dict.fromkeys(_SPRING_VERB_WORD_RE.findall(value))) or ("ALL",)


def _spring_type_bodies(
    content: str, annotations: set[int], pattern: re.Pattern[str]
) -> Iterator[tuple[int, int, int]]:
    """``(annotation name end, body start, body end)`` per type annotated *pattern*.

    The declaration scan is JAX-RS's. The body span, not the nearest type
    above, is what a member sits under: a class with no mapping of its own
    must not inherit the prefix of the class declared before it.
    """
    for m in pattern.finditer(content):
        if m.start() not in annotations:
            continue
        start = _jaxrs_decl_end(content, m.start())
        if not _JVM_TYPE_RE.search(content, m.end(), start):
            continue
        close = (
            _jvm_match_paren(content, start)
            if content.startswith("{", start)
            else -1
        )
        yield m.end(), start, len(content) if close == -1 else close


def spring_class_paths(
    content: str, annotations: set[int] | None = None, family: SpringMappingFamily = SPRING_MVC
) -> list[tuple[int, int, tuple[str, ...] | None]]:
    """``(body start, body end, prefixes)`` per type-level mapping of *family*, ascending.

    ``prefixes`` is ``None`` when the mapping names a path this cannot read; the
    routes under it are refused rather than served at their bare sub-path.
    """
    if family.type_marker not in content:
        return []
    code = micronaut_annotations(content) if annotations is None else annotations
    out: list[tuple[int, int, tuple[str, ...] | None]] = []
    for name_end, start, end in _spring_type_bodies(content, code, family.type_):
        paths = _spring_paths(_spring_args(content, name_end), family.path_key)
        out.append((start, end, None if paths is None else tuple(p.rstrip("/") for p in paths)))
    return out


def spring_route_prefixes(
    class_paths: list[tuple[int, int, tuple[str, ...] | None]], offset: int
) -> tuple[str, ...] | None:
    """The prefixes of the innermost mapped type around *offset*; ``("",)`` under none."""
    found: tuple[str, ...] | None = ("",)
    for start, end, prefixes in class_paths:
        if start < offset < end:
            found = prefixes  # ascending, so a later container is a nested one
    return found


def spring_feign_clients(
    content: str, annotations: set[int] | None = None
) -> list[tuple[int, int, str]]:
    """``(body start, body end, annotation arguments)`` per ``@FeignClient`` type, ascending.

    The arguments are the annotation's parenthesised source text, ``""`` when
    it has none; the client's ``name``, ``url`` and ``path`` sit in it.
    """
    return _client_types(content, annotations, _SPRING_CLIENT_RE, "@FeignClient")


def microprofile_rest_clients(
    content: str, annotations: set[int] | None = None
) -> list[tuple[int, int, str, str | None]]:
    """``(body start, body end, annotation arguments, prefix)`` per ``@RegisterRestClient`` type.

    A MicroProfile client is a JAX-RS interface: its verb annotations are calls
    out, not routes served. ``prefix`` is the type's own ``@Path``, ``""`` when
    it has none and ``None`` when it names one this cannot read.
    """
    clients = _client_types(content, annotations, _MICROPROFILE_CLIENT_RE, "@RegisterRestClient")
    if not clients:
        return []
    code = micronaut_annotations(content) if annotations is None else annotations
    # A type-level @Path is the one whose declaration ends at the type's body.
    paths: dict[int, str | None] = {}
    for m in _JAXRS_PATH_OPEN_RE.finditer(content):
        if m.start() in code:
            literal = _JAXRS_PATH_RE.match(content, m.start())
            paths[_jaxrs_decl_end(content, m.start())] = literal.group("path") if literal else None
    return [(start, end, args, paths.get(start, "")) for start, end, args in clients]


# A Retrofit interface declares calls out with the JAX-RS verb names, but the
# path rides inside the verb annotation (`@GET("users/{id}")`) and `@Path`
# names a parameter, so the JAX-RS reader takes the parameter for the route.
# Which verb names are Retrofit's is settled by the imports: a simple name is
# imported once, so `@GET` in a file importing `retrofit2.http.GET` cannot be
# Jakarta's, and a resource beside the client keeps the verbs it imported
# from Jakarta.
_RETROFIT_VERBS = ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS")
_RETROFIT_IMPORT_RE = re.compile(
    r"^[^\S\n]*import\s+retrofit2\.http\.(\w+|\*)(?:\s+as\s+(\w+))?\s*;?[^\S\n]*$",
    re.MULTILINE,
)
# An explicit import of a verb name wins over the wildcard beside it.
_OTHER_VERB_IMPORT_RE = re.compile(
    rf"^[^\S\n]*import\s+(?!retrofit2\.http\.)[\w.]+\.({'|'.join(_RETROFIT_VERBS)})\s*;?[^\S\n]*$",
    re.MULTILINE,
)
_RETROFIT_PATH_RE = re.compile(r"""\(\s*(?:value\s*=\s*)?["'](?P<path>[^"']*)["']\s*\)""")


def _retrofit_annotation_names(content: str) -> dict[str, str]:
    """Annotation name -> verb, for the verb names *content* imports from Retrofit."""
    names: dict[str, str] = {}
    for m in _RETROFIT_IMPORT_RE.finditer(content):
        imported, alias = m.group(1), m.group(2)
        if imported == "*":
            taken = set(_OTHER_VERB_IMPORT_RE.findall(content))
            names.update({verb: verb for verb in _RETROFIT_VERBS if verb not in taken})
        elif imported in _RETROFIT_VERBS:
            names[alias or imported] = imported
    return names


def retrofit_routes(
    content: str, annotations: set[int] | None = None
) -> Iterator[RouteMatch]:
    """Calls a Retrofit interface in *content* declares, verb and path in one annotation.

    Only verb names imported from ``retrofit2.http`` (or written fully
    qualified) are read. ``path`` is ``None`` when the argument is not one
    literal, and for a bare verb, whose URL arrives in an ``@Url`` parameter.
    """
    if "retrofit2.http" not in content:
        return
    names = _retrofit_annotation_names(content)
    qualified = rf"retrofit2\.http\.(?P<qualified>{'|'.join(_RETROFIT_VERBS)})"
    simple = rf"(?P<simple>{'|'.join(map(re.escape, names))})" if names else None
    pattern = re.compile(rf"@(?:{qualified}|{simple})\b" if simple else rf"@{qualified}\b")
    code = micronaut_annotations(content) if annotations is None else annotations
    for m in pattern.finditer(content):
        if m.start() not in code:
            continue
        args = _spring_args(content, m.end())
        literal = _RETROFIT_PATH_RE.fullmatch(args) if args else None
        yield RouteMatch(
            verb=m.group("qualified") or names[m.group("simple")],
            path=literal.group("path") if literal else None,
            receiver=None,
            handler=None,
            offset=m.start(),
            paren_offset=m.start(),
        )


def _client_types(
    content: str, annotations: set[int] | None, pattern: re.Pattern[str], marker: str
) -> list[tuple[int, int, str]]:
    """``(body start, body end, annotation arguments)`` per type annotated *pattern*."""
    if marker not in content:
        return []
    code = micronaut_annotations(content) if annotations is None else annotations
    return [
        (start, end, _spring_args(content, name_end))
        for name_end, start, end in _spring_type_bodies(content, code, pattern)
    ]


def _spring_method_mappings(
    content: str, annotations: set[int], family: SpringMappingFamily, feign: bool
) -> Iterator[re.Match[str]]:
    """Method mapping annotations written as code, inside Feign clients or outside them."""
    clients = (
        [(s, e) for s, e, _ in spring_feign_clients(content, annotations)]
        if family is SPRING_MVC
        else []
    )
    for m in family.method.finditer(content):
        if m.start() not in annotations:
            continue
        if any(s < m.start() < e for s, e in clients) != feign:
            continue
        # A type's own mapping is its prefix, read by spring_class_paths.
        if not _JVM_TYPE_RE.search(content, m.end(), _jaxrs_decl_end(content, m.start())):
            yield m


def spring_routes(
    content: str,
    annotations: set[int] | None = None,
    family: SpringMappingFamily = SPRING_MVC,
    *,
    feign: bool = False,
) -> Iterator[RouteMatch]:
    """Method-level mappings of *family* in *content*, one per verb and path.

    ``path`` is the method's own sub-path, ``""`` when it names none and
    ``None`` when it names one this cannot read; the type prefix is the
    consumer's to stitch, from :func:`spring_class_paths`. The handler is the
    method the annotation sits on, which every Spring route has, so ``offset``
    is all a consumer needs to find it.

    Spring MVC mappings inside a ``@FeignClient`` type are calls out: they are
    skipped by default and are the only ones read with *feign*.
    """
    if family.marker not in content:
        return
    code = micronaut_annotations(content) if annotations is None else annotations
    for m in _spring_method_mappings(content, code, family, feign):
        args = _spring_args(content, m.end())
        paths: tuple[str | None, ...] = _spring_paths(args, family.path_key) or (None,)
        for verb in _spring_verbs(m.group("verb"), args, family.generic):
            for path in paths:
                yield RouteMatch(
                    verb=verb,
                    path=path,
                    receiver=None,
                    handler=None,
                    offset=m.start(),
                    paren_offset=m.start(),
                )


# ---------------------------------------------------------------------------
# Remix
# ---------------------------------------------------------------------------

# Remix serves what it finds under `app/routes/`, so no route call exists to
# read: the path is the file's name read as a grammar and the verb is the name
# of each exported handler. `app/` is optional because the app directory is
# configurable and a repo that moves it still writes `routes/` under it.
_REMIX_ROUTES_DIR_RE = re.compile(r"(?:^|/)(?:app/)?routes/")

REMIX_ROUTE_EXTS: tuple[str, ...] = (".ts", ".tsx", ".js", ".jsx")

# A test written beside the route it exercises. `routes/` holds both.
_REMIX_TEST_RE = re.compile(r"\.(?:test|spec)\.")

# `loader` answers a GET. `action` answers every verb that is not a GET and the
# file never says which, so the route is recorded with the unknown-verb marker
# the URLconf dialects use rather than a guessed POST.
_REMIX_EXPORT_RE = re.compile(_EXPORT_HEAD + r"(?P<name>loader|action)\b", re.MULTILINE)

#: The HTTP method each exported handler answers.
REMIX_HANDLER_VERBS: dict[str, str] = {"loader": "GET", "action": "*"}


def remix_route_file(rel_path: str) -> bool:
    """True when *rel_path* is a route Remix loads by filesystem convention."""
    if not _REMIX_ROUTES_DIR_RE.search(rel_path):
        return False
    name = rel_path.rsplit("/", 1)[-1]
    if _REMIX_TEST_RE.search(name):
        return False
    return name.endswith(REMIX_ROUTE_EXTS)


def _remix_strip_ext(name: str) -> str:
    for ext in REMIX_ROUTE_EXTS:
        if name.endswith(ext):
            return name[: -len(ext)]
    return name


#: Written before a character the route name escaped, so the grammar below can
#: tell ``.`` from ``[.]`` without a second pass over the name.
_REMIX_ESCAPE_MARK = "\x00"


def _remix_split(part: str) -> list[str]:
    """The segments of one dotted route name, escapes marked.

    ``.`` separates segments, and inside ``[...]`` every character is literal:
    that is how a route serves a file name (``sitemap[.]xml``). The escape
    covers the bracketed characters and no more, so each one is marked rather
    than the segment holding it: ``$id[.]json`` is still a parameter.
    """
    segments: list[str] = []
    current = ""
    in_escape = False
    for ch in part:
        if ch == "[" and not in_escape:
            in_escape = True
        elif ch == "]" and in_escape:
            in_escape = False
        elif ch == "." and not in_escape:
            segments.append(current)
            current = ""
        else:
            current += _REMIX_ESCAPE_MARK + ch if in_escape else ch
    segments.append(current)
    return segments


def _remix_chars(segment: str) -> list[tuple[str, bool]]:
    """``(character, escaped)`` pairs, reading the marker back off *segment*."""
    out: list[tuple[str, bool]] = []
    marked = False
    for ch in segment:
        if ch == _REMIX_ESCAPE_MARK and not marked:
            marked = True
            continue
        out.append((ch, marked))
        marked = False
    return out


def _remix_segment_path(segment: str) -> str | None:
    """The URL segment a route-name segment names, or None when it names none.

    Every rule reads unescaped characters only: a ``$`` or a ``_`` written
    inside brackets is part of the name the route serves, not grammar.
    """
    chars = _remix_chars(segment)
    if chars and chars[0] == ("_", False):
        # `_index` and every other pathless layout: nesting, not a URL segment.
        return None
    # A trailing underscore opts the route out of its parent's layout, which
    # changes what renders and not what is served.
    while chars and chars[-1] == ("_", False):
        chars.pop()
    if len(chars) > 1 and chars[0] == ("(", False) and chars[-1] == (")", False):
        # Optional. Recorded in its present form: the absent form is a second
        # path, and emitting both would publish an endpoint per combination.
        chars = chars[1:-1]
    if chars == [("$", False)]:
        return "*"
    text = "".join(ch for ch, _esc in chars)
    if chars and chars[0] == ("$", False):
        return ":" + text[1:]
    return text or None


def remix_route_path(rel_path: str) -> str | None:
    """The URL the Remix route file *rel_path* serves, else None.

    Directories separate segments exactly as ``.`` does, so the nested form
    (``routes/users/$id.tsx``) and the flat form (``routes/users.$id.tsx``)
    read alike. A directory whose file is named ``route`` carries the route's
    name itself, and a trailing ``index`` is the parent's index route.
    """
    if not remix_route_file(rel_path):
        return None
    end = 0
    for m in _REMIX_ROUTES_DIR_RE.finditer(rel_path):
        end = m.end()
    parts = rel_path[end:].split("/")
    parts[-1] = _remix_strip_ext(parts[-1])
    if len(parts) > 1 and parts[-1] == "route":
        parts.pop()
    raw: list[str] = []
    for part in parts:
        raw.extend(_remix_split(part))
    if raw and raw[-1] == "index":
        raw.pop()
    segments = [seg for text in raw if (seg := _remix_segment_path(text)) is not None]
    return "/" + "/".join(segments)


def remix_route_verbs(content: str) -> list[tuple[str, int]]:
    """``(verb, offset)`` per exported route handler, in declaration order."""
    return [
        (REMIX_HANDLER_VERBS[name], offset)
        for name, offset in _exported_names(content, _REMIX_EXPORT_RE)
    ]
