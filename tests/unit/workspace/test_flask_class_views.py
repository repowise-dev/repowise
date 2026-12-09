"""Flask routes registered by call or on a class, bound to the method that serves them.

``add_url_rule``, flask-restful's ``add_resource`` and a flask-smorest
``@blp.route`` on a ``MethodView`` were invisible to the route table, so a
production route served by a class-based view never named a function. The
claims under test: each verb binds the method Flask dispatches to (inherited
across files, a ``dispatch_request`` override first, bases in Python's order),
the verbs come from ``methods=`` or from the class, and anything this cannot
resolve publishes no route rather than a guess.
"""

from __future__ import annotations

import ast
from pathlib import Path

from repowise.core.ingestion.framework_routes import flask_routes
from repowise.core.workspace.contracts import bind_symbol_ids
from repowise.core.workspace.extractors.http import HttpExtractor
from repowise.core.workspace.extractors.http.flask import FlaskDialect
from repowise.core.workspace.repo_index import IndexedSymbol, RepoIndex
from repowise.core.workspace.repo_routes import routes_from_contracts

BASE_PY = """\
from flask.views import MethodView


class CrudView(MethodView):
    def get(self, item_id=None):
        return ""

    def post(self):
        return ""
"""

ITEMS_PY = """\
from http import HTTPMethod

from flask import Blueprint
from flask.views import MethodView
from flask_login import login_required
from vendor_mixins import AuditMixin
from vendor_views import ext_view

from app.views.base import CrudView

bp = Blueprint("items", __name__, url_prefix="/items")


class Items(CrudView):
    def delete(self, item_id):
        return ""


class Routed(CrudView):
    def dispatch_request(self, **kwargs):
        return ""


class Audited(AuditMixin, MethodView):
    def get(self):
        return ""


def plain():
    return ""


def serve(self):
    return ""


class Aliased(MethodView):
    def get(self):
        return ""

    get = serve


items_view = Items.as_view("items")
bp.add_url_rule("/", view_func=items_view, methods=["GET", "POST"])
bp.add_url_rule("/<int:item_id>", view_func=items_view, methods=[HTTPMethod.DELETE])
bp.add_url_rule("/all", view_func=items_view)
bp.add_url_rule("/routed", view_func=Routed.as_view("routed"), methods=["GET"])
bp.add_url_rule("/audited", view_func=Audited.as_view("audited"), methods=["GET"])
bp.add_url_rule("/plain", "plain", plain)
bp.add_url_rule("/aliased", view_func=Aliased.as_view("aliased"), methods=["GET"])
bp.add_url_rule("/put", view_func=items_view, methods=["PUT", "GET"])
bp.add_url_rule("/wrapped", view_func=login_required(Items.as_view("w")), methods=["GET"])
other.add_url_rule("/elsewhere", view_func=items_view, methods=["GET"])


def setup():
    bp.add_url_rule("/external", view_func=ext_view)
"""

API_PY = """\
from flask import Blueprint
from flask_restful import Api, Resource

api_bp = Blueprint("api", __name__, url_prefix="/api")
api = Api(api_bp, prefix="/v1")


class Todo(Resource):
    def get(self, todo_id):
        return {}

    def put(self, todo_id):
        return {}


api.add_resource(Todo, "/todos/<todo_id>", "/t/<todo_id>")
api.add_resource(Todo, "/put/<todo_id>", methods=["PUT"])
"""

PETS_PY = """\
from flask.views import MethodView
from flask_smorest import Blueprint

blp = Blueprint("pets", __name__, url_prefix="/pets")


@blp.route("/")
class Pets(MethodView):
    def get(self):
        return []

    def post(self):
        return {}


@blp.route("/empty")
class Empty(MethodView):
    pass


@blp.route("/<int:pet_id>", methods=["GET"])
class Pet(MethodView):
    def get(self, pet_id):
        return {}

    def delete(self, pet_id):
        return {}
"""

ORDER_PY = """\
from flask import Blueprint
from flask.views import MethodView

bp = Blueprint("order", __name__)


class Left(MethodView):
    def get(self):
        return ""


class Middle(Left):
    pass


class Right(Left):
    def get(self):
        return ""


class Both(Middle, Right):
    pass


bp.add_url_rule("/both", view_func=Both.as_view("both"), methods=["GET"])
"""

