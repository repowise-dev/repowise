"""Django REST framework routers and Django class-based views, bound to the
method that answers each verb.

A router mounted under ``re_path("^api/", include([... *router.urls]))`` was
stored without the prefix, as ``*`` with no handler, and without its ``@action``
routes, so no production route of a Django API joined a function. The claims
under test: URL lists an ``include()`` takes inline put their prefix on every
entry; each verb of a viewset or class-based view binds the method Python runs
for it (the view class when the framework's own method answers); and anything
this cannot read (a regex prefix, a third-party base, an unreadable
``@action``, a router class that reshapes its routes) publishes no route.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from repowise.core.ingestion.framework_routes import django_includes, django_url_lists
from repowise.core.workspace.contracts import bind_symbol_ids
from repowise.core.workspace.extractors.http import HttpExtractor
from repowise.core.workspace.extractors.http.django import DjangoDialect
from repowise.core.workspace.extractors.http.drf import DrfDialect
from repowise.core.workspace.repo_index import IndexedSymbol, RepoIndex
from repowise.core.workspace.repo_routes import routes_from_contracts

URLS_PY = r"""
from django.urls import include, path, re_path
from rest_framework.routers import DefaultRouter

from app.routers import BadRouter, BulkRouter
from app.views import (
    Bulk, Custom, Delegating, Docs, Guarded, Limited, ListOnly, ReadOnly, Routed, SearchView,
    StatsView, Sub, TagViewSet, Unknown,
)

api_router = DefaultRouter()
api_router.register(r"tags", TagViewSet)
api_router.register(r"read", ReadOnly, basename="read")
api_router.register(r"listonly", ListOnly)
api_router.register(r"docs", Docs)
api_router.register(r"sub", Sub)
api_router.register(r"limited", Limited)
api_router.register(r"unknown", Unknown)
api_router.register(r"routed", Routed)
api_router.register(r"^any/.*", Docs)
# api_router.register(r"retired", Docs)

bulk_router = BulkRouter()
bulk_router.register("bulk", Bulk)

bad_router = BadRouter()
bad_router.register("bad", Docs)

lonely = DefaultRouter()
lonely.register("lonely", Docs)

v2 = [path("v2only/", StatsView.as_view())]

urlpatterns = [
    re_path(
        r"^api/",
        include(
            [
                re_path("^stats/", StatsView.as_view()),
                re_path("^search/", include([re_path("^$", SearchView.as_view())])),
                path("guarded/", Guarded.as_view()),
                path("delegating/", Delegating.as_view()),
                path("custom/", Custom.as_view()),
                path("kwargs/", StatsView.as_view(http_method_names=["get"])),
                *api_router.urls,
            ],
        ),
    ),
    re_path(r"^v\d+/", include([path("versioned/", StatsView.as_view())])),
    path("b/", include((bulk_router.urls, "bulk"))),
    path("bad/", include(bad_router.urls)),
    path("two/", include(v2)),
    re_path(r"^ver\d+/$", StatsView.as_view()),
]
"""

VIEWS_PY = r"""
from django.contrib.auth.mixins import LoginRequiredMixin
from django.views import View
from django.views.generic import TemplateView
from rest_framework import mixins
from rest_framework.decorators import action
from rest_framework.views import APIView
from rest_framework.viewsets import GenericViewSet, ModelViewSet, ReadOnlyModelViewSet
from vendor.mixins import VendorMixin


class TagViewSet(ModelViewSet[Tag]):
    def list(self, request):
        return []


class ReadOnly(ReadOnlyModelViewSet):
    pass


class ListOnly(mixins.ListModelMixin, GenericViewSet):
    pass


class Docs(ModelViewSet):
    @action(detail=True, methods=["get", "post"])
    def notes(self, request, pk=None):
        return []

    @notes.mapping.delete
    def delete_note(self, request, pk=None):
        return []

    @action(detail=False, url_path="bulk-edit", methods=["post"])
    def bulk_edit(self, request):
        return []

    @action(detail=FLAG)
    def unreadable(self, request):
        return []

    @action(detail=False, url_path=r"by/(?P<name>[^/]+)")
    def by_name(self, request, name=None):
        return []

    @action(detail=False, url_path=r"num/\d+")
    def by_number(self, request):
        return []

    def retrieve(self, request, pk=None):
        return {}


class Sub(Docs):
    def notes(self, request, pk=None):
        return []


