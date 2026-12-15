"""HTTP flow entries show the path a reader can call."""

from pathlib import Path

import networkx as nx
import pytest

from repowise.core.generation.flow_entries import (
    ROUTE,
    declared_entries,
    has_empty_route,
    line_reader,
)
from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.ingestion.parser import ASTParser

from .conftest import _make_file_info


def _graph(root: Path, files: dict[str, str]) -> nx.DiGraph:
    parser = ASTParser()
    builder = GraphBuilder(root)
    for path, source in files.items():
        builder.add_file(parser.parse_file(_make_file_info(path), source.encode()))
    return builder.build()


def _routes(
    root: Path, files: dict[str, str], graph: nx.DiGraph | None = None
) -> dict[str, str]:
    if graph is None:
        graph = _graph(root, files)
    read = line_reader(None, {path: source.encode() for path, source in files.items()})
    entries = declared_entries(graph, read, repo_root=root)
    return {entry.node: entry.public for entry in entries if entry.kind == ROUTE}


def test_identical_route_literals_keep_their_routers_prefixes(tmp_path):
    source = '''from fastapi import APIRouter
routes = APIRouter(prefix="/api/NAME")
@routes.post("/turns/{turn_id}/")
def stream(turn_id): pass
'''
    files = {f"{name}.py": source.replace("NAME", name) for name in ("coach1", "coach2")}
    assert _routes(tmp_path, files) == {
        "coach1.py::stream": "/api/coach1/turns/{turn_id}/",
        "coach2.py::stream": "/api/coach2/turns/{turn_id}/",
    }


def test_named_inferring_router_contributes_its_prefix(tmp_path):
    files = {"items.py": '''from fastapi_utils.inferring_router import InferringRouter
items = InferringRouter(prefix="/items")
@items.get("/count")
def count(): pass
'''}
    assert _routes(tmp_path, files) == {"items.py::count": "/items/count"}


@pytest.mark.parametrize(
    ("binding", "expected"),
    [
        ('routes = APIRouter(prefix="/live")\n# routes = APIRouter(prefix="/old")', "/live/list"),
        ("""routes = APIRouter()\nexample = 'routes = APIRouter(prefix="/demo")'""", "/list"),
        ('routes = FastAPI(openapi_prefix="/schema")', "/list"),
        ('routes = APIRouter(prefix="/tenants/" + tenant())', "/list"),
        ('routes: APIRouter = APIRouter(prefix="/users")', "/users/list"),
        ('routes = fastapi.APIRouter(prefix="/users")', "/users/list"),
        ('routes: fastapi.APIRouter = fastapi.APIRouter(prefix="/users")', "/users/list"),
        ('api = routes = APIRouter(prefix="/users")', "/users/list"),
        ('if enabled: routes = APIRouter(prefix="/users")', "/users/list"),
    ],
)
def test_only_the_active_router_binding_supplies_a_literal_prefix(tmp_path, binding, expected):
    files = {"users.py": f'''import fastapi
from fastapi import APIRouter, FastAPI
{binding}
@routes.get("/list")
def users(): pass
'''}
    assert _routes(tmp_path, files) == {"users.py::users": expected}


@pytest.mark.parametrize("body", ["pass", 'router = APIRouter(prefix="/private")'])
def test_factory_router_cannot_change_a_mounted_flow_title(tmp_path, body):
    files = {"api.py": f'''from fastapi import APIRouter, FastAPI
router = APIRouter(prefix="/api")
@router.get("/status")
def status(): {body}
app = FastAPI()
app.include_router(router, prefix="/v1")

def make_admin_router():
    router: APIRouter = APIRouter(prefix="/admin")
    return router
'''}
    assert _routes(tmp_path, files) == {"api.py::status": "/v1/api/status"}


def test_partial_mount_prefix_keeps_only_the_router_path(tmp_path):
    files = {
        "users.py": '''from fastapi import APIRouter
router = APIRouter(prefix="/users")
@router.get("/list")
def users(): pass
''',
        "main.py": '''from fastapi import FastAPI
import users
app = FastAPI()
app.include_router(users.router, prefix="/tenants/" + tenant())
''',
    }
    (tmp_path / "users.py").write_text(files["users.py"])
    assert _routes(tmp_path, files) == {"users.py::users": "/users/list"}


