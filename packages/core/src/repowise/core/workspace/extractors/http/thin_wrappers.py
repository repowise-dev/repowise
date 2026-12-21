"""Calls through thin JS/TS wrappers that hand their path argument to a request.

Frontends rarely call ``fetch`` or axios at each endpoint. They write a small
layer once and call that::

    const requests = {
      get: url => superagent.get(`${API_ROOT}${url}`).then(body),
      del: url => superagent.del(`${API_ROOT}${url}`).then(body),
    };
    const Auth = { current: () => requests.get('/user') };

The request inside the layer has no route of its own (its path is its caller's
argument), and the call that names the route (``requests.get('/user')``) is to
a function no other reader treats as HTTP. This module reads the layer as what
it is: a *thin wrapper* is a function, or a member of an object literal, whose
body makes one request whose URL puts one of its parameters at the start of
the path. The wrapper is recorded as its parameters, its method and its URL
template, and each call to it becomes a consumer contract with the caller's
arguments put into the template.

The rule is structural, not a list of names. The request may be a client
library verb (``superagent.del``, ``axios.post``), ``fetch`` with its method in
the options, or a call to another thin wrapper, so layers stack
(``ApiService.post(resource)`` calling ``request("POST", resource)`` calling
``fetch(`${API_URL}/${path}`, { method })``). A wrapper may take its URL and
method in a config object (``request({ url, method })`` reading
``fetch(options.url, options)``). Exported wrappers and string constants travel
to the files importing them through the mount pass.

Ceilings: a path built conditionally (``slug ? `${r}/${slug}` : r``) is no
template, so that wrapper is not read. A class method is left to the readers of
``this.http`` clients. An import is followed to the file the graph build resolves it to.
``export default X``, ``export *``, ``export let``, ``export var`` and a CommonJS export carry no
setting. ``import type { E }`` settles ``E`` as a value import does. An imported name inside
parentheses on one line before ``:``, ``{`` or ``=>`` (``if (API) {``) is taken as a parameter
there, and keeps its name in the whole file. A binding of an imported name that the reader does
not see leaves the import settled where that binding holds: a parameter after one whose type or
default holds parentheses (``(cb: (x) => void, E)``), a rest parameter (``...E``), ``let E;``
with no value, an inner ``function E`` or ``class E``, a destructuring assignment (``[E] = a``).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from repowise.core.ingestion.js_parameter_lists import PARAMETER_LIST_RE
from repowise.core.ingestion.models import Import
from repowise.core.ingestion.source_mask import mask_source
from repowise.core.workspace.origins import ContractOrigin

from ..base import line_at
from ..calls import FileStrings
from ..langs import JS_EXTENSION_RE
from ..strings import (
    ENV_READ_RE,
    FALLBACK_OP_RE,
    JS_NAME_RE,
    JS_SYNTAX,
    Arg,
    call_arguments,
    js_binds,
    match_paren,
    select_argument,
    setting_text,
    split_top_level,
)
from .client_calls import is_rooted_url, method_from_argument, method_from_options
from .dialect import build_consumer_contract
from .express import _exported_locals
from .wrappers import GENERIC_ARGS

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext

_WRAPPER_KEY = "thin-wrapper:"
_CONSTANT_KEY = "module-constant:"
_REEXPORT_KEY = "module-reexport:"
# Present when any file of the repo exports a wrapper or a constant.
_ANY = "thin-wrapper-exports"

# Client verbs, superagent's ``del`` included.
_VERBS = {"get", "post", "put", "patch", "delete", "del", "head", "options"}
# A hole naming a parameter or one of its members (``${url}``, ``${options.url}``).
_HOLE_RE = re.compile(r"\$\{\s*([A-Za-z_$][\w$]*)(?:\s*\.\s*([A-Za-z_$][\w$]*))?\s*\}")
_MEMBER_NAME_RE = re.compile(r"[A-Za-z_$][\w$]*(?:\s*\.\s*[A-Za-z_$][\w$]*)?")
# The `method` entry of an options object: `method: verb`, or the shorthand `method`.
_METHOD_ENTRY_RE = re.compile(r"(?:^|[{,])\s*method\s*(?::\s*(?P<value>[^,}]+?))?\s*(?=[,}])")
_PARAM_NAME_RE = re.compile(r"\s*(?:\.\.\.)?([A-Za-z_$][\w$]*)\s*(?:[?:=,]|$)")
# An environment read with a literal fallback (`process.env.X || 'http://localhost/api'`).
_ENV_FALLBACK_RE = re.compile(
    rf"^{ENV_READ_RE.pattern}\.[\w$]+\s*(?:{FALLBACK_OP_RE.pattern})\s*(?P<value>.+)$", re.DOTALL
)
_EXPORT_CONST_RE = re.compile(
    r"^[ \t]*export\s+(?:const|let|var)\s+(?P<name>[A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?=\s*",
    re.MULTILINE,
)
_EXPORT_CLAUSE_RE = re.compile(r"\bexport\s*\{")
_EXPORT_DEFAULT_NAME_RE = re.compile(r"^[ \t]*export\s+default\s+(?P<name>[A-Za-z_$][\w$]*)\s*;?\s*$", re.MULTILINE)

# A function's head, its parameter list opening at the end of the match.
_FUNCTION_RE = re.compile(
    r"\bfunction\s*\*?\s*(?P<name>[A-Za-z_$][\w$]*)\s*"
    + GENERIC_ARGS
    + r"\("
)
# `const name = (` / `const name = async (` / `const name = function (`, or one bare parameter.
_ARROW_RE = re.compile(
    r"\b(?:const|let|var)\s+(?P<name>[A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?=\s*"
    r"(?:async\s+)?(?:function\b\s*\*?\s*[\w$]*\s*)?(?:(?P<paren>\()|(?P<bare>[A-Za-z_$][\w$]*)\s*=>)"
)
_OBJECT_RE = re.compile(
    r"\b(?:const|let|var)\s+(?P<name>[A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?=\s*\{"
)
# One member of an object body, from its start: `key: (`, `key: async x =>`,
# `key: function (`, `key(`, `async key(`.
_MEMBER_RE = re.compile(
    r"\s*(?:async\s+)?(?P<key>[A-Za-z_$][\w$]*)\s*(?:"
    r":\s*(?:async\s+)?(?:function\b\s*\*?\s*[\w$]*\s*)?(?:(?P<paren>\()|(?P<bare>[A-Za-z_$][\w$]*)\s*=>)"
    r"|" + GENERIC_ARGS + r"(?P<method>\())"
)
_BODY_RE = re.compile(r"\s*(?::[^{};=`]*?)?\s*(?:=>\s*)?(?P<open>\{)?")


@dataclass(frozen=True)
class Wrapper:
    """A function that requests ``template`` with its callers' arguments put in.

    ``method`` is a verb, ``${param}`` or ``${param.key}`` when a caller passes
    it, or ``""`` for the GET a request with no method makes.
    """

    params: tuple[str, ...]
    method: str
    template: str
    #: The hole the caller's path fills (``url``, ``options.url``).
    lead: str

    def encode(self) -> list[object]:
        return [list(self.params), self.method, self.template, self.lead]

    @classmethod
    def decode(cls, value: list[object]) -> Wrapper:
        params, method, template, lead = value[:4]
        names = params if isinstance(params, list) else []
        return cls(tuple(str(p) for p in names), str(method), str(template), str(lead))


@dataclass(frozen=True)
class _Function:
    owner: str  # the object a member belongs to, "" for a plain function
    name: str
    params: tuple[str, ...]
    body_start: int
    body_end: int
    head: int  # where the definition starts, so its own head is not read as a call
    exported: bool


# ---------------------------------------------------------------------------
# Definitions
# ---------------------------------------------------------------------------


def _params(text: str) -> tuple[str, ...] | None:
    """Parameter names of a parameter list's text, ``None`` when one is destructured."""
    names: list[str] = []
    for raw in split_top_level(text, ","):
        if not raw.strip():
            continue
        m = _PARAM_NAME_RE.match(raw)
        if m is None:
            return None
        names.append(m.group(1))
    return tuple(names)


