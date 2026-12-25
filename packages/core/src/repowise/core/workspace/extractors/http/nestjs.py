"""NestJS HTTP provider dialect: ``@Controller`` classes and their verb decorators.

``@Get(':id')`` names the verb and the sub-path; the ``@Controller('cats')``
above it names the prefix (a string, an array of them, or ``{ path }``).
Where the app serves them comes from its bootstrap: ``app.setGlobalPrefix``
(with its ``exclude`` list) and URI versioning (``app.enableVersioning``,
``@Version``, ``@Controller({ version })``). Those calls sit in ``main.ts`` or
a helper it calls, so they travel through the orchestrator's mount pass keyed
by the app's root: the path above the declaring file's first ``src``
directory, else its directory. A ``NestFactory.create`` file marks a root too,
so an app with no prefix of its own does not inherit one from a root above it.
A controller takes the nearest root above it; one under no root (an Nx
library) takes the setting every app in the repo shares, and is refused when
they differ.

A prefix, version or path named by a constant is read through the file's own
constants and those it imports (:mod:`.js_constants`). A route whose place the
source does not settle (a prefix from the environment) is not guessed: it is
left out and counted through :meth:`..base.ScanContext.note_unresolved`.

Ceilings: an ``exclude`` list this cannot read (an imported array) excludes
nothing, so those few routes read as prefixed; ``RouterModule`` paths are not
read.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ..base import line_at
from ..calls import Call, call_sites, decorated_member
from ..langs import JS_TS
from ..strings import Arg, select_argument
from .dialect import build_provider_contract
from .js_constants import ImportingStrings
from .mounts import compose_prefix, declare_mount, declared_mount, declared_names
from .paths import normalize_http_path

if TYPE_CHECKING:
    from collections.abc import Mapping

    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext
    from ..calls import FileStrings

_NEST_COMMON = ("@nestjs/common",)
_FIRST = Arg(pos=0)
_PATH_KEY = Arg(keys=("path",))
_NEUTRAL = "VERSION_NEUTRAL"

_APP_MOUNT = "nest-app:"
_PREFIX_MOUNT = "nest-prefix:"
_VERSION_MOUNT = "nest-version:"

# `@Sse('events')` serves a GET. `@All`, `@Head`, `@Options` and `@Search`
# name no verb the contract layer records.
_VERBS = {
    "Get": "GET",
    "Post": "POST",
    "Put": "PUT",
    "Delete": "DELETE",
    "Patch": "PATCH",
    "Sse": "GET",
}

_CONTROLLER = Call(re.compile(r"@Controller\s*\("), JS_TS, _NEST_COMMON)
_ROUTE = Call(re.compile(rf"@(?P<verb>{'|'.join(_VERBS)})\s*\("), JS_TS, _NEST_COMMON)
_VERSION = Call(re.compile(r"@Version\s*\("), JS_TS, _NEST_COMMON)
_GLOBAL_PREFIX = Call(re.compile(r"\.setGlobalPrefix\s*\("), JS_TS, ("setGlobalPrefix",))
_VERSIONING = Call(re.compile(r"\.enableVersioning\s*\("), JS_TS, ("enableVersioning",))
_FACTORY = "NestFactory.create"

# `exclude: ['admin/(.*)']` and `'files/*'` cover what is below a path; Nest
# 11's `'files/{*splat}'` covers the path itself too.
_WILDCARD_TAIL_RE = re.compile(r"/?(?:\(\.\*\)|\*[\w$]*|(?P<splat>\{\*[\w$]*\}))$")


@dataclass(frozen=True)
class _Controller:
    offset: int
    name: str
    paths: list[str] | None  # None: unreadable
    member: int  # offset of the class name, which a class `@Version` decorates
    version: list[str] | None | bool  # False: not given


@dataclass(frozen=True)
class _Route:
    offset: int
    verb: str
    paths: list[str] | None
    handler: str | None
    member: int


def _paths(args: list[str], strings: FileStrings) -> list[str] | None:
    """The paths a decorator's first argument names, ``[""]`` for none; ``None`` if unreadable.

    ``{ path, host, version }`` carries its path under a key; an object with
    no ``path`` serves at the root, as no argument does.
    """
    if not args:
        return [""]
    values, refused = strings.resolve(args[:1], _PATH_KEY if args[0].startswith("{") else _FIRST)
    return None if refused else values or [""]


def _versions(raws: list[str], strings: FileStrings) -> list[str] | None:
    """The versions *raws* name (``""``: version-neutral), or ``None`` if unreadable."""
    out: list[str] = []
    for raw in raws:
        if raw.endswith(_NEUTRAL):
            out.append("")
            continue
        values, refused = strings.resolve([raw], _FIRST)
        if refused or not values:
            return None
        out.extend(values)
    return out


def _app_root(rel_path: str) -> str:
    parts = rel_path.split("/")[:-1]
    if "src" in parts:
        parts = parts[: parts.index("src")]
    return "/".join(parts)


def _root_setting(mounts: Mapping[str, str], root: str) -> tuple[str | None, str | None] | None:
    """The ``(prefix, versioning)`` mount values *root* declares (``None``: not declared).

    ``None`` overall when one it declares cannot be read, or two files disagree.
    """
    out: list[str | None] = []
    for kind in (_PREFIX_MOUNT, _VERSION_MOUNT):
        declared, value = declared_mount(mounts, kind + root)
        if declared and value is None:
            return None
        out.append(value)
    return out[0], out[1]


def _is_root(mounts: Mapping[str, str], root: str) -> bool:
    if _APP_MOUNT + root in mounts:
        return True
    return any(declared_mount(mounts, kind + root)[0] for kind in (_PREFIX_MOUNT, _VERSION_MOUNT))


def _app_settings(mounts: Mapping[str, str], rel_path: str) -> tuple[str | None, str | None] | None:
    """The ``(prefix, versioning)`` of the app serving *rel_path*; ``None`` to refuse it."""
    parts = rel_path.split("/")[:-1]
    for depth in range(len(parts), -1, -1):
        root = "/".join(parts[:depth])
        if _is_root(mounts, root):
            return _root_setting(mounts, root)
    roots = {k[len(_APP_MOUNT) :] for k in mounts if k.startswith(_APP_MOUNT)}
    roots.update(declared_names(mounts, _PREFIX_MOUNT), declared_names(mounts, _VERSION_MOUNT))
    if not roots:
        return None, None
    settings = {_root_setting(mounts, root) for root in roots}
    return settings.pop() if len(settings) == 1 else None


def _excluded(route: str, method: str, exclude: list[list[str]]) -> bool:
    """Whether the global prefix's ``exclude`` list names *route*."""
    norm = normalize_http_path(route)
    for verb, pattern in exclude:
        if verb and verb != method:
            continue
        tail = _WILDCARD_TAIL_RE.search(pattern)
        if tail is None:
            if normalize_http_path(pattern) == norm:
                return True
            continue
        head = normalize_http_path(pattern[: tail.start()])
        below = head == "/" or norm.startswith(head + "/")
        if below or (tail.group("splat") and norm == head):
            return True
    return False


