"""FastAPI route resolution at the boundary between mounts and decorators."""

from repowise.core.workspace.extractors.base import ScanContext
from repowise.core.workspace.extractors.calls import FileStrings
from repowise.core.workspace.extractors.http.fastapi import (
    FastApiDialect,
    _call_at,
    _constant_prefix,
    _prefix,
    _scoped_bindings,
    route_literal,
    router_bindings,
)
from repowise.core.workspace.extractors.strings import PYTHON_SYNTAX


def test_nested_mounts_use_the_parent_prefix_once():
    source = """parent = APIRouter(prefix="/api")
child = APIRouter(prefix="/orders")
parent.include_router(router=child, prefix="/shop")
app.include_router(parent, prefix="/v1")
@child.get("/recent")
def recent(): pass
"""
    mounts = FastApiDialect().collect_mounts(ScanContext("shop", "main.py", ".py", source))
    ctx = ScanContext("shop", "main.py", ".py", source, mounts)
    (contract,) = FastApiDialect().extract(ctx)
    assert contract.contract_id == "http::GET::/v1/api/shop/orders/recent"


def test_local_application_shadows_parent_router_only_inside_factory():
    source = 'api = APIRouter(prefix="/api")\ndef factory():\n    api = FastAPI()\n    return api'
    bindings = router_bindings(ScanContext("shop", "main.py", ".py", source), {}, "APIRouter")
    assert bindings.prefix_at("api", 1) == "/api"
    assert bindings.prefix_at("api", 4) is None


def test_nested_scopes_recover_outer_prefix_after_inner_definition():
    source = "def outer():\n    r = A()\n    def inner():\n        r = B()\n    return r"
    bindings = _scoped_bindings(
        source, [("r", source.index("r = A"), "/outer"), ("r", source.index("r = B"), "/inner")]
    )
    assert bindings.prefix_at("r", 4) == "/inner"
    assert bindings.prefix_at("r", 5) == "/outer"


def test_mount_constant_with_local_rebinding_is_ambiguous():
    source = (
        'BASE = "/api"\ndef local():\n    BASE = "/private"\napp.include_router(r, prefix=BASE)'
    )
    strings = FileStrings(source, PYTHON_SYNTAX)
    call = _call_at(source, source.index("(r,"), source)
    assert call is not None
    assert _constant_prefix(source, strings, "BASE") == ""
    assert _prefix(call, strings, source) == ""


def test_adjacent_literals_can_be_read_before_an_incomplete_statement():
    assert route_literal('("/items" "/new")\nif (', 0) == "/items/new"
    assert route_literal('("/items" + suffix)', 0) is None


def test_app_mount_skips_unresolved_target_and_keeps_local_child():
    source = """child = FastAPI()
def configure(app):
    app.mount("/external", unknown.api)
    app.mount("/local", child)
@child.get("/health")
def health(): pass
"""
    mounts = FastApiDialect().collect_mounts(ScanContext("shop", "main.py", ".py", source))
    assert "/external" not in mounts.values()
    ctx = ScanContext("shop", "main.py", ".py", source, mounts)
    (contract,) = FastApiDialect().extract(ctx)
    assert contract.contract_id == "http::GET::/local/health"


def test_mount_applies_only_to_the_exported_factory_router():
    source = """app = FastAPI()
def make():
    router = APIRouter(prefix="/admin")
    @router.get("/users")
    def users(): return []
    return router
def other():
    router = APIRouter(prefix="/shop")
    @router.get("/products")
    def products(): return []
    return router
router = make()
app.include_router(router, prefix="/v1")
"""
    dialect = FastApiDialect()
    mounts = dialect.collect_mounts(ScanContext("shop", "main.py", ".py", source))
    ctx = ScanContext("shop", "main.py", ".py", source, mounts)
    assert {route.contract_id for route in dialect.extract(ctx)} == {
        "http::GET::/v1/admin/users",
        "http::GET::/shop/products",
    }


def test_reassigned_factory_result_does_not_inherit_the_replacement_mount():
    source = """def make():
    router = APIRouter(prefix="/admin")
    @router.get("/users")
    def users(): return []
    return router
router = make()
router = APIRouter(prefix="/public")
app.include_router(router, prefix="/v1")
"""
    dialect = FastApiDialect()
    mounts = dialect.collect_mounts(ScanContext("shop", "main.py", ".py", source))
    ctx = ScanContext("shop", "main.py", ".py", source, mounts)
    (route,) = dialect.extract(ctx)
    assert route.contract_id == "http::GET::/admin/users"
