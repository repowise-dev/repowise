"""HTTP client libraries for JS / TS: axios, ky, got, ofetch, Angular's HttpClient,
Node's request, superagent and needle, and AngularJS ``$http``.

A call goes straight through the library (``axios.post(url)``, ``ky.get(url)``,
``got(url, { method })``) or through an instance created with a base
(``axios.create({ baseURL })``, ``ky.create({ prefixUrl })``,
``got.extend({ prefixUrl })``, ``ofetch.create({ baseURL })``). An instance is
read in the file creating it and in every file importing it from that module,
by name or as its default export: the key is the module's name (what an import
specifier ends with) and the export's, so an instance travels through the
orchestrator's mount pass, and two different instances one key names are read
as neither. A package import (``import http from 'http'``) names no module of
the repo and is never looked up.

A base resolves through the strings layer. One it cannot read
(``process.env.API_URL``) stays a ``${...}`` placeholder, which the consumer
builder records as the call's base token, exactly as for a hand-written
``${API_URL}/users``. ``ofetch(url)`` itself is the ``fetch`` reader's.

Ceilings: a call on an imported constant whose environment read has a default
(``process.env.API ?? "/x"``) takes the default and no token, as in any reader here;
a default on a public host gives the variable and the default's path.

Angular's ``HttpClient`` is a type, not a callable: its clients are the
receivers declared with it (:func:`.angular.http_client_receivers`). URLs also fold
what the file imports from an environment module (``environment.apiUrl``) and
class fields set once (``private base = `${environment.apiUrl}/users```), so
``this.http.get(`${this.base}/${id}`)`` reads whole.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, replace
from functools import lru_cache, partial
from typing import TYPE_CHECKING

from repowise.core.workspace.origins import ContractOrigin

from ..base import line_at
from ..calls import Call, call_arguments_uncommented, call_sites, file_strings, receiver_at
from ..langs import JS_EXTENSION_RE, JS_TS
from ..strings import (
    NAME_RE,
    Arg,
    Fallback,
    call_arguments,
    fallback,
    js_class_fields,
    js_local_value,
    match_paren,
    select_argument,
    setting_of,
    setting_text,
)
from .angular import ANGULAR_HTTP, http_client_receivers, imported_environment
from .client_calls import VERBS, is_rooted_url, join_base, method_from_argument, method_from_options
from .commonjs import imported_exports
from .dialect import build_consumer_contract, js_first_parameter_scope
from .thin_wrappers import (
    _import_keys,
    _imported_constant,
    _imported_module,
    _module_path,
    imported_constants,
)
from .url_builders import settle_url_builders
from .wrappers import GENERIC_ARGS

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterator

    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext
    from ..calls import FileStrings
    from ..strings import ClassFields


@dataclass(frozen=True)
class _Library:
    name: str
    factories: tuple[str, ...] = ()
    base_key: str = ""  # the option naming an instance's base
    verbs: bool = True  # `client.get(url)`; ofetch has none
    exports: tuple[str, ...] = ("default",)  # what an import of the client names
    specifier: str = ""  # the package, when it is not *name*
    # The import names a type, and the receivers declared with it are the
    # clients (Angular's injected `HttpClient`), not the import itself. Such a
    # client has verbs only; `client(url)` is not a call.
    typed: bool = False
    request: str = ""  # `request({ url, method })` ("config") or `request('GET', url)` ("method")
    body_first: bool = False  # post / put / patch take a body before their options
    url_keys: tuple[str, ...] = ("url",)  # the option a config object names its URL by
    # Names the client is reachable by with no import: a browser global, or
    # what a framework injects by name (AngularJS `$http`).
    globals: tuple[str, ...] = ()

    @property
    def package(self) -> str:
        return self.specifier or self.name


_LIBRARY_LIST = (
    # A global axios: a script tag, Laravel's `window.axios`, Nuxt's `$axios`.
    _Library(
        "axios",
        ("create",),
        "baseURL",
        request="config",
        body_first=True,
        globals=("axios", "$axios"),
    ),
    _Library("ky", ("create", "extend"), "prefixUrl"),
    _Library("got", ("extend",), "prefixUrl"),
    _Library("ofetch", ("create",), "baseURL", verbs=False, exports=("ofetch", "$fetch")),
    _Library(
        "angular",
        exports=("HttpClient",),
        specifier=ANGULAR_HTTP,
        typed=True,
        request="method",
        body_first=True,
    ),
    # `request(url, cb)`, `request({ uri, method }, cb)`, `request.post(url, cb)`.
    _Library("request", url_keys=("uri", "url")),
    _Library("request-promise", url_keys=("uri", "url")),
    _Library("superagent"),
    _Library("needle", request="method", body_first=True),
    # AngularJS injects `$http` by name; no import names it. Vue's
    # vue-resource and Nuxt's http module call theirs `$http` too.
    _Library("angularjs", exports=(), request="config", body_first=True, globals=("$http",)),
)
_LIBRARIES = {lib.package: lib for lib in _LIBRARY_LIST}
# A library's specifier in quotes, so `ky` is not read out of every word holding it.
_SPECIFIERS = tuple(f"{q}{package}{q}" for package in _LIBRARIES for q in "'\"")
_GLOBALS = tuple((g, lib) for lib in _LIBRARY_LIST for g in lib.globals)
_GLOBAL_NAMES = tuple(g for g, _ in _GLOBALS)
# Qualifiers a client is called through: its own class, the browser global, Vue.
_QUALIFIER_RE = re.compile(r"(?:this|window|Vue)\s*\.\s*$")

# A local a call's URL or options may be held in; a dotted name is a member, not a local.
_LOCAL_NAME_RE = re.compile(r"[A-Za-z_$][\w$]*")

_MOUNT_NAMED = "http-client:"
_MOUNT_DEFAULT = "http-client-default:"
# Present when any file of the repo exports an instance, so a file importing
# none of the libraries is only read for imports then.
_MOUNT_ANY = "http-client-exports"
_MOUNT_SETTING = "http-client-setting:"
_SETTING_ANY = "http-client-settings"
# A barrel's re-export: the key names an export of the barrel module and the
# value the module and export it forwards to. A reference is followed at the
# importing file, where the target module's mount is known.
_REEXPORT_REF = "http-client-reexport-ref:"
# ``export * from '<module>'`` entries: ``http-client-star:<barrel>:<target>``.
_MOUNT_STAR = "http-client-star:"
# A local non-client export shadows a star export in its own file, not every
# module with the same basename. The key is the module path and exported name.
_MOUNT_BLOCKED = "http-client-blocked:"


@dataclass(frozen=True)
class _Client:
    library: _Library
    base: str  # "" for none; an unreadable base is a `${...}` placeholder
    direct: bool = False  # the library itself, not an instance of it
    fallback: Fallback | None = None  # a base that is a condition on a name the file imports


_NO_CLIENT = _Client(_Library(""), "")


# `import x from 'm'`, `import x, { a, b as c } from 'm'`, `import { a } from 'm'`, `import * as x from 'm'`.
_IMPORT_RE = re.compile(
    r"""import(?<![\w$]import)\s+(?:type\s+)?(?:(?P<default>[A-Za-z_$][\w$]*)\s*,?\s*)?"""
    r"""(?:\*\s+as\s+(?P<star>[A-Za-z_$][\w$]*)\s*,?\s*)?"""
    r"""(?:\{(?P<named>[^{}]*)\}\s*)?from\s*['"](?P<spec>[^'"]+)['"]"""
)
# `const x = require('m')`, the binding read back from the `require`.
_REQUIRE_RE = re.compile(r"""require(?<![\w$]require)\s*\(\s*['"](?P<spec>[^'"]+)['"]\s*\)""")
# A declaration's first binding, or a later one in a comma list (`, request = require(...)`).
_REQUIRE_BIND_RE = re.compile(r"(?:(?:const|let|var)\s|,)\s*(?P<default>[A-Za-z_$][\w$]*)\s*=\s*$")
# What `<client>.create(` is assigned to, read back from the call on its line.
_FACTORY_BIND_RE = re.compile(
    r"(?:(?P<default>export\s+default)|(?P<export>export\s+)?(?:const|let|var)\s+(?P<name>[A-Za-z_$][\w$]*)"
    r"|this\s*\.\s*(?P<field>[A-Za-z_$][\w$]*)"
    r"|(?:(?:private|public|protected|readonly|static)\s+)+(?P<member>[A-Za-z_$][\w$]*))"
    r"(?:\s*:[^=\n]+)?\s*=?\s*(?:await\s+)?$"
)
_RETURN_RE = re.compile(r"(?:return|=>)\s*(?:await\s+)?$")
_FUNC_DECL_RE = re.compile(
    r"(?P<export>export\s+)?(?P<default>default\s+)?(?:async\s+)?function(?:\s*\*?)?(?:\s+(?P<name>[A-Za-z_$][\w$]*))?\s*\((?P<params>[^)]*)\)"
)
_ARROW_DECL_RE = re.compile(
    r"(?P<export>export\s+)?(?P<default>default\s+)?(?:(?:const|let|var)\s+(?P<name>[A-Za-z_$][\w$]*)\s*(?::[^\n=]+)?\s*=\s*)?(?:async\s+)?\((?P<params>[^)]*)\)\s*(?::[^\n=]+)?\s*=>"
)


def _is_zero_arg(params: str) -> bool:
    return not params.strip()


def _decl_encloses(content: str, brace: int, pos: int) -> bool:
    depth = 1
    for i in range(brace + 1, pos):
        ch = content[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth <= 0:
                return False
    return depth > 0


def _factory_return_func(content: str, pos: int) -> tuple[str, bool, bool] | None:
    """``(name, is_export, is_default)`` for a zero-argument function returning the factory call."""
    line_start = content.rfind("\n", 0, pos) + 1
    if not _RETURN_RE.search(content, line_start, pos):
        return None
    offset = max(0, pos - 400)
    window = content[offset:pos]
    decls: list[tuple[int, int, re.Match[str], bool]] = [
        (m.start() + offset, m.end() + offset, m, True) for m in _ARROW_DECL_RE.finditer(window)
    ]
    decls.extend(
        (m.start() + offset, m.end() + offset, m, False) for m in _FUNC_DECL_RE.finditer(window)
    )
    if not decls:
        return None
    _, end, m, is_arrow = max(decls, key=lambda d: d[0])
    if not _is_zero_arg(m.group("params")):
        return None
    if is_arrow and content[end:pos].strip() in ("", "await"):
        name = m.group("name") or ("default" if m.group("default") else "")
        return name, bool(m.group("export") or m.group("default")), bool(m.group("default"))
    brace = content.find("{", end, pos)
    if brace == -1 or not _decl_encloses(content, brace, pos):
        return None
    name = m.group("name") or ("default" if m.group("default") else "")
    return name, bool(m.group("export") or m.group("default")), bool(m.group("default"))


# `export { api, v2 as client }` and `export default api`.
_EXPORT_LIST_RE = re.compile(r"export(?<![\w$]export)\s*\{(?P<names>[^{}]*)\}")
_EXPORT_DEFAULT_RE = re.compile(
    r"export(?<![\w$]export)\s+default\s+(?P<name>[A-Za-z_$][\w$]*)\s*;?\s*$", re.MULTILINE
)


def _named(entries: str) -> list[tuple[str, str]]:
    """``(name, alias)`` per ``a`` / ``a as b`` entry of an import or export list."""
    out: list[tuple[str, str]] = []
    for entry in entries.split(","):
        parts = entry.split()
        if parts and parts[0] == "type":
            parts = parts[1:]
        if len(parts) == 1:
            out.append((parts[0], parts[0]))
        elif len(parts) == 3 and parts[1] == "as":
            out.append((parts[0], parts[2]))
    return out


def _imports(content: str) -> list[tuple[str, str, str]]:
    """``(local, imported, specifier)`` per binding; ``imported`` is ``default`` for a default."""
    out: list[tuple[str, str, str]] = []
    if "import" in content:
        for m in _IMPORT_RE.finditer(content):
            if m.group("default"):
                out.append((m.group("default"), "default", m.group("spec")))
            if m.group("star"):
                out.append((m.group("star"), "*", m.group("spec")))
            out.extend(
                (alias, name, m.group("spec")) for name, alias in _named(m.group("named") or "")
            )
    if "require" in content:
        for m in _REQUIRE_RE.finditer(content):
            line_start = content.rfind("\n", 0, m.start()) + 1
            bound = _REQUIRE_BIND_RE.search(content, line_start, m.start())
            if bound is not None:
                out.append((bound.group("default"), "default", m.group("spec")))
    return out


def _is_package(spec: str) -> bool:
    """Whether *spec* names an npm package (``http``, ``@scope/sdk``) rather than a module here."""
    if spec.startswith((".", "/", "~", "#", "@/")):
        return False
    parts = spec.split("/")
    return len(parts) == 1 or (spec.startswith("@") and len(parts) == 2)


def _module_name(path: str) -> str:
    """What a specifier naming *path* ends with: its stem, or its directory's for an index."""
    parts = JS_EXTENSION_RE.sub("", path).rstrip("/").split("/")
    if parts[-1] == "index" and len(parts) > 1:
        return parts[-2]
    return parts[-1]