_PUNCT_RE = re.compile(r"[()\[\]{},;]")


def _close(code: str, opening: int) -> int:
    """The bracket closing the one at *opening* in masked *code*, ``-1`` if none.

    *code* has its strings and comments blanked, so brackets are counted bare.
    """
    depth = 0
    for m in _PUNCT_RE.finditer(code, opening):
        ch = m.group()
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                return m.start()
    return -1


def _expression_end(code: str, start: int) -> int:
    """The end of an arrow's expression body: the first `,` `;` or closer at depth 0."""
    depth = 0
    for m in _PUNCT_RE.finditer(code, start):
        ch = m.group()
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            if depth == 0:
                return m.start()
            depth -= 1
        elif depth == 0:
            return m.start()
    return len(code)


def _definition(
    code: str, params_open: int | None, bare: str | None, after: int
) -> tuple[tuple[str, ...], int, int] | None:
    """``(params, body start, body end)`` of a definition whose parameters open at
    *params_open*, or that takes the one *bare* parameter with its arrow ending at *after*."""
    if bare is not None:
        params: tuple[str, ...] | None = (bare,)
        body_at = after
    else:
        assert params_open is not None
        close = _close(code, params_open)
        if close < 0:
            return None
        params = _params(code[params_open + 1 : close])
        body_at = close + 1
    if not params:
        return None
    body = _BODY_RE.match(code, body_at)
    if body is None:
        return None
    if body.group("open"):
        start = body.start("open")
        end = _close(code, start)
        return (params, start + 1, end) if end > 0 else None
    if bare is None and "=>" not in code[body_at : body.end()]:
        return None  # a call or a declaration, not an arrow
    return params, body.end(), _expression_end(code, body.end())


