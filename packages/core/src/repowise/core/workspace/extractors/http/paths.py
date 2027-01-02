"""HTTP path normalization and URL helpers shared by every HTTP dialect.

A contract's identity is its normalized ``method::path`` pair, so all dialects
funnel their raw matches through :func:`normalize_http_path` to compare on equal
footing regardless of the framework's parameter syntax.
"""

from __future__ import annotations

import re
from collections.abc import Collection

from ..strings import fallback_operands, match_paren

# `{id?}`, `{id:int?}`, `{*rest?}`: a route parameter marked optional.
_OPTIONAL_PARAM_RE = re.compile(r"\{(\*{0,2}[A-Za-z_]\w*(?::[^{}?]*)?)\?\}")

# `{id:int}`, `{year:\d{4}}`, ASP.NET `{id:regex(^\d{{3}}$)}`: a constraint
# may hold braces of its own, two levels deep, so the closing brace is matched.
_PARAM_CONSTRAINT_RE = re.compile(r"(\{[A-Za-z_]\w*):(?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})+(\})")

# Express 4 `:id(\d+)`, `:slug([a-z-]+)`: a parameter's inline regex.
_EXPRESS_PARAM_REGEX_RE = re.compile(r"(:\w+)\((?:[^()]|\([^()]*\))*\)")

# Express 5 `/users{/:id}`, `/:file{.:ext}`, `/assets{/*path}`: an optional
# group opens with a separator and holds a `:name` or `*name` parameter.
_EXPRESS_OPTIONAL_GROUP_RE = re.compile(r"\{([/.-][^{}]*[:*][A-Za-z_][^{}]*)\}")


def normalize_http_path(path: str) -> str:
    """Normalize an HTTP path for matching.

    Steps:
      1. Strip whitespace
      2. Remove query string
      3. Lowercase
      4. Strip trailing slash (but keep root ``/``)
      5. Unify param styles: ``:param``, ``{param}``, ``[param]`` → ``{param}``

    An optional route parameter (ASP.NET and Laravel ``{id?}``,
    ``{id:int?}``) loses its ``?`` first, so the query-string cut does not
    end the path inside the brace. An Express 5 optional group
    (``/users{/:id}``) loses its braces the same way, so it reads as the
    segment it wraps rather than leaving a stray ``}`` behind.
    """
    s = _EXPRESS_OPTIONAL_GROUP_RE.sub(r"\1", path.strip())
    s = _OPTIONAL_PARAM_RE.sub(r"{\1}", s)
    # A parameter's pattern may hold `?` (`:id(\d?)`), so it is removed before
    # the query-string cut. ASP.NET route constraints: `{id:int}` /
    # `{slug:regex(\d+)}` — strip the ``:type`` portion so the next
    # normalisation step doesn't double-wrap it.
    s = _PARAM_CONSTRAINT_RE.sub(r"\1\2", s)
    # Express inline regex: `:id(\d+)` is the parameter `:id`.
    s = _EXPRESS_PARAM_REGEX_RE.sub(r"\1", s)
    s = s.split("?")[0].lower()
    if s != "/":
        s = s.rstrip("/")
    # ASP.NET routes commonly omit the leading slash; add one so all
    # frameworks compare on equal footing. An absolute URL keeps its form; a
    # route segment that merely starts with "http" (``httpchecks``) does not.
    if s and not s.startswith(("/", "http://", "https://")):
        s = "/" + s
    # Unify Express :param (must run before {…} so it doesn't eat braces).
    s = re.sub(r":(\w+)", "{param}", s)
    # Unify Spring/FastAPI {name} → {param}
    s = re.sub(r"\{[^}]+\}", "{param}", s)
    # Unify Next.js [name] → {param}
    s = re.sub(r"\[[^\]]+\]", "{param}", s)
    # Unify JS template literal ${expr} → {param}
    s = re.sub(r"\$\{[^}]+\}", "{param}", s)
    # A whole-segment ``*`` (Spring ``/owners/*/pets``, Express ``/files/*``)
    # matches one segment, as a parameter does.
    s = re.sub(r"(?<=/)\*(?=/|$)", "{param}", s)
    # A whole-segment ``*name`` (gin and echo ``/swagger/*any``,
    # ``/static/*filepath``) is a named catch-all; ``/**`` and a ``*`` inside
    # a longer segment (``/a*b``) are left alone.
    s = re.sub(r"(?<=/)\*\w+(?=/|$)", "{param}", s)
    return s or "/"


