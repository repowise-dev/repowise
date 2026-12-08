"""Flask HTTP provider dialect: ``@app.route('/users/<int:id>')``.

The decorator is recognised by ``ingestion.framework_routes``, shared with the
graph-edge builder that reads the same ``register_blueprint`` call.

The real path is three segments stitched together, the same two-level shape
FastAPI has: a cross-file ``register_blueprint(bp, url_prefix=...)`` mount, the
in-file ``Blueprint(..., url_prefix=...)`` binding, and the decorator path.
Flask lets the registration override the blueprint's own prefix, so the mount
wins wherever both are present.

Routes registered by call (``add_url_rule``, flask-restful's
``add_resource``) and class-based views (``MethodView``, a flask-smorest
``@blp.route`` on a class) are read by :mod:`.flask_views`, which names the
method each verb reaches.

Ceilings, stated rather than guessed at:

- A ``methods=`` list or a ``url_prefix=`` naming a constant rather than a
  literal refuses the route: the verbs, or the mount, are spelled in another
  file, and serving the decorator's own path would publish an endpoint nothing
  answers.

An app, blueprint, ``Api`` or restx ``Namespace`` another module binds is
read through :mod:`.flask_bindings`: ``from app.admin import admin`` then
``@admin.route(...)`` serves under ``admin``'s own prefix, and a restx
``@ns.route`` on a ``Resource`` serves where ``api.add_namespace`` mounts the
namespace.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING

from repowise.core.ingestion.framework_routes import (
    HTTP_METHODS,
    flask_blueprints,
    flask_routes,
)

from ..base import line_at
from ..langs import PYTHON
from .dialect import build_provider_contract
from .flask_bindings import Bindings, collect
from .flask_views import ClassViewRoutes
from .mounts import compose_prefix, router_prefixes

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext

# Namespaced so a blueprint name cannot collide with a FastAPI router variable
# in the one mount map every provider dialect shares.
_MOUNT_PREFIX = "flask:"

# `route`, `get` and `post` are ordinary attribute names, so the file has to
# prove its decorators are Flask's before they become endpoints: without this
# an `@app.route` on any other object is read as a route.
_FLASK_IMPORT_RE = re.compile(
    r"^[^\S\n]*(?:from\s+flask(?:\.[\w.]+)?\s+import\b|import\s+flask\b)|flask\.Blueprint",
    re.MULTILINE,
)

#: Names conventionally holding an app or a blueprint where the binding is in
#: another file (an application factory, a package ``__init__``).
_DEFAULT_APP_NAMES = frozenset({"app", "bp", "blueprint", "api"})

#: The constructors binding an app or a blueprint in the file, imported by name
#: or spelled through the module (``flask.Blueprint(...)``).
_APP_CTORS = r"(?:flask\.)?(?:Blueprint|Flask)"

#: Recorded for a blueprint registered at a prefix this cannot read
#: (``url_prefix=PREFIX``). The blueprint is mounted somewhere, and not at the
#: prefix it declares itself, so its routes are refused rather than published at
#: a path nothing serves.
_UNKNOWN_MOUNT = "?unresolved"


#: flask-restful and flask-restx modules: a ``Resource`` file need not import
#: Flask itself. Only their class-based routes are read in such a file.
_RESTFUL_IMPORT_RE = re.compile(
    r"^[^\S\n]*(?:from|import)\s+flask_(?:restful|restx)\b",
    re.MULTILINE,
)


def registered_prefix(mounts: Mapping[str, str], var: str) -> str | bool | None:
    """Where a ``register_blueprint`` call mounts the blueprint named *var*:
    the prefix, None when no call names one, False when it cannot be read."""
    found = mounts.get(_MOUNT_PREFIX + var)
    if found == _UNKNOWN_MOUNT:
        return False
    return found


def restful_file(content: str) -> bool:
    """True when *content* imports flask-restful or flask-restx."""
    return "flask_rest" in content and _RESTFUL_IMPORT_RE.search(content) is not None


def flask_file(content: str) -> bool:
    """True when *content* is a Flask module, so its decorators are routes.

    Every other reader of a Python file asks this before treating ``@x.route``
    or ``@x.get`` as an endpoint: both are ordinary attribute names, and the
    import is the only thing in the text that says otherwise.
    """
    return "flask" in content and _FLASK_IMPORT_RE.search(content) is not None


class FlaskDialect:
    name = "flask"
    extensions = PYTHON
    # Beyond Flask files: a route on an app, blueprint, Api or namespace
    # another module binds (checked against the mounts before any parse).
    requires = ("flask", ".route(", "add_resource(", "add_url_rule(")
    mount_requires = ("flask", "add_namespace")

    def collect_mounts(self, ctx: ScanContext) -> dict[str, str]:
        """``register_blueprint(bp, url_prefix=...)`` mounts declared in the file.

        Keyed by the blueprint expression's final name segment (``views.bp`` ->
        ``bp``), which is the name its own file binds. Only registrations
        carrying an explicit prefix are recorded; the rest leave the blueprint's
        own ``url_prefix`` in charge. A prefix the registration names but this
        cannot read is recorded as unknown, which refuses the routes below it.
        """
        is_flask = flask_file(ctx.content)
        # A file may mount an imported namespace on an imported Api and import
        # neither Flask nor a REST extension itself.
        mounts_ns = "add_namespace" in ctx.content
        if not is_flask and not restful_file(ctx.content) and not mounts_ns:
            return {}
        out: dict[str, str] = collect(ctx)
        for mount in flask_blueprints(ctx.content) if is_flask else ():
            if mount.prefix is None:
                out[_MOUNT_PREFIX + mount.var.split(".")[-1]] = _UNKNOWN_MOUNT
            elif mount.prefix:
                out[_MOUNT_PREFIX + mount.var.split(".")[-1]] = mount.prefix
        return out

    def extract(self, ctx: ScanContext) -> list[Contract]:
        bindings = Bindings(ctx)
        is_flask = flask_file(ctx.content)
        # A file importing neither Flask nor a REST extension still registers
        # routes on an app, blueprint, Api or namespace it imports.
        if not is_flask and not restful_file(ctx.content) and not _uses_bound(ctx, bindings):
            return []
        # The conventional names and in-file bindings count only in a Flask file.
        prefixes = router_prefixes(ctx.content, _APP_CTORS) if is_flask else {}
        known = set(prefixes) | _DEFAULT_APP_NAMES if is_flask else set()
        mount = _mounter(ctx, prefixes, known, bindings)
        views = ClassViewRoutes(ctx, mount, bindings)
        out: list[Contract] = []
        for route in flask_routes(ctx.content):
            prefix = mount(route.receiver)
            if prefix is None or route.verb not in HTTP_METHODS:
                continue
            line = line_at(ctx.content, route.offset)
            if route.handler is None and views.on_class(line):
                continue  # a view class: its verbs and methods are read below
            c = build_provider_contract(
                ctx,
                method=route.verb,
                path_raw=compose_prefix(prefix, route.path or ""),
                framework="flask",
                line=line,
                handler=route.handler,
            )
            if c is not None:
                out.append(c)
        out.extend(views.contracts())
        return out


def _mounter(
    ctx: ScanContext, prefixes: dict[str, str], known: set[str], bindings: Bindings
) -> Callable[[str], str | None]:
    def mount(receiver: str) -> str | None:
        """Where *receiver*'s routes are served; None when it is not an app or
        blueprint here, or is mounted at a prefix this cannot read."""
        # An app or blueprint another module binds and this one imports, even
        # under a conventional name (`from app.admin import admin as bp`).
        if receiver not in known or (receiver not in prefixes and bindings.bound(receiver)):
            served = bindings.name(receiver)
            return served.prefix if served and served.kind in ("app", "bp") else None
        # A registration prefix replaces the blueprint's own, as Flask does.
        found = ctx.mounts.get(_MOUNT_PREFIX + receiver)
        if found == _UNKNOWN_MOUNT:
            return None
        return prefixes.get(receiver, "") if found is None else found

    return mount


_CALL_RECEIVER_RE = re.compile(r"\b(\w+)\s*\.\s*(?:add_resource|add_url_rule)\s*\(")


def _uses_bound(ctx: ScanContext, bindings: Bindings) -> bool:
    """Whether a route in *ctx*'s file hangs off a name another module binds."""
    receivers = {r.receiver for r in flask_routes(ctx.content)}
    receivers.update(m.group(1) for m in _CALL_RECEIVER_RE.finditer(ctx.content))
    return any(bindings.bound(r) for r in receivers)
