"""Django class-based views and Django REST framework viewsets: which verbs a
view serves and which method answers each; and the verbs a function view's
``@api_view([...])`` or ``@require_http_methods([...])`` allows.

Django's ``View.dispatch`` calls the method named after the request verb, when
the verb is in ``http_method_names``. A DRF viewset is the same dispatch after
its router has bound each verb to an action (``GET`` on a list route ->
``list``) and kept only the actions the viewset has. Both are read by walking
the view's bases in Python's own order (C3, :class:`.flask_views.ClassViews`)
through the repository's symbols, with Django's and DRF's own classes known by
name (:data:`_LIBRARY`): the first class binding a name is the one Python runs.

The handler of a verb is that method when the repository defines it. When it is
the framework's own (``ListModelMixin.list``), the view class the URLconf or
router names is the handler: the request runs in its code and the framework's,
and no other repository function is a closer answer.

Precision over recall, every refusal stated:

- a base the repo does not define and that is not in :data:`_LIBRARY` may
  define any verb or ``dispatch``, so the view resolves to nothing;
- a ``dispatch`` the repo defines that never calls ``super().dispatch`` routes
  however it likes, and an ``http_method_names`` this cannot read may drop any
  verb: neither view resolves;
- an ``@action`` whose ``detail``, ``methods`` or ``url_path`` is not a literal
  (or whose path is a regex matching more than one path) is left out;
- a router class the repo subclasses resolves only when it overrides nothing
  but its root view, and its ``__init__`` at most adds verbs to the list or
  detail route by a literal ``self.routes[i].mapping.update({...})``.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple

from repowise.core.ingestion.framework_routes import django_prefix

from .flask_views import ClassViews, Handler, _dotted, _keyword, _Module, _string

if TYPE_CHECKING:
    from repowise.core.workspace.repo_index import RepoIndex

    from ..base import ScanContext

_Node = tuple[str, ...]

_V = "django.views.generic.base.View"
_API = "rest_framework.views.APIView"
_GENERIC = "rest_framework.generics.GenericAPIView"
_SET_MIXIN = "rest_framework.viewsets.ViewSetMixin"
_GENERIC_SET = "rest_framework.viewsets.GenericViewSet"
_SIMPLE_ROUTER = "rest_framework.routers.SimpleRouter"


def _m(name: str) -> str:
    return f"rest_framework.mixins.{name}ModelMixin"


def _g(name: str) -> str:
    return f"rest_framework.generics.{name}APIView"


def _detail(name: str) -> str:
    return f"django.views.generic.detail.{name}"


def _list(name: str) -> str:
    return f"django.views.generic.list.{name}"


def _edit(name: str) -> str:
    return f"django.views.generic.edit.{name}"


def _dates(name: str) -> str:
    return f"django.views.generic.dates.{name}"


_CTX = "django.views.generic.base.ContextMixin"
_TRM = "django.views.generic.base.TemplateResponseMixin"
_ARCHIVES = (
    "ArchiveIndexView", "YearArchiveView", "MonthArchiveView", "WeekArchiveView",
    "DayArchiveView", "TodayArchiveView",
)  # fmt: skip


#: Django's and DRF's classes a view may extend: their bases, in order.
_LIBRARY: dict[str, tuple[str, ...]] = {
    "object": (),
    _V: ("object",),
    _CTX: ("object",),
    _TRM: ("object",),
    "django.views.generic.base.TemplateView": (_TRM, _CTX, _V),
    "django.views.generic.base.RedirectView": (_V,),
    # Django's generic display, editing and date views (django/views/generic/
    # detail.py, list.py, edit.py, dates.py at 5.2), each with its bases in order.
    _detail("SingleObjectMixin"): (_CTX,),
    _detail("BaseDetailView"): (_detail("SingleObjectMixin"), _V),
    _detail("SingleObjectTemplateResponseMixin"): (_TRM,),
    _detail("DetailView"): (
        _detail("SingleObjectTemplateResponseMixin"),
        _detail("BaseDetailView"),
    ),
    _list("MultipleObjectMixin"): (_CTX,),
    _list("BaseListView"): (_list("MultipleObjectMixin"), _V),
    _list("MultipleObjectTemplateResponseMixin"): (_TRM,),
    _list("ListView"): (_list("MultipleObjectTemplateResponseMixin"), _list("BaseListView")),
    _edit("FormMixin"): (_CTX,),
    _edit("ModelFormMixin"): (_edit("FormMixin"), _detail("SingleObjectMixin")),
    _edit("ProcessFormView"): (_V,),
    _edit("BaseFormView"): (_edit("FormMixin"), _edit("ProcessFormView")),
    _edit("FormView"): (_TRM, _edit("BaseFormView")),
    _edit("BaseCreateView"): (_edit("ModelFormMixin"), _edit("ProcessFormView")),
    _edit("CreateView"): (_detail("SingleObjectTemplateResponseMixin"), _edit("BaseCreateView")),
    _edit("BaseUpdateView"): (_edit("ModelFormMixin"), _edit("ProcessFormView")),
    _edit("UpdateView"): (_detail("SingleObjectTemplateResponseMixin"), _edit("BaseUpdateView")),
    _edit("DeletionMixin"): ("object",),
    _edit("BaseDeleteView"): (
        _edit("DeletionMixin"),
        _edit("FormMixin"),
        _detail("BaseDetailView"),
    ),
    _edit("DeleteView"): (_detail("SingleObjectTemplateResponseMixin"), _edit("BaseDeleteView")),
    **{
        _dates(n): ("object",)
        for n in ("YearMixin", "MonthMixin", "DayMixin", "WeekMixin", "DateMixin")
    },
    _dates("BaseDateListView"): (_list("MultipleObjectMixin"), _dates("DateMixin"), _V),
    _dates("BaseArchiveIndexView"): (_dates("BaseDateListView"),),
    _dates("BaseYearArchiveView"): (_dates("YearMixin"), _dates("BaseDateListView")),
    _dates("BaseMonthArchiveView"): (
        _dates("YearMixin"),
        _dates("MonthMixin"),
        _dates("BaseDateListView"),
    ),
    _dates("BaseWeekArchiveView"): (
        _dates("YearMixin"),
        _dates("WeekMixin"),
        _dates("BaseDateListView"),
    ),
    _dates("BaseDayArchiveView"): (
        _dates("YearMixin"),
        _dates("MonthMixin"),
        _dates("DayMixin"),
        _dates("BaseDateListView"),
    ),
    _dates("BaseTodayArchiveView"): (_dates("BaseDayArchiveView"),),
    **{
        _dates(n): (_list("MultipleObjectTemplateResponseMixin"), _dates(f"Base{n}"))
        for n in _ARCHIVES
    },
    _dates("BaseDateDetailView"): (
        _dates("YearMixin"),
        _dates("MonthMixin"),
        _dates("DayMixin"),
        _dates("DateMixin"),
        _detail("BaseDetailView"),
    ),
    _dates("DateDetailView"): (
        _detail("SingleObjectTemplateResponseMixin"),
        _dates("BaseDateDetailView"),
    ),
    # Defines `form_valid` and `get_success_message` only (contrib/messages/views.py).
    "django.contrib.messages.views.SuccessMessageMixin": ("object",),
    "django.contrib.auth.mixins.AccessMixin": ("object",),
    "django.contrib.auth.mixins.LoginRequiredMixin": ("django.contrib.auth.mixins.AccessMixin",),
    "django.contrib.auth.mixins.PermissionRequiredMixin": (
        "django.contrib.auth.mixins.AccessMixin",
    ),
    "django.contrib.auth.mixins.UserPassesTestMixin": ("django.contrib.auth.mixins.AccessMixin",),
    _API: (_V,),
    _GENERIC: (_API,),
    **{_m(n): ("object",) for n in ("Create", "List", "Retrieve", "Update", "Destroy")},
    _g("Create"): (_m("Create"), _GENERIC),
    _g("List"): (_m("List"), _GENERIC),
    _g("Retrieve"): (_m("Retrieve"), _GENERIC),
    _g("Destroy"): (_m("Destroy"), _GENERIC),
    _g("Update"): (_m("Update"), _GENERIC),
    _g("ListCreate"): (_m("List"), _m("Create"), _GENERIC),
    _g("RetrieveUpdate"): (_m("Retrieve"), _m("Update"), _GENERIC),
    _g("RetrieveDestroy"): (_m("Retrieve"), _m("Destroy"), _GENERIC),
    _g("RetrieveUpdateDestroy"): (_m("Retrieve"), _m("Update"), _m("Destroy"), _GENERIC),
    _SET_MIXIN: ("object",),
    "rest_framework.viewsets.ViewSet": (_SET_MIXIN, _API),
    _GENERIC_SET: (_SET_MIXIN, _GENERIC),
    "rest_framework.viewsets.ReadOnlyModelViewSet": (_m("Retrieve"), _m("List"), _GENERIC_SET),
    "rest_framework.viewsets.ModelViewSet": (
        *(_m(n) for n in ("Create", "Retrieve", "Update", "Destroy", "List")),
        _GENERIC_SET,
    ),
    "rest_framework.routers.BaseRouter": ("object",),
    _SIMPLE_ROUTER: ("rest_framework.routers.BaseRouter",),
    "rest_framework.routers.DefaultRouter": (_SIMPLE_ROUTER,),
}

#: The names each library class defines itself that this reads: verbs,
#: actions and ``dispatch``.
_DEFINES: dict[str, frozenset[str]] = {
    _V: frozenset({"dispatch"}),
    _API: frozenset({"dispatch"}),
    "django.views.generic.base.TemplateView": frozenset({"get"}),
    "django.views.generic.base.RedirectView": frozenset({"get", "post", "put", "patch", "delete"}),
    _detail("BaseDetailView"): frozenset({"get"}),
    _list("BaseListView"): frozenset({"get"}),
    _edit("ProcessFormView"): frozenset({"get", "post", "put"}),
    _edit("BaseCreateView"): frozenset({"get", "post"}),
    _edit("BaseUpdateView"): frozenset({"get", "post"}),
    _edit("DeletionMixin"): frozenset({"delete", "post"}),
    _edit("BaseDeleteView"): frozenset({"post"}),
    _dates("BaseDateListView"): frozenset({"get"}),
    _m("Create"): frozenset({"create"}),
    _m("List"): frozenset({"list"}),
    _m("Retrieve"): frozenset({"retrieve"}),
    _m("Update"): frozenset({"update", "partial_update"}),
    _m("Destroy"): frozenset({"destroy"}),
    _g("Create"): frozenset({"post"}),
    _g("List"): frozenset({"get"}),
    _g("Retrieve"): frozenset({"get"}),
    _g("Destroy"): frozenset({"delete"}),
    _g("Update"): frozenset({"put", "patch"}),
    _g("ListCreate"): frozenset({"get", "post"}),
    _g("RetrieveUpdate"): frozenset({"get", "put", "patch"}),
    _g("RetrieveDestroy"): frozenset({"get", "delete"}),
    _g("RetrieveUpdateDestroy"): frozenset({"get", "put", "patch", "delete"}),
    # Each checks access, then hands the request on to `super().dispatch`.
    **dict.fromkeys(
        (
            "django.contrib.auth.mixins.LoginRequiredMixin",
            "django.contrib.auth.mixins.PermissionRequiredMixin",
            "django.contrib.auth.mixins.UserPassesTestMixin",
        ),
        frozenset({"dispatch"}),
    ),
}

#: Library classes whose ``dispatch`` calls the verb's method.
_VERB_DISPATCH = frozenset({_V, _API})

#: Other importable spellings of the classes above.
_ALIASES: dict[str, str] = {
    "django.views.View": _V,
    "django.views.generic.View": _V,
    "django.views.generic.TemplateView": "django.views.generic.base.TemplateView",
    "django.views.generic.RedirectView": "django.views.generic.base.RedirectView",
    "rest_framework.generics.APIView": _API,
    # `django.views.generic` re-exports each generic view.
    **{
        f"django.views.generic.{n}": f(n)
        for f, names in (
            (_detail, ("DetailView",)),
            (_list, ("ListView",)),
            (_edit, ("FormView", "CreateView", "UpdateView", "DeleteView")),
            (_dates, (*_ARCHIVES, "DateDetailView")),
        )
        for n in names
    },
}

_VERBS = ("GET", "POST", "PUT", "PATCH", "DELETE")
#: A router's list and detail routes: verb -> action (``SimpleRouter.routes``
#: ``[0]`` and ``[2]``).
_LIST_MAP = {"GET": "list", "POST": "create"}
_DETAIL_MAP = {"GET": "retrieve", "PUT": "update", "PATCH": "partial_update", "DELETE": "destroy"}
#: What DRF's routers define or read: a repo subclass binding one of these
#: may route differently, unless it is one of :data:`_ROUTER_SAFE`. A name
#: DRF never reads (a helper such as ``extend``) leaves its routes alone.
_ROUTER_NAMES = frozenset(
    {
        "__init__", "register", "is_already_registered", "get_default_basename",
        "get_urls", "urls", "routes", "get_routes", "_get_dynamic_route",
        "get_method_map", "get_lookup_regex", "trailing_slash", "_base_pattern",
        "_default_value_pattern", "_url_conf", "registry", "include_root_view",
        "include_format_suffixes", "root_view_name", "default_schema_renderers",
        "APIRootView", "APISchemaView", "SchemaGenerator", "get_api_root_view",
    }
)  # fmt: skip
#: Overrides that leave the registered routes as DRF builds them (the root
#: view); ``__init__`` is read on its own (:func:`_init_ok`).
_ROUTER_SAFE = frozenset({"__init__", "get_api_root_view", "APIRootView", "root_view_name"})
_ACTION = "rest_framework.decorators.action"
#: Decorators that limit a function view's verbs (DRF 3.16 decorators.py,
#: Django 5.2 views/decorators/http.py).
_API_VIEW = "rest_framework.decorators.api_view"
_REQUIRE = "django.views.decorators.http.require_http_methods"
_REQUIRE_FIXED = {
    "django.views.decorators.http.require_GET": frozenset({"GET"}),
    "django.views.decorators.http.require_POST": frozenset({"POST"}),
    "django.views.decorators.http.require_safe": frozenset({"GET"}),  # and HEAD
}
_VERB_DECORATORS = frozenset({_API_VIEW, _REQUIRE, *_REQUIRE_FIXED})
_METHOD_DECORATOR = "django.utils.decorators.method_decorator"
_VERB_METHODS = frozenset(v.lower() for v in ("GET", "POST", "PUT", "PATCH", "DELETE"))


class RouteVerb(NamedTuple):
    """One verb a view serves at one path below its mount, and who answers it."""

    tail: str
    verb: str
    handler: Handler


@dataclass
class DjangoView:
    views: ClassViews
    node: _Node
    order: list[_Node]

    def first(self, name: str) -> tuple[_Node, str] | None:
        """The first class in the order binding *name*, and how (``def``,
        ``assign``, or ``lib`` for a framework class)."""
        for n in self.order:
            if n[0] == "base":
                if name in _DEFINES.get(n[1], ()):
                    return n, "lib"
                continue
            how = self.views.binding(n, name)
            if how is not None:
                return n, how
        return None

    def is_viewset(self) -> bool:
        return ("base", _SET_MIXIN) in self.order

    def dispatches_by_verb(self) -> bool:
        """Whether a request reaches the verb's method: every ``dispatch`` above
        the framework's only hands it on, each of its returns
        ``super().dispatch(...)`` (an early return answers some requests itself)."""
        for n in self.order:
            if n[0] == "base":
                if n[1] in _VERB_DISPATCH:
                    return True
                continue
            how = self.views.binding(n, "dispatch")
            if how is not None and not self.views.delegates(n, "dispatch"):
                return False
        return False

    def allowed(self) -> frozenset[str] | None:
        """The verbs ``http_method_names`` allows, upper-cased, or None when it
        cannot be read. Django compares the lower-cased request verb, so an
        upper-case entry allows nothing."""
        found = self.first("http_method_names")
        if found is None:
            return frozenset(_VERBS)
        node, how = found
        value = _class_value(self.views, node, "http_method_names") if how == "assign" else None
        names = _strings(value)
        if names is None:
            return None
        return frozenset(n.upper() for n in names if n == n.lower())

    def handler(self, name: str) -> Handler | None:
        """What answers *name* (a verb's method or an action), or None when the
        view has no such attribute or this cannot name it (a method the index
        does not hold, a name bound by assignment)."""
        found = self.first(name)
        if found is None or found[1] == "assign":
            return None
        node, how = found
        if how == "def":
            sym = self.views.member(node, name)
            return Handler(sym.symbol_id, f"{node[2]}.{name}") if sym is not None else None
        cls = self.views.class_symbol(self.node)
        return Handler(cls.symbol_id, self.node[2]) if cls is not None else None

    def verbs(self) -> list[RouteVerb] | None:
        """A plain class-based view's verbs at its own path, or None when this
        cannot read them (a viewset routed by hand reads its own map)."""
        allowed = self.allowed()
        if allowed is None or self.is_viewset() or not self.dispatches_by_verb():
            return None
        out = [
            RouteVerb("", verb, h)
            for verb in _VERBS
            if verb in allowed and (h := self.handler(verb.lower())) is not None
        ]
        return out or None

    def routes(self, extra: dict[int, dict[str, str]]) -> list[RouteVerb] | None:
        """A viewset's routes under its router prefix, or None when unreadable.

        *extra* adds verbs to the router's list (``0``) or detail (``2``) route.
        """
        allowed = self.allowed()
        if allowed is None or not self.is_viewset() or not self.dispatches_by_verb():
            return None
        maps = (
            ("", {**_LIST_MAP, **extra.get(0, {})}),
            ("{pk}", {**_DETAIL_MAP, **extra.get(2, {})}),
        )
        routes = [
            (tail, verb, action) for tail, mapping in maps for verb, action in mapping.items()
        ]
        return self._bound([*routes, *self._actions()], allowed)

    def _bound(
        self, routes: list[tuple[str, str, str]], allowed: frozenset[str]
    ) -> list[RouteVerb]:
        """Each allowed ``(tail, verb, name)`` whose name the view has, with its handler."""
        out: list[RouteVerb] = []
        for tail, verb, name in routes:
            h = self.handler(name) if verb in allowed else None
            if h is not None:
                out.append(RouteVerb(tail, verb, h))
        return out

    def _actions(self) -> list[tuple[str, str, str]]:
        """``(tail, verb, method name)`` per ``@action`` route verb the viewset
        has, the first binding of each name deciding, as Python's lookup does."""
        seen: set[str] = set()
        out: list[tuple[str, str, str]] = []
        for n in (n for n in self.order if n[0] == "repo"):
            cls = _class_def(self.views, n)
            for stmt in cls.body if cls is not None else ():
                if not isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef):
                    continue
                if stmt.name in seen or self.first(stmt.name) != (n, "def"):
                    continue
                seen.add(stmt.name)
                out.extend(_action_routes(self.views, n, cls, stmt))
        return out