def _after_authority(url: str) -> str | None:
    """Return the portion of *url* after scheme+authority, or ``None`` if relative.

    Handles both ``scheme://host/path`` and protocol-relative ``//host/path``.
    """
    if url.startswith("//"):
        return url[2:]
    start = 0
    if url.startswith("${"):
        # A scheme inside a leading interpolation (`${prod ? 'https://x' : ''}/api`)
        # is not this URL's; one after it (`${proto}://host/api`) is.
        start = match_paren(url, 1, closer="}") + 1
        if start == 0:
            return None
    scheme = url.find("://", start)
    return url[scheme + 3 :] if scheme >= 0 else None


# A string literal opening with `?` inside an interpolation: a query suffix.
# The quote must open a literal, so `a=="x"?b:c` (a closing quote) is not one.
_QUERY_LITERAL_RE = re.compile(r"""(?:^|[\s?:(,=+|&])[`'"]\?""")


def flatten_interpolations(path: str) -> str:
    """*path* with each ``${...}`` holding braces of its own reduced to ``${expr}``.

    ``/rate/${format(d, F, { in: utc })}`` is one parameter segment; the
    brace-free patterns of :func:`normalize_http_path` would stop inside it.
    An unbalanced interpolation is left for :func:`is_unusable_consumer_path`.
    A last hole holding a literal that starts with ``?``
    (`` ${q ? `?${q}` : ""} ``) is the query string, so the path ends before it.
    """
    out: list[str] = []
    pos = 0
    while (start := path.find("${", pos)) >= 0:
        end = match_paren(path, start + 1, closer="}")
        if end < 0:
            break
        inner = path[start + 2 : end]
        out.append(path[pos:start])
        if end == len(path) - 1 and _QUERY_LITERAL_RE.search(inner):
            return "".join(out)
        out.append("${expr}" if "{" in inner else path[start : end + 1])
        pos = end + 1
    out.append(path[pos:])
    return "".join(out)


def extract_path_from_url(url: str) -> str:
    """Extract just the path portion from a URL, stripping scheme and host."""
    after = _after_authority(url)
    if after is None:
        return url
    slash_idx = after.find("/")
    return after[slash_idx:] if slash_idx >= 0 else "/"


# The hole of `127.0.0.1:${port}/x`, right after a literal host.
_OPEN_PORT_RE = re.compile(r"(?<=[\w\]]):\$\{[^{}]*\}(?=/|$)")


def _authority(url: str) -> str | None:
    """The ``host:port`` of an absolute URL, a port the file does not settle left out; ``None``
    when relative or not a literal host."""
    after = _after_authority(url)
    if after is None:
        return None
    authority = _OPEN_PORT_RE.sub("", after).split("/", 1)[0]
    if "$" in authority or "{" in authority:
        return None  # the host is itself an unresolved expression, not a literal
    return authority


def absolute_host(url: str) -> str | None:
    """Return the lower-cased host (sans port) of an absolute URL, else ``None``.

    ``https://formspree.io/f/x`` -> ``formspree.io``; ``http://backend:8000/api``
    -> ``backend``; protocol-relative ``//cdn.example.com/x`` -> ``cdn.example.com``.
    A relative path (``/api/users``) or a base placeholder (``${API_BASE}/users``)
    has no host and returns ``None``.
    """
    authority = _authority(url)
    if authority is None:
        return None
    if authority.startswith("["):
        host, closing, _ = authority[1:].partition("]")
        return host.lower() if closing and host else None
    return authority.split(":", 1)[0].lower() or None