SHADOW_PY = """\
from flask import Blueprint
from flask.views import MethodView

bp = Blueprint("shadow", __name__)


class V(MethodView):
    def get(self):
        return ""


def create_app(V=None):
    bp.add_url_rule("/shadow", view_func=V.as_view("v"), methods=["GET"])
"""

FILES = {
    "app/views/base.py": BASE_PY,
    "app/views/items.py": ITEMS_PY,
    "app/api.py": API_PY,
    "app/pets.py": PETS_PY,
    "app/order.py": ORDER_PY,
    "app/shadow.py": SHADOW_PY,
}


class _Extractor(HttpExtractor):
    provider_dialects = (FlaskDialect(),)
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
        if isinstance(node, ast.ClassDef):
            add(node.name, node.name, "class", node.name, node)
            for item in node.body:
                if isinstance(item, ast.FunctionDef):
                    qualified = f"{node.name}.{item.name}"
                    add(item.name, qualified, "method", f"{node.name}::{item.name}", item)
        elif isinstance(node, ast.FunctionDef):
            add(node.name, node.name, "function", node.name, node)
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
        (r.method, r.path): r.handler_symbol_id for r in routes_from_contracts(contracts, index)
    }


def test_each_verb_binds_the_method_flask_dispatches_to(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path))
    base, items = "app/views/base.py", "app/views/items.py"
    # Inherited from a class in another file, and the class's own method.
    assert rows[("GET", "/items")] == f"{base}::CrudView::get"
    assert rows[("POST", "/items")] == f"{base}::CrudView::post"
    assert rows[("DELETE", "/items/{param}")] == f"{items}::Items::delete"
    # A view function registered by call keeps its own name.
    assert rows[("GET", "/items/plain")] == f"{items}::plain"


def test_without_methods_the_verbs_are_the_ones_the_class_defines(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path))
    assert {m for m, p in rows if p == "/items/all"} == {"GET", "POST", "DELETE"}


def test_an_overridden_dispatch_request_serves_every_verb(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path))
    assert rows[("GET", "/items/routed")] == "app/views/items.py::Routed::dispatch_request"


def test_what_cannot_be_resolved_publishes_no_route(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path))
    paths = {p for _, p in rows}
    # A base the repo does not define may answer the verb itself; a wrapped view
    # is a call; `other` is no app or blueprint this file binds.
    assert "/items/audited" not in paths
    assert "/items/wrapped" not in paths
    assert "/elsewhere" not in paths
    # A view function the index does not hold binds nothing, never `setup`.
    assert "/items/external" not in paths
    # A verb bound by assignment is a function this does not follow.
    assert "/items/aliased" not in paths
    # A class name a parameter shadows may hold another class at registration.
    assert "/shadow" not in paths
    # A verb the view never binds fails in Flask; the verb it binds stays.
    assert ("PUT", "/items/put") not in rows
    assert rows[("GET", "/items/put")] == "app/views/base.py::CrudView::get"


def test_flask_restful_resources_bind_under_the_api_and_blueprint_prefix(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path))
    for path in ("/api/v1/todos/{param}", "/api/v1/t/{param}"):
        assert rows[("GET", path)] == "app/api.py::Todo::get"
        assert rows[("PUT", path)] == "app/api.py::Todo::put"
    assert ("POST", "/api/v1/todos/{param}") not in rows
    # `methods=` passes through add_resource to Flask.
    assert rows[("PUT", "/api/v1/put/{param}")] == "app/api.py::Todo::put"
    assert ("GET", "/api/v1/put/{param}") not in rows


def test_a_smorest_route_on_a_class_serves_the_verbs_the_class_defines(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path))
    assert rows[("GET", "/pets")] == "app/pets.py::Pets::get"
    assert rows[("POST", "/pets")] == "app/pets.py::Pets::post"
    # `methods=` on the decorator still limits the verbs.
    assert rows[("GET", "/pets/{param}")] == "app/pets.py::Pet::get"
    assert ("DELETE", "/pets/{param}") not in rows
    # A class this reads no verb for keeps the decorator's own row.
    assert rows[("GET", "/pets/empty")] == "app/pets.py::Empty"


def test_bases_are_searched_in_python_method_resolution_order(tmp_path: Path) -> None:
    # Both(Middle, Right): C3 puts Right before Left, so Right.get answers.
    rows = _rows(tmp_path, _repo(tmp_path))
    assert rows[("GET", "/both")] == "app/order.py::Right::get"