def _global_prefix(args: list[str], strings: FileStrings) -> str | None:
    """``setGlobalPrefix(args)`` as mount JSON: the prefix and its readable excludes."""
    values, refused = strings.resolve(args[:1], _FIRST)
    if refused or len(values) != 1:
        return None
    exclude: list[list[str]] = []
    for raw in select_argument(args[1:], Arg(keys=("exclude",))):
        # `{ path, method: RequestMethod.GET }` or a bare path.
        paths, _ = strings.resolve([raw], _PATH_KEY if raw.startswith("{") else _FIRST)
        method = select_argument([raw], Arg(keys=("method",))) if raw.startswith("{") else []
        verb = method[0].rpartition(".")[2].upper() if method else ""
        exclude.extend([verb if verb != "ALL" else "", p] for p in paths)
    return json.dumps({"prefix": values[0], "exclude": exclude})


def _versioning(args: list[str], strings: FileStrings) -> str | None:
    """``enableVersioning(args)`` as mount JSON when it versions by URI.

    ``""`` when it versions by header or media type, which leaves paths alone;
    ``None`` when what shapes the path cannot be read (options held in a variable).
    """
    if args and not args[0].startswith("{"):
        return None
    kind = select_argument(args, Arg(keys=("type",)))
    if kind and not kind[0].endswith("URI"):
        return ""
    prefix = select_argument(args, Arg(keys=("prefix",)))
    segment: str | None = "v"
    if prefix:
        values, refused = strings.resolve(prefix, _FIRST)
        segment = "" if prefix[0] == "false" else None if refused or not values else values[0]
    default = _versions(select_argument(args, Arg(keys=("defaultVersion",))), strings)
    if segment is None or default is None:
        return None
    return json.dumps({"prefix": segment, "default": default})


def _route_versions(
    route: _Route, owner: _Controller, decorated: dict[int, list[str] | None], default: list[str]
) -> list[str] | None:
    """The versions a route serves: its own ``@Version``, else its controller's, else the default."""
    if route.member in decorated:
        return decorated[route.member]
    if owner.member in decorated:
        return decorated[owner.member]
    return default if owner.version is False else owner.version