# A leading base/host placeholder in a consumer URL, e.g. ``${API_BASE}/users``
# or ``${apiUrl}/v1/users``. The captured group is the inner expression, used to
# resolve the call's target service (see :func:`base_token_identifier`). Anchored
# at the start so interior expressions (real path params like ``/users/${id}``)
# are untouched. A scheme placeholder may lead an authority that is one too,
# ``${location.protocol}//${location.host}/users``: the whole base goes, and the
# host's expression is the token, since it names the service. Only a whole
# host: ``${tenant}.example.com`` is not one.
_LEADING_BASE_EXPR_RE = re.compile(
    r"^\s*\$\{([^}]+)\}(?://\$\{([^}]+)\}(?::(?:\$\{[^}]+\}|\d+))?(?=/|$))?"
)


def strip_leading_base_expr(path: str) -> tuple[str, str]:
    """Strip a leading base/host placeholder from a consumer URL path.

    Returns ``(path, base_token)``. ``${API_BASE}/users`` becomes
    ``("/users", "API_BASE")``; a path with no leading placeholder returns
    ``(path, "")``. Treating the placeholder as an ordinary ``{param}`` segment
    (which is what :func:`normalize_http_path` would otherwise do) prevents the
    route from lining up with a concrete provider path, so we drop it and let the
    matcher resolve the call's target service from the suffix and the token.
    """
    m = _LEADING_BASE_EXPR_RE.match(path)
    if m is None:
        return path, ""
    new_path = path[m.end() :]
    if not new_path.startswith("/"):
        new_path = "/" + new_path
    if m.group(2) is None:
        return new_path, m.group(1).strip()
    # ``${env.API_HOST || location.host}``: the configured name comes first.
    return new_path, fallback_operands(m.group(2))[0]


# A trailing interpolated suffix, e.g. ``/repos${qs}``. Anchored, and required
# to follow an alphanumeric, or the ``}`` of another hole (``/files/${p}${qs}``),
# so a real parameter segment (``/users/${id}``) and a separator-composed value
# (``/users/user-${id}``) are both left alone.
_TRAILING_QUERY_EXPR_RE = re.compile(r"(?<=[A-Za-z0-9}])(?:\$\{[^}]*\})+$")


def strip_trailing_query_expr(path: str) -> str:
    """Drop a trailing interpolated query string from a consumer URL path.

    ``/snapshots/${id}/graph${q}`` becomes ``/snapshots/${id}/graph``. The
    expression holds ``?limit=...`` at run time, but the ``?`` is inside it, so
    :func:`normalize_http_path` cannot see it and the call normalizes to
    ``/snapshots/{param}/graph{param}`` — a path no provider declares. The same
    goes for a hole that follows a path parameter: ``/files/${p}${qs}`` becomes
    ``/files/${p}``, so the parameter is kept and only the trailing hole goes.

    Ceiling: the only signal available is that the expression is glued onto a
    complete segment, so an optional *path* suffix built the same way
    (``/docs${path}`` where ``path`` is ``/${slug}`` or ``""``) also reduces to
    its empty-suffix form. That is the route the call makes when the suffix is
    empty, so it is still a path the caller reaches; what is lost is the
    populated variant. Widen only with evidence of the value's shape.
    """
    return _TRAILING_QUERY_EXPR_RE.sub("", path)


_HOLE_NAME_RE = re.compile(r"\$\{\s*([A-Za-z_$][\w$]*)\s*\}")


def trailing_glued_name(path: str) -> str | None:
    """The name of the one bare-name hole glued onto *path*'s last segment.

    ``/api/v1${endpoint}`` gives ``endpoint``, and so does ``/repos/${id}${endpoint}``,
    where the hole follows a parameter; a parameter segment (``/users/${id}``), an
    expression hole, or two holes glued onto a segment give None.

    Ceiling: a hole after a parameter is read the same way as one after a literal
    segment, so a query string held in a function's first parameter (``list(qs)``
    requesting `` `/users/${id}${qs}` ``) reads as a wrapper and the call is left out.
    """
    m = _TRAILING_QUERY_EXPR_RE.search(path)
    hole = _HOLE_NAME_RE.fullmatch(m.group()) if m else None
    return hole.group(1) if hole else None