def _spec_module(rel_path: str, spec: str) -> str:
    """The module name an import specifier in *rel_path* names.

    A relative specifier is resolved against the importing file so that
    ``./index`` names the importing directory's module rather than ``index``.
    """
    if spec.startswith("."):
        joined = posixpath.normpath(posixpath.join(posixpath.dirname(rel_path), spec))
        if not joined.startswith(".."):
            return _module_name(joined)
    return _module_name(spec)


def _key(module: str, export: str) -> str:
    return _MOUNT_DEFAULT + module if export == "default" else f"{_MOUNT_NAMED}{module}:{export}"


def _encode(client: _Client) -> str:
    return f"{client.library.package}\n{client.base}"


def _decode(value: str) -> _Client:
    package, _, base = value.partition("\n")
    return _Client(_LIBRARIES[package], base)


def _alternation(names: tuple[str, ...]) -> str:
    # Longest first, so `$api` is not read as `api` behind a `$`.
    return "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))


@lru_cache(maxsize=256)
def _factory_re(names: tuple[str, ...]) -> re.Pattern[str]:
    """``<client>.create(`` / ``.extend(`` on *names*, led by the names so it has a literal start."""
    return re.compile(rf"(?P<parent>{_alternation(names)})\s*\.\s*(?P<factory>create|extend)\s*\(")