def _object_members(code: str, owner: str, brace: int, exported: bool) -> list[_Function]:
    """The function members of the object literal whose body opens at *brace*."""
    end = _close(code, brace)
    out: list[_Function] = []
    at = brace + 1
    while 0 < at < end:
        m = _MEMBER_RE.match(code, at)
        found = None
        if m is not None:
            paren = m.start("paren") if m.group("paren") else m.start("method") if m.group("method") else None
            found = _definition(code, paren, m.group("bare"), m.end())
        if m is not None and found is not None:
            params, start, stop = found
            out.append(_Function(owner, m.group("key"), params, start, stop, m.start("key"), exported))
            at = stop + 1 if code[stop : stop + 1] == "}" else stop
        # Step past the rest of this member to the comma that ends it.
        nxt = _expression_end(code, at)
        if nxt >= end or code[nxt] != ",":
            break
        at = nxt + 1
    return out


_EXPORTED_RE = re.compile(r"\bexport\s+(?:default\s+)?(?:async\s+)?$")


def _exported(code: str, at: int) -> bool:
    return _EXPORTED_RE.search(code, max(0, at - 24), at) is not None


def _functions(code: str) -> list[_Function]:
    """Every plain function and object-literal member the file defines with parameters."""
    out: list[_Function] = []
    for m in _FUNCTION_RE.finditer(code):
        found = _definition(code, m.end() - 1, None, m.end())
        if found:
            out.append(
                _Function("", m.group("name"), *found, m.start("name"), _exported(code, m.start()))
            )
    for m in _ARROW_RE.finditer(code):
        paren = m.start("paren") if m.group("paren") else None
        found = _definition(code, paren, m.group("bare"), m.end())
        if found:
            out.append(_Function("", m.group("name"), *found, m.start(), _exported(code, m.start())))
    for m in _OBJECT_RE.finditer(code):
        out.extend(_object_members(code, m.group("name"), m.end() - 1, _exported(code, m.start())))
    return out


# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------


