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
``export default X``, ``export *`` and a CommonJS export carry no setting, and an ``export let``
or ``export var`` that the file sets again carries nothing. ``import type { E }`` settles ``E`` as a value import does. An imported constant whose
name the file also gives to a parameter or a local is not read anywhere in it.
A call that passes its options in a name the function does not set once is not read, as
the method may be among them.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING

from repowise.core.ingestion.source_mask import mask_source
from repowise.core.workspace.origins import ContractOrigin

from ..base import line_at
from ..calls import FileStrings
from ..langs import JS_EXTENSION_RE
from ..strings import (
    COMMENTS_RE,
    ENV_READ_RE,
    FALLBACK_OP_RE,
    JS_SYNTAX,
    Arg,
    base_with_path,
    call_arguments,
    fallback_operands,
    js_bound_names,
    js_local_value,
    match_paren,
    select_argument,
    setting_text,
    split_top_level,
)
from .client_calls import TS_CAST_RE, is_rooted_url, method_from_argument
from .dialect import build_consumer_contract, method_from_callee
from .express import _exported_locals
from .js_methods import BRACKETED_KEY_RE, option_entries, options_methods, verbs_of, written_options
from .paths import LOCALHOST_HOSTS, absolute_host, candidate_http_path, extract_path_from_url
from .wrappers import GENERIC_ARGS

if TYPE_CHECKING:
    from collections.abc import Mapping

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
# An entry of an options object: `method: verb`, or the shorthand `method`.
_ENTRY_RE = re.compile(r"""(['"]?)(?P<key>[A-Za-z_$][\w$]*)\1\s*(?::\s*(?P<value>.+))?""", re.DOTALL)
_WORD_RE = re.compile(r"[A-Za-z_$][\w$]*")
# A method the caller names: ``${options.method}`` where the wrapper reads that entry,
# ``${options.method?}`` where it takes the options whole, so an absent one is a GET, or
# the method in the wrapper's own options (``${options.method||POST}``).
_METHOD_HOLE_RE = re.compile(
    r"\$\{(?P<param>[A-Za-z_$][\w$]*)(?:\.(?P<key>[A-Za-z_$][\w$]*))?(?:(?P<whole>\?)|\|\|(?P<default>[A-Z]+))?\}"
)
# `(options.method ?? "GET").toUpperCase()`: the caller's method, or the wrapper's own.
_METHOD_CHOICE_RE = re.compile(
    r"\(?\s*(?P<param>[A-Za-z_$][\w$]*)\s*\??\.\s*(?P<key>[A-Za-z_$][\w$]*)\s*(?:\?\?|\|\|)\s*"
    r"""(['"])(?P<default>[A-Za-z]+)\3\s*\)?(?:\s*\.\s*toUpperCase\s*\(\s*\))?"""
)
_TRAILING_COMMENT_RE = re.compile(r"(?://[^\n]*|/\*(?:(?!\*/).)*\*/)\s*$", re.DOTALL)
# An argument that passes nothing.
_NOT_PASSED = ("", "undefined", "null")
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
    r"(?:async\s+)?(?:function\b\s*(?:\*\s*)?(?:[\w$]+\s*)?)?(?:" + GENERIC_ARGS + r"(?P<paren>\()|(?P<bare>[A-Za-z_$][\w$]*)\s*=>)"
)
_OBJECT_RE = re.compile(
    r"\b(?:const|let|var)\s+(?P<name>[A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?=\s*\{"
)
# One member of an object body, from its start: `key: (`, `key: async x =>`,
# `key: function (`, `key(`, `async key(`.
_MEMBER_RE = re.compile(
    r"\s*(?:async\s+)?(?P<key>[A-Za-z_$][\w$]*)\s*(?:"
    r":\s*(?:async\s+)?(?:function\b\s*\*?\s*[\w$]*\s*)?(?:" + GENERIC_ARGS + r"(?P<paren>\()|(?P<bare>[A-Za-z_$][\w$]*)\s*=>)"
    r"|" + GENERIC_ARGS + r"(?P<method>\())"
)
# A return type goes on past its line only after a mark that leaves it open, or before one that
# continues it: an overload with no `;` has no body, and the next function's is not its own.
_BODY_RE = re.compile(
    r"\s*(?::(?:[<(\[,|&:]\s*|[^{};=`\n]|\n\s*(?=[>)\],|&?:{=])|\{[^{}]*\}(?=\s*(?:[>\[|&{]|=>))){0,2000})?"
    r"(?:=>\s*)?(?P<open>\{)?"
)


# A method the wrapper's request does not show: the one a call writes in its argument ``a`` or
# ``b`` (``?a,b``), else the verb of the wrapper's name (``?a||POST``), else the one a call that
# passes none makes (``?a??GET``), where the options it passes can be read.
_ASSUMED_RE = re.compile(r"\?(?P<params>[\w$,]*)(?:(?P<how>\|\||\?\?)(?P<verb>[A-Z]+))?")

#: ``(method, url, lead)`` of a request, the method None when it is there and unread.
_Request = tuple["str | None", str, "str | None"]
#: The source text a local name holds, ``None`` for one it does not know.
Local = Callable[[str], "str | None"]


