"""Next.js Pages Router API routes: ``pages/api/**``.

The path comes from the file's location under ``pages/api/``, as in the App
Router, but one default-exported handler serves every verb. The verbs a handler
compares ``req.method`` against are the ones it serves; a handler that compares
none is recorded as ``*``.
"""

from __future__ import annotations

import re

from .framework_routes import NEXT_APP_ROUTER_EXTS, match_paren

# `[id]`, `[...slug]`, `[[...slug]]` -> `{id}` / `{slug}`.
_DYNAMIC_SEG_RE = re.compile(r"^\[+\.{0,3}(?P<name>[^\]]+)\]+$")
# A test, mock or type declaration beside a handler is not a route a
# deployment serves.
_TEST_NAME_RE = re.compile(r"\.(?:test|spec|d)$")
_NON_ROUTE_DIRS = frozenset({"__tests__", "__mocks__", "__fixtures__"})
# What says a default export is a handler: it touches a request or response,
# names Next's types, takes `(req, res)`, or is built by a handler factory
# (`export default startServerAndCreateNextHandler(server)`).
_HANDLER_RE = re.compile(
    r"\b(?:req|res|request|response)\s*\.|\bNext(?:Api)?(?:Request|Response)\b"
    r"|^[^\S\n]*(?:export\s+default|module\.exports\s*=)\s*(?:async\s+)?"
    r"(?:[\w$.]+\s*\(|function\b[^(]*\(\s*[\w$]+[^,)]*,|\(\s*[\w$]+[^,)]*,)",
    re.MULTILINE,
)

_VERBS = "GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS"
# `req.method === 'POST'` and `req.method !== 'POST'` (an early 405) both name
# a verb the handler serves; so does a `case 'POST':` under `switch (req.method)`.
_METHOD_COMPARE_RE = re.compile(rf"""\.method\s*[!=]==?\s*['"`](?P<verb>{_VERBS})['"`]""")
_METHOD_SWITCH_RE = re.compile(r"switch\s*\(\s*[\w$.]*\.method\s*\)")
_METHOD_CASE_RE = re.compile(rf"""\bcase\s+['"`](?P<verb>{_VERBS})['"`]\s*:""")
# `const { method } = req` (or `{ method: verb }`) takes the verb into a local,
# which the handler then compares or switches on directly, as Next.js's own
# api-routes example does.
_DESTRUCTURE_RE = re.compile(r"\b(?:const|let|var)\s*(?P<brace>\{)")
# A key, not a value: `{ query: method }` binds `query`, not the method.
_METHOD_KEY_RE = re.compile(r"(?:^|,)\s*method\s*(?::\s*(?P<alias>[\w$]+)\s*)?(?=[,}])")
_INNER_OBJECT_RE = re.compile(r"\{[^{}]*\}")
# The object destructured: a bare name, so it can be checked to be the request.
_ASSIGNED_RE = re.compile(r"\s*=(?!=)\s*(?P<source>[\w$]+)\s*(?:;|$)", re.MULTILINE)
# The default-exported handler's first parameter, which names the request:
# `export default function h(req, res)`, `export default async (req, res) =>`,
# `export default handler` naming a function or arrow the file binds, or that
# name wrapped in calls (`export default withSessionRoute(handler)`).
_EXPORTED_HANDLER_RE = re.compile(
    r"^[^\S\n]*(?:export\s+default|module\.exports\s*=)\s*(?:async\s+)?"
    r"(?:function\b\s*[\w$]*\s*\(\s*(?P<fn>[\w$]+)|\(\s*(?P<arrow>[\w$]+)"
    r"|(?P<name>[A-Za-z_$][\w$]*)\s*;?[^\S\n]*$"
    r"|(?:[\w$.]+\s*\(\s*)+(?P<wrapped>[A-Za-z_$][\w$]*)\s*[,)])",
    re.MULTILINE,
)
_REQUEST_NAMES = frozenset({"req", "request"})
_DEFAULT_EXPORT_RE = re.compile(r"^[^\S\n]*(?:export\s+default\b|module\.exports\s*=)", re.MULTILINE)