def _value(arg: str, scope: tuple[str, ...], strings: FileStrings) -> str | None:
    """*arg* as template text, a parameter of the enclosing *scope* kept as its hole."""
    arg = arg.strip()
    if _MEMBER_NAME_RE.fullmatch(arg) and arg.split(".")[0].strip() in scope:
        return "${" + re.sub(r"\s+", "", arg) + "}"
    return strings.text(arg)


def _method(options: str | None, scope: tuple[str, ...], local: dict[str, str]) -> str | None:
    """The method the request options name: a verb, a parameter's hole, ``""`` for none."""
    if options is None:
        return ""
    options = local.get(options.strip(), options).strip()
    if options in scope:
        return "${" + options + ".method}"  # a config object the caller passes
    verb = method_from_options([options])
    if verb:
        return verb.upper()
    entry = _METHOD_ENTRY_RE.search(options)
    if entry is None:
        return "" if options.startswith("{") else None
    value = (entry.group("value") or "method").strip()
    return _value(value, scope, FileStrings("", JS_SYNTAX)) if value.split(".")[0] in scope else None


# What may stand before the path a caller passes: base holes and a host, then one `/`.
_BASE_ONLY_RE = re.compile(r"(?:\$\{[^{}]+\}|https?://[^/]*)*")


def _first_param_hole(template: str, params: tuple[str, ...]) -> re.Match[str] | None:
    """The hole a parameter fills at the start of *template*'s path, else ``None``.

    ``${API_ROOT}${url}``, ``${API_URL}/${path}`` and ``/api/v1${endpoint}``
    start the path with the parameter. ``/articles/${slug}`` does not: the
    path is the wrapper's own and the parameter an id in it.
    """
    for hole in _HOLE_RE.finditer(template):
        if hole.group(1) not in params:
            continue
        before = template[: hole.start()]
        if "?" in before:
            return None  # a query value, not the path
        if not before.endswith("/") or _BASE_ONLY_RE.fullmatch(before[:-1]):
            return hole
        return None
    return None


def substitute(
    wrapper: Wrapper, args: list[str], scope: tuple[str, ...], strings: FileStrings
) -> tuple[str, str] | None:
    """``(method, url, lead)`` a call passing *args* to *wrapper* makes, in terms of *scope*.

    *lead* is the text the caller's path argument gave. A parameter of *scope*
    (the function holding the call) stays a hole, so a wrapper built on
    another reads as one. ``None`` when the argument the path starts with is
    not readable, or a method argument names no verb.
    """
    def arg_text(param: str, key: str | None) -> str | None:
        index = wrapper.params.index(param)
        arg = args[index].strip() if index < len(args) else ""
        if key and arg.startswith("{"):
            picked = select_argument([arg], Arg(keys=(key,)))
            arg = picked[0] if picked else ""
        elif key:
            arg = ""
        return _value(arg, scope, strings) if arg else None

    def fill(m: re.Match[str]) -> str:
        if m.group(1) not in wrapper.params:
            return m.group(0)
        text = arg_text(m.group(1), m.group(2))
        return text if text is not None else "${" + m.group(1) + "}"

    first = next(
        (h for h in _HOLE_RE.finditer(wrapper.template) if _hole_name(h) == wrapper.lead), None
    )
    lead = arg_text(first.group(1), first.group(2)) if first is not None else None
    if first is None or lead is None:
        return None
    url = wrapper.template[: first.start()] + lead + _HOLE_RE.sub(fill, wrapper.template[first.end() :])
    method = wrapper.method
    hole = _HOLE_RE.fullmatch(method)
    if hole is not None and hole.group(1) in wrapper.params:
        text = arg_text(hole.group(1), hole.group(2))
        if text is None:
            method = ""  # the caller passed none: a request with no method is a GET
        elif _HOLE_RE.fullmatch(text):
            method = text  # the holding function's own parameter, passed on
        else:
            verb = method_from_argument(f"'{text}'")
            if verb is None:
                return None
            method = verb.upper()
    return method, url, lead


def _hole_name(hole: re.Match[str]) -> str:
    return f"{hole.group(1)}.{hole.group(2)}" if hole.group(2) else hole.group(1)


