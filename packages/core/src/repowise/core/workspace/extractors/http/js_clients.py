"""JavaScript / TypeScript HTTP consumer dialect.

Covers direct ``fetch`` calls, the client libraries of :mod:`.node_clients`
(axios, ky, got, ofetch, request, superagent, needle, AngularJS ``$http``
and their instances), plus wrapper calls whose first
argument is a concrete URL literal, e.g. ``fetchJSON(`${BASE}/path`, { method:
"POST" })``. Wrapper detection is signal-gated (the callee name looks HTTP-ish,
or the call carries a ``method:`` option) so ordinary `/`-prefixed string
arguments, router navigation and i18n keys, are not mistaken for service calls.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Iterator
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING

from repowise.core.ingestion.source_mask import mask_source
from repowise.core.workspace.origins import ContractOrigin

from ..calls import FileStrings, receiver_name
from ..langs import JS_COMPONENTS, JS_EXTENSION_RE, JS_TS
from ..strings import (
    ENV_READ_RE,
    JS_SYNTAX,
    Arg,
    call_arguments,
    inline_names,
    js_local_value,
    literal_span,
    match_paren,
    resolve_string,
    select_argument,
    split_top_level,
    string_constants,
)
from .angular import environment_mounts
from .client_calls import (
    TS_CAST_RE,
    ClientCallMatch,
    consumer_contracts,
    is_rooted_url,
    join_base,
    method_from_argument,
    method_from_options,
)
from .commonjs import exports_mounts
from .js_factories import factory_bases, factory_mounts
from .node_clients import (
    _EXPORT_DEFAULT_RE,
    FieldScope,
    _imports,
    _is_package,
    client_calls,
    client_mounts,
)
from .thin_wrappers import (
    METHOD_ENTRY_RE,
    imported_constants,
    thin_wrapper_calls,
    thin_wrapper_mounts,
)
from .url_builders import settle_url_builders, url_builder_mounts
from .wrappers import GENERIC_ARGS

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext

# fetch('/api/users') or fetch('/api/users', { method: 'POST' })
_FETCH_RE = re.compile(
    r"""fetch\s*\(\s*['"`]([^'"`]+)['"`]""",
)
# What may stand before `fetch` in a call of it: nothing (the name stands
# alone), ofetch's `ofetch` / `$fetch`, or the global's own (`window.fetch`).
# `prefetch(`, `refetch(` and `obj.fetch(` are other functions.
_FETCH_PREFIX_RE = re.compile(
    r"(?<![\w$.])(?:[o$]|(?:window|globalThis|global|self)\s*(?:\?\s*)?\.\s*)\Z"
)
# The apostrophe of a word in JSX text (`Don't`), which opens no string.
_CONTRACTION_RE = re.compile(r"(?<=[A-Za-z])'(?=(?:t|s|re|ll|ve|d|m)\b(?!'))")
# What follows a literal joined to something, a comment between them or not.
_JOINED_RE = re.compile(r"\s*(?:\+|/[/*])")
_HTTP_RESOURCE_RE = re.compile(r"\bhttpResource\s*(?:<[^()\n]*>)?\s*\(")
_URL_PROP_RE = re.compile(r"""(?<![\w$.])url\s*(?::\s*|(?=[,}\n]|$))""")
_METHOD_PROP_RE = re.compile(r"""\bmethod\s*:\s*['"`]([A-Za-z]+)['"`]""")
_QUOTES = "'\"`"


def _clean_resource_url(url: str | None) -> str | None:
    if url and (
        url.startswith("this.") or (url.isidentifier() and not url.startswith(("'", '"', "`")))
    ):
        return f"`${{{url}}}`"
    return url


def _scan_quote(
    text: str, i: int, end: int, quote: str, depth: int, tmpl: list[int]
) -> tuple[int, str | None, int]:
    ch = text[i]
    if ch == "\\":
        return i + 2, quote, depth
    if quote == "`" and ch == "$" and i + 1 < end and text[i + 1] == "{":
        tmpl.append(depth)
        return i + 2, None, depth + 1
    return i + 1, (None if ch == quote else quote), depth


def _extract_url_value(text: str, start: int) -> str:
    depth = 0
    tmpl: list[int] = []
    quote: str | None = None
    i, end = start, len(text)
    while i < end:
        if quote is not None:
            i, quote, depth = _scan_quote(text, i, end, quote, depth, tmpl)
            continue
        ch = text[i]
        if ch in _QUOTES:
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            if depth == 0:
                return text[start:i].strip()
            depth -= 1
            if tmpl and depth == tmpl[-1]:
                tmpl.pop()
                quote = "`"
        elif ch == "," and depth == 0:
            return text[start:i].strip()
        i += 1
    return text[start:i].strip()


def _arrow_target(text: str) -> str | None:
    if "=>" not in text:
        return text
    rhs = text.split("=>", 1)[1].strip()
    if rhs.startswith("(") and rhs.endswith(")"):
        rhs = rhs[1:-1].strip()
    return None if rhs.startswith("{") and rhs.endswith("}") else rhs


def _http_resource_url(arg_text: str) -> str | None:
    if m_url := _URL_PROP_RE.search(arg_text):
        if ":" in m_url.group(0):
            val = _extract_url_value(arg_text, m_url.end())
            val = _arrow_target(val) if val else None
        else:
            val = "`${url}`"
        return _clean_resource_url(val)
    if "=>" in arg_text:
        return _clean_resource_url(_arrow_target(arg_text))
    if not (arg_text.startswith("{") and arg_text.endswith("}")):
        return _clean_resource_url(arg_text)
    return None


def http_resource_calls(content: str) -> Iterator[ClientCallMatch]:
    """Angular ``httpResource(...)`` calls; method defaults to GET."""
    if "httpResource" not in content:
        return
    for m in _HTTP_RESOURCE_RE.finditer(content):
        paren = m.end() - 1
        close = match_paren(content, paren)
        if close <= 0:
            continue
        arg_text = content[paren + 1 : close].strip()
        if not arg_text:
            continue
        url = _http_resource_url(arg_text)
        if not url:
            continue
        m_method = _METHOD_PROP_RE.search(arg_text)
        method = m_method.group(1).upper() if m_method else "GET"
        yield ClientCallMatch(
            client="angular",
            url=url,
            offset=m.start(),
            callee="httpResource",
            method=method,
        )


# Wrapper call: IDENT("<url>" | `<url>`, ...) where the URL literal is concrete,
# or relative when the callee has prefix evidence.
_WRAPPER_ARG_RE = re.compile(r"""\(\s*['"`]([^'"`\n]+)['"`]""")
# The callee may carry TypeScript type arguments, nested up to three levels
# (`apiGet<Paginated<Array<Commit>>>(`). Each inner level starts at a `<`, so
# the pattern cannot backtrack across levels. The `<` must follow the name
# directly, as type arguments do and a spaced comparison (`a < b && c > (`) does not.
_TYPE_ARGS = r"(?:<[^<>()]*(?:<[^<>()]*(?:<[^<>()]*>[^<>()]*)*>[^<>()]*)*>)?"
_CALLEE_BEFORE_RE = re.compile(r"\b(\w+)" + _TYPE_ARGS + r"\s*$")
_CALLEE_WINDOW = 200


def _callee_before(content: str, end: int) -> re.Match[str] | None:
    """:data:`_CALLEE_BEFORE_RE` ending at *end*, the callee of the call opening there.

    A search over the window tries the pattern at every character, and this
    runs at every string-argument call of every file. With no type arguments
    the callee is the identifier just before *end*, so it is matched there
    directly.
    """
    lo = max(0, end - _CALLEE_WINDOW)
    i = end
    while i > lo and content[i - 1].isspace():
        i -= 1
    if i > lo and content[i - 1] == ">":
        return _CALLEE_BEFORE_RE.search(content, lo, end)
    start = i
    while start > lo and (content[start - 1].isalnum() or content[start - 1] == "_"):
        start -= 1
    return _CALLEE_BEFORE_RE.match(content, start, end) if start < i else None


# The callee names that read as an HTTP wrapper rather than navigation/util.
_HTTP_NAME_RE = re.compile(r"(?i)fetch|request|http|api|ajax|rest|rpc")

# Callees already handled elsewhere (`ofetch(` is a fetch call), or never an HTTP wrapper.
_WRAPPER_SKIP = frozenset(
    {"fetch", "ofetch", "httpResource", "if", "for", "while", "switch", "catch", "return"}
)
# A factory with an HTTP-ish name (`createUsersApi`) is a builder, not a call:
# with no method option its bare prefix argument is a base, not a GET. Only the
# names that *end* in the built thing (``...api``/``...clients``) are factories
# --``makeRequest`` is a call that fetches on its own.
_FACTORY_NAME_RE = re.compile(r"(?i)^(?:create|make|build)\w*(?:api|client)s?$")


def _bare_prefix(literal: str) -> bool:
    """A factory's base argument: rooted, and free of path parameters or a query."""
    return literal.startswith("/") and "${" not in literal and "?" not in literal


def _enclosing_paren(content: str, before: int) -> int:
    """Index of the `(` that opens the call *before* is inside, or -1.

    Walks backwards from *before* over balanced ``)``/``(`` pairs, so the first
    unmatched ``(`` met is the immediately-enclosing call's own. The scan stops
    after ``_CALLEE_WINDOW`` characters: a truly enclosing call is nearby, and
    a boundless walk is quadratic on long call chains. It steps from paren to
    paren instead of character by character, because it runs at every
    string-argument call.
    """
    lo = max(0, before - _CALLEE_WINDOW)
    depth = 0
    i = before
    while (opening := content.rfind("(", lo, i)) > -1:
        closing = content.rfind(")", opening + 1, i)
        if closing > -1:
            depth += 1
            i = closing
        elif depth:
            depth -= 1
            i = opening
        else:
            return opening
    return -1


def _is_fetch_callee(content: str, start: int) -> bool:
    """Whether the ``fetch`` at *start* is the function, not the tail of another name."""
    before = content[max(0, start - 80) : start]
    if not before.rstrip().endswith(".") and not re.search(r"[\w$#]\Z", before):
        return True
    return _FETCH_PREFIX_RE.search(before) is not None


def _url_argument(
    content: str, m: re.Match[str], uncommented: Callable[[], str] | None = None
) -> str:
    """The URL whose first literal *m* captured, one joined from parts as the template it
    equals (``"/orders/" + id`` is `` `/orders/${id}` ``), ``""`` when a part is not settled.

    *uncommented* gives *content* with its comments blanked, when they are not yet.
    """
    literal = literal_span(content, m, 1)
    if _JOINED_RE.match(content, m.start(1) - 1 + len(literal)) is None:
        return literal
    source = uncommented() if uncommented else content
    args = call_arguments(source, content.index("(", m.start()))
    if not args:
        return ""
    parts = split_top_level(args[0], "+")
    if len(parts) == 1:
        return literal
    url: list[str] = []
    for part in parts:
        # Read as a later part of a join, where a name is a value and not a base.
        text = resolve_string(f"'' + {part}", JS_SYNTAX)
        if text is None:
            return ""
        url.append(text)
        if "?" in _outside_holes(text):
            break  # the path is complete
    return f"`{''.join(url)}`"


def _outside_holes(text: str) -> str:
    """Template *text* without its ``${...}``, braces nested in them included."""
    while (shorter := re.sub(r"\$?\{[^{}]*\}", "", text)) != text:
        text = shorter
    return text


def fetch_calls(content: str) -> Iterator[ClientCallMatch]:
    """``fetch(url)`` and ``fetch(url, { method })``; no method option is a GET.

    A choice of two verbs is two calls, and a method the file does not settle
    gives ``""``, which is not a GET. A match inside a string literal
    (``'Failed to fetch ('``) is not a call.
    """
    code: str | None = None
    for m in _FETCH_RE.finditer(content):
        start = m.start()
        if not _is_fetch_callee(content, start):
            continue
        if code is None:
            code = mask_source(_CONTRACTION_RE.sub(" ", content), ".js", strings=True)
        if code[start] != content[start]:
            continue
        url = _url_argument(content, m)
        for method in fetch_methods(content, start):
            yield ClientCallMatch(
                client="fetch",
                url=url,
                offset=start,
                callee="fetch",
                method=method,
            )


_BLOCK_COMMENT_RE = re.compile(r"/\*[^*]*\*+(?:[^/*][^*]*\*+)*/")
_TWO_WAY_RE = re.compile(r"[^?]+\?(?![.?])([^?:]+):([^?:]+)")


def fetch_methods(content: str, start: int) -> list[str | None]:
    """The verbs the options of the ``fetch`` at *start* name, ``[None]`` when they name none
    and ``[""]`` when the file does not settle the one they name.

    Options handed on whole (``(init) => fetch("/api/orders", init)``) name none: a GET unless
    a caller says otherwise, as for a wrapper with a route of its own.
    """
    args = call_arguments(content, content.index("(", start)) or []
    options = _written_options(content, args[1:2], start)
    value = _option_value(options, "method")
    if value is None:
        written = not options or options[0].startswith("{")
        # `on ? { method: 'POST' } : undefined`
        return [None] if written or METHOD_ENTRY_RE.search(options[0]) is None else [""]
    return _verbs_of(content, value, start)


def _written_options(content: str, args: list[str], start: int) -> list[str]:
    """The options argument *args* holds, a local name (``const init = {...}``) as its value."""
    options = [TS_CAST_RE.sub("", a).strip() for a in args]
    if options and options[0].isidentifier():
        options = [TS_CAST_RE.sub("", js_local_value(content, options[0], start) or options[0])]
    return options


def _option_value(options: list[str], key: str) -> str | None:
    """What the options object gives *key*, which is itself for a shorthand (``{ method, body }``)."""
    value = next(iter(select_argument(options, Arg(keys=(key,)))), None)
    if value is None and key in (e.strip() for e in _option_entries(options)):
        return key
    return value


def _option_entries(options: list[str]) -> list[str]:
    return split_top_level(options[0].strip()[1:-1], ",") if options else []


def _verbs_of(content: str, value: str, start: int) -> list[str | None]:
    """The verbs a method entry's *value* gives the call at *start*, ``[""]`` when unsettled."""
    value = TS_CAST_RE.sub("", _BLOCK_COMMENT_RE.sub("", value)).strip()
    if value.isidentifier():
        value = js_local_value(content, value, start) or value
    if "${" not in value:
        value = value.replace("`", "'")
    both = _TWO_WAY_RE.fullmatch(value)
    verbs = [method_from_argument(v) for v in (both.groups() if both else (value,))]
    return [*dict.fromkeys(verbs)] if all(verbs) else [""]


_JQUERY_VERBS = ("ajax", "get", "getJSON", "post")
_JQUERY_RE = re.compile(rf"(?<![\w$.])(?:\$|jQuery)\s*\.\s*({'|'.join(_JQUERY_VERBS)})\s*\(")


def jquery_calls(content: str) -> Iterator[ClientCallMatch]:
    """``$.ajax({ url, type })``, ``$.ajax(url, { method })``, ``$.get(url)``, ``$.getJSON(url)``
    and ``$.post(url)`` in *content*, its comments blanked."""
    default = "" if _sets_a_default_verb(content) else None
    for m in _JQUERY_RE.finditer(content):
        args = call_arguments(content, m.end() - 1)
        if not args:
            continue
        verb = m.group(1)
        url, options = args[0].strip(), args[1:2]
        if url.startswith("{"):
            options = args[:1]
            url = (_option_value(options, "url") or "").strip()
        url = _settled_url(content, url, m.start())
        methods: list[str | None] = ["POST" if verb == "post" else "GET"]
        if verb == "ajax":
            methods = _ajax_methods(content, options, m.start(), default)
        for method in methods if url else ():
            yield ClientCallMatch(
                client="jquery",
                url=url,
                offset=m.start(),
                callee=verb,
                method="GET" if method is None else method,
            )


def _settled_url(content: str, url: str, start: int) -> str:
    """The *url* expression of the call at *start* as a template, so that the file's constants
    and the imported ones fill it; ``""`` for a name with no value there, such as a parameter."""
    if re.fullmatch(r"[\w$]+", url):
        url = js_local_value(content, url, start) or ""
    text = resolve_string(url, JS_SYNTAX)
    return url if text is None else f"`{text}`"


def _sets_a_default_verb(content: str) -> bool:
    """Whether an ``$.ajaxSetup`` may name the verb of a call that has none of its own."""
    for m in re.finditer(r"\bajaxSetup\s*\(", content):
        setup = call_arguments(content, m.end() - 1) or []
        written = bool(setup) and setup[0].strip().startswith("{")
        if not written or _option_value(setup, "method") or _option_value(setup, "type"):
            return True
    return False


def _ajax_methods(
    content: str, args: list[str], start: int, default: str | None
) -> list[str | None]:
    """The verbs the settings of the ``$.ajax`` at *start* name, *default* when they name none
    and ``[""]`` when they are not all written there."""
    options = _written_options(content, args, start)
    if options and not options[0].startswith("{"):
        return [""]  # `$.extend(...)`, a parameter
    value = _option_value(options, "method") or _option_value(options, "type")  # jQuery's order
    if value is not None:
        return _verbs_of(content, value, start)
    spread = any(e.strip().startswith("...") for e in _option_entries(options))
    return [""] if spread else [default]


def _options_method(content: str, paren: int, uncommented: Callable[[], str] | None) -> str | None:
    """The verb the options after the URL of the call opening at *paren* name.

    Read with the comments blanked first, as an apostrophe in one opens no string. The mask
    can take ``//`` in JSX text for a comment, so *content* itself is read after it.
    """
    for text in (uncommented() if uncommented else content, content):
        args = call_arguments(text, paren)
        if args and (method := method_from_options(args[1:])):
            return method
    return None


def _callee(content: str, start: int, end: int) -> str:
    """The whole identifier around ``content[start:end]``, a leading ``$`` included."""
    while start > 0 and (content[start - 1].isalnum() or content[start - 1] in "_$"):
        start -= 1
    return content[start:end]


def _receiver(content: str, start: int) -> str | None:
    """The name a member call at *start* is made on (``http`` in ``this.http.get``)."""
    dot = start - 1
    while dot >= 0 and content[dot] in " \t\n":
        dot -= 1
    return receiver_name(content, dot) if dot >= 0 and content[dot] == "." else None


def _method_after(
    content: str, paren: int, last_key: int, uncommented: Callable[[], str] | None
) -> str | None:
    """:func:`_options_method`, skipped when no ``method`` key follows *paren*.

    *last_key* is where the file's last ``method`` starts. The options are read
    after the URL, so a call that opens past it names no verb, and the argument
    scan, the costly part of most string-argument calls, is spared.
    """
    return _options_method(content, paren, uncommented) if last_key > paren else None


def _outer_wrapper(
    content: str,
    head: re.Match[str],
    clients: frozenset[str],
    last_key: int,
    uncommented: Callable[[], str] | None,
) -> tuple[re.Match[str], str | None] | None:
    """``(callee match, verb)`` of the HTTP call wrapping the call *head* names, or None.

    One call outward, as in `request(withQuery(`${base}/x`))`, where the callee
    before the URL literal is the query builder and the HTTP wrapper is the call
    around it.
    """
    outer = _enclosing_paren(content, head.start())
    if outer < 0:
        return None
    if re.search(r"=>|\bfunction\b", content[outer + 1 : head.start()]):
        # The inner literal sits in a callback handed to the outer call
        # (apiRequest(opts, () => track(`${base}/users`))), it is not a
        # URL argument flowing outward to the wrapper.
        return None
    head2 = _callee_before(content, outer)
    if head2 is None or not _is_http_wrapper_callee(content, head2, clients):
        return None
    # The outer call's options carry the verb when there are any:
    # `request(withQuery('/x'), { method: 'POST' })` is a POST.
    return head2, _method_after(content, outer, last_key, uncommented)


def _is_http_wrapper_callee(content: str, head: re.Match[str], clients: frozenset[str]) -> bool:
    """*head* names an HTTP-ish callee that is no skipped name and none of the file's *clients*."""
    callee = head.group(1)
    if not _HTTP_NAME_RE.search(callee) or callee in _WRAPPER_SKIP:
        return False
    if _callee(content, head.start(1), head.end(1)) in clients:
        return False
    return not (clients and _receiver(content, head.start(1)) in clients)


def wrapper_calls(
    content: str, clients: frozenset[str], uncommented: Callable[[], str] | None = None
) -> Iterator[ClientCallMatch]:
    """``fetchJSON(`${BASE}/path`, { method: "POST" })`` and its relatives.

    *clients* are the client names the file calls, read with their base elsewhere.
    """
    last_key = content.rfind("method")
    for m in _WRAPPER_ARG_RE.finditer(content):
        head = _callee_before(content, m.start())
        if head is None:
            continue
        callee = head.group(1)
        if callee in _WRAPPER_SKIP or _callee(content, head.start(1), head.end(1)) in clients:
            continue
        if clients and _receiver(content, head.start(1)) in clients:
            continue  # `http.post(url, { method })`, a client's own verb
        if callee in _JQUERY_VERBS and _receiver(content, head.start(1)) in ("$", "jQuery"):
            continue  # read by `jquery_calls`
        # The options may span lines: `apiRequest(url, {\n  method: 'POST',`.
        method = _method_after(content, m.start(), last_key, uncommented)
        # Require an HTTP signal: an HTTP-ish callee name or a method option.
        if not (_HTTP_NAME_RE.search(callee) or method):
            # When its own callee is the HTTP signal, the consumer is the outer
            # call's, and the outer call's options carry the verb.
            outer = _outer_wrapper(content, head, clients, last_key, uncommented)
            if outer is None:
                continue
            head, method = outer
            callee = head.group(1)
        # `createUsersApi('/api/v1')`: an HTTP-sounding factory name with a
        # bare prefix argument and no method option builds a client, it does
        # not call one, adopted from one call outward or not
        # (`createUsersApi(withPrefix('/api/v1'))`). A bare prefix carries no
        # path parameter and no query, so `/overview/${id}?x=1` still reads.
        if _FACTORY_NAME_RE.search(callee) and not method and _bare_prefix(m.group(1)):
            continue
        # No `method:` option: the callee name is the only verb evidence there
        # is, and `apiPost`/`apiDelete` carry it.
        yield ClientCallMatch(
            client="wrapper",
            url=_url_argument(content, m, uncommented),
            offset=head.start(),
            callee=callee,
            method=method,
            origin=ContractOrigin.NAME_HEURISTIC,
        )


# ---------------------------------------------------------------------------
# Bases a call's URL does not spell itself
# ---------------------------------------------------------------------------

# The `(` of a definition of a wrapper: a function declaration, a
# `name = (...) =>` or `name = function (...)` binding, or a method in a class
# or object body. A call matches the last form too; only a parameter list
# followed by a body is read as a definition.
_DEF_HEAD = (
    r"(?:\bfunction\s*\*?\s*{n1}\s*{g}"
    r"|(?<![\w$.]){n2}\s*(?::[^=;\n]+)?=\s*(?:async\s+)?(?:function\b\s*)?{g}"
    r"|(?:^|(?<=[{{,;]))[ \t]*(?:(?:private|public|protected|static|async|override|readonly)\s+)*"
    r"{n3}\s*{g})\("
)
# After the parameter list: an optional return type with no brace in it, then
# the body's `{`, an arrow into a template, or an arrow expression.
_BODY_START_RE = re.compile(
    r"\s*(?::[^{;=`]*?)?\s*(?:=>\s*)?(?P<open>[{`])|\s*(?::[^{;=`]*?)?\s*=>\s*(?P<arrow_expr>[^{`\s])"
)
_WRAPPER_MOUNT_KEY = "wrapper-prefix:"
_EXPORT_NAMES_RE = re.compile(
    r"""export(?<![\w$]export)\s+(?P<default>default\s+)?(?:async\s+)?(?:function\s*\*?\s*(?P<fn>[A-Za-z_$][\w$]*)|(?:const|let|var)\s+(?P<var>[A-Za-z_$][\w$]*))"""
)
_TEMPLATE_RE = re.compile(r"`[^`]*`")
_FIRST_PARAM_RE = re.compile(r"\s*(?:\.\.\.)?([A-Za-z_$][\w$]*)")
# One leading base placeholder (`${API_BASE_URL}/api/x`).
_LEAD_HOLE_RE = re.compile(r"\$\{([^{}]+)\}")
# Statement text before a template that makes it something other than the URL
# the wrapper requests: a nested callback, a log line, an error message.
_NOT_A_REQUEST_RE = re.compile(
    r"=>|\bfunction\b|\bconsole\.|\bthrow\b|Error\s*\(|\b(?:log|logger)\s*[.(]|\bwarn\s*\("
)


def _module_path(rel_path: str) -> str:
    path = JS_EXTENSION_RE.sub("", rel_path)
    return path.removesuffix("/index") if path.endswith("/index") else path


def _mounted_wrapper_prefixes(
    ctx: ScanContext,
    callees: set[str],
    prefixes: dict[str, str | None],
) -> None:
    content = ctx.content
    if not any(c not in prefixes for c in callees) or (
        "import" not in content and "require" not in content
    ):
        return
    imports = _imports(content)
    imported_map = {
        local: (imported, spec) for local, imported, spec in imports if not _is_package(spec)
    }
    for callee in callees:
        if callee in prefixes or callee not in imported_map:
            continue
        imported_name, spec = imported_map[callee]
        target = (
            posixpath.normpath(posixpath.join(posixpath.dirname(ctx.rel_path), spec))
            if spec.startswith(".")
            else spec
        )
        module = _module_path(target)
        mounted = ctx.mounts.get(f"{_WRAPPER_MOUNT_KEY}{module}:{imported_name}")
        if mounted is not None:
            prefixes[callee] = mounted


def with_bases(ctx: ScanContext, matches: list[ClientCallMatch]) -> list[ClientCallMatch]:
    """*matches* with the bases their URLs leave out composed back on.

    Three places hold a base a call does not spell: a constant the file imports
    (`` `${API}/x` ``), a class field the URL reads (`` `${this.baseUrl}/x` ``,
    set once to a constant), and a wrapper this file defines that puts a prefix before
    its path argument (``apiRequest(path)``
    building `` `/api/resume${path}` ``). A call whose base is one of those but
    does not resolve is dropped and counted as unresolved, never matched on its
    path alone. A field read from the environment stays the host placeholder.
    """
    content = ctx.content
    callees = {m.callee for m in matches if m.client == "wrapper"}
    imported = imported_constants(ctx) if callees or any("${" in m.url for m in matches) else {}
    if not callees and not imported and not any("this." in m.url for m in matches):
        return matches
    strings = FileStrings(content, JS_SYNTAX, settled=dict(imported))
    settle_url_builders(ctx, _imports(content), strings)
    fields = FieldScope(strings)
    prefixes = wrapper_prefixes(content, callees, strings, fields)
    _mounted_wrapper_prefixes(ctx, callees, prefixes)
    out: list[ClientCallMatch] = []
    for m in matches:
        settled = imported
        if "this." in m.url:
            fields.enter(m.offset)
            text = strings.text(m.url)
            if text is None or unsettled_field(text, fields):
                ctx.note_unresolved(m.offset)
                continue
            settled = dict(strings.settled)
        prefix = ""
        # Only a call that reaches this file's definition: no receiver, or `this`.
        if m.client == "wrapper" and _receiver(content, m.offset) in (None, "this"):
            prefix = prefixes.get(m.callee, "")
        if prefix is None:
            ctx.note_unresolved(m.offset)
            continue
        unquoted = m.url[1:-1] if len(m.url) >= 2 and m.url[0] in "'\"`" else m.url
        reads_base = m.client == "wrapper" or "this." in m.url
        if reads_base and not prefix and not is_rooted_url(unquoted):
            continue
        if settled or prefix:
            m = replace(m, compose=partial(_compose, settled, prefix))
        out.append(m)
    return out


def unsettled_field(text: str, fields: FieldScope) -> bool:
    """Whether *text* starts with a class field this cannot settle and is no env host."""
    lead = _LEAD_HOLE_RE.match(text)
    name = lead.group(1).strip() if lead else ""
    if not name.startswith("this."):
        return False
    raw = fields.raw(name)
    return raw is None or ENV_READ_RE.match(raw) is None


def based_url(url: str | None, prefix: str | None, fields: FieldScope) -> str | None:
    """*url* with a wrapper's *prefix* put on; None when either base cannot be read."""
    if url is None or prefix is None or unsettled_field(url, fields):
        return None
    return join_base(prefix, url) if prefix else url


def _compose(settled: dict[str, str], prefix: str, url: str) -> str:
    url = inline_names(url, settled) if settled else url
    return join_base(prefix, url) if prefix else url


def wrapper_prefixes(
    content: str, names: set[str], strings: FileStrings, fields: FieldScope
) -> dict[str, str | None]:
    """``{wrapper name: prefix}`` for each of *names* this file defines with one.

    The prefix is what the wrapper's body puts before its first parameter in
    the URL it requests. ``None`` when that cannot be read (a field set from a
    parameter, a reassigned or destructured parameter, two candidates or two
    definitions that disagree). A name the file does not define, or whose
    body adds no prefix, is absent.
    """
    if not names:
        return {}
    alt = "|".join(sorted((re.escape(n) for n in names), key=len, reverse=True))
    head = re.compile(
        _DEF_HEAD.format(
            n1=f"(?P<n1>{alt})", n2=f"(?P<n2>{alt})", n3=f"(?P<n3>{alt})", g=GENERIC_ARGS
        ),
        re.MULTILINE,
    )
    found: dict[str, set[str | None]] = {}
    for m in head.finditer(content):
        name = m.group("n1") or m.group("n2") or m.group("n3")
        found.setdefault(name, set()).add(_definition_prefix(content, m.end() - 1, strings, fields))
    out: dict[str, str | None] = {}
    for name, prefixes in found.items():
        prefixes.discard("")
        if prefixes:
            out[name] = prefixes.pop() if len(prefixes) == 1 else None
    return out


def _definition_prefix(
    content: str, paren: int, strings: FileStrings, fields: FieldScope
) -> str | None:
    """The prefix the definition whose parameter list opens at *paren* adds ("" for none)."""
    found = _definition_body(content, paren)
    if not isinstance(found, tuple):
        return found
    name, start, end, arrow_template = found
    if re.search(rf"(?<![\w$.]){re.escape(name)}\s*(?:\+|\|\||\?\?)?=(?![=>])", content[start:end]):
        return None  # reassigned: the path the call passes is not what is sent
    fields.enter(start)
    candidates = {
        _template_prefix(text, name, strings, fields)
        for text in _url_templates(content, name, start, end, arrow_template)
    }
    candidates.discard("")
    if not candidates:
        return ""
    return candidates.pop() if len(candidates) == 1 else None


def _definition_body(content: str, paren: int) -> tuple[str, int, int, bool] | str | None:
    """``(first parameter, body start, body end, arrow template)`` of the
    definition whose parameter list opens at *paren*; "" when it is no
    definition worth reading, None when its parameter cannot be read."""
    close = match_paren(content, paren)
    body = _BODY_START_RE.match(content, close + 1) if close > 0 else None
    params = content[paren + 1 : close].strip() if body else ""
    if not params:
        return ""  # a call, a signature with no body, or nothing to prefix
    param = _FIRST_PARAM_RE.match(params)
    if param is None:
        return None  # destructured: what the URL is cannot be read
    if body.group("open"):
        start = body.start("open")
        arrow_template = body.group("open") == "`"
        end = start + 1 if arrow_template else match_paren(content, start, closer="}")
        return (param.group(1), start, end, arrow_template) if end > 0 else ""
    start = body.start("arrow_expr")
    line_end = content.find("\n", start)
    semi = content.find(";", start)
    end = len(content)
    if line_end != -1:
        end = min(end, line_end)
    if semi != -1:
        end = min(end, semi)
    return (param.group(1), start, end, False)


def _url_templates(
    content: str, name: str, start: int, end: int, arrow_template: bool
) -> Iterator[str]:
    """The templates in a wrapper body that put *name* into the URL it requests."""
    hole = re.compile(r"\$\{\s*" + re.escape(name) + r"\s*\}")
    if arrow_template:
        t = _TEMPLATE_RE.match(content, start)
        if t and hole.search(t.group(0)):
            yield t.group(0)
        return
    for t in _TEMPLATE_RE.finditer(content, start, end):
        if hole.search(t.group(0)) and _requested(content, start, t.start()):
            yield t.group(0)
    concat = re.compile(rf"""(['"])([^'"\n]*)\1\s*\+\s*{re.escape(name)}\b""")
    for c in concat.finditer(content, start, end):
        if _requested(content, start, c.start()):
            yield f"`{c.group(2)}${{{name}}}`"


def _requested(content: str, body: int, at: int) -> bool:
    """Whether the expression at *at* sits in the body's own statements, not a
    nested function or block, a callback, a log line or an error message."""
    inner = content[body + 1 : at]
    if inner.count("{") - inner.count("}") != 0:
        return False
    statement = re.split(r"[;{}\n]", inner)[-1]
    return _NOT_A_REQUEST_RE.search(statement) is None


def _template_prefix(
    template: str, param: str, strings: FileStrings, fields: FieldScope
) -> str | None:
    """What *template* puts before ``${param}``: "" when not a URL prefix, None when unresolved."""
    text = strings.text(template)
    hole = "${" + param + "}"
    if text is None or text.count(hole) != 1:
        return ""
    before, after = text.split(hole)
    if after and not after.startswith(("?", "${")):
        return ""  # the argument sits inside a path, not at its end
    if unsettled_field(before, fields):
        return None
    lead = _LEAD_HOLE_RE.match(before)
    path = before[lead.end() :] if lead else before
    if "${" in path:
        return None
    if path.startswith("/") or (not lead and path.startswith(("http://", "https://"))):
        return before.rstrip("/")
    return ""


def wrapper_mounts(ctx: ScanContext) -> dict[str, str]:
    """Prefixes for exported wrappers defined in *ctx*."""
    content = ctx.content
    if "export" not in content or not _HTTP_NAME_RE.search(content):
        return {}
    strings = FileStrings(content, JS_SYNTAX)
    fields = FieldScope(strings)
    names = {m.group("fn") or m.group("var") for m in _EXPORT_NAMES_RE.finditer(content)}
    http_names = {n for n in names if n and _HTTP_NAME_RE.search(n)}
    if not http_names:
        return {}
    prefixes = wrapper_prefixes(content, http_names, strings, fields)
    module = _module_path(ctx.rel_path)
    mounts = {
        f"{_WRAPPER_MOUNT_KEY}{module}:{name}": prefix
        for name, prefix in prefixes.items()
        if prefix
    }
    for m in _EXPORT_NAMES_RE.finditer(content):
        if m.group("default"):
            name = m.group("fn") or m.group("var")
            if prefixes.get(name):
                mounts[f"{_WRAPPER_MOUNT_KEY}{module}:default"] = prefixes[name]
    for m in _EXPORT_DEFAULT_RE.finditer(content):
        name = m.group("name")
        if prefixes.get(name):
            mounts[f"{_WRAPPER_MOUNT_KEY}{module}:default"] = prefixes[name]
    return mounts


class JsClientsDialect:
    name = "js-clients"
    extensions = JS_TS | frozenset(JS_COMPONENTS)
    # Next to no JS file lacks one of these: the URL literal a fetch or a
    # wrapper reads, the import a client library or an imported instance needs,
    # or the export an environment module is. Recorded as the dialect's
    # ceiling: this gate is the extension, near enough.
    requires = ("fetch", "'/", '"/', "`/", "${", "$.", "jQuery", "http", "axios", "import", "require", "export")

    def collect_mounts(self, ctx: ScanContext) -> dict[str, str]:
        return (
            client_mounts(ctx)
            | environment_mounts(ctx)
            | exports_mounts(ctx)
            | factory_mounts(ctx)
            | url_builder_mounts(ctx)
            | wrapper_mounts(ctx)
            | thin_wrapper_mounts(ctx)
        )

    def extract(self, ctx: ScanContext) -> list[Contract]:
        content = ctx.content
        thin = ctx.once(thin_wrapper_calls)
        from_clients, clients = client_calls(ctx, thin.answered)
        # A client named like `apifetch` is read with its base above, not as `fetch`.
        fetches = [
            m
            for m in fetch_calls(ctx.uncommented if ctx.has_any(("fetch",)) else "")
            if m.offset not in thin.answered
            and _callee(content, m.offset, m.offset + 5) not in clients
        ]
        if ctx.has_any(("$.", "jQuery")) and _JQUERY_RE.search(content):
            fetches += jquery_calls(ctx.uncommented)
        for m in fetches:
            if m.method == "":
                ctx.note_unresolved(m.offset)
        fetches = [m for m in fetches if m.method != ""]
        wrapped = [
            m
            for m in wrapper_calls(content, clients, lambda: ctx.uncommented)
            if m.offset not in thin.answered
        ]
        matches = factory_bases(
            ctx,
            with_bases(
                ctx,
                [*fetches, *http_resource_calls(content), *wrapped],
            ),
        )
        # A `${BASE}` interpolation folds when the file binds BASE to a constant.
        constants = (
            string_constants(content, JS_SYNTAX) if any("${" in m.url for m in matches) else {}
        )
        found = from_clients + consumer_contracts(ctx, matches, JS_SYNTAX, constants=constants)
        seen = {(c.line, c.contract_id) for c in found}
        return found + [c for c in thin.contracts if (c.line, c.contract_id) not in seen]