@pytest.mark.parametrize(
    ("target", "prefixes", "expected"),
    [
        ("users.router", ("/v1",), "/v1/users/list"),
        ("router=users.router", ("/v1",), "/v1/users/list"),
        ("users.router", ("/v1", "/v2"), "/users/list"),
    ],
)
def test_mounts_in_a_file_without_symbols_apply_only_when_unambiguous(
    tmp_path, target, prefixes, expected
):
    files = {
        "app/users.py": '''from fastapi import APIRouter
router = APIRouter(prefix="/users")
@router.get("/list")
def users(): pass
''',
        "app/application.py": "from fastapi import FastAPI\napp = FastAPI()\n",
        "app/main.py": (
            "from app.application import app\nfrom app import users\n"
            + "".join(f'app.include_router({target}, prefix="{p}")\n' for p in prefixes)
        ),
    }
    graph = _graph(tmp_path, files)
    # Import resolution only needs the target module on disk.
    (tmp_path / "app").mkdir()
    (tmp_path / "app/users.py").write_text(files["app/users.py"])
    # Mount collection must work from the file node alone.
    graph.remove_nodes_from(["app/main.py::__module__"])
    assert _routes(tmp_path, files, graph) == {"app/users.py::users": expected}


def test_unresolved_and_other_framework_routes_keep_the_literal(tmp_path):
    files = {
        "api.py": '''from fastapi import APIRouter
router = APIRouter(prefix="/api")
dynamic = APIRouter(prefix=read_prefix())
plain = APIRouter()
@cache.get("/cached")
def cached(): pass
@dynamic.get("/dynamic")
def dynamic_route(): pass
@plain.get("/health/")
def health(): pass
''',
        "site.py": '''from flask import Flask
from fastapi import APIRouter
app = Flask(__name__)
@app.route("/items")
def items(): pass
def make_router():
    app = APIRouter(prefix="/elsewhere")
    return app
''',
    }
    assert _routes(tmp_path, files) == {
        "api.py::cached": "/cached",
        "api.py::dynamic_route": "/dynamic",
        "api.py::health": "/health/",
        "site.py::items": "/items",
    }


def test_empty_path_and_slash_are_distinct_on_a_prefixed_router(tmp_path):
    files = {"api.py": '''from fastapi import APIRouter
router = APIRouter(prefix="/api")
plain = APIRouter()
@router.get("")
def collection(): pass
@router.get("/")
def slash(): pass
@plain.get("")
def unnamed(): pass
'''}
    assert _routes(tmp_path, files) == {
        "api.py::collection": "/api",
        "api.py::slash": "/api/",
    }


def test_only_a_complete_literal_can_supply_the_decorator_path(tmp_path):
    files = {"items.py": '''from fastapi import APIRouter
router = APIRouter(prefix="/api")
NAME = "/user"
@router.get("", tags=["items"])
def collection(): pass
@router.get("" + NAME)
def dynamic(): pass
@router.get("/v2" + NAME)
def partial(): pass
@router.get("" "/fixed")
def fixed(): pass
'''}
    graph = _graph(tmp_path, files)
    assert _routes(tmp_path, files, graph) == {
        "items.py::collection": "/api",
        "items.py::fixed": "/api/fixed",
    }
    assert {node for node, attrs in graph.nodes(data=True) if has_empty_route(attrs)} == {
        "items.py::collection"
    }


def test_other_languages_keep_the_literal_without_reading_python_sources(tmp_path):
    graph = nx.DiGraph()
    graph.add_node(
        "items.ts::get", node_type="symbol", kind="method", file_path="items.ts",
        decorators=['@router.get("/list", value => Boolean(value))'],
    )
    entries = declared_entries(
        graph, lambda path: pytest.fail(f"unexpected read of {path}"), repo_root=tmp_path
    )
    assert [entry.public for entry in entries] == ["/list"]


def test_in_memory_plan_without_a_repo_root_keeps_the_literal(tmp_path):
    files = {"api.py": '''from fastapi import APIRouter
router = APIRouter(prefix="/api")
@router.get("/status")
def status(): pass
'''}
    graph = _graph(tmp_path, files)
    read = line_reader(None, {path: source.encode() for path, source in files.items()})
    assert [entry.public for entry in declared_entries(graph, read)] == ["/status"]