def next_pages_api_path(rel_path: str) -> str | None:
    """The URL a ``pages/api/**`` handler serves, else None."""
    parts = rel_path.split("/")
    name = parts[-1]
    ext = next((e for e in NEXT_APP_ROUTER_EXTS if name.endswith(e)), None)
    if ext is None:
        return None
    stem = name[: -len(ext)]
    if stem == "_middleware" or _TEST_NAME_RE.search(stem):
        return None
    # The nearest `pages/api/` pair, so a nested app's own pages win.
    at = next(
        (i for i in range(len(parts) - 3, -1, -1) if parts[i] == "pages" and parts[i + 1] == "api"),
        None,
    )
    if at is None:
        return None
    if _NON_ROUTE_DIRS.intersection(parts[at + 2 : -1]):
        return None
    segments = parts[at + 1 : -1] + ([] if stem == "index" else [stem])
    out = []
    for seg in segments:
        dyn = _DYNAMIC_SEG_RE.match(seg)
        out.append("{" + dyn.group("name") + "}" if dyn else seg)
    return "/" + "/".join(out)


def next_pages_api_verbs(content: str) -> list[tuple[str, int]] | None:
    """``(verb, offset)`` per verb the handler serves, ``[("*", offset)]`` when it
    compares none, or None when the file default-exports no handler (a helper
    module kept under ``pages/api`` touches no request or response)."""
    export = _DEFAULT_EXPORT_RE.search(content)
    if export is None or _HANDLER_RE.search(content) is None:
        return None
    found = [(m.group("verb"), m.start()) for m in _METHOD_COMPARE_RE.finditer(content)]
    switches = list(_METHOD_SWITCH_RE.finditer(content))
    for name in _method_locals(content):
        local = re.escape(name)
        compare = rf"""(?<![\w$.]){local}\s*[!=]==?\s*['"`](?P<verb>{_VERBS})['"`]"""
        found += [(m.group("verb"), m.start()) for m in re.finditer(compare, content)]
        switches += re.finditer(rf"switch\s*\(\s*{local}\s*\)", content)
    for switch in switches:
        found += _switch_cases(content, switch.end())
    if not found:
        return [("*", export.start())]
    first: dict[str, int] = {}
    for verb, at in sorted(found, key=lambda f: f[1]):
        first.setdefault(verb, at)
    return list(first.items())


def _switch_cases(content: str, after: int) -> list[tuple[str, int]]:
    """``(verb, offset)`` per ``case 'VERB':`` in the body of the switch whose
    discriminant ends at *after*; none from any other switch in the file."""
    brace = re.compile(r"\s*\{").match(content, after)
    if brace is None:
        return []
    close = match_paren(content, brace.end() - 1)
    if close < 0:
        return []
    body = _METHOD_CASE_RE.finditer(content, brace.end(), close)
    return [(m.group("verb"), m.start()) for m in body]


def _handler_request(content: str) -> set[str]:
    """The name the default-exported handler gives its request parameter, when
    the file spells it; a callback's or helper's parameters never count."""
    m = _EXPORTED_HANDLER_RE.search(content)
    if m is None:
        return set()
    if m.group("fn") or m.group("arrow"):
        return {m.group("fn") or m.group("arrow")}
    name = re.escape(m.group("name") or m.group("wrapped"))
    bound = re.search(
        rf"\bfunction\s+{name}\s*\(\s*(?P<p>[\w$]+)"
        rf"|\b(?:const|let|var)\s+{name}\b[^=\n]*=\s*(?:async\s+)?"
        rf"(?:function\b\s*[\w$]*\s*)?\(\s*(?P<q>[\w$]+)",
        content,
    )
    return {bound.group("p") or bound.group("q")} if bound else set()


def _method_locals(content: str) -> set[str]:
    """Names a ``const { method } = req`` destructuring binds the request method
    to. Only a destructuring of the request counts: the exported handler's first
    parameter, or the conventional ``req`` / ``request``; ``const { method } =
    init`` on fetch options or a callback's argument is not the request's."""
    requests = _REQUEST_NAMES | _handler_request(content)
    names: set[str] = set()
    for m in _DESTRUCTURE_RE.finditer(content):
        close = match_paren(content, m.start("brace"))
        if close < 0:
            continue
        source = _ASSIGNED_RE.match(content, close + 1)
        if source is None or source.group("source") not in requests:
            continue
        pattern = content[m.start("brace") + 1 : close]
        # Only the pattern's own keys: `query: { method }` is not the request's.
        while (flat := _INNER_OBJECT_RE.sub("", pattern)) != pattern:
            pattern = flat
        for key in _METHOD_KEY_RE.finditer(pattern + "}"):
            names.add(key.group("alias") or "method")
    return names