def _class_def(views: ClassViews, node: _Node) -> ast.ClassDef | None:
    module = views.module(node[1])
    return module.classes.get(node[2]) if module is not None else None


def _binds_conditionally(cls: ast.ClassDef | None) -> bool:
    """Whether a compound statement in *cls*'s body binds a name."""
    return cls is None or any(
        isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.Assign | ast.AnnAssign)
        for stmt in cls.body
        if not isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
        for n in ast.walk(stmt)
        if n is not stmt
    )


def _class_value(views: ClassViews, node: _Node, name: str) -> ast.expr | None:
    cls = _class_def(views, node)
    value: ast.expr | None = None
    for stmt in cls.body if cls is not None else ():
        if isinstance(stmt, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == name for t in stmt.targets
        ):
            value = stmt.value
    return value


def _strings(node: ast.AST | None) -> tuple[str, ...] | None:
    if not isinstance(node, ast.List | ast.Tuple):
        return None
    out = [_string(e) for e in node.elts]
    return None if any(s is None for s in out) else tuple(s for s in out if s is not None)


def _action_routes(
    views: ClassViews,
    node: _Node,
    cls: ast.ClassDef,
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[tuple[str, str, str]]:
    """The routes ``@action`` on *fn* adds, with the verbs ``@<fn>.mapping.<verb>``
    functions in the same class add; ``[]`` when any part is unreadable."""
    module = views.module(node[1])
    imports = module.imports if module is not None else {}
    deco = next(
        (
            d
            for d in fn.decorator_list
            if isinstance(d, ast.Call) and _imported(imports, _dotted(d.func)) == _ACTION
        ),
        None,
    )
    found = _action_route(deco, fn.name) if deco is not None else None
    if found is None:
        return []
    tail, methods = found
    out = [(tail, m.upper(), fn.name) for m in methods]
    for other in cls.body:
        if isinstance(other, ast.FunctionDef | ast.AsyncFunctionDef):
            out.extend((tail, verb, other.name) for verb in _mapped(other, fn.name))
    return [r for r in out if r[1] in _VERBS]


def _action_route(deco: ast.Call, name: str) -> tuple[str, tuple[str, ...]] | None:
    """``(tail, methods)`` an ``@action(...)`` call spells, or None when unreadable."""
    if deco.args or any(k.arg is None for k in deco.keywords):
        return None  # `**options` may hold `url_path` or `methods`
    detail = _keyword(deco, "detail")
    if not isinstance(detail, ast.Constant) or not isinstance(detail.value, bool):
        return None
    methods_node = _keyword(deco, "methods")
    methods = ("get",) if methods_node is None else _strings(methods_node)
    path_node = _keyword(deco, "url_path")
    raw = name if path_node is None else _string(path_node)
    path = django_prefix(raw, "re_path") if raw is not None else None
    if not methods or not path:
        return None
    return (f"{{pk}}/{path}" if detail.value else path), methods


def _mapped(fn: ast.FunctionDef | ast.AsyncFunctionDef, action: str) -> list[str]:
    """Verbs ``@<action>.mapping.<verb>`` decorators on *fn* add to *action*."""
    out = []
    for d in fn.decorator_list:
        dotted = _dotted(d)
        parts = dotted.split(".") if dotted else []
        if len(parts) == 3 and parts[0] == action and parts[1] == "mapping":
            out.append(parts[2].upper())
    return out


def _imported(imports: dict[str, str | None], expr: str | None) -> str | None:
    """The dotted name *expr* means through the file's imports, or None."""
    if not expr:
        return None
    head, _, rest = expr.partition(".")
    target = imports.get(head)
    if target is None:
        return None
    return f"{target}.{rest}" if rest else target


class DjangoViews:
    """Django and DRF views resolved through *index*, one per scanned file."""

    def __init__(self, index: RepoIndex, ctx: ScanContext) -> None:
        self.views = ClassViews(
            index,
            ctx.repo_root,
            (ctx.rel_path, ctx.content),
            library=_LIBRARY,
            aliases=_ALIASES,
        )
        self._file = ctx.rel_path

    @classmethod
    def of(cls, ctx: ScanContext) -> DjangoViews | None:
        return cls(ctx.index, ctx) if ctx.index is not None else None

    def view(self, expr: str) -> DjangoView | None:
        found = self.views.resolve(self._file, expr)
        if found is None or found[0][0] != "repo":
            return None
        repo = [n for n in found[1] if n[0] == "repo"]
        # A name bound under `if`/`try` in a class body is one this cannot see.
        if any(_binds_conditionally(_class_def(self.views, n)) for n in repo):
            return None
        # `@method_decorator(require_POST, name="dispatch")` drops verbs the
        # class's methods still name.
        if any(_verb_method_decorator(self.views, n) for n in repo):
            return None
        return DjangoView(self.views, *found)

    def function_verbs(self, expr: str) -> list[RouteVerb] | None:
        """A function view's verbs, read from ``@api_view([...])`` or Django's
        ``@require_http_methods([...])`` family, or None when it has none of
        them or one this cannot read.

        Each such decorator answers a verb outside its list itself, wherever it
        sits among the others, so several narrow to the verbs all allow. Any
        other decorator may answer some requests itself, as it may on a ``*``
        row; it never brings a verb to the view the list refuses.
        """
        sym = self.views.function(self._file, expr)
        module = self.views.module(sym.file_path) if sym is not None else None
        fn = module.functions.get(sym.name) if module is not None and sym is not None else None
        if fn is None or sym is None or module is None or sym.name in module.assigned:
            return None
        verbs = _decorated_verbs(fn, module)
        if not verbs:
            return None
        # Named by its module, as the index qualifies it: the URLconf may
        # import that module under another name.
        h = Handler(sym.symbol_id, ".".join(sym.qualified_name.split(".")[-2:]))
        return [RouteVerb("", v, h) for v in _VERBS if v in verbs]

    def router(self, ctor: str) -> dict[int, dict[str, str]] | None:
        """The verbs a router built by *ctor* adds to DRF's routes (``{}`` for
        DRF's own routers), or None when it is no router this reads."""
        found = self.views.resolve(self._file, ctor)
        if found is None or ("base", _SIMPLE_ROUTER) not in found[1]:
            return None
        order = found[1]
        extra: dict[int, dict[str, str]] = {}
        for n in (n for n in order if n[0] == "repo"):
            if not _router_class_ok(self.views, n, extra):
                return None
        return extra


def _verb_method_decorator(views: ClassViews, node: _Node) -> bool:
    """Whether *node*'s class or one of its methods carries a
    ``method_decorator`` that may refuse a verb its methods name."""
    cls = _class_def(views, node)
    module = views.module(node[1])
    if cls is None or module is None:
        return True
    methods = [s for s in cls.body if isinstance(s, ast.FunctionDef | ast.AsyncFunctionDef)]
    return any(
        _limits_verbs(d, module, None if owner is cls else owner.name)
        for owner in (cls, *methods)
        for d in owner.decorator_list
    )


def _limits_verbs(deco: ast.expr, module: _Module, method: str | None) -> bool:
    """Whether *deco*, on *method* (None: on the class), is ``method_decorator``
    of a decorator that may refuse a verb: a verb decorator, unless it sits on
    that verb's own method and allows it, or one this cannot name (a list held
    in a variable)."""
    if not isinstance(deco, ast.Call) or _named(module, deco.func) != _METHOD_DECORATOR:
        return False
    arg = deco.args[0] if deco.args else _keyword(deco, "decorator")
    target = method if method is not None else _string(_keyword(deco, "name"))
    if not isinstance(arg, ast.expr):
        return True
    inner = arg.elts if isinstance(arg, ast.List | ast.Tuple) else [arg]
    return any(_refuses(e, module, target) for e in inner)


def _refuses(deco: ast.expr, module: _Module, method: str | None) -> bool:
    """Whether one decorator ``method_decorator`` applies to *method* may
    refuse a verb its methods name."""
    call = deco if isinstance(deco, ast.Call) else None
    name = _named(module, call.func if call is not None else deco)
    if name is None:
        return True
    if name not in _VERB_DECORATORS:
        return False
    verbs = _decorator_verbs(call, name)
    return verbs is None or method not in _VERB_METHODS or method.upper() not in verbs


def _named(module: _Module, node: ast.expr) -> str | None:
    """The dotted name *node* means through *module*'s imports, ``local.<f>``
    for a function the module defines, or None (a name a module-level
    assignment binds, or anything else)."""
    expr = _dotted(node)
    head = expr.partition(".")[0] if expr else ""
    if not expr or head in module.assigned:
        return None
    if expr in module.functions:
        return f"local.{expr}"
    return _imported(module.imports, expr)


def _decorated_verbs(
    fn: ast.FunctionDef | ast.AsyncFunctionDef, module: _Module
) -> frozenset[str] | None:
    """The verbs *fn*'s verb decorators all allow, or None when it has none
    or one is unreadable (a decorator named by a module-level assignment may
    be one)."""
    found: frozenset[str] | None = None
    for d in fn.decorator_list:
        call = d if isinstance(d, ast.Call) else None
        target = call.func if call is not None else d
        if _assigned_head(module, target):
            return None
        name = _named(module, target)
        if name is None or name not in _VERB_DECORATORS:
            continue
        verbs = _decorator_verbs(call, name)
        if verbs is None:
            return None
        found = verbs if found is None else found & verbs
    return found


def _assigned_head(module: _Module, node: ast.expr) -> bool:
    expr = _dotted(node)
    return expr is not None and expr.partition(".")[0] in module.assigned


def _decorator_verbs(call: ast.Call | None, name: str) -> frozenset[str] | None:
    """The verbs one verb decorator allows, or None when unreadable."""
    if name in (_API_VIEW, _REQUIRE):
        return _listed_verbs(call, name)
    return _REQUIRE_FIXED[name] if call is None else None


def _listed_verbs(call: ast.Call | None, name: str) -> frozenset[str] | None:
    """The verbs ``api_view(...)`` or ``require_http_methods(...)`` lists.

    ``api_view()`` serves GET and lower-cases its list; Django compares the
    request's upper-case verb, so a lower-case entry allows nothing.
    """
    keyword = "http_method_names" if name == _API_VIEW else "request_method_list"
    readable, node = _sole_argument(call, keyword)
    if not readable:
        return None
    if node is None:
        return frozenset({"GET"}) if name == _API_VIEW else None
    names = _strings(node)
    if names is None:
        return None
    if name == _API_VIEW:
        names = tuple(n.upper() for n in names)
    return frozenset(n for n in names if n in _VERBS)


def _sole_argument(call: ast.Call | None, keyword: str) -> tuple[bool, ast.AST | None]:
    """``(readable, value)`` of a decorator call's one argument, positional or
    *keyword*: unreadable for a bare decorator (``@api_view`` fails at import),
    ``**kwargs`` (it may hold the list) or any other argument."""
    if call is None or len(call.args) > 1 or any(k.arg != keyword for k in call.keywords):
        return False, None
    if call.args and call.keywords:
        return False, None
    return True, call.args[0] if call.args else _keyword(call, keyword)


def _router_class_ok(views: ClassViews, node: _Node, extra: dict[int, dict[str, str]]) -> bool:
    """Whether a repo router class overrides only what leaves DRF's routes as
    they are, reading the verbs its ``__init__`` adds into *extra*."""
    cls = _class_def(views, node)
    if cls is None:
        return False
    for stmt in cls.body:
        if isinstance(stmt, ast.Expr) and _string(stmt.value) is not None:
            continue  # the docstring
        names = _bound_names(stmt)
        if names is None or not (names & _ROUTER_NAMES) <= _ROUTER_SAFE:
            return False
        if "__init__" in names and not _init_ok(stmt, extra):
            return False
    return True


def _bound_names(stmt: ast.stmt) -> set[str] | None:
    if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef):
        return {stmt.name}
    if isinstance(stmt, ast.Assign) and all(isinstance(t, ast.Name) for t in stmt.targets):
        return {t.id for t in stmt.targets if isinstance(t, ast.Name)}
    return None