_IDENTIFIER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


#: ``meta`` key: the part of a call's path that the default of its ``base_token`` setting
#: holds. A deploy file that sets the setting replaces it.
DEFAULT_BASE_KEY = "default_base"
#: ``meta`` key: the call drops the path of its ``base_token``'s value, as ``urljoin`` does.
HOST_ONLY_KEY = "base_host_only"
#: ``meta`` key: the call starts with what a function returns, and the function was not read,
#: so its path may lack a prefix. Absent when the prefix is known.
UNREAD_PREFIX_KEY = "unread_prefix"
#: The function may return only a host: a route found under the path alone stands.
PREFIX_CALL = "call"
#: The function writes a path, so the path alone is no route of the call.
PREFIX_ADDS_PATH = "path"

# `API.replace(/x$/, "")`, `url.toString()`: still the base the name holds.
_CALL_RE = re.compile(
    r"(?:await\s+)?[\w$]+(?:\.(?!(?:replace|replaceAll|trim|trimEnd|toString|rstrip|strip)\b)[\w$]+)*"
    r"\s*\(.*\)",
    re.DOTALL,
)


def is_call(base_token: str) -> bool:
    """Whether a base placeholder is the result of a function: ``apiBase(scope)``."""
    return _CALL_RE.fullmatch(base_token.strip()) is not None


def unread_prefix_meta(base_token: str, adds_path: bool) -> dict[str, str]:
    """:data:`UNREAD_PREFIX_KEY` of a call whose base is what a function returns, else nothing."""
    if not is_call(base_token):
        return {}
    return {UNREAD_PREFIX_KEY: PREFIX_ADDS_PATH if adds_path else PREFIX_CALL}


def base_token_identifier(base_token: str) -> str:
    """Reduce a base expression to its trailing identifier for config lookup.

    ``import.meta.env.VITE_API_URL`` -> ``VITE_API_URL``; ``process.env.API_BASE``
    -> ``API_BASE``; ``apiUrl`` -> ``apiUrl``. Empty when the token holds no
    identifier (e.g. a bare string concatenation).
    """
    ids = _IDENTIFIER_RE.findall(base_token)
    return ids[-1] if ids else ""


# A scheme with no authority: ``mailto:x``, ``data:image/png;base64,..``, and the key of
# a cache whose client also has a ``fetch`` (``website:${id}``). A port after the colon
# (``api:8080``, ``api:${PORT}``) makes the name a host.
_NO_PORT = r":(?!\d|\$?\{[^}]*port)"
_OPAQUE_URL_RE = re.compile(
    rf"\s*(?:(?:data|blob){_NO_PORT}|[A-Za-z][\w+.-]*{_NO_PORT}[^/]*$)", re.IGNORECASE
)


def is_opaque_url(url: str) -> bool:
    """Whether *url* names something other than a path on a server."""
    return _OPAQUE_URL_RE.match(url) is not None


def is_unusable_consumer_path(path: str) -> bool:
    """True when a normalized consumer path can never be a meaningful match key.

    Two cases, both pure noise rather than a real cross-repo call:

    - an **unbalanced** ``${`` survived normalization (a template literal whose
      capture was truncated by a nested quote, e.g. ``/repos/explore${qs``);
    - the path has **no concrete segment** — every segment is ``{param}`` (or it
      is bare ``/``), so it would match indiscriminately.
    """
    if "${" in path:
        return True
    segments = [s for s in path.split("/") if s]
    return not any(s != "{param}" for s in segments)


# Hosts that name the local machine, not a specific service. A consumer URL
# pointing here carries no service identity (the matcher resolves it by path).
LOCALHOST_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1"})


