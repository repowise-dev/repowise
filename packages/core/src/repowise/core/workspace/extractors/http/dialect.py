"""The shared HTTP contract builders.

Every HTTP dialect (see :mod:`..dialect` for the protocol) turns raw matches
into :class:`Contract` instances via the two builders here, so every dialect
emits identically-shaped providers/consumers and the normalization rules live
in one place.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from typing import TYPE_CHECKING

from repowise.core.workspace.origins import HANDLER_WRAPS_KEY, ContractOrigin

from ..dialect import build_contract
from ..langs import JS_TS
from ..strings import js_first_parameter_scope
from .js_prefix_calls import settle_prefix_call
from .paths import (
    PREFIX_ADDS_PATH,
    PREFIX_CALL,
    UNREAD_PREFIX_KEY,
    absolute_host,
    consumer_meta,
    extract_path_from_url,
    flatten_interpolations,
    host_prefix,
    is_call,
    is_opaque_url,
    is_unusable_consumer_path,
    names_a_target,
    normalize_http_path,
    strip_leading_base_expr,
    strip_trailing_query_expr,
    trailing_glued_name,
)

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext

# Regex fragments for the HTTP method verbs, shared by every dialect's patterns.
METHODS = r"get|post|put|delete|patch"
METHODS_UPPER = r"GET|POST|PUT|DELETE|PATCH"

_VERB_TOKENS = frozenset(METHODS.split("|"))

# A base ending in ``/`` before a path starting with one; a URL inside the path keeps its ``://``.
_DOUBLED_SLASH_RE = re.compile(r"(?<!:)/{2,}")

# Identifier tokens, splitting camelCase and acronym runs: ``apiJSONPost`` ->
# ``api``, ``JSON``, ``Post``.
_CAMEL_TOKEN_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+")


def method_from_callee(callee: str, default: str = "GET") -> str:
    """Read the HTTP verb a wrapper's *name* encodes, else *default*.

    ``apiPost`` -> ``POST``, ``apiDelete`` -> ``DELETE``. A leading verb wins
    outright so ``getPostById`` stays ``GET``; failing that, a single verb token
    names the method, and anything more ambiguous falls back rather than guess.
    """
    tokens = [t.lower() for t in _CAMEL_TOKEN_RE.findall(callee)]
    if tokens and tokens[0] in _VERB_TOKENS:
        return tokens[0].upper()
    verbs = [t for t in tokens if t in _VERB_TOKENS]
    return verbs[0].upper() if len(verbs) == 1 else default


def nearest_prefix(mappings: list[tuple[int, str]], pos: int) -> str:
    """Return the prefix of the nearest class mapping declared before *pos*.

    *mappings* is ``(start_offset, prefix)`` in ascending offset order (as
    produced by :func:`re.finditer`). Used by frameworks where a class-level
    route prefix (`@RequestMapping` / `[Route(...)]`) stitches onto each
    method-level route below it.
    """
    prefix = ""
    for cls_pos, cls_prefix in mappings:
        if cls_pos < pos:
            prefix = cls_prefix
        else:
            break
    return prefix


def build_provider_contract(
    ctx: ScanContext,
    *,
    method: str,
    path_raw: str,
    framework: str,
    line: int | None = None,
    origin: ContractOrigin = ContractOrigin.ROUTE_REGISTRATION,
    handler: str | None = None,
    handler_lines: tuple[int, int] | None = None,
    handler_wraps: tuple[str, ...] = (),
) -> Contract | None:
    """Build a provider contract, or ``None`` if the path is unusable.

    An empty path is dropped: with no prefix to stitch onto, nothing was
    declared. A root route spelled ``/`` is kept; a service whose whole API is
    ``POST /`` serves it there, and a base path applied later (a Spring
    context-path) turns it into ``/accounts``.

    *handler* is the expression the registration names, for frameworks that
    declare a route away from its handler (an ASP.NET minimal API). It is what
    lets :func:`.contracts.bind_symbol_ids` reach the handler rather than the
    registration site; without it the line lookup binds to ``Program.cs``.

    *handler_lines* are the first and last line of a handler written inside the
    registration. It has no symbol, so its lines are what a reader joins calls on.

    *handler_wraps* are the names handed to a handler that is a call
    (``adminOnly(users.list)``), see :mod:`.wrapped`.
    """
    if not path_raw.strip():
        return None
    norm_path = normalize_http_path(path_raw)

    return build_contract(
        ctx,
        contract_id=f"http::{method}::{norm_path}",
        contract_type="http",
        role="provider",
        symbol_name=f"{framework}:{method} {path_raw}",
        origin=origin,
        line=line,
        meta={
            "method": method,
            "path": norm_path,
            "framework": framework,
            **({"handler": handler} if handler else {}),
            **({"handler_lines": list(handler_lines)} if handler_lines else {}),
            **({HANDLER_WRAPS_KEY: list(handler_wraps)} if handler_wraps else {}),
        },
    )


#: What opens a route segment past itself, in any framework's spelling:
#: ``{rest:path}``, ``<path:rest>``, ``[...slug]``, ``*rest``, ``.+``.
_OPEN_SEGMENT_RE = re.compile(r"\*|\.\.\.|\.\+|:path\b|<path:|(?:^|/)\$(?:/|$)")


def open_route_head(contract: Contract) -> list[str] | None:
    """The fixed segments of a route that also serves paths below them, else ``None``.

    The contract id reads a catch-all as one ``{param}``, so this asks the path as
    its source writes it, which the contract keeps in its name. Next.js writes it
    in the file's own path.
    """
    written = contract.symbol_name.partition(" ")[2]
    whole = _route_segments(contract.contract_id.split("::", 2)[2])
    found = _OPEN_SEGMENT_RE.search(written)
    if found is None:
        if "[..." in contract.file_path and whole[-1:] == ["{param}"]:
            return whole[:-1]
        # ``net/http`` serves everything below a path that ends in a slash.
        return whole if contract.meta.get("framework") == "go" and written.endswith("/") else None
    at = found.start() + found.group().startswith("/")
    head = _route_segments(normalize_http_path(written[: written.rfind("/", 0, at) + 1]))
    # A base path set elsewhere is in the id and not in the name.
    base = max(0, len(whole) - len(_route_segments(normalize_http_path(written))))
    return whole[: base + len(head)]


def _route_segments(path: str) -> list[str]:
    return [s for s in path.split("/") if s]


def build_consumer_contract(
    ctx: ScanContext,
    *,
    method: str,
    url: str,
    client: str,
    line: int | None = None,
    origin: ContractOrigin = ContractOrigin.CLIENT_CALL,
    bound_bases: Collection[str] = (),
    offset: int | None = None,
) -> Contract | None:
    """Build a consumer contract from a raw client-call URL.

    Returns ``None`` for URLs that can never be a meaningful match key — a
    truncated template literal or a path with no concrete segment (see
    :func:`is_unusable_consumer_path`), and a URL that names no server path
    (:func:`.paths.is_opaque_url`).

    The one exception is the service root: ``POST /`` is a real route, and a
    call to it is kept when its host, or a base placeholder one of
    *bound_bases* names, places it on a target (:func:`names_a_target`), so the
    matcher can resolve it. A root call with neither is still dropped, as the
    path alone would match any service. So is one with only the start of a host
    (:func:`host_prefix`): whether that names a service is known when matching.

    A JS call at *offset* whose URL ends in the first parameter of the
    function holding it (`` baseFetch(`/api/v1${endpoint}`) `` inside
    ``apiFetch(endpoint)``) is that wrapper's own request: the path is its
    caller's, read at each call site, so the bare prefix is no route. Ceiling:
    a function whose first parameter is a query string glued on the same way
    (``list(qs)`` requesting `` `/items${qs}` ``) reads as a wrapper too.

    A prefix a function returns is read by :func:`.js_prefix_calls.settle_prefix_call`; one
    that stays unread is marked (:data:`.paths.UNREAD_PREFIX_KEY`).
    """
    written, adds_path = url, False
    if ctx.suffix in JS_TS and url.startswith("${"):
        url, adds_path = settle_prefix_call(ctx.uncommented, url)
    if is_opaque_url(url):
        return None
    host = absolute_host(url)
    path = extract_path_from_url(url)
    path, base_token = strip_leading_base_expr(path)
    if "${" in path:
        path = flatten_interpolations(path)
    if adds_path:
        path = "/${prefix}" + path
    path = _DOUBLED_SLASH_RE.sub("/", path)
    if offset is not None and ctx.suffix in JS_TS:
        tail = trailing_glued_name(path)
        if tail and js_first_parameter_scope(ctx.content, tail, offset):
            return None
    path = strip_trailing_query_expr(path)
    norm_path = normalize_http_path(path)
    if is_unusable_consumer_path(norm_path) and not (
        norm_path == "/" and names_a_target(host, base_token, bound_bases)
    ):
        return None
    meta = consumer_meta(method, norm_path, client, base_token, host, host_prefix(url))
    if is_call(base_token):
        meta[UNREAD_PREFIX_KEY] = PREFIX_ADDS_PATH if adds_path else PREFIX_CALL
    return build_contract(
        ctx,
        contract_id=f"http::{method}::{norm_path}",
        contract_type="http",
        role="consumer",
        symbol_name=f"{client}:{method} {written}",
        origin=origin,
        line=line,
        meta=meta,
    )