@dataclass(frozen=True)
class Wrapper:
    """A function that requests ``template`` with its callers' arguments put in.

    ``method`` is a verb, ``${param}`` or ``${param.key}`` when a caller passes
    it (``${param.key||POST}`` when the wrapper has one of its own), or ``""``
    for the GET a request with no method makes. One the request does not show is
    :data:`_ASSUMED_RE`.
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


# What may end an expression: punctuation, or a line that starts a statement.
_EXPRESSION_MARK_RE = re.compile(
    r"[()\[\]{},;]|\n[ \t]*(?:(?:function|async\s+function|return|if|for|while|switch|throw)\b(?!\s*:)"
    r"|(?:const|let|var|class|try|export|import)\b(?!\s*[:(]))"
)


def _expression_end(code: str, start: int) -> int:
    """The end of an arrow's expression body: the first `,` `;`, closer or new statement at depth 0."""
    depth = 0
    for m in _EXPRESSION_MARK_RE.finditer(code, start):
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


def _verb(value: str, scope: tuple[str, ...], strings: FileStrings) -> str | None:
    """The method *value* names: a verb, a hole of *scope*, ``""`` for none, ``None`` unread."""
    if value in _NOT_PASSED:
        return ""
    if (choice := _METHOD_CHOICE_RE.fullmatch(value)) and choice.group("param") in scope:
        return f"${{{choice.group('param')}.{choice.group('key')}||{choice.group('default').upper()}}}"
    if _MEMBER_NAME_RE.fullmatch(value) and value.split(".")[0].strip() in scope:
        return "${" + re.sub(r"\s+", "", value) + "}"
    verb = method_from_argument(value) or method_from_argument(f"'{strings.text(value)}'")
    return verb.upper() if verb else None


def _method(
    options: str,
    scope: tuple[str, ...],
    strings: FileStrings,
    local: Local,
    key: str = "method",
    hops: int = 4,
) -> str | None:
    """The method that entry *key* of the request *options* names, as :func:`_verb` gives it.

    Entries are read in order, as they are at run time: a spread of a parameter
    (``{ method: 'POST', ...options }``) is the caller's method where it names one.
    """
    options = options.strip()
    if hops == 0:
        return None  # objects spread into each other, further than any seen
    if _MEMBER_NAME_RE.fullmatch(options) and options not in scope:
        name = options
        options = local(name) or name
        local = _without(name, local)  # a name set from itself is followed once
    options = TS_CAST_RE.sub("", options).strip()
    if options in _NOT_PASSED:
        return ""
    if options in scope:
        return f"${{{options}.{key}?}}"  # a config object the caller passes
    if not options.startswith("{"):
        # `cond ? { next } : { cache }`: what both name, or neither
        objects = _written_out(options) or []
        each = {_method(o, scope, strings, local, key, hops - 1) for o in objects}
        each |= {""} if len(objects) == 1 else set()
        return each.pop() if len(each) == 1 else None
    found: str | None = ""
    for entry in split_top_level(options[1:-1], ","):
        entry = BRACKETED_KEY_RE.sub(r"\1", COMMENTS_RE.sub("", entry, count=1).strip())
        if entry.startswith("..."):
            spread = _spread_value(entry[3:])
            if spread in scope or local(spread) is not None:
                found = _overridden(found, _method(spread, scope, strings, local, key, hops - 1))
            elif _may_set(spread, key, scope) or any(
                re.search(rf"\b{key}\b", local(word) or "") for word in _WORD_RE.findall(spread)
            ):
                found = None  # Ceiling: any other spread (shared defaults) is taken to name none.
        elif (named := _ENTRY_RE.fullmatch(entry)) is not None and named.group("key") == key:
            value = TS_CAST_RE.sub("", named.group("value") or key).strip()
            held = local(value) if _WORD_RE.fullmatch(value) and value not in scope else None
            found = _verb(held or value, scope, strings)
    return found


def _without(name: str, local: Local) -> Local:
    return lambda other: None if other == name else local(other)


_LONGEST_SPREAD = 10_000
_CONDITION_MARK_RE = re.compile(
    r"""'(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*"|\|\||&&|\?\?|\?\.|[?:()\[\]{}]"""
)


def _outer_marks(text: str) -> Iterator[tuple[str, int]]:
    """Each operator and opening bracket of *text* outside its brackets, with its offset."""
    depth = 0
    for m in _CONDITION_MARK_RE.finditer(text):
        mark = m.group()
        if mark in ")]}":
            depth -= 1
            continue
        if depth == 0:
            yield mark, m.start()
        if mark in "([{":
            depth += 1


def _conditional_object(spread: str) -> tuple[str, int] | None:
    """The operator and brace of ``cond && {`` or ``cond ? {``, for a condition with no choice of its own."""
    if len(spread) > _LONGEST_SPREAD:
        return None
    operator = ""
    for mark, at in _outer_marks(spread):
        if mark == "{":
            return (operator, at) if operator and "`" not in spread[:at] else None
        if mark in ("||", "??", ":") or (mark == "?" and operator == "?"):
            return None
        if mark in ("&&", "?"):
            operator = mark
    return None