@lru_cache(maxsize=256)
def _calls_for(names: tuple[str, ...]) -> tuple[Call, ...]:
    """``x.get(url)``, ``x.request(config)`` and ``x(url)`` on *names*."""
    verbs = "|".join(sorted(VERBS | {"request"}))
    head = re.compile(
        rf"(?P<recv>{_alternation(names)})\s*(?:\(\s*\)\s*)?(?:\.\s*(?P<verb>{verbs})\s*)?{GENERIC_ARGS}\("
    )
    return (Call(head, JS_TS),)


def _base(
    args: list[str], library: _Library, strings: FileStrings
) -> tuple[str | None, Fallback | None]:
    """The base a factory call's options name, ``None`` for none; and a condition it leaves open."""
    raws = library.base_key and select_argument(args, Arg(keys=(library.base_key,)))
    if not raws:
        return None, None
    expr = strings.constants.get(raws[0].strip(), raws[0])
    found = fallback(expr, strings.syntax, strings.constants)
    text = strings.text(raws[0]) if found is None else None  # the setting has an entry of its own
    if text is not None:
        return text, None
    name = NAME_RE.match(raws[0])
    return f"${{{name.group(0) if name else 'base'}}}", found


def _own_setting(client: _Client, strings: FileStrings) -> _Client:
    if (found := client.fallback) is None:
        return client
    setting = setting_of(found.key, strings.constants) or strings.settled.get(found.key)
    return replace(client, base=setting + found.tail) if _is_setting(setting) else client