@dataclass(frozen=True)
class _Declared:
    """What one file's decorators declare."""

    controllers: list[_Controller]  # in file order
    routes: list[_Route]
    versions: dict[int, list[str] | None]  # member offset -> its `@Version`

    def owner(self, route: _Route) -> _Controller | None:
        return next((c for c in reversed(self.controllers) if c.offset < route.offset), None)


def _read_file(ctx: ScanContext) -> _Declared:
    """The controllers, routes and versions *ctx*'s decorators declare."""
    strings = ImportingStrings(ctx)
    declared = _Declared([], [], {})
    for shape, args, m, _ in call_sites(ctx, (_CONTROLLER, _ROUTE, _VERSION), strings, empty=True):
        member = decorated_member(ctx.content, m.start())
        if member is None:
            continue
        name, at = member.group("name"), member.start("name")
        if shape is _ROUTE:
            handler = None if member.group("cls") else name
            verb = _VERBS[m.group("verb")]
            declared.routes.append(_Route(m.start(), verb, _paths(args, strings), handler, at))
        elif shape is _VERSION:
            declared.versions[at] = _versions(select_argument(args, _FIRST), strings)
        elif member.group("cls"):
            given = select_argument(args[:1], Arg(keys=("version",)))
            version = _versions(given, strings) if given else False
            declared.controllers.append(
                _Controller(m.start(), name, _paths(args, strings), at, version)
            )
    declared.controllers.sort(key=lambda c: c.offset)
    return declared


@dataclass(frozen=True)
class _App:
    """Where one app serves its routes: its global prefix and URI versioning."""

    prefix: dict[str, Any] | None
    versioning: dict[str, Any] | None

    @classmethod
    def read(cls, settings: tuple[str | None, str | None]) -> _App:
        prefix, versioning = (json.loads(s) if s is not None else None for s in settings)
        return cls(prefix, versioning)

    def serves(
        self, route: _Route, owner: _Controller, decorated: dict[int, list[str] | None]
    ) -> list[str] | None:
        """The full paths *route* is served at, or None when one cannot be read."""
        if owner.paths is None or route.paths is None:
            return None
        segments = [""]
        if self.versioning is not None:
            versions = _route_versions(route, owner, decorated, self.versioning["default"])
            if versions is None:
                return None
            segments = [self.versioning["prefix"] + v if v else "" for v in versions] or [""]
        out: list[str] = []
        for base in owner.paths:
            for sub in route.paths:
                path = compose_prefix(base, sub)
                head = self._head(path, route.verb)
                out += [compose_prefix(compose_prefix(head, seg), path) for seg in segments]
        return out

    def _head(self, path: str, verb: str) -> str:
        if self.prefix is None or _excluded(path, verb, self.prefix["exclude"]):
            return ""
        return self.prefix["prefix"]


class NestDialect:
    name = "nestjs"
    extensions = JS_TS
    requires = ("@Controller", _FACTORY, *_GLOBAL_PREFIX.requires, *_VERSIONING.requires)

    def collect_mounts(self, ctx: ScanContext) -> dict[str, str]:
        out: dict[str, str] = {}
        root = _app_root(ctx.rel_path)
        if _FACTORY in ctx.content:
            out[_APP_MOUNT + root] = ""
        for shape, args, _m, strings in call_sites(
            ctx, (_GLOBAL_PREFIX, _VERSIONING), ImportingStrings(ctx), empty=True
        ):
            if shape is _GLOBAL_PREFIX:
                out.update(declare_mount(_PREFIX_MOUNT + root, _global_prefix(args, strings)))
            elif (setting := _versioning(args, strings)) != "":
                out.update(declare_mount(_VERSION_MOUNT + root, setting))
        return out

    def extract(self, ctx: ScanContext) -> list[Contract]:
        if "@Controller" not in ctx.content or _NEST_COMMON[0] not in ctx.content:
            return []
        declared = _read_file(ctx)
        settings = _app_settings(ctx.mounts, ctx.rel_path)
        app = _App.read(settings) if settings is not None else None
        out: list[Contract] = []
        for route in declared.routes:
            owner = declared.owner(route)
            if owner is None:
                continue
            paths = app.serves(route, owner, declared.versions) if app is not None else None
            if paths is None:
                ctx.note_unresolved(route.offset)
                continue
            line = line_at(ctx.content, route.offset)
            handler = f"{owner.name}.{route.handler}" if route.handler else None
            for path in paths:
                c = build_provider_contract(
                    ctx,
                    method=route.verb,
                    path_raw=path if path.startswith("/") else "/" + path,
                    framework=self.name,
                    line=line,
                    handler=handler,
                )
                if c is not None:
                    out.append(c)
        return out