def _written_out(spread: str) -> list[str] | None:
    """The objects ``cond && { .. }`` or ``cond ? { .. } : { .. }`` may spread, else ``None``."""
    head = _conditional_object(spread)
    if head is None:
        return None
    operator, brace = head
    end = _close(spread, brace)
    rest = spread[end + 1 :].strip()
    if end < 0 or (operator == "&&") != (not rest):
        return None
    objects = [spread[brace : end + 1]]
    if rest:
        other = rest.removeprefix(":").strip()
        if other not in ("undefined", "null"):
            if not other.startswith("{") or _close(other, 0) != len(other) - 1:
                return None
            objects.append(other)
    return objects


def _may_set(spread: str, key: str, scope: tuple[str, ...]) -> bool:
    """Whether *spread* names *key*, or a parameter that may hold it (``options.init``).

    An object written out sets the entries it shows, so in
    ``...(body && { body: JSON.stringify(body) })`` no parameter gives a method.
    """
    names = {key, *scope}
    objects = _written_out(spread)
    if objects is None:
        return any(word in names for word in _WORD_RE.findall(spread))
    for entry in (e.strip() for o in objects for e in split_top_level(o[1:-1], ",")):
        named = _ENTRY_RE.fullmatch(entry)
        if named is not None:
            if named.group("key") == key:
                return True
        elif any(word in names for word in _WORD_RE.findall(entry)):
            return True
    return False


def _spread_value(text: str) -> str:
    """What ``...(options || {})`` and its casts and comments spread: ``options``."""
    text = re.sub(r"[ \t]{2,}", " ", COMMENTS_RE.sub("", text, count=1)).strip()
    text = TS_CAST_RE.sub("", _TRAILING_COMMENT_RE.sub("", text)).strip()
    if text.startswith("(") and match_paren(text, 0) == len(text) - 1:
        return _spread_value(text[1:-1])
    value, *rest = fallback_operands(text)
    return value.rstrip("!").strip() if all(r == "{}" for r in rest) else text


def _overridden(method: str | None, by: str | None) -> str | None:
    """*method* where *by*, written after it, names none."""
    if by == "":
        return method
    if by is None or method is None:
        return None
    hole = _METHOD_HOLE_RE.fullmatch(by)
    if hole is None or not hole.group("whole") or not method:
        return by
    # What two callers' objects may each name is not one hole.
    return f"{by[:-2]}||{method}}}" if not method.startswith("${") else None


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
    wrapper: Wrapper, args: list[str], scope: tuple[str, ...], strings: FileStrings, local: Local
) -> _Request | None:
    """``(method, url, lead)`` a call passing *args* to *wrapper* makes, in terms of *scope*.

    *lead* is the text the caller's path argument gave. A parameter of *scope*
    (the function holding the call) stays a hole, so a wrapper built on
    another reads as one. *local* gives the value of a local name. ``None`` when
    the argument the path starts with is not readable; the method alone is ``None``
    when the argument it comes from is not.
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
    return _passed_method(wrapper, args, scope, strings, local), url, lead


def _passed_method(
    wrapper: Wrapper, args: list[str], scope: tuple[str, ...], strings: FileStrings, local: Local
) -> str | None:
    """The method *wrapper* requests with when called with *args*, ``None`` when unread."""
    if (assumed := _ASSUMED_RE.fullmatch(wrapper.method)) is not None:
        return _assumed_for(assumed, wrapper, args, scope, strings, local)
    hole = _METHOD_HOLE_RE.fullmatch(wrapper.method)
    if hole is None or hole.group("param") not in wrapper.params:
        return wrapper.method
    index = wrapper.params.index(hole.group("param"))
    arg = args[index].strip() if index < len(args) else ""
    key = hole.group("key")
    passed = _method(arg, scope, strings, local, key) if key else _verb(arg, scope, strings)
    return _overridden(hole.group("default") or "", passed)


def _is_whole_hole(method: str) -> bool:
    """Whether *method* is what a parameter passed on whole may hold, or not."""
    hole = _METHOD_HOLE_RE.fullmatch(method)
    return hole is not None and hole.group("whole") is not None


def _all_read(passed: list[str], read: list[str | None]) -> bool:
    """Whether the options *passed* show all the methods they hold, as *read* from them."""
    if None in read:
        return False
    # `{ init: { method: 'POST' } }` may still reach the request
    return not any(not m and METHOD_ENTRY_RE.search(a) for a, m in zip(passed, read, strict=True))


def _own_method(holes: list[str], how: str, verb: str) -> str | None:
    """The method of a call that hands on options naming *holes*.

    The enclosing function's own options are for its callers to say: any of several.
    """
    own = [_METHOD_HOLE_RE.fullmatch(m) for m in holes]
    if all(m is not None and m.group("whole") for m in own):
        return f"?{','.join(m.group('param') for m in own if m)}{how}{verb}"
    return holes[0] if len(holes) == 1 else None


def _assumed_for(
    assumed: re.Match[str],
    wrapper: Wrapper,
    args: list[str],
    scope: tuple[str, ...],
    strings: FileStrings,
    local: Local,
) -> str | None:
    """The method a call passing *args* makes through a *wrapper* whose method is *assumed*."""
    names, verb = assumed.group("params").split(","), assumed.group("verb") or ""
    passed = [arg for param, arg in zip(wrapper.params, args, strict=False) if param in names]
    read = [_method(arg, scope, strings, local) for arg in passed]
    # Options are merged in order, so the last to name a method says it.
    if said := next((m for m in reversed(read) if m and not _is_whole_hole(m)), None):
        return said
    settled = _all_read(passed, read)
    named = assumed.group("how") == "||"
    if (settled or named) and (holes := [m for m in read if m and verb]):
        return _own_method(holes, assumed.group("how"), verb)
    return verb or None if settled or named else None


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
    #: Where a function requests the path its own caller passed: no call of a route.
    passed_on: set[int] = field(default_factory=set)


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
    for offset, callee, args in file.body_calls[fn.body_start]:
        if callee in file.wrappers and callee != _qualified(fn):
            request = _layered_request(file, fn, callee, args, local)
        else:
            request = _sink_request(file, fn, callee, args, local)
        if request is not None:
            out.append(request)
            if _is_callers_path(request):
                file.passed_on.add(offset)
    return out


def _is_callers_path(request: _Request) -> bool:
    """Whether *request*'s path is its caller's (``/api/v1${path}``, ``${resource}/${id}``).

    With a segment of its own beside the one passed it is a route:
    ``${base}/users``, ``/api/users/${id}``.
    """
    _method, url, lead = request
    if lead is None:
        return False
    before, hole, after = url.partition("${" + lead + "}")
    if not hole:
        return False
    own = _BASE_ONLY_RE.sub("", before, count=1)
    if _HOLE_RE.sub("", after.partition("?")[0]).partition("/")[2]:
        return bool(own) and not own.endswith("/")
    return not own.endswith("/") or candidate_http_path(own) == "/"


def _layered_request(
    file: _File, fn: _Function, callee: str, args: list[str], local: dict[str, str]
) -> _Request | None:
    """The request a call to another wrapper makes, its lead one of *fn*'s parameters or none."""
    via = substitute(file.wrappers[callee], args, fn.params, file.strings, local.get)
    return (via[0], via[1], _scope_lead(via[2], fn.params)) if via is not None else None