def _is_setting(text: str | None) -> bool:
    return text is not None and text == setting_text(text[2:-1])


def _settled(
    ctx: ScanContext, client: _Client, origin_path: str | None, origin_name: str
) -> _Client:
    if _SETTING_ANY not in ctx.mounts or origin_path is None:
        return client
    entry = ctx.mounts.get(f"{_MOUNT_SETTING}{origin_path}:{origin_name}", "")
    key, _, tail = entry.partition("\n")
    setting = key if _is_setting(key) else _imported_constant(ctx.mounts, key)
    return replace(client, base=setting + tail) if _is_setting(setting) else client


@dataclass
class _FileClients:
    callable: dict[str, _Client]  # every client this file can call, by local name
    exported: dict[str, _Client]  # what it exports, by exported name (`default` too)


def _pure_spec_path(rel_path: str, spec: str) -> str | None:
    """The repo-relative path a relative *spec* names, without asking the resolver."""
    if not spec.startswith("."):
        return None
    joined = posixpath.normpath(posixpath.join(posixpath.dirname(rel_path), spec))
    return None if joined.startswith("..") else _module_path(joined)


def _spec_path(ctx: ScanContext, spec: str) -> str | None:
    """The repo-relative module path *spec* names, matching what a file records as its own."""
    found = _imported_module(ctx, spec)
    return found if found is not None else _pure_spec_path(ctx.rel_path, spec)


def _has_local_shadow(ctx: ScanContext, path: str | None, name: str) -> bool:
    return path is not None and f"{_MOUNT_BLOCKED}{path}:{name}" in ctx.mounts


def _mounted_client(
    ctx: ScanContext, module: str, imported: str, path: str | None
) -> tuple[_Client, str | None, str] | None:
    """The instance *module* exports as *imported*, following barrel re-exports.

    Returns the client and the module path and export name it came from, so the
    caller can settle the base setting recorded by the file that created it.
    ``None`` when no mount names it, or when it is ambiguous: the star
    re-exports reach two different instances, or a mount value collides in the
    merged map. Walked with a visited set so cyclic barrels stay linear.
    """
    stars: dict[str, list[tuple[str, str | None]]] = {}
    for key, value in ctx.mounts.items():
        if key.startswith(_MOUNT_STAR):
            barrel, _, target = key[len(_MOUNT_STAR) :].partition(":")
            _, _, target_path = value.partition("\n")
            stars.setdefault(barrel, []).append((target, target_path or None))
    pending = [(module, imported, path)]
    seen: set[tuple[str, str, str | None]] = set()
    found: tuple[_Client, str | None, str] | None = None
    while pending:
        module, imported, path = pair = pending.pop()
        if pair in seen:
            continue
        seen.add(pair)
        if _has_local_shadow(ctx, path, imported):
            continue  # a local non-client export in this file shadows any star export
        value = ctx.mounts.get(_key(module, imported))
        if value is not None:
            if value.startswith(_REEXPORT_REF):
                target, _, tail = value[len(_REEXPORT_REF) :].partition("\n")
                target_path, _, name = tail.partition("\n")
                pending.append((target, name or imported, target_path or path))
            else:
                resolved = (_decode(value), path, imported)
                if found is not None and resolved != found:
                    return None
                found = resolved
            continue
        if imported != "default":  # `export *` never re-exports a default
            pending.extend(
                (target, imported, target_path) for target, target_path in stars.get(module, ())
            )
    return found