def test_without_an_index_no_class_route_is_published(tmp_path: Path) -> None:
    _repo(tmp_path)
    contracts = [c for c in _Extractor().extract(tmp_path, "r") if c.role == "provider"]
    paths = {(c.meta["method"], c.meta["path"]) for c in contracts}
    assert ("GET", "/items/routed") not in paths
    # The smorest decorator keeps its own reading, as before this change.
    assert ("GET", "/pets") in paths and ("POST", "/pets") not in paths


def test_an_http_method_enum_member_is_a_verb_in_a_decorator() -> None:
    source = (
        "from http import HTTPMethod\n"
        '@app.route("/x", methods=[HTTPMethod.GET, HTTPMethod.POST])\n'
        "def f(): ...\n"
    )
    assert [(r.verb, r.handler) for r in flask_routes(source)] == [("GET", "f"), ("POST", "f")]


def test_a_module_qualified_blueprint_is_a_known_receiver(tmp_path: Path) -> None:
    files = {
        "ui.py": (
            "import flask\n\n"
            'ui = flask.Blueprint("ui", __name__, url_prefix="/ui")\n\n\n'
            '@ui.route("/projects")\n'
            "def projects():\n"
            '    return ""\n'
        )
    }
    rows = _rows(tmp_path, _repo(tmp_path, files))
    assert rows == {("GET", "/ui/projects"): "ui.py::projects"}


# ---------------------------------------------------------------------------
# Bound in one module, used in another
# ---------------------------------------------------------------------------

RESTX_FILES = {
    "app/__init__.py": "",
    "app/api/__init__.py": """\
from flask import Blueprint
from flask_restx import Api

from app.api.challenges import challenges_namespace
from app.api.users import users_namespace

api = Blueprint("api", __name__, url_prefix="/api/v1")
CTFd_API_v1 = Api(api, version="v1")
CTFd_API_v1.add_namespace(challenges_namespace, "/challenges")
CTFd_API_v1.add_namespace(users_namespace)
""",
    "app/api/challenges.py": """\
from flask_restx import Namespace, Resource

challenges_namespace = Namespace("challenges", description="x")


@challenges_namespace.route("")
class ChallengeList(Resource):
    def get(self):
        return []


@challenges_namespace.route("/<challenge_id>/solves")
class ChallengeSolves(Resource):
    def get(self, challenge_id):
        return []
""",
    "app/api/users.py": """\
from flask_restx import Namespace, Resource

users_namespace = Namespace("users")


@users_namespace.route("/<int:user_id>")
class User(Resource):
    def get(self, user_id):
        return {}

    def patch(self, user_id):
        return {}
""",
    "app/api/orphan.py": """\
from flask_restx import Namespace, Resource

orphan_namespace = Namespace("orphan")


@orphan_namespace.route("/x")
class Orphan(Resource):
    def get(self):
        return {}
""",
    "app/admin/__init__.py": """\
from flask import Blueprint

admin = Blueprint("admin", __name__)
""",
    "app/admin/scoreboard.py": """\
from flask import render_template

from app.admin import admin


@admin.route("/admin/scoreboard")
def scoreboard_listing():
    return render_template("x.html")
""",
}


def test_a_restx_namespace_serves_where_add_namespace_mounts_it(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path, RESTX_FILES))
    ch, users = "app/api/challenges.py", "app/api/users.py"
    # Blueprint url_prefix, then the add_namespace path, then the route.
    assert rows[("GET", "/api/v1/challenges")] == f"{ch}::ChallengeList::get"
    assert rows[("GET", "/api/v1/challenges/{param}/solves")] == f"{ch}::ChallengeSolves::get"
    # No add_namespace path: the namespace's own, "/" + its name.
    assert rows[("GET", "/api/v1/users/{param}")] == f"{users}::User::get"
    assert rows[("PATCH", "/api/v1/users/{param}")] == f"{users}::User::patch"
    # A namespace no Api mounts is served nowhere this can see.
    assert not any("/x" in path for _, path in rows)


def test_a_blueprint_another_module_binds_serves_its_function_routes(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path, RESTX_FILES))
    assert rows[("GET", "/admin/scoreboard")] == "app/admin/scoreboard.py::scoreboard_listing"