def _scope_lead(text: str, scope: tuple[str, ...]) -> str | None:
    """The parameter of *scope* that *text* starts with, as a hole names it."""
    hole = _HOLE_RE.match(text)
    return _hole_name(hole) if hole is not None and hole.group(1) in scope else None


# ---------------------------------------------------------------------------
# Reading a file
# ---------------------------------------------------------------------------


@dataclass
class _File:
    content: str
    code: str
    strings: FileStrings
    clients: frozenset[str]
    functions: list[_Function]
    # Wrappers callable here: `name` for a function, `owner.name` for a member.
    wrappers: dict[str, Wrapper]
    #: Each function body's calls, read once across the layering rounds.
    body_calls: dict[int, list[tuple[int, str, list[str]]]] = field(default_factory=dict)


_CALL_RE = re.compile(
    r"(?<![\w$.])(?P<callee>[A-Za-z_$][\w$]*(?:\s*\.\s*[A-Za-z_$][\w$]*)?)\s*" + GENERIC_ARGS + r"\("
)


def _calls(file: _File, start: int, end: int) -> list[tuple[int, str, list[str]]]:
    """``(offset, callee, args)`` of each call in ``code[start:end]``, dotted callees compacted."""
    out = []
    for m in _CALL_RE.finditer(file.code, start, end):
        args = call_arguments(file.content, m.end() - 1)
        if args is not None:
            out.append((m.start(), re.sub(r"\s+", "", m.group("callee")), args))
    return out


_Request = tuple[str, str, "str | None"]


def _requests(file: _File, fn: _Function) -> list[_Request]:
    """``(method, url, lead)`` of each request *fn*'s body makes, in terms of its parameters.

    *lead* names the parameter the URL's path starts with, ``None`` when it
    starts with none. It is judged on the URL as written, before constants
    fold in: ``${API_URL}/${path}`` starts its path with ``path`` whatever
    ``API_URL`` holds, where ``/articles/${slug}`` does not.
    """
    if fn.body_start not in file.body_calls:
        file.body_calls[fn.body_start] = _calls(file, fn.body_start, fn.body_end)
    local = _locals(file, fn)
    out: list[_Request] = []
    for _offset, callee, args in file.body_calls[fn.body_start]:
        if callee in file.wrappers and callee != _qualified(fn):
            request = _layered_request(file, fn, callee, args)
        else:
            request = _sink_request(file, fn, callee, args, local)
        if request is not None:
            out.append(request)
    return out


def _layered_request(file: _File, fn: _Function, callee: str, args: list[str]) -> _Request | None:
    """The request a call to another wrapper makes, its lead one of *fn*'s parameters or none."""
    via = substitute(file.wrappers[callee], args, fn.params, file.strings)
    return (via[0], via[1], _scope_lead(via[2], fn.params)) if via is not None else None


def _sink_request(
    file: _File, fn: _Function, callee: str, args: list[str], local: dict[str, str]
) -> _Request | None:
    """The request a ``fetch`` or client-verb call makes, else ``None``."""
    method = _sink_method(file, fn, callee, args, local) if args else None
    url = _value(args[0], fn.params, file.strings) if method is not None else None
    if method is None or url is None:
        return None
    return method, url, _written_lead(args[0], fn.params)


def _sink_method(
    file: _File, fn: _Function, callee: str, args: list[str], local: dict[str, str]
) -> str | None:
    """The method of a ``fetch`` or client-verb call, ``None`` when *callee* is neither."""
    if callee == "fetch":
        return _method(args[1] if len(args) > 1 else None, fn.params, local)
    receiver, _, verb = callee.rpartition(".")
    if receiver in file.clients and verb in _VERBS:
        return "DELETE" if verb == "del" else verb.upper()
    return None


def _written_lead(arg: str, params: tuple[str, ...]) -> str | None:
    """The parameter the URL *arg* starts its path with, read off the expression as written."""
    raw = _value(arg, params, FileStrings("", JS_SYNTAX))
    hole = _first_param_hole(raw, params) if raw is not None else None
    return _hole_name(hole) if hole is not None else None