class Limited(ModelViewSet):
    http_method_names = ["get", "post", "head"]


class Unknown(VendorMixin, ModelViewSet):
    pass


class Routed(ModelViewSet):
    def dispatch(self, request, *args, **kwargs):
        return self.other(request)


class Bulk(ModelViewSet):
    def bulk_update(self, request):
        return []


class StatsView(APIView):
    def get(self, request):
        return {}


class SearchView(TemplateView):
    template_name = "search.html"


class Delegating(LoginRequiredMixin, View):
    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except KeyError:
            return None

    def post(self, request):
        return None


class Guarded(LoginRequiredMixin, View):
    def dispatch(self, request, *args, **kwargs):
        if not request.user:
            return None
        return super().dispatch(request, *args, **kwargs)

    def post(self, request):
        return None


class Custom(View):
    def dispatch(self, request, *args, **kwargs):
        return None
"""

ROUTERS_PY = """
from rest_framework.routers import DefaultRouter


class BulkRouter(DefaultRouter):
    \"\"\"Bulk verbs on the list route.\"\"\"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.routes[0].mapping.update({"put": "bulk_update", "delete": "bulk_destroy"})

    def get_api_root_view(self, api_urls=None):
        return None


class BadRouter(DefaultRouter):
    def get_routes(self, viewset):
        return []