# `user${domain}/x`: one literal label, one hole up to the port or the path.
_HOST_PREFIX_RE = re.compile(r"([a-z0-9][\w-]*)\$?\{[^{}]*\}(?=[:/]|$)(?![^/]*@)", re.I)


def host_prefix(url: str) -> str | None:
    """The lower-cased start of a host whose end the code sets at run time, else ``None``.

    ``http://user${domain}/cards`` -> ``user``, the service whatever the DNS
    suffix is. ``None`` when :func:`absolute_host` reads the host, and when
    literal text follows the hole (``api${env}.example.com``): that host may be
    anyone's. Ceiling: a hole that ends the name itself (``order${kind}`` for
    ``orders``) reads as ``order`` when a service has that name too.
    """
    after = _after_authority(url)
    if after is None or absolute_host(url) is not None:
        return None
    m = _HOST_PREFIX_RE.match(after)
    return m.group(1).lower() if m else None


def names_a_target(host: str | None, base_token: str, bound_bases: Collection[str] = ()) -> bool:
    """True when a consumer URL carries something that can place it on a service.

    A literal host other than the local machine is that evidence. A base
    placeholder is only when the dialect read its name from a binding
    (*bound_bases*, e.g. the env keys a Go ``mustMapEnv`` fills): in
    ``${endpoint}`` the name is a local variable and says nothing about where
    the call goes. A path alone is never enough: ``/`` is served by nearly
    every service, so a root call with neither would link anywhere.
    """
    if host is not None and host not in LOCALHOST_HOSTS:
        return True
    ident = base_token_identifier(base_token)
    return bool(ident) and ident in bound_bases


def consumer_meta(
    method: str,
    norm_path: str,
    client: str,
    base_token: str = "",
    host: str | None = None,
    host_prefix: str | None = None,
) -> dict:
    """Build a consumer contract's ``meta`` dict.

    ``base_stripped`` / ``base_token`` record an unresolved base placeholder so
    the matcher resolves the call's target service from the suffix; ``host``
    records a literal absolute host so the matcher can exclude third-party APIs.
    ``host_prefix`` stands in for a host whose end is a hole (:func:`host_prefix`).
    """
    meta: dict = {"method": method, "path": norm_path, "client": client}
    if base_token:
        meta["base_stripped"] = True
        ident = base_token_identifier(base_token)
        if ident:
            meta["base_token"] = ident
    if host:
        meta["host"] = host
    if host_prefix:
        meta["host_prefix"] = host_prefix
    return meta


# Common API mount / version path prefixes. When exact matching fails, the
# candidate pass strips these leading segments (plus unresolved base ``{param}``
# segments) from both provider and consumer paths so a consumer that hits
# ``/api/v1/users`` can still link to a provider mounted at ``/users`` (or vice
# versa). Such links are emitted as lower-confidence ``candidate`` matches
# (:attr:`LinkStrategy.PREFIX_STRIPPED`).
#
# Kept deliberately small: only segments that are almost never real resource
# names. Words like ``internal``/``public``/``gateway`` are excluded because
# they double as legitimate route segments and would conflate unrelated routes.
MOUNT_PREFIX_SEGMENTS = frozenset({"api", "rest"})
VERSION_SEGMENT_RE = re.compile(r"^v\d+$")


def candidate_http_path(path: str) -> str:
    """Reduce an HTTP path to its mount-agnostic core for candidate matching.

    Strips leading unresolved base ``{param}`` segments and known mount/version
    prefixes so routes that differ only by an API mount or version prefix
    collapse to the same key:

    - ``/api/v1/users`` → ``/users``
    - ``/{param}/resource`` → ``/resource``
    - ``/v1/resource`` → ``/resource``
    """
    segments = [s for s in path.split("/") if s]
    while segments and (
        segments[0] == "{param}"
        or segments[0] in MOUNT_PREFIX_SEGMENTS
        or VERSION_SEGMENT_RE.match(segments[0])
    ):
        segments.pop(0)
    return "/" + "/".join(segments)