def _locals(file: _File, fn: _Function) -> dict[str, str]:
    """``{name: object literal}`` for each `const name = {...}` in *fn*'s body."""
    out: dict[str, str] = {}
    for m in re.finditer(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*\{", file.code[fn.body_start : fn.body_end]):
        brace = fn.body_start + m.end() - 1
        close = match_paren(file.content, brace, closer="}")
        if close > 0:
            out[m.group(1)] = file.content[brace : close + 1]
    return out


def _qualified(fn: _Function) -> str:
    return f"{fn.owner}.{fn.name}" if fn.owner else fn.name


def _derive_wrappers(file: _File) -> None:
    """Add each function whose one request starts its path with a parameter, layer by layer."""
    for _ in range(3):  # a layer per round: fetch, then `request`, then `ApiService.post`
        added = False
        for fn in file.functions:
            name = _qualified(fn)
            if name in file.wrappers:
                continue
            found = {(m, url, lead) for m, url, lead in _requests(file, fn) if lead is not None}
            if len(found) == 1:
                method, url, lead = found.pop()
                file.wrappers[name] = Wrapper(fn.params, method, url, lead)
                added = True
        if not added:
            return


def _module_path(rel_path: str) -> str:
    path = JS_EXTENSION_RE.sub("", rel_path)
    return path.removesuffix("/index") if path.endswith("/index") else path


def _imported_module(ctx: ScanContext, spec: str) -> str | None:
    if ctx.imports is None:
        return None
    imp = Import("", spec, [], spec.startswith("."), None)
    try:  # JS and TS imports resolve alike
        found = ctx.imports()(imp, ctx.rel_path, "typescript")
    except Exception:  # a config the resolver cannot read leaves the aliases unread
        return None
    return _module_path(found[0]) if found else None


def _import_keys(ctx: ScanContext) -> list[tuple[str, str]]:
    """``(local name, module:export)`` for each binding *ctx* imports from a module of the repo."""
    from .node_clients import _imports

    out = []
    for local, imported, spec in _imports(ctx.content):
        module = _imported_module(ctx, spec)
        if module is not None:
            out.append((local, f"{module}:{imported}"))
    return out


def _imported_constant(mounts: Mapping[str, str], key: str) -> str | None:
    seen: set[str] = set()
    while key not in seen:
        seen.add(key)
        if (value := mounts.get(_CONSTANT_KEY + key)) is not None:
            return value
        key = mounts.get(_REEXPORT_KEY + key, key)
    return None


def _imported_constants(ctx: ScanContext) -> dict[str, str]:
    if _ANY not in ctx.mounts:
        return {}
    found = {n: t for n, key in _import_keys(ctx) if (t := _imported_constant(ctx.mounts, key))}
    # A name the file binds again is not the import where that binding holds; its scope is not read.
    bound = _binds(ctx, found)
    return {name: t for name, t in found.items() if name not in bound}


def _binds(ctx: ScanContext, names: Iterable[str]) -> frozenset[str]:
    code = mask_source(ctx.content, ctx.suffix, strings=True)
    # Also a name of a parameter list on one line, in a form the reader may miss.
    lists = (m[1] for m in PARAMETER_LIST_RE.finditer(code) if "\n" not in m[0])
    listed = {n for text in lists for n in JS_NAME_RE.findall(text)}
    return js_binds(code, names) | listed.intersection(names)


def _imported(ctx: ScanContext, strings: FileStrings) -> dict[str, Wrapper]:
    """Wrappers this file imports, keyed as it calls them; imported constants settled into *strings*."""
    if _ANY not in ctx.mounts:
        return {}
    strings.settled.update(_imported_constants(ctx))
    out: dict[str, Wrapper] = {}
    for local, key in _import_keys(ctx):
        value = ctx.mounts.get(_WRAPPER_KEY + key)
        if value is None:
            continue
        for member, encoded in json.loads(value).items():
            out[f"{local}.{member}" if member else local] = _settled_bases(
                Wrapper.decode(encoded), encoded[4] if len(encoded) > 4 else {}, ctx.mounts
            )
    return out


def _settled_bases(wrapper: Wrapper, bases: dict[str, str], mounts: Mapping[str, str]) -> Wrapper:
    """*wrapper* with each base its own module imported (``${API_URL}``) put in, where known.

    The wrapper's module is read before the mount pass is complete, so a base
    it imports travels as the key of the constant, settled here.
    """
    template = wrapper.template
    for name, key in bases.items():
        value = _imported_constant(mounts, key)
        if value is not None:
            template = template.replace("${" + name + "}", value)
    return Wrapper(wrapper.params, wrapper.method, template, wrapper.lead)


def _encoded(wrapper: Wrapper, imports: list[tuple[str, str]]) -> list[object]:
    """*wrapper* for a mount, with the module keys of the imported bases its template names."""
    bases = {local: key for local, key in imports if "${" + local + "}" in wrapper.template}
    return [*wrapper.encode(), bases] if bases else wrapper.encode()


def _read(ctx: ScanContext, sinks: bool, code: str | None = None) -> _File:
    """The file's functions and the wrappers among them; with no *sinks*, only imported ones.

    *code* is the file with strings and comments blanked, when already made.
    """
    from .node_clients import file_client_names

    strings = FileStrings(ctx.content, JS_SYNTAX)
    wrappers = _imported(ctx, strings)
    code = code if code is not None else mask_source(ctx.content, ctx.suffix, strings=True)
    clients = file_client_names(ctx) if sinks else frozenset()
    file = _File(ctx.content, code, strings, clients, _functions(code), wrappers)
    if sinks or wrappers:
        _derive_wrappers(file)
    return file


_FETCH_CALL_RE = re.compile(r"(?<![\w$.])fetch\s*\(")


def _has_sink(ctx: ScanContext) -> bool:
    """Whether *ctx* can make a request itself: it calls ``fetch`` or names a client library."""
    from .node_clients import _should_scan_clients

    # `fetch` first through the token memo: the lookbehind regex has no literal prefix to skip by.
    if ctx.has_any(("fetch",)) and _FETCH_CALL_RE.search(ctx.content) is not None:
        return True
    return _should_scan_clients(ctx)


def _imports_wrapper(ctx: ScanContext) -> bool:
    """Whether *ctx* imports a wrapper another file of the repo exports."""
    if _ANY not in ctx.mounts or "import" not in ctx.content:
        return False
    return any(_WRAPPER_KEY + key in ctx.mounts for _, key in _import_keys(ctx))


# ---------------------------------------------------------------------------
# Mounts and contracts
# ---------------------------------------------------------------------------


def _exported_constant(expr: str, strings: FileStrings) -> str | None:
    """The text an exported constant holds; an environment read gives its literal fallback."""
    text = strings.text(expr)
    if text is None:
        fallback = _ENV_FALLBACK_RE.match(expr.strip())
        text = strings.text(fallback.group("value")) if fallback else None
    return text if text is not None and "${" not in text else None


def thin_wrapper_mounts(ctx: ScanContext) -> dict[str, str]:
    """The wrappers and string constants *ctx* exports, as mount entries."""
    if "export" not in ctx.content:
        return {}
    module = _module_path(ctx.rel_path)
    code = mask_source(ctx.content, ctx.suffix, strings=True)
    out = _constant_mounts(ctx, module, code)
    if _has_sink(ctx):
        out.update(_wrapper_mounts(ctx, module, code))
    if out:
        out[_ANY] = ""
    return out


def _constant_mounts(ctx: ScanContext, module: str, code: str) -> dict[str, str]:
    """Exported URL constants, settings (``${process.env.API}``) and re-exports as mount entries."""
    strings = FileStrings(ctx.content, JS_SYNTAX)
    out: dict[str, str] = {}
    for m in _EXPORT_CONST_RE.finditer(ctx.content):
        expr = ctx.content[m.end() : _expression_end(code, m.end())]
        text = _exported_constant(expr, strings)
        if not text and m.group(0).split()[1] == "const":  # a let or var can be set again
            text = setting_text(expr)
        if text is not None and is_rooted_url(text):
            out[f"{_CONSTANT_KEY}{module}:{m.group('name')}"] = text
    if _EXPORT_CLAUSE_RE.search(ctx.content) is None:
        return out
    masked = mask_source(ctx.content, ctx.suffix)
    for exported, (local, spec) in _exported_locals(masked, commonjs=False).items():
        if spec is not None:
            if (target := _imported_module(ctx, spec)) is not None:
                out[f"{_REEXPORT_KEY}{module}:{exported}"] = f"{target}:{local}"
            continue
        expr = strings.constants.get(local)
        text = expr and (_exported_constant(expr, strings) or setting_text(expr))
        if text and is_rooted_url(text):
            out[f"{_CONSTANT_KEY}{module}:{exported}"] = text
    return out


def _wrapper_mounts(ctx: ScanContext, module: str, code: str) -> dict[str, str]:
    """The exported wrappers of *ctx*, one entry per exported name (``default`` too)."""
    file = _read(ctx, sinks=True, code=code)
    imports = _import_keys(ctx)
    default = _EXPORT_DEFAULT_NAME_RE.search(ctx.content)
    by_export: dict[str, dict[str, list[object]]] = {}
    for fn in file.functions:
        wrapper = file.wrappers.get(_qualified(fn))
        if wrapper is None:
            continue
        top = fn.owner or fn.name
        member = fn.name if fn.owner else ""
        exports = ([top] if fn.exported else []) + (
            ["default"] if default is not None and default.group("name") == top else []
        )
        for name in exports:
            by_export.setdefault(name, {})[member] = _encoded(wrapper, imports)
    return {
        f"{_WRAPPER_KEY}{module}:{name}": json.dumps(members, sort_keys=True)
        for name, members in by_export.items()
    }


def thin_wrapper_calls(ctx: ScanContext) -> list[Contract]:
    """Consumer contracts at the calls to the thin wrappers this file defines or imports."""
    sinks = _has_sink(ctx)
    if not sinks and not _imports_wrapper(ctx):
        return []
    file = _read(ctx, sinks)
    if not file.wrappers:
        return []
    heads = {fn.head for fn in file.functions}
    out: list[Contract] = []
    for offset, callee, args in _calls(file, 0, len(file.code)):
        if callee in file.wrappers and offset not in heads and not ctx.in_comment(offset):
            contract = _call_contract(ctx, file, offset, callee, args)
            if contract is not None:
                out.append(contract)
    return out


def _call_contract(
    ctx: ScanContext, file: _File, offset: int, callee: str, args: list[str]
) -> Contract | None:
    """The consumer contract of one call to a wrapper, ``None`` for a layer passing its path on."""
    scope = _enclosing_params(file, offset)
    if callee.split(".")[0] in scope:
        return None  # a parameter of the same name, not the wrapper
    request = substitute(file.wrappers[callee], args, scope, file.strings)
    if request is None:
        return None
    method, url, lead = request
    if method.startswith("${") or _scope_lead(lead, scope) is not None:
        return None  # a layer passing its own parameters on: its callers are the calls
    if not is_rooted_url(url):
        return None  # a relative path on a base this file does not show
    return build_consumer_contract(
        ctx,
        method=method or "GET",
        url=url,
        client=callee,
        line=line_at(ctx.content, offset),
        origin=ContractOrigin.TYPED_CLIENT,
        offset=offset,
    )


def _enclosing_params(file: _File, offset: int) -> tuple[str, ...]:
    """The parameters of every function holding *offset*."""
    return tuple(
        p for fn in file.functions if fn.body_start <= offset < fn.body_end for p in fn.params
    )


__all__ = ["Wrapper", "substitute", "thin_wrapper_calls", "thin_wrapper_mounts"]