"""

FILES = {
    "project/urls.py": URLS_PY,
    "app/views.py": VIEWS_PY,
    "app/routers.py": ROUTERS_PY,
}

V = "app/views.py"


class _Extractor(HttpExtractor):
    provider_dialects = (DjangoDialect(), DrfDialect())
    consumer_dialects = ()


def _symbols(rel: str, source: str) -> list[IndexedSymbol]:
    """The rows ingestion stores for *source*: classes, their methods, functions."""
    module = rel.removesuffix(".py").replace("/", ".")
    out: list[IndexedSymbol] = []

    def add(name: str, qualified: str, kind: str, sid: str, node: ast.stmt) -> None:
        out.append(
            IndexedSymbol(
                symbol_id=f"{rel}::{sid}",
                name=name,
                qualified_name=f"{module}.{qualified}",
                kind=kind,
                signature="",
                file_path=rel,
                start_line=node.lineno,
                end_line=node.end_lineno or node.lineno,
                visibility="public",
            )
        )

    for node in ast.parse(source).body:
        if isinstance(node, ast.FunctionDef):
            add(node.name, node.name, "function", node.name, node)
        if isinstance(node, ast.ClassDef):
            add(node.name, node.name, "class", node.name, node)
            for item in node.body:
                if isinstance(item, ast.FunctionDef):
                    qualified = f"{node.name}.{item.name}"
                    add(item.name, qualified, "method", f"{node.name}::{item.name}", item)
    return out


def _repo(tmp_path: Path, files: dict[str, str] = FILES) -> RepoIndex:
    symbols: list[IndexedSymbol] = []
    for rel, source in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
        symbols.extend(_symbols(rel, source))
    index = RepoIndex.from_symbols("r", symbols, repo_id="r")
    index.repo_path = tmp_path
    return index


def _rows(tmp_path: Path, index: RepoIndex | None) -> dict[tuple[str, str], str | None]:
    contracts = [
        c for c in _Extractor().extract(tmp_path, "r", repo_index=index) if c.role == "provider"
    ]
    bind_symbol_ids(contracts, index)
    return {
        (r.method, r.path): r.handler_symbol_id for r in routes_from_contracts(contracts)
    }


def test_a_router_spread_into_an_inline_include_takes_its_prefix(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path))
    # The repo's own method answers; DRF's mixin method leaves the viewset.
    assert rows[("GET", "/api/tags")] == f"{V}::TagViewSet::list"
    assert rows[("POST", "/api/tags")] == f"{V}::TagViewSet"
    assert rows[("PATCH", "/api/tags/{param}")] == f"{V}::TagViewSet"
    assert ("*", "/tags") not in rows and ("*", "/api/tags") not in rows


def test_only_the_actions_a_viewset_has_are_routed(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path))
    assert {m for m, p in rows if p == "/api/read"} == {"GET"}
    assert {m for m, p in rows if p == "/api/read/{param}"} == {"GET"}
    # A list-only viewset has no detail route at all.
    assert {m for m, p in rows if p == "/api/listonly"} == {"GET"}
    assert not [p for _, p in rows if p == "/api/listonly/{param}"]


def test_action_routes_bind_the_action_and_its_mapped_verbs(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path))
    assert rows[("GET", "/api/docs/{param}/notes")] == f"{V}::Docs::notes"
    assert rows[("POST", "/api/docs/{param}/notes")] == f"{V}::Docs::notes"
    assert rows[("DELETE", "/api/docs/{param}/notes")] == f"{V}::Docs::delete_note"
    assert rows[("POST", "/api/docs/bulk-edit")] == f"{V}::Docs::bulk_edit"
    assert rows[("GET", "/api/docs/{param}")] == f"{V}::Docs::retrieve"
    # A named group is a parameter; a non-literal `detail=` and a regex
    # matching many paths are left out.
    assert rows[("GET", "/api/docs/by/{param}")] == f"{V}::Docs::by_name"
    assert not [p for _, p in rows if "unreadable" in p or "/num" in p]


def test_an_action_overridden_without_the_decorator_is_no_route(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path))
    assert not [p for _, p in rows if p.startswith("/api/sub/{param}/notes")]
    # Inherited actions the subclass leaves alone stay.
    assert rows[("POST", "/api/sub/bulk-edit")] == f"{V}::Docs::bulk_edit"


def test_http_method_names_limits_the_verbs(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path))
    assert {m for m, p in rows if p.startswith("/api/limited")} == {"GET", "POST"}


def test_what_cannot_be_read_publishes_no_route(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path))
    paths = {p for _, p in rows}
    # A third-party base, a dispatch that never reaches the verb, a regex
    # registration prefix, a router class that reshapes its routes, a router
    # whose urls the file never serves, a commented-out registration.
    for gone in ("unknown", "routed", "/any", "/bad", "lonely", "retired"):
        assert not [p for p in paths if gone in p], gone
    # An include under a regex matching many paths.
    assert not [p for p in paths if "versioned" in p]


def test_a_router_subclass_adding_list_verbs_is_read(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path))
    assert rows[("PUT", "/b/bulk")] == f"{V}::Bulk::bulk_update"
    # The viewset has no bulk_destroy, so DRF routes no DELETE there.
    assert ("DELETE", "/b/bulk") not in rows
    assert rows[("GET", "/b/bulk")] == f"{V}::Bulk"


def test_class_based_views_bind_each_verb(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path))
    assert rows[("GET", "/api/stats")] == f"{V}::StatsView::get"
    assert ("POST", "/api/stats") not in rows
    # Nested inline lists stack their prefixes; Django's own `get` leaves the view.
    assert rows[("GET", "/api/search")] == f"{V}::SearchView"
    # A dispatch that only hands the request on keeps the verbs; one that
    # answers some requests itself, or none, and `as_view()` arguments keep
    # the `*` row.
    assert rows[("POST", "/api/delegating")] == f"{V}::Delegating::post"
    assert ("*", "/api/guarded") in rows
    assert ("*", "/api/custom") in rows
    assert ("*", "/api/kwargs") in rows
    # A view's own pattern matching many paths names no verb.
    assert not [p for m, p in rows if "ver" in p and "versioned" not in p and m != "*"]
    # A module-level list named only by its include.
    assert rows[("GET", "/two/v2only")] == f"{V}::StatsView::get"


def test_without_an_index_routes_keep_the_star_rows_under_their_prefix(tmp_path: Path) -> None:
    _repo(tmp_path)
    rows = _rows(tmp_path, None)
    assert ("*", "/api/tags") in rows and ("*", "/api/tags/{param}") in rows
    assert ("*", "/api/stats") in rows
    assert not [p for _, p in rows if "lonely" in p]


@pytest.mark.parametrize("entry", ['path("", views.home)', 're_path("^$", views.home)'])
def test_an_unprefixed_empty_django_route_is_the_root(tmp_path: Path, entry: str) -> None:
    (tmp_path / "urls.py").write_text(
        "from django.urls import include, path, re_path\n"
        "from . import views\n"
        f'urlpatterns = [{entry}, path("api/", include([path("", views.home)]))]\n',
        encoding="utf-8",
    )
    assert set(_rows(tmp_path, None)) == {("*", "/"), ("*", "/api")}


def test_url_lists_and_pair_includes_are_read() -> None:
    text = 'urlpatterns = [path("a/", include(("app.urls", "app"))), path("b/", include([]))]\n'
    assert list(django_includes(text)) == [("a/", "app.urls")]
    ((start, end, prefix),) = django_url_lists(text)
    assert text[start] == "[" and text[end] == "]" and prefix == "b/"


EDGE_URLS_PY = r"""
from django.urls import include, path
from rest_framework.routers import DefaultRouter