def _imported_and_global_clients(
    ctx: ScanContext, imports: list[tuple[str, str, str]]
) -> dict[str, _Client]:
    content = ctx.content
    clients: dict[str, _Client] = {}
    for local, imported, spec in imports:
        library = _LIBRARIES.get(spec)
        if library is not None:
            if imported not in library.exports:
                continue
            receivers = http_client_receivers(content, local) if library.typed else [local]
            for name in receivers:
                clients[name] = _Client(library, "", direct=True)
        elif not _is_package(spec) and _MOUNT_ANY in ctx.mounts:
            module = _spec_module(ctx.rel_path, spec)
            mounted = _mounted_client(ctx, module, imported, _spec_path(ctx, spec))
            if mounted is not None:
                client, origin_path, origin_name = mounted
                clients[local] = _settled(ctx, client, origin_path, origin_name)
    for name, library in _GLOBALS:
        if name not in clients and (f"{name}." in content or f"{name}(" in content):
            clients[name] = _Client(library, "", direct=True)
    if clients:
        _bind_wrapped_clients(content, clients)
    return clients


# `const superagent = superagentPromise(_superagent, Promise)`: a call handed the library.
_WRAPPED_CLIENT_RE = re.compile(
    r"\b(?:const|let|var)\s+(?P<name>[A-Za-z_$][\w$]*)\s*=\s*[A-Za-z_$][\w$.]*\s*\("
)


def _bind_wrapped_clients(content: str, clients: dict[str, _Client]) -> None:
    """Bind a name to the client a call returns when the call is handed the library itself.

    Promise adapters and plugin wrappers (``superagentPromise(superagent,
    Promise)``, ``setupCache(axios)``) return the client they wrap, with its
    verbs. A call handed an instance, or anything else, binds nothing.
    """
    for m in _WRAPPED_CLIENT_RE.finditer(content):
        if m.group("name") in clients:
            continue
        args = call_arguments(content, m.end() - 1) or []
        wrapped = next(
            (clients[a.strip()] for a in args if clients.get(a.strip(), _NO_CLIENT).direct), None
        )
        if wrapped is not None:
            clients[m.group("name")] = wrapped


def file_client_names(ctx: ScanContext) -> frozenset[str]:
    """The local names *ctx* can call an HTTP client library or instance through."""
    if not _should_scan_clients(ctx):
        return frozenset()
    return frozenset(_file_clients(ctx, _imports(ctx.content), file_strings(ctx)).callable)


def _register_factory_client(
    client: _Client,
    name: str | None,
    is_export: bool,
    is_default: bool,
    locals_: dict[str, _Client],
    exported: dict[str, _Client],
) -> None:
    if is_default:
        exported["default"] = client
    if name and name != "default":
        locals_[name] = client
        if is_export:
            exported[name] = client


def _export_local_clients(
    content: str, locals_: dict[str, _Client], exported: dict[str, _Client]
) -> None:
    for m in _EXPORT_LIST_RE.finditer(content):
        for name, alias in _named(m.group("names")):
            if name in locals_:
                exported[alias] = locals_[name]
    named = _EXPORT_DEFAULT_RE.search(content)
    if named is not None and named.group("name") in locals_:
        exported.setdefault("default", locals_[named.group("name")])


def _match_factory_binding(content: str, pos: int) -> tuple[str | None, bool, bool] | None:
    bound = _FACTORY_BIND_RE.search(content, content.rfind("\n", 0, pos) + 1, pos)
    if bound is None:
        return _factory_return_func(content, pos)
    name = bound.group("name") or bound.group("field") or bound.group("member")
    return name, bool(bound.group("export")), bool(bound.group("default"))