def _init_ok(stmt: ast.stmt, extra: dict[int, dict[str, str]]) -> bool:
    """``super().__init__(...)`` and ``self.routes[0|2].mapping.update({...})`` only."""
    if not isinstance(stmt, ast.FunctionDef):
        return False
    body = stmt.body[1:] if stmt.body and _is_docstring(stmt.body[0]) else stmt.body
    for s in body:
        call = s.value if isinstance(s, ast.Expr) and isinstance(s.value, ast.Call) else None
        if call is None:
            return False
        if _calls_super_init(call):
            continue
        update = _mapping_update(call)
        if update is None:
            return False
        index, mapping = update
        extra.setdefault(index, {}).update(mapping)
    return True


def _is_docstring(stmt: ast.stmt) -> bool:
    return isinstance(stmt, ast.Expr) and _string(stmt.value) is not None


def _calls_super_init(call: ast.Call) -> bool:
    func = call.func
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "__init__"
        and isinstance(func.value, ast.Call)
        and isinstance(func.value.func, ast.Name)
        and func.value.func.id == "super"
    )


def _mapping_update(call: ast.Call) -> tuple[int, dict[str, str]] | None:
    """``(i, {VERB: action})`` for ``self.routes[i].mapping.update({...})``."""
    func = call.func
    if not (isinstance(func, ast.Attribute) and func.attr == "update" and len(call.args) == 1):
        return None
    owner = func.value
    index = (
        _route_index(owner.value)
        if isinstance(owner, ast.Attribute) and owner.attr == "mapping"
        else None
    )
    mapping = _literal_mapping(call.args[0]) if not call.keywords else None
    return (index, mapping) if index is not None and mapping is not None else None


def _route_index(node: ast.expr) -> int | None:
    """``i`` of ``self.routes[i]`` for the list (``0``) or detail (``2``) route."""
    if not (isinstance(node, ast.Subscript) and _dotted(node.value) == "self.routes"):
        return None
    index = node.slice
    if isinstance(index, ast.Constant) and index.value in (0, 2) and type(index.value) is int:
        return int(index.value)
    return None


def _literal_mapping(node: ast.expr) -> dict[str, str] | None:
    """``{VERB: action}`` for a dict of string literals, else None."""
    if not isinstance(node, ast.Dict):
        return None
    pairs = [(_string(k), _string(v)) for k, v in zip(node.keys, node.values, strict=True)]
    out = {k.upper(): v for k, v in pairs if k is not None and v is not None}
    return out if len(out) == len(pairs) else None


__all__ = ["DjangoView", "DjangoViews", "RouteVerb"]