from app.edge import Plain, Shouting

router = DefaultRouter()
router.register("plain", Plain)
router.register("plain", Shouting)
router.register("shout", Shouting)

api_urlpatterns = router.urls
router.register("late", Plain)

nested = DefaultRouter()
nested.register("n", Plain)

ghost = DefaultRouter()
ghost.register("ghost", Plain)
unused = [path("ghost/", include(ghost.urls))]


def build():
    router = DefaultRouter()
    router.register("local", Plain)
    return router


urlpatterns = [
    path("api/", include(api_urlpatterns)),
    path("v1", include(nested.urls)),
]
"""

EDGE_VIEWS_PY = r"""
from rest_framework.decorators import action
from rest_framework.viewsets import ModelViewSet

OPTIONS = {}


class Plain(ModelViewSet):
    @action(detail=False, **OPTIONS)
    def extra(self, request):
        return []


class Shouting(ModelViewSet):
    http_method_names = ["GET", "post"]
"""


def test_routes_a_router_never_serves_are_left_out(tmp_path: Path) -> None:
    rows = _rows(
        tmp_path, _repo(tmp_path, {"proj/urls.py": EDGE_URLS_PY, "app/edge.py": EDGE_VIEWS_PY})
    )
    paths = {p for _, p in rows}
    # `api_urlpatterns = router.urls` is a list the URLconf includes under api/.
    assert ("GET", "/api/plain") in rows and ("GET", "/plain") not in rows
    # The first registration of a prefix answers; one after `urls` is read is in no list.
    assert rows[("GET", "/api/plain")] == "app/edge.py::Plain"
    assert not [p for p in paths if "late" in p]
    # Django uses an upper-case `http_method_names` entry for nothing.
    assert {m for m, p in rows if p == "/api/shout"} == {"POST"}
    # `**options` may hold url_path or methods.
    assert not [p for p in paths if "extra" in p]
    # `path("v1", ...)` serves `v1n/`: no slash is put between them.
    assert not [p for p in paths if p.startswith("/v1")]
    # A list the URLconf never serves, and a router local to a function.
    assert not [p for p in paths if "ghost" in p or "local" in p]


I18N_URLS_PY = """
from django.conf.urls.i18n import i18n_patterns
from django.urls import include, path

from app.views import StatsView

urlpatterns = [path("plain/", StatsView.as_view())]
urlpatterns += i18n_patterns(
    path("about/", StatsView.as_view()),
    path("shop/", include("shop.urls")),
)
urlpatterns += i18n_patterns(path("home/", StatsView.as_view()), prefix_default_language=False)
"""

SHOP_URLS_PY = """
from django.urls import path

from app.views import StatsView

urlpatterns = [path("cart/", StatsView.as_view())]
"""


def test_routes_under_a_language_prefix_are_left_out(tmp_path: Path) -> None:
    files = {**FILES, "proj/i18n.py": I18N_URLS_PY, "shop/urls.py": SHOP_URLS_PY}
    paths = {p for _, p in _rows(tmp_path, _repo(tmp_path, files))}
    assert "/plain" in paths and "/home" in paths
    # `/<lang>/about/`, and a module included there: no stored path names them.
    assert not [p for p in paths if "about" in p or "cart" in p]


GENERIC_URLS_PY = r"""
from django.urls import include, path, re_path

from app import fviews
from app import fviews as aliased
from app.cbv import (
    Archive, Contact, DropThing, EditThing, Messaged, NewThing, OwnGet, PostOnly, Things,
)

shared = [path("ping/", fviews.post_only)]