def _file_clients(
    ctx: ScanContext, imports: list[tuple[str, str, str]], strings: FileStrings | None
) -> _FileClients:
    content = ctx.content
    clients = _imported_and_global_clients(ctx, imports)
    exported: dict[str, _Client] = {}
    if not clients or strings is None or (".create" not in content and ".extend" not in content):
        return _FileClients(clients, exported)

    locals_: dict[str, _Client] = {}
    for m in _factory_re(tuple(clients)).finditer(content):
        parent = clients[m.group("parent")]
        if (
            not receiver_at(content, m.start(), _QUALIFIER_RE)
            or m.group("factory") not in parent.library.factories
        ):
            continue
        args = call_arguments_uncommented(ctx, m.end() - 1)
        binding = _match_factory_binding(content, m.start()) if args is not None else None
        if args is None or binding is None:
            continue
        name, is_export, is_default = binding
        base, found = _base(args, parent.library, strings.at(m.start()))
        client = _Client(parent.library, parent.base if base is None else base, fallback=found)
        _register_factory_client(client, name, is_export, is_default, locals_, exported)
    if locals_:
        _export_local_clients(content, locals_, exported)
        clients.update({name: _own_setting(c, strings) for name, c in locals_.items()})
    return _FileClients(clients, exported)


# ``export { api } from './client'`` and ``export * from './client'``.
_REEXPORT_LIST_RE = re.compile(
    r"(?<![\w$])export\s*\{(?P<names>[^{}]*)\}\s*from\s*['\"](?P<spec>[^'\"]+)['\"]"
)
_STAR_EXPORT_RE = re.compile(r"(?<![\w$])export\s*\*\s*from\s*['\"](?P<spec>[^'\"]+)['\"]")
# Local value exports and local export lists: these shadow a star-exported name.
_LOCAL_EXPORT_RE = re.compile(
    r"(?<![\w$])export\s+(?:declare\s+)?(?:const|let|var|function|class|enum|async\s+function)"
    r"\s*\*?\s*(?P<name>[A-Za-z_$][\w$]*)"
)
_LOCAL_EXPORT_LIST_RE = re.compile(r"(?<![\w$])export\s*\{(?P<names>[^{}]*)\}(?!\s*from\b)")


def _barrel_code_matches(ctx: ScanContext, pattern: re.Pattern[str]) -> Iterator[re.Match[str]]:
    """Read exports outside comments and strings, keeping literal module specifiers."""
    for match in pattern.finditer(ctx.uncommented):
        if not ctx.in_string(match.start()):
            yield match


def _barrel_mounts(ctx: ScanContext, module: str, out: dict[str, str]) -> None:
    """Record the instances this barrel re-exports by name or through ``export *``."""
    content = ctx.uncommented
    if "export" not in content or "from" not in content:
        return
    for m in _barrel_code_matches(ctx, _REEXPORT_LIST_RE):
        spec = m.group("spec")
        if _is_package(spec):
            continue
        target = _spec_module(ctx.rel_path, spec)
        target_path = _pure_spec_path(ctx.rel_path, spec) or ""
        for imported, exported in _named(m.group("names")):
            out[_key(module, exported)] = f"{_REEXPORT_REF}{target}\n{target_path}\n{imported}"
    for m in _barrel_code_matches(ctx, _STAR_EXPORT_RE):
        spec = m.group("spec")
        if _is_package(spec):
            continue
        target = _spec_module(ctx.rel_path, spec)
        if target != module:
            target_path = _pure_spec_path(ctx.rel_path, spec) or ""
            out[f"{_MOUNT_STAR}{module}:{target}"] = f"{target}\n{target_path}"
    path = _module_path(ctx.rel_path)
    for m in _barrel_code_matches(ctx, _LOCAL_EXPORT_RE):
        out[f"{_MOUNT_BLOCKED}{path}:{m.group('name')}"] = ""
    for m in _barrel_code_matches(ctx, _LOCAL_EXPORT_LIST_RE):
        for _name, alias in _named(m.group("names")):
            out[f"{_MOUNT_BLOCKED}{path}:{alias}"] = ""


def client_mounts(ctx: ScanContext) -> dict[str, str]:
    """The client instances *ctx* exports, as mount entries."""
    content = ctx.content
    module = _module_name(ctx.rel_path)
    out: dict[str, str] = {}
    _barrel_mounts(ctx, module, out)
    if (".create" in content or ".extend" in content) and (
        any(s in content for s in _SPECIFIERS) or "axios.create" in content
    ):
        strings = file_strings(ctx)
        exported = _file_clients(ctx, _imports(content), strings).exported
        path = _module_path(ctx.rel_path)  # not its name: two apps may each hold a `client.ts`
        out.update({_key(module, name): _encode(client) for name, client in exported.items()})
        for name, client in exported.items():
            out.pop(f"{_MOUNT_BLOCKED}{path}:{name}", None)
            if (found := client.fallback) is None:
                continue
            # A setting of the file itself is its text; one it imports is the key of its constant.
            key = setting_of(found.key, strings.constants) or dict(_import_keys(ctx)).get(found.key)
            if key:
                out |= {
                    f"{_MOUNT_SETTING}{path}:{name}": f"{key}\n{found.tail}",
                    _SETTING_ANY: "",
                }
    if out:
        out[_MOUNT_ANY] = ""
    return out