SUBCLASS_FILES = {
    "libs/__init__.py": "",
    "libs/external_api.py": """\
from flask_restx import Api


class ExternalApi(Api):
    def handle_error(self, e):
        return super().handle_error(e)


class RoutingApi(Api):
    def add_resource(self, resource, *urls, **kwargs):
        return super().add_resource(resource, *urls, **kwargs)
""",
    "controllers/__init__.py": "",
    "controllers/console/__init__.py": """\
from flask import Blueprint
from flask_restx import Namespace

from libs.external_api import ExternalApi, RoutingApi

bp = Blueprint("console", __name__, url_prefix="/console/api")
api = ExternalApi(bp, version="1.0")
console_ns = Namespace("console", description="x", path="/")
api.add_namespace(console_ns)

other_bp = Blueprint("other", __name__, url_prefix="/other")
routing = RoutingApi(other_bp)
other_ns = Namespace("other", path="/")
routing.add_namespace(other_ns)
""",
    "controllers/console/wraps.py": """\
from flask_restx import Resource


class AppResource(Resource):
    pass
""",
    "controllers/console/apps.py": """\
from controllers.console import console_ns, other_ns
from controllers.console.wraps import AppResource


@console_ns.route("/apps")
class AppListApi(AppResource):
    def get(self):
        return []


@other_ns.route("/hidden")
class Hidden(AppResource):
    def get(self):
        return []
""",
}


def test_an_api_built_from_a_repo_subclass_serves_its_namespaces(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path, SUBCLASS_FILES))
    assert rows[("GET", "/console/api/apps")] == "controllers/console/apps.py::AppListApi::get"
    # A subclass placing routes itself serves them where this cannot read.
    assert not any("hidden" in path for _, path in rows)


REDASH_FILES = {
    "redash/__init__.py": "",
    "redash/settings.py": "MULTI_ORG = False\n",
    "redash/handlers/__init__.py": "",
    "redash/handlers/base.py": """\
from flask_restful import Resource

from redash import settings


def org_scoped_rule(rule):
    if settings.MULTI_ORG:
        return "/<org_slug>{}".format(rule)

    return rule


class BaseResource(Resource):
    def dispatch_request(self, *args, **kwargs):
        kwargs.pop("org_slug", None)
        return super(BaseResource, self).dispatch_request(*args, **kwargs)
""",
    "redash/handlers/alerts.py": """\
from redash.handlers.base import BaseResource


class AlertListResource(BaseResource):
    def get(self):
        return []

    def post(self):
        return {}
""",
    "redash/handlers/api.py": """\
from flask_restful import Api

from redash.handlers.alerts import AlertListResource
from redash.handlers.base import org_scoped_rule


class ApiExt(Api):
    def add_org_resource(self, resource, *urls, **kwargs):
        urls = [org_scoped_rule(url) for url in urls]
        return self.add_resource(resource, *urls, **kwargs)


api = ApiExt()
api.add_org_resource(AlertListResource, "/api/alerts", endpoint="alerts")
""",
}


def test_a_forwarding_api_method_registers_each_path_its_rule_can_give(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path, REDASH_FILES))
    # BaseResource.dispatch_request hands on to Resource's, which dispatches by verb.
    handler = "redash/handlers/alerts.py::AlertListResource::get"
    # org_scoped_rule prefixes by configuration: both paths are served by it.
    assert rows[("GET", "/api/alerts")] == handler
    assert rows[("GET", "/{param}/api/alerts")] == handler
    assert rows[("POST", "/api/alerts")] == "redash/handlers/alerts.py::AlertListResource::post"


HELPER_FILES = {
    "app.py": """\
from flask import Flask
from flask_restful import Api

from routes import initialize_routes

app = Flask(__name__)
api = Api(app, prefix="/v1")
initialize_routes(api)
""",
    "routes.py": """\
from flask_restful import Resource


class Todo(Resource):
    def get(self):
        return []


def initialize_routes(api):
    api.add_resource(Todo, "/todos")


def never_called(api):
    api.add_resource(Todo, "/nowhere")
""",
}


def test_an_api_handed_to_a_registering_helper_serves_under_its_prefix(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path, HELPER_FILES))
    assert rows[("GET", "/v1/todos")] == "routes.py::Todo::get"
    # A helper nothing hands an Api to registers nowhere this can see.
    assert not any("nowhere" in path for _, path in rows)