urlpatterns = [
    path("v1/", include(shared)),
    path("v2/", include(shared)),
    path("things/", Things.as_view()),
    path("things/new/", NewThing.as_view()),
    path("things/<int:pk>/edit/", EditThing.as_view()),
    path("things/<int:pk>/delete/", DropThing.as_view()),
    path("contact/", Contact.as_view()),
    path("archive/", Archive.as_view()),
    path("own/<int:pk>/", OwnGet.as_view()),
    path("messaged/", Messaged.as_view()),
    path("post-only/", PostOnly.as_view()),
    path("f/default/", fviews.default_get),
    path("f/listed/", fviews.listed),
    path("f/aliased/", aliased.post_only),
    path("f/lower/", fviews.lower_api),
    path("f/post/", fviews.post_only),
    path("f/narrow/", fviews.narrowed),
    path("f/case/", fviews.mixed_case),
    path("f/computed/", fviews.computed),
    path("f/bare/", fviews.bare),
    path("f/plain/", fviews.plain),
    path("f/rebound/", fviews.rebound),
    re_path(r"^f/re/\d+/$", fviews.listed),
]
"""

CBV_PY = r"""
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.messages.views import SuccessMessageMixin
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from django.views.generic import CreateView, DeleteView, DetailView, FormView, ListView, UpdateView
from django.views.generic.dates import ArchiveIndexView


class Things(ListView):
    model = None


class NewThing(CreateView):
    def post(self, request, *args, **kwargs):
        return None


class EditThing(UpdateView):
    pass


class DropThing(DeleteView):
    pass


class Contact(FormView):
    pass


class Archive(ArchiveIndexView):
    pass


class OwnGet(LoginRequiredMixin, DetailView):
    def get(self, request, *args, **kwargs):
        return None


@method_decorator(never_cache, name="dispatch")
class Messaged(SuccessMessageMixin, UpdateView):
    pass


@method_decorator(require_POST, name="dispatch")
class PostOnly(FormView):
    def post(self, request, *args, **kwargs):
        return None
"""

FVIEWS_PY = r"""
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST, require_safe
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import api_view, permission_classes

METHODS = ["GET"]


@extend_schema(summary="x")
@api_view()
@permission_classes([])
def default_get(request):
    return None


@api_view(["GET", "POST"])
def listed(request):
    return None


@api_view(http_method_names=["get", "delete"])
def lower_api(request):
    return None


@require_POST
def post_only(request):
    return None


@require_safe
@api_view(["GET", "POST"])
def narrowed(request):
    return None


@require_http_methods(["GET", "post"])
def mixed_case(request):
    return None


@api_view(METHODS)
def computed(request):
    return None


@api_view
def bare(request):
    return None


def plain(request):
    return None


@require_POST
def rebound(request):
    return None


rebound = csrf_exempt(rebound)
"""

GENERIC_FILES = {"proj/urls.py": GENERIC_URLS_PY, "app/cbv.py": CBV_PY, "app/fviews.py": FVIEWS_PY}
C = "app/cbv.py"
F = "app/fviews.py"


def _verbs(rows: dict[tuple[str, str], str | None], path: str) -> dict[str, str | None]:
    return {m: h for (m, p), h in rows.items() if p == path}


def test_generic_views_bind_the_verbs_django_serves(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path, GENERIC_FILES))
    # Django's own verb methods leave the view class; the repo's own names itself.
    assert _verbs(rows, "/things") == {"GET": f"{C}::Things"}
    # ProcessFormView also serves PUT (it calls post).
    assert _verbs(rows, "/things/new") == {
        "GET": f"{C}::NewThing",
        "POST": f"{C}::NewThing::post",
        "PUT": f"{C}::NewThing",
    }
    assert set(_verbs(rows, "/things/{param}/edit")) == {"GET", "POST", "PUT"}
    assert set(_verbs(rows, "/things/{param}/delete")) == {"GET", "POST", "DELETE"}
    assert set(_verbs(rows, "/contact")) == {"GET", "POST", "PUT"}
    assert _verbs(rows, "/archive") == {"GET": f"{C}::Archive"}
    assert _verbs(rows, "/own/{param}") == {"GET": f"{C}::OwnGet::get"}
    # A decorator that limits no verb leaves them; one that does keeps the `*` row.
    assert set(_verbs(rows, "/messaged")) == {"GET", "POST", "PUT"}
    assert set(_verbs(rows, "/post-only")) == {"*"}


def test_function_views_take_their_decorators_verbs(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path, GENERIC_FILES))
    # `api_view()` serves GET; other decorators leave the verbs alone.
    assert _verbs(rows, "/f/default") == {"GET": f"{F}::default_get"}
    assert _verbs(rows, "/f/listed") == {"GET": f"{F}::listed", "POST": f"{F}::listed"}
    # api_view lower-cases its list; Django's decorator compares it as written.
    assert set(_verbs(rows, "/f/lower")) == {"GET", "DELETE"}
    assert set(_verbs(rows, "/f/case")) == {"GET"}
    assert _verbs(rows, "/f/post") == {"POST": f"{F}::post_only"}
    # A module imported under another name still names its function.
    assert _verbs(rows, "/f/aliased") == {"POST": f"{F}::post_only"}
    # Several verb decorators allow only what each allows.
    assert set(_verbs(rows, "/f/narrow")) == {"GET"}
    # A list this cannot read, a bare `@api_view`, no decorator, a name bound
    # again, and a pattern matching many paths keep the one `*` row.
    for path in ("/f/computed", "/f/bare", "/f/plain", "/f/rebound"):
        assert set(_verbs(rows, path)) == {"*"}, path
    assert not [m for m, p in rows if p.startswith("/f/re") and m != "*"]


def test_a_list_included_under_several_prefixes_serves_each(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path, GENERIC_FILES))
    assert _verbs(rows, "/v1/ping") == {"POST": f"{F}::post_only"}
    assert _verbs(rows, "/v2/ping") == {"POST": f"{F}::post_only"}
    assert not _verbs(rows, "/ping")


EDGE2_URLS_PY = r"""
from django.urls import include, path, re_path