# axios verbs that take a body before their options.
_BODY_VERBS = frozenset({"post", "put", "patch"})


def _local(content: str, pos: int, raw: str) -> str:
    """*raw*, or the value it holds at *pos* when it is a plain local name."""
    if _LOCAL_NAME_RE.fullmatch(raw):
        return js_local_value(content, raw, pos) or raw
    return raw


def _request(
    verb: str | None,
    args: list[str],
    client: _Client,
    strings: FileStrings,
    local: Callable[[str], str],
) -> tuple[str, str] | None:
    """``(method, url)`` a call names: ``x.post(url)``, ``x(url, { method })``,
    ``x({ url, method })``, ``x.request('GET', url)``.

    A base in the call's own options (``axios.get(url, { baseURL })``) wins over
    the client's, as it does at run time. *local* reads a local name the
    config object or the URL is held in (``request(options, cb)``).
    """
    if not args:
        return None
    args = [local(args[0]), *args[1:]]
    library = client.library
    if verb is not None and verb != "request":
        url_raws, method = args[:1], verb.upper()
        options = args[2:3] if library.body_first and verb in _BODY_VERBS else args[1:2]
    elif verb == "request" and library.request == "method":
        named = method_from_argument(args[0])
        if named is None:
            return None  # a variable, or an `HttpRequest` object
        url_raws, method, options = args[1:2], named, args[2:3]
    else:
        config = args[0].startswith("{")
        if verb == "request" and not config:
            return None  # `request` takes a config object
        url_raws = select_argument(args[:1], Arg(keys=library.url_keys)) if config else args[:1]
        options = args[:1] if config else args[1:2]
        method = method_from_options(options) or "GET"
    url = strings.text(local(url_raws[0])) if url_raws else None
    if url is None:
        return None
    base, found = _base(options, library, strings)
    if base is not None:
        client = _own_setting(_Client(library, base, fallback=found), strings)
    return method, join_base(client.base, url)


class FieldScope:
    """The class fields in scope at a call, settled into the file's strings.

    Only the innermost class holding the call is in scope, so a field of one
    class never folds into another's URL, and inside a static member only the
    class's static fields are. Holes are allowed, and a field built on
    another (``users = `${this.base}/users```) resolves on the second round,
    once the first has settled ``this.base``.
    """

    def __init__(self, strings: FileStrings) -> None:
        self._strings = strings
        self._classes: list[ClassFields] | None = None
        self._cache: dict[tuple[int, bool], dict[str, str]] = {}
        self._current: dict[str, str] | None = None

    def raw(self, name: str) -> str | None:
        """The source text the class entered last sets field *name* (``this.x``) to."""
        return self._current.get(name) if self._current else None

    def _resolve_fields(self, found: ClassFields, is_static: bool) -> dict[str, str]:
        chain = [found]
        seen = {found.name}
        current = found
        while current.base_name:
            if current.base_name in seen:
                break
            seen.add(current.base_name)
            base = next((c for c in self._classes or () if c.name == current.base_name), None)
            if base is None:
                break
            chain.append(base)
            current = base
        merged: dict[str, str] = {}
        for cls in reversed(chain):
            merged.update(cls.static_fields if is_static else cls.fields)
        return merged

    def enter(self, pos: int) -> None:
        if self._classes is None:
            self._classes = js_class_fields(self._strings.content)
            self._cache = {}
        found = next((c for c in self._classes if c.start <= pos < c.end), None)
        if found is None:
            fields = None
        else:
            is_static = any(a <= pos < b for a, b in found.static_spans)
            key = (found.start, is_static)
            if key not in self._cache:
                self._cache[key] = self._resolve_fields(found, is_static)
            fields = self._cache[key]
        if fields == self._current:
            return
        settled = self._strings.settled
        for name in self._current or ():
            settled.pop(name, None)
        self._current = fields
        if not fields:
            return
        for _ in range(2):
            for name, rhs in fields.items():
                text = self._strings.text(rhs)
                if text is not None:
                    settled[name] = text


def _should_scan_clients(ctx: ScanContext) -> bool:
    """Whether *ctx* can call a client: it names a library, or imports with one exported.

    Read through the file's token memo, so the readers asking per file
    (client calls, thin wrappers) search the text once.
    """
    return (
        ctx.has_any(_SPECIFIERS)
        or ctx.has_any(_GLOBAL_NAMES)
        or (_MOUNT_ANY in ctx.mounts and ctx.has_any(("import", "require")))
    )