LOOP_PY = """\
from flask import Blueprint

web = Blueprint("web", __name__)


def books_list(data, sort_param):
    return ""


data = ["rated", "hot"]
for d in data:
    web.add_url_rule("/{}/<sort_param>".format(d), view_func=books_list)
    web.add_url_rule(f"/{d}/<sort_param>/<int:page>", view_func=books_list)
"""


def test_add_url_rule_in_a_loop_over_literal_strings_registers_each(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path, {"web.py": LOOP_PY}))
    for name in ("rated", "hot"):
        assert rows[("GET", f"/{name}/{{param}}")] == "web.py::books_list"
        assert rows[("GET", f"/{name}/{{param}}/{{param}}")] == "web.py::books_list"


REFUSAL_FILES = {
    "svc/__init__.py": "",
    "svc/rules.py": """\
def rewritten(rule):
    if MULTI:
        rule = "/org" + rule
    else:
        return "/x" + rule
    return rule
""",
    "svc/api.py": """\
from flask import Blueprint
from flask_restful import Api, Resource

from svc.rules import rewritten


class Fixed(Api):
    def __init__(self, app=None, **kw):
        super().__init__(app, prefix="/api/v1", **kw)


class Rewriting(Api):
    def add_rewritten(self, resource, *urls, **kwargs):
        urls = [rewritten(url) for url in urls]
        return self.add_resource(resource, *urls, **kwargs)


class Cached(Resource):
    def dispatch_request(self, *args, **kwargs):
        if HIT:
            return CACHE
        return super().dispatch_request(*args, **kwargs)

    def get(self):
        return {}


class Item(Resource):
    def get(self):
        return {}


fixed = Fixed(Blueprint("f", __name__))
fixed.add_resource(Item, "/fixed")
rewriting = Rewriting()
rewriting.add_rewritten(Item, "/rewritten")
plain = Api()
plain.add_resource(Cached, "/cached")
""",
    "svc/loop.py": """\
from flask import Blueprint

web = Blueprint("web", __name__)


def view():
    return ""


for label in ["old", "last"]:
    pass
else:
    web.add_url_rule(f"/{label}", view_func=view)
""",
}


def test_what_the_new_readers_cannot_settle_stores_no_guess(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path, REFUSAL_FILES))
    paths = {p for _, p in rows}
    # An Api subclass fixing its own prefix serves where the call does not say.
    assert not any("fixed" in p for p in paths)
    # A rule that rewrites its argument before returning it is not read.
    assert not any("rewritten" in p for p in paths)
    # An override that answers some requests itself still names itself.
    assert rows[("GET", "/cached")] == "svc/api.py::Cached::dispatch_request"
    # A loop's `else` runs once: no route per value.
    assert "/old" not in paths


ROOT_NS_FILES = {
    "app.py": """\
from flask import Flask
from flask_restx import Api, Namespace, Resource

app = Flask(__name__)
api = Api(app, prefix="/v2")
ns = Namespace("things")
api.add_namespace(ns, "/")


@ns.route("/items")
class Items(Resource):
    def get(self):
        return []
""",
}


def test_a_namespace_added_at_the_root_path_serves_under_the_api_prefix(tmp_path: Path) -> None:
    rows = _rows(tmp_path, _repo(tmp_path, ROOT_NS_FILES))
    assert rows == {("GET", "/v2/items"): "app.py::Items::get"}


def test_a_namespace_mounted_in_a_file_importing_no_framework_serves(tmp_path: Path) -> None:
    files = {
        "app/__init__.py": "",
        "app/ext.py": (
            "from flask import Blueprint\n"
            "from flask_restx import Api\n\n"
            'bp = Blueprint("api", __name__, url_prefix="/api")\n'
            "api = Api(bp)\n"
        ),
        "app/users.py": (
            "from flask_restx import Namespace, Resource\n\n"
            'users_ns = Namespace("users")\n\n\n'
            '@users_ns.route("/<int:user_id>")\n'
            "class User(Resource):\n"
            "    def get(self, user_id):\n"
            "        return {}\n"
        ),
        "app/routes.py": (
            "from app.ext import api\n"
            "from app.users import users_ns\n\n"
            "api.add_namespace(users_ns)\n"
        ),
    }
    rows = _rows(tmp_path, _repo(tmp_path, files))
    assert rows == {("GET", "/api/users/{param}"): "app/users.py::User::get"}