from app import fviews
from app.cbv2 import KeywordGuard, ListedGuard, OwnPost

shared = [path("ping/", fviews.post_only)]
nested = [path("deep/", fviews.post_only)]
spaced = [path("sp/", fviews.post_only)]

urlpatterns = [
    path("v1/", include(shared)),
    # path("ghost/", include(shared)),
    path("api/", include([path("n1/", include(nested))])),
    path("s1/", include (spaced)),
    path("kw/", KeywordGuard.as_view()),
    path("listed/", ListedGuard.as_view()),
    path("own-post/", OwnPost.as_view()),
    path("swapped/", fviews.swapped),
    re_path(r"^fo{2}/$", fviews.post_only),
    path("anchor#tag/", fviews.post_only),
    path("v3/", include([path("inner/", fviews.post_only)])),
    re_path(r"^ba{2}/", include([path("counted/", fviews.post_only)])),
    # path("old/", include(orphan)),
    # path("legacy/", include("app.legacy_urls")),
]

orphan = [path("orphaned/", fviews.post_only)]
"""

CBV2_PY = r"""
from django.utils.decorators import method_decorator
from django.views.decorators.http import require_POST
from django.views.generic import FormView

GUARDS = [require_POST]


@method_decorator(decorator=require_POST, name="dispatch")
class KeywordGuard(FormView):
    pass


@method_decorator(GUARDS, name="dispatch")
class ListedGuard(FormView):
    pass


class OwnPost(FormView):
    @method_decorator(require_POST)
    def post(self, request, *args, **kwargs):
        return None
"""

FVIEWS2_PY = (
    FVIEWS_PY
    + r"""

require_GET = require_POST


@require_GET
def swapped(request):
    return None
"""
)


def test_list_and_decorator_shapes_that_mislead_are_read_or_refused(tmp_path: Path) -> None:
    files = {"proj/urls.py": EDGE2_URLS_PY, "app/cbv2.py": CBV2_PY, "app/fviews.py": FVIEWS2_PY}
    rows = _rows(tmp_path, _repo(tmp_path, files))
    paths = {p for _, p in rows}
    # A commented-out include serves nothing; an include with a space is one.
    assert _verbs(rows, "/v1/ping") == {"POST": f"{F}::post_only"}
    assert not [p for p in paths if "ghost" in p or p == "/ping"]
    assert _verbs(rows, "/s1/sp") == {"POST": f"{F}::post_only"}
    # A named list included inside another list: its outer prefix is not in
    # its own span, so it publishes nothing, not `/n1/deep`.
    assert not [p for p in paths if "deep" in p]
    # `method_decorator` by keyword or through a variable list may refuse
    # verbs: the `*` row stays. So does one on a verb's own method: Django's
    # `put` calls `post`, which `require_POST` answers with a 405.
    assert set(_verbs(rows, "/kw")) == {"*"}
    assert set(_verbs(rows, "/listed")) == {"*"}
    assert set(_verbs(rows, "/own-post")) == {"*"}
    # A decorator name bound again may be another decorator.
    assert set(_verbs(rows, "/swapped")) == {"*"}
    # A regex count is no literal path, nor a prefix.
    assert not [m for m, p in rows if p.startswith("/fo") and m != "*"]
    assert not [p for p in paths if "counted" in p]
    # A `#` inside a string starts no comment.
    assert _verbs(rows, "/v3/inner") == {"POST": f"{F}::post_only"}
    # A list only a comment includes is served nowhere.
    assert not [p for p in paths if "orphaned" in p]


ROOT_URLS_PY = """
from django.urls import include, path