# `base + '/'` before the name: a lone separator after a base the code holds elsewhere.
_SEPARATOR_AFTER_BASE_RE = re.compile(r"""[A-Za-z_$)\]][\w$.]*\s*\+\s*(['"`])/\1\s*$""")

# A literal path ending in a separator before the name (`'/profiles/'`).
_LITERAL_SEPARATOR_RE = re.compile(r"""(['"`])[^'"`]*[^/'"`]/\1\s*$""")

# A parameter named for one value in a segment (`id`, `petId`, `username`, `slug`).
_ID_PARAM_RE = re.compile(r"(?i)(?:id|name|slug|uuid|code)s?$")


# A parameter named for a path its callers pass, never an id in one segment.
_PATH_PARAM_RE = re.compile(r"(?i)(?:path|url|uri|endpoint|route|resource|href)(?:name)?s?$")


def _unparenthesised(text: str) -> str:
    """*text* without balanced outer parentheses, as the string resolver reads it."""
    text = text.strip()
    while text.startswith("(") and match_paren(text, 0) == len(text) - 1:
        text = text[1:-1].strip()
    return text


def _separates_segment(before: str, name: str) -> bool:
    """Whether the URL text *before* a trailing ``+ name`` ends a segment for *name*.

    ``this.entityUrl + '/' + petId`` puts an id in a segment of its own, so
    the call is a route even though ``petId`` is the function's first
    parameter. ``'/api/' + url`` is a wrapper's prefix, and so is
    ``API_URL + '/' + path``: a parameter named for a path is its callers'.
    After a bare literal the name must read as one value
    (``'/profiles/' + username``), since ``'/api/' + p`` is as likely a
    wrapper's prefix, as `` `/profiles/${username}` `` is already a route.
    """
    if _PATH_PARAM_RE.search(name):
        return False
    if _SEPARATOR_AFTER_BASE_RE.search(before):
        return True
    return (
        _LITERAL_SEPARATOR_RE.search(before) is not None and _ID_PARAM_RE.search(name) is not None
    )


def _extract_client_call_contract(
    ctx: ScanContext,
    client: _Client,
    verb: str | None,
    args: list[str],
    offset: int,
    strings: FileStrings,
) -> Contract | None:
    library = client.library
    if (verb in VERBS and not library.verbs) or (verb is None and library.typed):
        return None
    if verb == "request" and not library.request:
        return None
    request = _request(verb, args, client, strings, partial(_local, ctx.content, offset))
    if request is None:
        return None
    method, url = request
    if not is_rooted_url(url):
        return None  # relative to a base this cannot see
    url_text = _unparenthesised(args[0])
    glued = re.search(r"\+\s*([A-Za-z_$][\w$]*)\s*$", url_text)
    if (
        glued
        and not _separates_segment(url_text[: glued.start()], glued.group(1))
        and js_first_parameter_scope(ctx.content, glued.group(1), offset)
    ):
        return None  # the wrapper's own request: its callers name the path
    return build_consumer_contract(
        ctx,
        method=method,
        url=url,
        client=library.name,
        line=line_at(ctx.content, offset),
        origin=ContractOrigin.INSTANCE_BASE if client.base else ContractOrigin.CLIENT_CALL,
        offset=offset,
    )


def client_calls(
    ctx: ScanContext, answered: Collection[int] = ()
) -> tuple[list[Contract], frozenset[str]]:
    """Consumer contracts for the library and instance calls in *ctx*, and the names read.

    A call that starts at one of *answered* is another reader's.
    """
    content = ctx.content
    if not _should_scan_clients(ctx):
        return [], frozenset()
    strings = file_strings(ctx)
    if strings is None:
        return [], frozenset()
    imports = _imports(content)
    strings.settled.update(imported_constants(ctx))
    strings.settled.update(imported_environment(ctx, imports))
    strings.settled.update(imported_exports(ctx, imports))
    settle_url_builders(ctx, imports, strings)
    clients = _file_clients(ctx, imports, strings).callable
    # `ofetch(url)` is a fetch call the fetch reader already reads.
    names = tuple(n for n, c in clients.items() if not (c.direct and not c.library.verbs))
    if not names:
        return [], frozenset()
    fields = FieldScope(strings)
    out: list[Contract] = []
    for _call, args, m, here in call_sites(
        ctx, _calls_for(names), strings, uncommented=True
    ):
        if any("this." in a for a in args[:3]):
            fields.enter(m.start())  # read only for a call whose URL may name a field
        if m.start() in answered or not receiver_at(content, m.start(), _QUALIFIER_RE):
            continue
        c = _extract_client_call_contract(
            ctx, clients[m.group("recv")], m.group("verb"), args, m.start(), here
        )
        if c is not None:
            out.append(c)
    return out, frozenset(names)


__all__ = ["FieldScope", "client_calls", "client_mounts", "file_client_names"]