def _sink_request(
    file: _File, fn: _Function, callee: str, args: list[str], local: dict[str, str]
) -> _Request | None:
    """The request a ``fetch`` or client-verb call makes, else ``None``."""
    receiver, _, verb = callee.rpartition(".")
    if not args or not (callee == "fetch" or (receiver in file.clients and verb in _VERBS)):
        return None
    url = _value(args[0], fn.params, file.strings)
    if url is None:
        return None
    if callee == "fetch":
        method = _method(args[1] if len(args) > 1 else "", fn.params, file.strings, local.get)
    else:
        method = "DELETE" if verb == "del" else verb.upper()
    return method, url, _written_lead(args[0], fn.params)


def _written_lead(arg: str, params: tuple[str, ...]) -> str | None:
    """The parameter the URL *arg* starts its path with, read off the expression as written."""
    raw = _value(arg, params, FileStrings("", JS_SYNTAX))
    hole = _first_param_hole(raw, params) if raw is not None else None
    return _hole_name(hole) if hole is not None else None


_REST_RE = re.compile(
    r"\b(?:const|let|var)\s*\{(?P<taken>(?:[^{}]|\{[^{}]*\}){0,2000}?)\.\.\.\s*(?P<rest>[A-Za-z_$][\w$]*)\s*\}"
    r"\s*(?::[^=;\n]{1,200})?=\s*(?P<source>[A-Za-z_$][\w$]*)"
)
_LOCAL_OBJECT_RE = re.compile(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=;\n]{1,200})?=\s*\{")
_LOCAL_CHOICE_RE = re.compile(
    r"\bconst\s+([A-Za-z_$][\w$]*)\s*(?::[^=;\n]{1,200})?=\s*(?=\(?\s*[A-Za-z_$][\w$]*\s*\??\.)"
)
# `init = `, `init.method = `, `init["method"] = ` and `Object.assign(init, `.
_CHANGED_RE = re.compile(
    r"(?<![\w$.])(?:([A-Za-z_$][\w$]*)\s*(?:\.\s*method\s*|\[[^\[\]\n]{0,200}\]\s*)?=(?![=>])"
    r"|Object\s*\.\s*assign\s*\(\s*([A-Za-z_$][\w$]*)\s*,)"
)


def _locals(file: _File, fn: _Function) -> dict[str, str]:
    """``{name: object literal}`` for each `const name = {...}` in *fn*'s body, a method chosen
    there (``const method = options.method ?? 'GET'``) as written, and what a destructuring
    leaves over (``const { auth, ...rest } = options``) as the name it is taken from.
    One that is set again, or may be given a method, holds no object to read."""
    out: dict[str, str] = {}
    declared: set[int] = set()
    for m in _LOCAL_OBJECT_RE.finditer(file.code, fn.body_start, fn.body_end):
        declared.add(m.start(1))
        brace = m.end() - 1
        close = match_paren(file.content, brace, closer="}")
        if close > 0:
            out[m.group(1)] = file.content[brace : close + 1]
    for m in _LOCAL_CHOICE_RE.finditer(file.code, fn.body_start, fn.body_end):
        value = file.content[m.end() : _expression_end(file.code, m.end())].strip()
        if _METHOD_CHOICE_RE.fullmatch(value):
            declared.add(m.start(1))
            out[m.group(1)] = value
    for m in _REST_RE.finditer(file.code, fn.body_start, fn.body_end):
        declared.add(m.start("rest"))
        names = (_WORD_RE.match(entry.strip()) for entry in split_top_level(m.group("taken"), ","))
        taken = any(name is not None and name.group() == "method" for name in names)
        out[m.group("rest")] = "{}" if taken else m.group("source")
    for m in _CHANGED_RE.finditer(file.code, fn.body_start, fn.body_end):
        name = m.group(1) or m.group(2)
        if name in out and m.start(1) not in declared and _may_give_method(file.content, m):
            out[name] = "?"
    return out


def _may_give_method(content: str, change: re.Match[str]) -> bool:
    """Whether a change :data:`_CHANGED_RE` found may set a method: ``init["body"] = `` does not."""
    if change.group(2):  # `Object.assign(init, { headers })`
        close = match_paren(content, content.index("(", change.start()))
        given = split_top_level(content[change.end() : close], ",") if close > 0 else [""]
        entries = [e.strip() for g in given for e in split_top_level(g.strip()[1:-1], ",")]
        return not all(g.strip().startswith("{") for g in given) or any(
            (named := _ENTRY_RE.fullmatch(e)) is None or named.group("key") == "method"
            for e in entries
            if e
        )
    key = re.search(r"""\[\s*(['"])(.*?)\1\s*\]""", content[change.start() : change.end()])
    return key is None or key.group(2) == "method"


def _qualified(fn: _Function) -> str:
    return f"{fn.owner}.{fn.name}" if fn.owner else fn.name


def _derive_wrappers(ctx: ScanContext, file: _File) -> None:
    """Add each function whose one request starts its path with a parameter, layer by layer."""
    for _ in range(3):  # a layer per round: fetch, then `request`, then `ApiService.post`
        added = False
        for fn in file.functions:
            name = _qualified(fn)
            if name in file.wrappers:
                continue
            found = {(m, url, lead) for m, url, lead in _requests(file, fn) if lead is not None}
            method, url, lead = found.pop() if len(found) == 1 else (None, "", None)
            if lead is not None:
                method = _assumed_method(file, fn) if method is None else method
                named = method_from_callee(fn.name, default="")
                if named and method.startswith("?"):  # `apiGet = (url, o) => request(url, o)`
                    method = method.replace("??GET", f"||{named}")
                file.wrappers[name] = Wrapper(fn.params, method, url, lead)
                added = True
        if not added:
            return


_OPTIONS_NAME_RE = re.compile(r"(?:[\w$]*(?:options|init|config)|opts|params|o)$", re.IGNORECASE)
METHOD_ENTRY_RE = re.compile(
    r"""\bmethod['"]?\s*:\s*['"`](?:get|post|put|patch|delete|head)\b""", re.IGNORECASE
)
# `{ method: x }`, `{ method }`, `init.method = x`, `init['method'] = x`.
_METHOD_SET_RE = re.compile(
    r"""(?<![\w$.])(['"]?)method\1\s*:|[{,]\s*(?P<short>method)\s*(?=[,}])"""
    r"""|(?P<into>[\w$]+)\s*(?:\.\s*method|\[\s*(['"])method\4\s*\])\s*=(?!=)"""
)
# `const method = options.method ?? 'GET'`, `const { method = 'GET', body } = options`.
_LOCAL_METHOD_RE = re.compile(
    r"\b(?:const|let|var)\s+(?:method\s*(?::[^=;\n]{1,200})?=(?P<value>[^;\n]+)"
    r"|\{(?:[^{}]*,)?\s*method\s*(?:=(?P<default>[^,{}]+))?(?:,[^{}]*)?\}\s*(?::[^=;\n]{1,200})?=\s*(?P<source>[\w$]+))"
)
_SET_AGAIN_RE = re.compile(r"(?<![\w$.])method\s*=(?![=>])")
_VERB_LITERAL_RE = re.compile(r"""(['"`])(get|post|put|patch|delete|head)\1""", re.IGNORECASE)
_METHOD_NOISE_RE = re.compile(r"\.\s*to(?:Upper|Lower)Case\s*\(\s*\)|\|\||\?\?|[()\s!]")


def _named_method(text: str, body: str, into: str = "") -> tuple[str, set[str]] | None:
    """``(source, verbs)`` of the method expression *text*: the name it takes a ``.method`` of,
    ``""`` for none, and the verbs written beside it. ``None`` for any other expression, a
    condition included. *into* is the object it is set on, whose own method is no source."""
    verbs = {m.group(2).upper() for m in _VERB_LITERAL_RE.finditer(text)}
    rest = _VERB_LITERAL_RE.sub("", TS_CAST_RE.sub("", text)).replace("?.", ".")
    rest = _METHOD_NOISE_RE.sub("", rest).rstrip(",;")
    if rest == "method":
        found = list(_LOCAL_METHOD_RE.finditer(body))
        local = found[0] if len(found) == 1 else None
        if local is None or _SET_AGAIN_RE.search(body.replace(local.group(), "")):
            return None
        if local.group("source"):
            text, rest = local.group("default") or "", f"{local.group('source')}.method"
            verbs |= {m.group(2).upper() for m in _VERB_LITERAL_RE.finditer(text)}
        else:
            deeper = _named_method(local.group("value"), body.replace(local.group(), ""))
            return (deeper[0], deeper[1] | verbs) if deeper is not None else None
    source, _, key = rest.partition(".")
    if rest and (key != "method" or not _WORD_RE.fullmatch(source)):
        return None
    return ("" if source == into else source), verbs


def _is_outright(code: str, fn: _Function, at: int) -> bool:
    """Whether the statement at *at* runs whenever *fn* does: in no block, after no ``if (..)``."""
    before = code[fn.body_start : at]
    return before.count("{") == before.count("}") and not re.split(r"[;{}\n]", before)[-1].strip()


def _methods_set(file: _File, fn: _Function) -> Iterator[tuple[re.Match[str], str]]:
    """Each place the body of *fn* gives a ``method``, with the value it gives."""
    for m in _METHOD_SET_RE.finditer(file.content, fn.body_start, fn.body_end):
        if not m.group(1) and m.group(4) is None and "method" not in file.code[m.start() : m.end()]:
            continue  # the text of a log line
        if m.group("short"):
            yield m, "method"
            continue
        value = file.content[m.end() : _expression_end(file.code, m.end())].strip()
        value = value.split("\n")[0] if m.group("into") else value
        if value != "string":  # a type
            yield m, value


_URL_TEXT_RE = re.compile(r"\$\{[^{}]*\}|URLSearchParams\([^()]*\)")


def _options_among(params: list[str], body: str) -> list[str]:
    """Those of *params* that may carry a method: an options name the *body* hands on whole."""
    named = [p for p in params if _OPTIONS_NAME_RE.match(p)]
    rest = _URL_TEXT_RE.sub("", body)  # `${qs(params)}` is the query
    # `config.timeout` is a field of its own, `config.init` may hold the method.
    field = r"(?![\w$])(?!\??\.(?!method\b|\w*(?i:options|init|config)\b)\w)"
    handed = [p for p in named if re.search(rf"(?<![\w$]){re.escape(p)}{field}", rest)] or named
    # `params` beside a real `options` is the query too.
    return [p for p in handed if p not in ("params", "o")] or handed


def _assumption(options: list[str], defaults: set[str], named: str) -> str:
    """What to assume of a body that takes its method from *options*, empty for nothing."""
    if len(defaults) > 1:
        return ""
    if not options:
        return named
    default = next(iter(defaults), named) or "GET"
    return f"?{','.join(dict.fromkeys(options))}{'||' if default == named else '??'}{default}"


def _assumed_method(file: _File, fn: _Function) -> str:
    """The method of a wrapper whose request does not show it, read from the rest of its body.

    The caller's, where the body takes it from the options (``const { method = 'GET' } = options``)
    or only hands them on (``withAuth(options)``), over the verb the wrapper's name holds
    (``apiPost``). No default where the body sets one of its own that does not agree, and no parameter
    either where it sets a verb whatever the caller passes. Written as :data:`_ASSUMED_RE` reads it.
    """
    named = method_from_callee(fn.name, default="")
    body = file.content[fn.body_start : fn.body_end]
    used = [p for p in fn.params if re.search(rf"(?:(?<![\w$.])|(?<=\.{{3}})){re.escape(p)}(?![\w$])", body)]
    unread = "?" + ",".join(used)
    options = _options_among(used, body)
    defaults: set[str] = set()
    for m, value in _methods_set(file, fn):
        read = _named_method(value, body, m.group("into") or "")
        if read is None:
            return unread
        source, verbs = read
        if source in fn.params:
            options.append(source)
            defaults |= verbs
        elif verbs if source else not verbs <= {"GET", named}:
            return "?" if m.group("into") and _is_outright(file.code, fn, m.start()) else unread
    return _assumption(options, defaults, named) or unread


def _module_path(rel_path: str) -> str:
    path = JS_EXTENSION_RE.sub("", rel_path)
    return path.removesuffix("/index") if path.endswith("/index") else path


def _imported_module(ctx: ScanContext, spec: str) -> str | None:
    found = ctx.imports(ctx.rel_path, spec) if ctx.imports is not None else None
    return _module_path(found) if found else None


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


def imported_constants(ctx: ScanContext) -> dict[str, str]:
    """``local name -> text`` of each URL constant or setting *ctx* imports from the repo.

    A setting is kept, as the base of the calls built on it; :mod:`.js_constants` refuses
    one, since a prefix read wrongly would move every route of an app.
    """
    if _ANY not in ctx.mounts:
        return {}
    found = {n: t for n, key in _import_keys(ctx) if (t := _imported_constant(ctx.mounts, key))}
    # A name the file also gives to a parameter or a local may mean that one.
    bound = js_bound_names(mask_source(ctx.content, ctx.suffix, strings=True)) if found else ()
    return {n: t for n, t in found.items() if n not in bound}


def _imported(ctx: ScanContext, strings: FileStrings) -> dict[str, Wrapper]:
    """Wrappers this file imports, keyed as it calls them; imported constants settled into *strings*."""
    if _ANY not in ctx.mounts:
        return {}
    strings.settled.update(imported_constants(ctx))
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
    file = _File(ctx.uncommented, code, strings, clients, _functions(code), wrappers)
    if sinks or wrappers:
        imported = set(wrappers)
        _derive_wrappers(ctx, file)
        for name in wrappers.keys() - imported:
            wrappers[name] = _on_own_base(ctx, strings, wrappers[name])
    return file


def _on_own_base(ctx: ScanContext, strings: FileStrings, wrapper: Wrapper) -> Wrapper:
    """*wrapper* with the path of the constant its template starts with
    (``const API = `${HOST}/api/v1` ``) written out.

    The constant's name stays the base, as :func:`..strings.url_on_base` keeps it, unless
    the host is imported: then its own name does, for :func:`_settled_bases` to read. One
    the file computes (``configured.replace(...)``) is dropped: its name says nothing of
    where the call goes, and would read as another host's.
    """
    first = _HOLE_RE.match(wrapper.template)
    if first is None or first.group(2) or first.group(1) in wrapper.params:
        return wrapper
    if first.group(1) not in strings.constants and re.search(
        rf"^(?:export\s+)?(?:const|let|var)\s+{re.escape(first.group(1))}\b",
        ctx.content,
        re.MULTILINE,
    ):
        return replace(wrapper, template=wrapper.template[first.end() :])
    held = base_with_path(first.group(1), JS_SYNTAX, strings.constants, ctx.content)
    if held is None:
        return wrapper
    imported = any(held["host"] == "${" + local + "}" for local, _ in _import_keys(ctx))
    base = held["host"] if imported else held["literal"] or first.group()
    return replace(wrapper, template=base + held["path"] + wrapper.template[first.end() :])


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
    """The text an exported constant holds; an environment read gives its literal fallback.

    A fallback on a public host is what runs where nobody sets the variable, so
    the variable stays the base and only the fallback's path is put after it.
    A lone ``/`` says no more than that the calls go to the page's own host, so
    it is not kept.
    """
    text = strings.text(expr)
    if text is not None:
        return text if "${" not in text and text != "/" else None
    fallback = _ENV_FALLBACK_RE.match(expr.strip())
    text = strings.text(fallback.group("value")) if fallback else None
    if text is None or "${" in text or text == "/":
        return None
    setting = setting_text(fallback_operands(expr)[0])
    host = absolute_host(text)
    if setting is None or host is None or host in LOCALHOST_HOSTS:
        return text
    path = extract_path_from_url(text)
    return setting + path if text.endswith(path) else setting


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


_ASSIGNED_RE = re.compile(
    r"(?<![\w$.])(?:([A-Za-z_$][\w$]*)\s*(?:[-+*/]|\|\||&&|\?\?)?|\[([^\[\]\n]{1,200})\]\s*)=(?![=>])"
)


def _assigned_at(code: str) -> defaultdict[str, list[int]]:
    """Where the masked *code* gives each name a value, one written ``[a, b] = ..`` included."""
    out: defaultdict[str, list[int]] = defaultdict(list)
    for m in _ASSIGNED_RE.finditer(code):
        for name in [m.group(1)] if m.group(1) else _WORD_RE.findall(m.group(2)):
            out[name].append(m.start())
    return out


def _exported_declarations(content: str, code: str) -> Iterator[tuple[str, str]]:
    """``(name, value)`` of each ``export const``, and of a ``let`` or ``var`` never set again."""
    assigned: defaultdict[str, list[int]] | None = None  # read for the first `let` or `var`
    for m in _EXPORT_CONST_RE.finditer(content):
        name = m.group("name")
        if not re.search(r"\bconst\b", m.group(0)):
            assigned = _assigned_at(code) if assigned is None else assigned
            if any(at != m.start("name") for at in assigned[name]):
                continue
        yield name, content[m.end() : _expression_end(code, m.end())]


def _base_text(expr: str | None, strings: FileStrings) -> str | None:
    """The URL constant or setting (``${process.env.API}``) *expr* holds, else ``None``."""
    text = expr and (_exported_constant(expr, strings) or setting_text(expr))
    return text if text and is_rooted_url(text) else None


def _constant_mounts(ctx: ScanContext, module: str, code: str) -> dict[str, str]:
    """Exported URL constants, settings and re-exports as mount entries."""
    strings = FileStrings(ctx.content, JS_SYNTAX)
    exported = dict(_exported_declarations(ctx.content, code))
    out: dict[str, str] = {}
    for name, (local, spec) in _clause_exports(ctx).items():
        if spec is None:
            exported[name] = strings.constants.get(local) or ""
        elif (target := _imported_module(ctx, spec)) is not None:
            out[f"{_REEXPORT_KEY}{module}:{name}"] = f"{target}:{local}"
    for name, expr in exported.items():
        if (text := _base_text(expr, strings)) is not None:
            out[f"{_CONSTANT_KEY}{module}:{name}"] = text
    return out


def _clause_exports(ctx: ScanContext) -> dict[str, tuple[str, str | None]]:
    """What ``export { a as b } from './c'`` names: ``{b: (a, './c')}``."""
    if _EXPORT_CLAUSE_RE.search(ctx.content) is None:
        return {}
    return _exported_locals(mask_source(ctx.content, ctx.suffix), commonjs=False)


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


@dataclass
class ThinCalls:
    """What this reader makes of a file: the contracts, and the calls it answers for.

    ``answered`` holds where each such call starts and where its last name does
    (``api.get(``), a call that names no route or whose method is unread
    included, so no other reader guesses at it. ``requests`` holds each method
    and URL of those that made a contract, by where the call starts.
    """

    contracts: list[Contract] = field(default_factory=list)
    answered: set[int] = field(default_factory=set)
    requests: dict[int, list[tuple[str, str]]] = field(default_factory=dict)


def thin_wrapper_calls(ctx: ScanContext) -> ThinCalls:
    """The calls to the thin wrappers this file defines or imports, and the wrappers' own."""
    out = ThinCalls()
    sinks = _has_sink(ctx)
    if not sinks and not _imports_wrapper(ctx):
        return out
    file = _read(ctx, sinks)
    out.answered |= file.passed_on
    if not file.wrappers:
        return out
    heads = {fn.head for fn in file.functions}
    for offset, callee, args in _calls(file, 0, len(file.code)):
        if offset in heads or ctx.in_comment(offset):
            continue
        if callee in file.wrappers:
            _read_call(ctx, file, offset, callee, args, out)
    return out


def _settled_method(method: str, url: str, lead: str | None, scope: tuple[str, ...]) -> str | None:
    """The verb of a call making this request, or None for a layer passing its own parameters on."""
    if (assumed := _ASSUMED_RE.fullmatch(method)) is not None:
        method = assumed.group("verb") or ""  # what the enclosing function's callers may change
    hole = _METHOD_HOLE_RE.fullmatch(method)
    if hole and not (hole.group("whole") or hole.group("default")):
        return None
    if _is_callers_path((method, url, _scope_lead(lead, scope))):
        return None  # its callers are the calls
    if hole:  # a route of its own, whose caller may pass more options
        method = hole.group("default") or ""
    return method or "GET"


def _read_call(
    ctx: ScanContext, file: _File, offset: int, callee: str, args: list[str], out: ThinCalls
) -> None:
    """Add one call to a wrapper to *out*; a layer passing its path on makes no contract."""
    scope = _enclosing_params(file, offset)
    if callee.split(".")[0] in scope:
        return  # a parameter of the same name, not the wrapper
    local = partial(js_local_value, ctx.content, pos=offset)
    request = substitute(file.wrappers[callee], args, scope, file.strings, local)
    if request is None:
        return
    owner, _, name = callee.rpartition(".")
    out.answered |= {offset, file.code.index(name, offset + len(owner))}
    method, url, lead = request
    methods = [method] if method is not None else _either(ctx, file.wrappers[callee], args, offset)
    if not methods:
        ctx.note_unread_verb(offset)
    for named in methods:
        settled = _settled_method(named, url, lead, scope)
        if not is_rooted_url(url):
            return  # a relative path on a base this file does not show
        if settled is None:
            if not _is_callers_path((named, url, _scope_lead(lead, scope))):
                ctx.note_unread_verb(offset)  # its own route, with the verb a caller gives
            return
        contract = build_consumer_contract(
            ctx,
            method=settled,
            url=url,
            client=callee,
            line=line_at(ctx.content, offset),
            origin=ContractOrigin.TYPED_CLIENT,
            offset=offset,
        )
        if contract is not None:
            out.contracts.append(contract)
            out.requests.setdefault(offset, []).append((settled, url))


def _either(ctx: ScanContext, wrapper: Wrapper, args: list[str], offset: int) -> list[str]:
    """Both methods of a call that chooses one (``{ method: on ? 'PUT' : 'DELETE' }``), or none."""
    hole = _METHOD_HOLE_RE.fullmatch(wrapper.method)
    if hole is None or hole.group("param") not in wrapper.params:
        return []
    index = wrapper.params.index(hole.group("param"))
    passed = args[index : index + 1]
    if hole.group("key") not in (None, "method"):
        return []
    entries = option_entries(written_options(ctx.content, passed, offset))
    for entry in map(str.strip, reversed(entries)):
        if entry.startswith("..."):
            spread = written_options(ctx.content, [entry[3:]], offset)[0]
            if spread.startswith("{") and "method" not in spread and "..." not in spread:
                continue
            return []  # written after the method, so it may hold another
        named = _ENTRY_RE.fullmatch(BRACKETED_KEY_RE.sub(r"\1", entry))
        if named is not None and named.group("key") == "method":
            break
    if not passed:
        return []
    if hole.group("key"):
        found = options_methods(ctx.content, passed, offset)
    else:
        found = verbs_of(ctx.content, passed[0], offset)
    return [m for m in found if m]


def _enclosing_params(file: _File, offset: int) -> tuple[str, ...]:
    """The parameters of every function holding *offset*."""
    return tuple(
        p for fn in file.functions if fn.body_start <= offset < fn.body_end for p in fn.params
    )


__all__ = ["ThinCalls", "Wrapper", "imported_constants", "substitute", "thin_wrapper_calls", "thin_wrapper_mounts"]