urlpatterns = [
    path("api/", include("app.api_urls")),
    # path("ghost/", include("app.api_urls")),
]
"""

API_URLS_PY = """
from django.urls import path

from app import fviews

urlpatterns = [path("ping/", fviews.post_only)]
"""


def test_a_commented_out_module_include_mounts_nothing(tmp_path: Path) -> None:
    files = {
        "proj/urls.py": ROOT_URLS_PY,
        "app/api_urls.py": API_URLS_PY,
        "app/fviews.py": FVIEWS_PY,
    }
    rows = _rows(tmp_path, _repo(tmp_path, files))
    assert _verbs(rows, "/api/ping") == {"POST": f"{F}::post_only"}
    assert not [p for _, p in rows if "ghost" in p]


EDGE3_URLS_PY = r"""
from django.urls import include, path
from rest_framework.routers import DefaultRouter

from app import fviews
from app.views import Docs

extra = [path("ping/", fviews.post_only)]
inner = [path("deep/", fviews.post_only)]
outer = [path("inner/", include(inner))]

router = DefaultRouter()
router.register("items", Docs)

note = 'Example # path("fake/", include(extra))'

urlpatterns = [
    path("api/", include(extra)),
    # path("outer/", include(outer)),
    # *router.urls,
    path("cond/", fviews.shadowed),
]
"""

FVIEWS3_PY = (
    FVIEWS_PY
    + r"""

if True:

    def require_safe(view):
        return require_POST(view)


@require_safe
def shadowed(request):
    return None
"""
)


def test_comments_strings_and_conditional_defs_are_read_as_python_does(tmp_path: Path) -> None:
    files = {"proj/urls.py": EDGE3_URLS_PY, "app/fviews.py": FVIEWS3_PY, "app/views.py": VIEWS_PY}
    rows = _rows(tmp_path, _repo(tmp_path, files))
    paths = {p for _, p in rows}
    assert _verbs(rows, "/api/ping") == {"POST": f"{F}::post_only"}
    # A `#` inside a string is no comment, so that text includes nothing.
    assert not [p for p in paths if "fake" in p]
    # A list inside a list only a comment includes, and a commented spread.
    assert not [p for p in paths if "deep" in p or "items" in p]
    # A `def` under `if` may replace the imported decorator.
    assert set(_verbs(rows, "/cond")) == {"*"}


SHARED_ROUTER_URLS_PY = """
from django.urls import include, path
from rest_framework.routers import DefaultRouter

from app.views import ReadOnly

router = DefaultRouter()
router.register("read", ReadOnly)

api = [path("", include(router.urls))]

urlpatterns = [
    path("api/v1/", include(api)),
    path("api/v2/", include(api)),
]
"""


def test_a_router_in_a_list_included_twice_serves_under_each(tmp_path: Path) -> None:
    files = {"proj/urls.py": SHARED_ROUTER_URLS_PY, "app/views.py": VIEWS_PY}
    rows = _rows(tmp_path, _repo(tmp_path, files))
    assert rows[("GET", "/api/v1/read")] == f"{V}::ReadOnly"
    assert rows[("GET", "/api/v2/read/{param}")] == f"{V}::ReadOnly"
    assert not [p for _, p in rows if p.startswith("/read")]


SHARED_MODULE_URLS_PY = """
from django.urls import include, path

api = [path("sub/", include("app.sub_urls"))]

urlpatterns = [
    path("v1/", include(api)),
    path("v2/", include(api)),
]
"""

SUB_URLS_PY = """
from django.urls import path

from app import fviews

urlpatterns = [path("ping/", fviews.post_only)]
"""


def test_a_module_under_a_list_included_twice_stores_no_route(tmp_path: Path) -> None:
    # The mount map holds one prefix per module, so the module stores nothing
    # instead of `/sub/ping`, a path Django never serves.
    files = {
        "proj/urls.py": SHARED_MODULE_URLS_PY,
        "app/sub_urls.py": SUB_URLS_PY,
        "app/fviews.py": FVIEWS_PY,
    }
    rows = _rows(tmp_path, _repo(tmp_path, files))
    assert not [p for _, p in rows if p.endswith("/ping")]


@pytest.mark.parametrize(
    ("binding", "handler"),
    [
        ("from hc.api import views", "views.metrics"),
        ("import hc.api.views as endpoints", "endpoints.metrics"),
        ("from hc.api.views import metrics as endpoint", "endpoint"),
    ],
)
def test_plain_function_view_uses_urlconf_imports(
    tmp_path: Path, binding: str, handler: str
) -> None:
    files = {
        "hc/urls.py": (
            f"from django.urls import path\n{binding}\n"
            f"urlpatterns = [path('api/metrics/', {handler})]\n"
        ),
        "hc/api/views.py": "def metrics(request): pass\n",
        "hc/front/views.py": "def metrics(request): pass\n",
    }
    rows = _rows(tmp_path, _repo(tmp_path, files))
    assert rows[("*", "/api/metrics")] == "hc/api/views.py::metrics"


@pytest.mark.parametrize(
    ("binding", "handler"),
    [
        ("from hc.unindexed import views", "views.metrics"),
        ("from hc.unindexed.views import metrics", "metrics"),
        ("from hc.api import views\nfrom hc.front import views", "views.metrics"),
    ],
)
def test_plain_function_view_never_guesses_an_unresolved_import(
    tmp_path: Path, binding: str, handler: str
) -> None:
    files = {
        "hc/urls.py": (
            f"from django.urls import path\n{binding}\n"
            f"urlpatterns = [path('api/metrics/', {handler})]\n"
        ),
        # A lone same-named function must not supply a repo-wide fallback.
        "hc/front/views.py": "def metrics(request): pass\n",
    }
    rows = _rows(tmp_path, _repo(tmp_path, files))
    assert rows[("*", "/api/metrics")] is None


def test_wrapped_plain_function_view_keeps_no_handler(tmp_path: Path) -> None:
    files = {
        "hc/urls.py": (
            "from django.urls import path\n"
            "from django.contrib.auth.decorators import login_required\n"
            "from hc.api import views\n"
            "urlpatterns = [path('api/metrics/', login_required(views.metrics))]\n"
        ),
        "hc/api/views.py": "def metrics(request): pass\n",
    }
    rows = _rows(tmp_path, _repo(tmp_path, files))
    assert rows[("*", "/api/metrics")] is None


def test_an_included_module_named_through_an_import_takes_the_prefix(tmp_path: Path) -> None:
    # `include(shop_urls)` hands Django the module object the import binds, so
    # it mounts `shop.urls` exactly as `include("shop.urls")` would.
    files = {
        "proj/urls.py": (
            "from django.urls import include, path\n"
            "from shop import urls as shop_urls\n"
            "import blog.urls as blog_urls\n"
            "from . import admin_urls\n"
            "urlpatterns = [\n"
            "    path('api/', include(shop_urls)),\n"
            "    path('blog/', include(blog_urls)),\n"
            "    path('admin/', include(admin_urls)),\n"
            "]\n"
        ),
        "proj/admin_urls.py": "from django.urls import path\nurlpatterns = [path('stats/', stats)]\n",
        "shop/urls.py": "from django.urls import path\nurlpatterns = [path('items/', items)]\n",
        "blog/urls.py": "from django.urls import path\nurlpatterns = [path('posts/', posts)]\n",
    }
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "svc") if c.role == "provider"}
    assert {"http::*::/api/items", "http::*::/blog/posts", "http::*::/admin/stats"} <= ids
    assert not ids & {"http::*::/items", "http::*::/posts", "http::*::/stats"}


def test_an_included_module_bound_as_urls_mounts_only_that_module(tmp_path: Path) -> None:
    # `from shop import urls` then `include(urls)`: read as the bare name
    # `urls`, every urls.py in the repo (the root URLconf too) took the prefix.
    files = {
        "proj/urls.py": (
            "from django.urls import include, path\n"
            "from shop import urls\n"
            "urlpatterns = [path('health/', health), path('api/', include(urls))]\n"
        ),
        "shop/urls.py": "from django.urls import path\nurlpatterns = [path('items/', items)]\n",
        "blog/urls.py": "from django.urls import path\nurlpatterns = [path('posts/', posts)]\n",
    }
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "svc") if c.role == "provider"}
    assert ids == {"http::*::/api/items", "http::*::/health", "http::*::/posts"}
