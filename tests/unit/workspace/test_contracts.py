"""Tests for contract extraction — HTTP, gRPC, socket extractors, matching, persistence."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.workspace.contracts import (
    CONTRACTS_FILENAME,
    ROUTES_UNRESOLVED_STAT,
    Contract,
    ContractLink,
    ContractStore,
    load_contract_store,
    normalize_contract_id,
    save_contract_store,
)
from repowise.core.workspace.extractors.grpc import GrpcExtractor
from repowise.core.workspace.extractors.http import (
    HttpExtractor,
    normalize_http_path,
)
from repowise.core.workspace.extractors.socket import SocketExtractor
from repowise.core.workspace.matching import annotate_consumer_targets, match_contracts
from repowise.core.workspace.matching.common import AMBIGUOUS_PROVIDER
from repowise.core.workspace.origins import LinkStrategy

# ---------------------------------------------------------------------------
# normalize_http_path
# ---------------------------------------------------------------------------


class TestNormalizeHttpPath:
    def test_express_param(self) -> None:
        assert normalize_http_path("/api/users/:id") == "/api/users/{param}"

    def test_spring_param(self) -> None:
        assert normalize_http_path("/api/users/{userId}") == "/api/users/{param}"

    def test_nextjs_param(self) -> None:
        assert normalize_http_path("/api/users/[id]") == "/api/users/{param}"

    def test_query_string_stripped(self) -> None:
        assert normalize_http_path("/api/users?page=1") == "/api/users"

    def test_trailing_slash_stripped(self) -> None:
        assert normalize_http_path("/api/users/") == "/api/users"

    def test_case_lowered(self) -> None:
        assert normalize_http_path("/Api/Users") == "/api/users"

    def test_multiple_params(self) -> None:
        assert normalize_http_path("/api/:org/repos/:id") == "/api/{param}/repos/{param}"

    def test_root_path(self) -> None:
        assert normalize_http_path("/") == "/"

    def test_optional_param_keeps_its_brace_and_the_rest_of_the_path(self) -> None:
        assert normalize_http_path("/brand/{brandId?}") == "/brand/{param}"
        assert normalize_http_path("orders/{id:int?}/lines") == "/orders/{param}/lines"
        assert normalize_http_path("/users/{id}?page={page}") == "/users/{param}"

    def test_gin_echo_named_catch_all_is_a_param(self) -> None:
        assert normalize_http_path("/swagger/*any") == "/swagger/{param}"
        assert normalize_http_path("/static/*filepath") == "/static/{param}"
        assert normalize_http_path("/v1/*path/sub") == "/v1/{param}/sub"

    def test_star_inside_a_segment_and_double_star_stay_literal(self) -> None:
        assert normalize_http_path("/a*b") == "/a*b"
        assert normalize_http_path("/files/*") == "/files/{param}"
        assert normalize_http_path("/**") == "/**"

    def test_express_param_inline_regex_is_not_path(self) -> None:
        assert normalize_http_path(r"/users/:id(\d+)") == "/users/{param}"
        assert normalize_http_path("/posts/:slug([a-z-]+)/comments") == "/posts/{param}/comments"
        assert normalize_http_path("/files/:name((a|b)+)/raw") == "/files/{param}/raw"

    def test_express_param_inline_regex_with_question_mark(self) -> None:
        assert normalize_http_path(r"/api/items/:id(\d?)/edit") == "/api/items/{param}/edit"
        assert normalize_http_path("/api/tags/:t((?:a|b))/list") == "/api/tags/{param}/list"

    def test_param_constraint_with_braces_is_stripped_whole(self) -> None:
        assert normalize_http_path(r"/archive/{year:\d{4}}") == "/archive/{param}"
        assert normalize_http_path(r"/books/{id:regex(^\d{{3}}$)}/x") == "/books/{param}/x"

    def test_express_5_optional_group_reads_as_its_parameter(self) -> None:
        # Express 5 writes an optional segment as a brace group (`/users{/:id}`).
        assert normalize_http_path("/users{/:id}") == "/users/{param}"
        assert normalize_http_path("/posts{/:page}/comments") == "/posts/{param}/comments"
        assert normalize_http_path("/files/:name{.:ext}") == "/files/{param}.{param}"
        assert normalize_http_path("/assets{/*path}") == "/assets/{param}"

    def test_relative_route_whose_first_segment_starts_with_http_gets_a_slash(self) -> None:
        # Only an absolute URL keeps its form; a route named ``httpchecks`` is relative.
        assert normalize_http_path("httpchecks/{id}") == "/httpchecks/{param}"
        assert normalize_http_path("HttpLogs") == "/httplogs"
        assert normalize_http_path("http://host/api") == "http://host/api"
        assert normalize_http_path("https://host/api") == "https://host/api"


# ---------------------------------------------------------------------------
# HttpExtractor
# ---------------------------------------------------------------------------


class TestHttpExtractor:
    def _write_file(self, repo: Path, rel: str, content: str) -> None:
        fpath = repo / rel
        fpath.parent.mkdir(parents=True, exist_ok=True)
        fpath.write_text(content, encoding="utf-8")

    def test_express_provider(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "src/routes.js", """
            const router = require('express').Router();
            router.get('/api/users', handler);
            router.post('/api/users', createHandler);
        """)
        contracts = HttpExtractor().extract(tmp_path, "backend")
        providers = [c for c in contracts if c.role == "provider"]
        assert len(providers) == 2
        ids = {c.contract_id for c in providers}
        assert "http::GET::/api/users" in ids
        assert "http::POST::/api/users" in ids

    def test_fastapi_provider(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "main.py", """
            @app.get("/api/items/{item_id}")
            async def get_item(item_id: int): ...
        """)
        contracts = HttpExtractor().extract(tmp_path, "api")
        providers = [c for c in contracts if c.role == "provider"]
        assert len(providers) == 1
        assert providers[0].contract_id == "http::GET::/api/items/{param}"

    def test_spring_with_class_prefix(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "UserController.java", """
            @RequestMapping("/api/v1")
            @RestController
            public class UserController {
                @GetMapping("/users")
                public List<User> list() { ... }
            }
        """)
        contracts = HttpExtractor().extract(tmp_path, "backend")
        providers = [c for c in contracts if c.role == "provider"]
        assert len(providers) == 1
        assert providers[0].contract_id == "http::GET::/api/v1/users"

    def test_spring_multiple_classes_correct_prefix(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "MultiController.java", """
            @RequestMapping("/api/v1")
            @RestController
            public class UserController {
                @GetMapping("/users")
                public List<User> list() { ... }
            }

            @RequestMapping("/internal")
            @RestController
            public class AdminController {
                @PostMapping("/admin")
                public void doAdmin() { ... }
            }
        """)
        contracts = HttpExtractor().extract(tmp_path, "backend")
        providers = [c for c in contracts if c.role == "provider"]
        ids = {c.contract_id for c in providers}
        assert "http::GET::/api/v1/users" in ids
        assert "http::POST::/internal/admin" in ids
        # The inner class prefix must NOT be applied to the first class's methods
        assert "http::GET::/internal/users" not in ids

    def test_laravel_provider(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "routes/web.php", """
            Route::delete('/posts/{id}', [PostController::class, 'destroy']);
        """)
        contracts = HttpExtractor().extract(tmp_path, "app")
        providers = [c for c in contracts if c.role == "provider"]
        assert len(providers) == 1
        assert providers[0].contract_id == "http::DELETE::/posts/{param}"

    def test_go_provider(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "main.go", """
            r.GET("/health", healthHandler)
        """)
        contracts = HttpExtractor().extract(tmp_path, "svc")
        providers = [c for c in contracts if c.role == "provider"]
        assert len(providers) == 1
        assert providers[0].contract_id == "http::GET::/health"

    def test_fastapi_router_prefix_infile(self, tmp_path: Path) -> None:
        # APIRouter(prefix=...) must be stitched onto each decorator path.
        self._write_file(tmp_path, "routers/snapshots.py", """
            router = APIRouter(prefix="/snapshots", tags=["snap"])

            @router.get("/{snapshot_id}/symbols")
            async def symbols(snapshot_id: str): ...

            @router.post("/{snapshot_id}/chat")
            async def chat(snapshot_id: str): ...
        """)
        contracts = HttpExtractor().extract(tmp_path, "backend")
        ids = {c.contract_id for c in contracts if c.role == "provider"}
        assert "http::GET::/snapshots/{param}/symbols" in ids
        assert "http::POST::/snapshots/{param}/chat" in ids

    def test_fastapi_multiple_routers_distinct_prefixes(self, tmp_path: Path) -> None:
        # Each route uses its own router's prefix, not the first one in the file.
        self._write_file(tmp_path, "routers/multi.py", """
            repos_router = APIRouter(prefix="/repos")
            users_router = APIRouter(prefix="/users")

            @repos_router.get("/{repo_id}")
            async def repo(repo_id: str): ...

            @users_router.get("/me")
            async def me(): ...
        """)
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "backend") if c.role == "provider"}
        assert "http::GET::/repos/{param}" in ids
        assert "http::GET::/users/me" in ids

    def test_fastapi_dependency_paren_in_args(self, tmp_path: Path) -> None:
        # A nested call in the constructor args must not truncate the prefix scan.
        self._write_file(tmp_path, "routers/secure.py", """
            router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])

            @router.get("/stats")
            async def stats(): ...
        """)
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "backend") if c.role == "provider"}
        assert "http::GET::/admin/stats" in ids

    def test_fastapi_unknown_decorator_not_a_route(self, tmp_path: Path) -> None:
        # @cache.get(...) on a non-router object must not become a contract.
        self._write_file(tmp_path, "service.py", """
            @cache.get("/some-key")
            def cached(): ...
        """)
        providers = [c for c in HttpExtractor().extract(tmp_path, "api") if c.role == "provider"]
        assert providers == []

    def test_fastapi_api_route_one_contract_per_method(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "api.py", """
            router = APIRouter(prefix="/auth")

            @router.get("/logout")
            def logout(): ...

            @router.api_route("/login", methods=["GET", "POST"])
            def login(): ...
        """)
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "svc") if c.role == "provider"}
        assert ids == {"http::GET::/auth/logout", "http::GET::/auth/login", "http::POST::/auth/login"}

    def test_fastapi_api_route_without_methods_serves_get(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "api.py", """
            @app.api_route("/health")
            def health(): ...

            @app.api_route("/ready", methods=None)
            def ready(): ...
        """)
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "svc") if c.role == "provider"}
        assert ids == {"http::GET::/health", "http::GET::/ready"}

    def test_fastapi_api_route_multi_line_call(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "api.py", """
            router = APIRouter(prefix="/oauth")

            @router.api_route(
                "/consent",
                name="consent",  # shown in the docs
                dependencies=[Depends(get_user)],
                methods=("GET", "post", "HEAD"),
            )
            def consent(): ...
        """)
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "svc") if c.role == "provider"}
        assert ids == {"http::GET::/oauth/consent", "http::POST::/oauth/consent"}

    def test_fastapi_api_route_unreadable_methods_or_path_is_skipped(self, tmp_path: Path) -> None:
        # Verbs or a path spelled elsewhere: skip the route rather than guess.
        self._write_file(tmp_path, "api.py", """
            VERBS = ["GET", "POST"]

            @app.api_route("/a", methods=VERBS)
            def a(): ...

            @app.api_route("/b", methods=["GET", verb()])
            def b(): ...

            @app.api_route(PATH, methods=["GET"])
            def c(): ...

            @app.api_route("/d", **route_options)
            def d(): ...

            @cache.api_route("/e")
            def e(): ...
        """)
        assert [c for c in HttpExtractor().extract(tmp_path, "svc") if c.role == "provider"] == []

    def test_fastapi_api_route_on_a_mounted_router(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "app/main.py", """
            from .auth import router
            app = FastAPI()
            app.include_router(router, prefix="/api")
        """)
        self._write_file(tmp_path, "app/auth.py", """
            router = APIRouter(prefix="/auth")

            @router.api_route(path="/login", methods={"POST"})
            def login(): ...
        """)
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "svc") if c.role == "provider"}
        assert ids == {"http::POST::/api/auth/login"}

    def test_fastapi_cross_file_include_router_prefix(self, tmp_path: Path) -> None:
        # include_router(items_router, prefix="/api") in main.py mounts a router
        # defined in another file under that prefix.
        self._write_file(tmp_path, "app/main.py", """
            from .items import items_router
            app = FastAPI()
            app.include_router(items_router, prefix="/api")
        """)
        self._write_file(tmp_path, "app/items.py", """
            items_router = APIRouter(prefix="/items")

            @items_router.get("/{item_id}")
            async def get_item(item_id: int): ...
        """)
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "backend") if c.role == "provider"}
        assert "http::GET::/api/items/{param}" in ids

    def test_fastapi_mount_prefix_stays_on_the_mounted_module(self, tmp_path: Path) -> None:
        # Both modules name their router `router`; only study_plan's mount has a
        # prefix, so only its routes carry it.
        self._write_file(tmp_path, "backend/app.py", """
from fastapi import FastAPI
from routers import roadmap
app = FastAPI()
app.include_router(roadmap.router)
try:
    from routers import study_plan
    app.include_router(study_plan.router, prefix="/api/v1/study-plan")
except ImportError:
    pass
""")
        self._write_file(tmp_path, "backend/routers/__init__.py", "")
        self._write_file(tmp_path, "backend/routers/study_plan.py", """
router = APIRouter()

@router.get("/plans")
async def plans(): ...
""")
        self._write_file(tmp_path, "backend/routers/roadmap.py", """
router = APIRouter(prefix="/api/roadmap")

@router.post("/purchase")
async def purchase(): ...
""")
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "backend") if c.role == "provider"}
        assert "http::GET::/api/v1/study-plan/plans" in ids
        assert "http::POST::/api/roadmap/purchase" in ids
        assert "http::POST::/api/v1/study-plan/api/roadmap/purchase" not in ids

    def test_fastapi_mounted_sub_application_serves_under_its_path(self, tmp_path: Path) -> None:
        # `app.mount("/v2", v2_app)` serves the sub-application's routes under
        # /v2, in the same file and from another module; an inline ASGI app
        # (StaticFiles) is not followed.
        self._write_file(tmp_path, "app/main.py", """
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from app.v2 import app as v2_app
app = FastAPI()
admin = FastAPI()

@admin.get("/stats")
async def stats(): ...

app.mount("/admin", admin)
app.mount("/v2", v2_app)
app.mount("/static", StaticFiles(directory="static"), name="static")
""")
        self._write_file(tmp_path, "app/v2.py", """
from fastapi import FastAPI
app = FastAPI()

@app.get("/items")
async def items(): ...
""")
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "backend") if c.role == "provider"}
        assert {"http::GET::/admin/stats", "http::GET::/v2/items"} <= ids
        assert not ids & {"http::GET::/stats", "http::GET::/items"}

    def test_fastapi_mount_on_an_imported_app_in_a_mount_only_file(self, tmp_path: Path) -> None:
        # wire.py only mounts: it imports both apps and names none of the
        # route tokens. `app=` comes before `path=`, and the parent app is
        # itself mounted at /x, so the sub-app serves under /x/v3.
        self._write_file(tmp_path, "app/main.py", """
from fastapi import FastAPI
from app.api import api
app = FastAPI()
app.mount("/x", api)
""")
        self._write_file(tmp_path, "app/api.py", """
from fastapi import FastAPI
api = FastAPI()
""")
        self._write_file(tmp_path, "app/wire.py", """
from app.api import api
from app.v3 import app as v3_app
api.mount(app=v3_app, path="/v3")
""")
        self._write_file(tmp_path, "app/v3.py", """
from fastapi import FastAPI
app = FastAPI()

@app.get("/things")
async def things(): ...
""")
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "backend") if c.role == "provider"}
        assert "http::GET::/x/v3/things" in ids
        assert not ids & {"http::GET::/things", "http::GET::/v3/things"}

    def test_fastapi_sub_app_mounted_on_an_in_file_sub_app(self, tmp_path: Path) -> None:
        # `admin` is a FastAPI() mounted at /admin in the same file, and
        # `v2_app` is mounted on `admin`, so it serves under /admin/v2.
        self._write_file(tmp_path, "app/main.py", """
from fastapi import FastAPI
from app.v2 import app as v2_app
app = FastAPI()
admin = FastAPI()
app.mount("/admin", admin)
admin.mount("/v2", v2_app)
""")
        self._write_file(tmp_path, "app/v2.py", """
from fastapi import FastAPI
app = FastAPI()

@app.get("/items")
async def items(): ...
""")
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "backend") if c.role == "provider"}
        assert "http::GET::/admin/v2/items" in ids
        assert not ids & {"http::GET::/items", "http::GET::/v2/items"}

    def test_fastapi_nested_router_prefixes_compose(self, tmp_path: Path) -> None:
        # main mounts api_router at /api/v1; api_router (own prefix /x) mounts
        # users.router at /users through a relative import.
        self._write_file(tmp_path, "app/main.py", """
from fastapi import FastAPI
from app.api.api import api_router
app = FastAPI()
app.include_router(api_router, prefix="/api/v1")
""")
        self._write_file(tmp_path, "app/api/api.py", """
from fastapi import APIRouter
from .endpoints import users
api_router = APIRouter(prefix="/x")
api_router.include_router(users.router, prefix="/users")
""")
        self._write_file(tmp_path, "app/api/endpoints/users.py", """
router = APIRouter()

@router.get("/{user_id}")
async def get_user(user_id: int): ...
""")
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "backend") if c.role == "provider"}
        assert "http::GET::/api/v1/x/users/{param}" in ids

    def test_fastapi_mount_follows_a_package_reexport(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "app/main.py", """
from fastapi import FastAPI
from app.users import router as users_router
app = FastAPI()
app.include_router(users_router, prefix="/users")
""")
        self._write_file(tmp_path, "app/users/__init__.py", "from .routes import router\n")
        self._write_file(tmp_path, "app/users/routes.py", """
router = APIRouter()

@router.get("/me")
async def me(): ...
""")
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "backend") if c.role == "provider"}
        assert "http::GET::/users/me" in ids

    def test_fastapi_router_built_from_a_repo_subclass_keeps_its_prefix(self, tmp_path: Path) -> None:
        # mealie: UserAPIRouter(APIRouter) hands `prefix` on; the router of a
        # class-based controller is mounted at a prefix the parent module binds.
        self._write_file(tmp_path, "app/routers.py", """
from fastapi import APIRouter, Depends


class UserAPIRouter(APIRouter):
    def __init__(self, tags=None, prefix: str = "", **kwargs):
        super().__init__(tags=tags, prefix=prefix, dependencies=[Depends(user)], **kwargs)


class FixedRouter(APIRouter):
    def __init__(self, **kwargs):
        super().__init__(prefix="/fixed", **kwargs)


class V1Router(APIRouter):
    def __init__(self, prefix: str = "/v1", **kwargs):
        super().__init__(prefix=prefix, **kwargs)
""")
        self._write_file(tmp_path, "app/recipes.py", """
from app.routers import FixedRouter, UserAPIRouter, V1Router
from fastapi_utils.inferring_router import InferringRouter

router = UserAPIRouter(route_class=Crud, prefix="/recipes")
fixed = FixedRouter(prefix="/ignored")
v1 = V1Router()
positional = UserAPIRouter("/pos")
inferring = InferringRouter(prefix="/inferred")


@controller(router)
class RecipeController:
    @router.get("/{slug}")
    def get_one(self, slug: str): ...

    @fixed.get("/x")
    def fixed_x(self): ...

    @v1.get("/v")
    def v1_v(self): ...

    @positional.get("/p")
    def pos_p(self): ...

    @inferring.get("/y")
    def inferred_y(self): ...
""")
        self._write_file(tmp_path, "app/main.py", """
from fastapi import FastAPI
from app import recipes

prefix = "/api"
app = FastAPI()
app.include_router(recipes.router, prefix=prefix)
""")
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "backend") if c.role == "provider"}
        assert "http::GET::/api/recipes/{param}" in ids
        assert "http::GET::/inferred/y" in ids
        # A subclass that sets its own prefix, one whose prefix defaults to
        # another, and a positional argument are not read as ours passed on.
        assert not any(i.endswith(("/x", "/v", "/p")) for i in ids)

    def test_fastapi_router_mounted_at_two_prefixes_keeps_its_path(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "main.py", """
from fastapi import FastAPI
import items
app = FastAPI()
app.include_router(items.router, prefix="/v1")
app.include_router(items.router, prefix="/v2")
""")
        self._write_file(tmp_path, "items.py", """
router = APIRouter()

@router.get("/items")
async def items(): ...
""")
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "backend") if c.role == "provider"}
        assert "http::GET::/items" in ids

    def test_fastapi_a_nested_import_does_not_override_the_module_one(self, tmp_path: Path) -> None:
        # The helper's local `users` is another module; the mount at module
        # level is still users.py's router.
        self._write_file(tmp_path, "main.py", """
from fastapi import FastAPI
try:
    import users
except ImportError:
    from legacy import users
app = FastAPI()
app.include_router(users.router, prefix="/users")

def legacy():
    from legacy import users
    return users
""")
        self._write_file(tmp_path, "users.py", """
router = APIRouter()

@router.get("/me")
async def me(): ...
""")
        self._write_file(tmp_path, "legacy/users.py", "router = APIRouter()\\n")
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "backend") if c.role == "provider"}
        assert "http::GET::/users/me" in ids

    def test_express_cross_file_app_use_prefix(self, tmp_path: Path) -> None:
        # app.use('/api/users', userRouter) mounts a uniquely-named router.
        self._write_file(tmp_path, "src/app.js", """
            const userRouter = require('./users');
            app.use('/api/users', userRouter);
        """)
        self._write_file(tmp_path, "src/users.js", """
            const userRouter = express.Router();
            userRouter.get('/:id', handler);
        """)
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "backend") if c.role == "provider"}
        assert "http::GET::/api/users/{param}" in ids

    def test_express_mount_follows_the_import_not_the_name(self, tmp_path: Path) -> None:
        # Each module names its router `router`, and the mounting file names it
        # something else: the prefix is the module's, found through the import.
        self._write_file(tmp_path, "src/server.js", """
            const express = require('express');
            const app = express();
            const usersRouter = require('./routes/users');
            const ordersRouter = require('./routes/orders');
            app.use('/api/users', usersRouter);
            app.use('/api/orders', ordersRouter);
        """)
        for name, route in (("users", "/:id"), ("orders", "/")):
            self._write_file(tmp_path, f"src/routes/{name}.js", f"""
                const router = require('express').Router();
                router.get('{route}', handler);
                module.exports = router;
            """)
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "backend") if c.role == "provider"}
        assert ids == {"http::GET::/api/users/{param}", "http::GET::/api/orders"}

    def test_express_mount_reaches_only_the_module_it_mounts(self, tmp_path: Path) -> None:
        # `router` mounted in one file is not every module's `router`.
        self._write_file(tmp_path, "src/server.ts", """
            import express from 'express';
            import router from './routes/users';
            const app = express();
            app.use('/api', router);
        """)
        self._write_file(tmp_path, "src/routes/users.ts", """
            import { Router } from 'express';
            const router = Router();
            router.get('/users', handler);
            export default router;
        """)
        self._write_file(tmp_path, "src/admin.ts", """
            import { Router } from 'express';
            const router = Router();
            router.get('/admin/stats', handler);
            export default router;
        """)
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "backend") if c.role == "provider"}
        assert ids == {"http::GET::/api/users", "http::GET::/admin/stats"}

    def test_express_mount_through_a_namespace_or_named_import(self, tmp_path: Path) -> None:
        # `import * as` reads a member of the whole module; a named import finds
        # a router the module also exports as its default.
        self._write_file(tmp_path, "src/server.ts", """
            import * as users from './users';
            import { router as orders } from './orders';
            const app = express();
            app.use('/api/users', users.router);
            app.use('/api/orders', orders);
        """)
        self._write_file(tmp_path, "src/users.ts", """
            export const router = Router();
            router.get('/me', handler);
        """)
        self._write_file(tmp_path, "src/orders.ts", """
            export const router = Router();
            router.get('/recent', handler);
            export default router;
        """)
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "backend") if c.role == "provider"}
        assert ids == {"http::GET::/api/users/me", "http::GET::/api/orders/recent"}

    def test_express_nested_module_mounts_compose(self, tmp_path: Path) -> None:
        # A router module mounting another, a named export read as a member, an
        # in-file child router, and an inline require.
        self._write_file(tmp_path, "src/server.js", """
            const app = require('express')();
            const routes = require('./routes');
            app.use('/api', routes);
            app.use('/health', require('./health'));
        """)
        self._write_file(tmp_path, "src/routes/index.js", """
            const { Router } = require('express');
            const router = Router();
            const users = require('./users');
            const v2 = Router();
            v2.get('/ping', handler);
            router.use('/v2', v2);
            router.use('/users', users.router);
            module.exports = router;
        """)
        self._write_file(tmp_path, "src/routes/users.js", """
            const { Router } = require('express');
            const router = Router();
            router.get('/:id', handler);
            module.exports = { router };
        """)
        self._write_file(tmp_path, "src/health.js", """
            const router = require('express').Router();
            router.get('/', handler);
            module.exports = router;
        """)
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "backend") if c.role == "provider"}
        assert ids == {
            "http::GET::/api/users/{param}",
            "http::GET::/api/v2/ping",
            "http::GET::/health",
        }

    def test_go_route_group_nested(self, tmp_path: Path) -> None:
        # Nested groups compose: v1 := api.Group("/v1") under api := r.Group("/api").
        self._write_file(tmp_path, "main.go", """
            r := gin.Default()
            api := r.Group("/api")
            v1 := api.Group("/v1")
            v1.GET("/users", listUsers)
        """)
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "svc") if c.role == "provider"}
        assert "http::GET::/api/v1/users" in ids

    def test_go_routes_in_a_raw_string_fixture_are_not_providers(self, tmp_path: Path) -> None:
        # A test writing another program's main.go: only the file's own route counts.
        self._write_file(tmp_path, "internal/watch/watch_test.go", """
            const mainGo = `package main
            func main() {
                r := gin.Default()
                r.GET("/users/{id}", getUser)
                r.POST("/orders", createOrder)
            }
            `

            func TestWatch(t *testing.T) {
                r.GET("/health", healthHandler)
            }
        """)
        providers = [c for c in HttpExtractor().extract(tmp_path, "svc") if c.role == "provider"]
        assert [(c.contract_id, c.line) for c in providers] == [("http::GET::/health", 11)]

    def test_fetch_consumer(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "src/api.ts", """
            const users = await fetch('/api/users');
        """)
        contracts = HttpExtractor().extract(tmp_path, "frontend")
        consumers = [c for c in contracts if c.role == "consumer"]
        assert len(consumers) == 1
        assert consumers[0].contract_id == "http::GET::/api/users"

    def test_fetch_with_method_consumer(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "src/api.ts", """
            await fetch('/api/users', { method: 'POST', body: data });
        """)
        contracts = HttpExtractor().extract(tmp_path, "frontend")
        consumers = [c for c in contracts if c.role == "consumer"]
        assert len(consumers) == 1
        assert consumers[0].contract_id == "http::POST::/api/users"

    def test_axios_consumer(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "src/client.js", """
            const items = await axios.get('/api/items');
        """)
        contracts = HttpExtractor().extract(tmp_path, "frontend")
        consumers = [c for c in contracts if c.role == "consumer"]
        assert len(consumers) == 1
        assert consumers[0].contract_id == "http::GET::/api/items"

    def test_requests_consumer(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "client.py", """
            resp = requests.post('http://backend:8000/api/data')
        """)
        contracts = HttpExtractor().extract(tmp_path, "worker")
        consumers = [c for c in contracts if c.role == "consumer"]
        assert len(consumers) == 1
        assert consumers[0].contract_id == "http::POST::/api/data"

    def test_fetch_consumer_strips_leading_base_expr(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "src/api.ts", """
            const users = await fetch(`${API_BASE}/api/users`);
        """)
        contracts = HttpExtractor().extract(tmp_path, "frontend")
        consumers = [c for c in contracts if c.role == "consumer"]
        assert len(consumers) == 1
        # The unresolved base placeholder is stripped, not turned into {param}.
        assert consumers[0].contract_id == "http::GET::/api/users"
        assert consumers[0].meta.get("base_stripped") is True

    def test_fetch_consumer_folds_a_const_base(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "src/api.ts", """
            const API = 'http://ticketing:8000/api';
            const users = await fetch(`${API}/users`);
        """)
        contracts = HttpExtractor().extract(tmp_path, "frontend")
        consumers = [c for c in contracts if c.role == "consumer"]
        assert [c.contract_id for c in consumers] == ["http::GET::/api/users"]
        assert "base_stripped" not in consumers[0].meta

    def test_fetch_consumer_keeps_interior_param(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "src/api.ts", """
            const u = await fetch(`/users/${id}`);
        """)
        contracts = HttpExtractor().extract(tmp_path, "frontend")
        consumers = [c for c in contracts if c.role == "consumer"]
        assert len(consumers) == 1
        # Interior expressions are genuine path params and must remain.
        assert consumers[0].contract_id == "http::GET::/users/{param}"
        assert "base_stripped" not in consumers[0].meta

    def test_rust_axum_provider(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "src/main.rs", """
            let app = Router::new()
                .route("/path", post(find_path))
                .route("/systems/{id}", get(get_system))
                .route("/health", get(health));
        """)
        contracts = HttpExtractor().extract(tmp_path, "rust-svc")
        providers = [c for c in contracts if c.role == "provider"]
        ids = {c.contract_id for c in providers}
        assert "http::POST::/path" in ids
        assert "http::GET::/systems/{param}" in ids
        assert "http::GET::/health" in ids

    def _utoipa_routes(self, tmp_path: Path, source: str) -> set[tuple[str, str]]:
        """``(contract id, handler)`` of each route in a file that uses utoipa-axum."""
        head = "use utoipa_axum::{router::OpenApiRouter, routes};\n"
        self._write_file(tmp_path, "src/main.rs", head + source)
        found = HttpExtractor().extract(tmp_path, "rust-svc")
        return {(c.contract_id, c.meta["handler"]) for c in found if c.role == "provider"}

    def test_rust_utoipa_axum_provider(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "src/main.rs", """
            use utoipa_axum::{router::OpenApiRouter, routes};

            #[utoipa::path(get, path = "/pets/{id}", responses((status = 200)))]
            async fn get_pet() -> &'static str { "pet" }

            #[utoipa::path(post, path = "/pets", responses((status = 201)))]
            async fn create_pet() -> &'static str { "ok" }

            async fn health() -> &'static str { "ok" }

            fn app() -> OpenApiRouter {
                OpenApiRouter::new()
                    .routes(routes!(get_pet))
                    .routes(routes!(create_pet))
                    .route("/health", axum::routing::get(health))
            }
        """)
        contracts = HttpExtractor().extract(tmp_path, "rust-svc")
        assert {
            (c.contract_id, c.meta["framework"], c.meta["handler"], c.line)
            for c in contracts
            if c.role == "provider"
        } == {
            ("http::GET::/pets/{param}", "axum", "get_pet", 14),
            ("http::POST::/pets", "axum", "create_pet", 15),
            ("http::GET::/health", "axum", "health", 16),
        }

    def test_rust_utoipa_axum_handlers_verbs_and_modules(self, tmp_path: Path) -> None:
        found = self._utoipa_routes(tmp_path, """
            /// Settings, as `[a, (b` in a comment must not unbalance.
            #[utoipa::path(
                // the verb
                get,
                tag = "Settings",
                description = "Reads ) the \\"path\\", path = \\"/wrong\\"",
                responses((status = 200, body = Vec<Setting>), (status = 404)),
                // where
                path = "/settings", // here
            )]
            #[axum::debug_handler(state = App)]
            pub(crate) async fn list(State(app): State<App>) -> Json<Vec<Setting>> { todo!() }

            #[utoipa::path(method(get, head), path = r"/live", context_path = "/v1")]
            async fn live() {}

            #[utoipa::path(put, path = "")]
            async fn root() {}

            mod pets {
                #[utoipa::path(delete, path = "/pets/{id}")]
                pub async fn remove() {}
                #[utoipa::path(delete, path = "/toys/{id}")]
                pub async fn list() {}
                pub mod admin {
                    #[utoipa::path(patch, path = "/pets/all")]
                    pub async fn tidy() {}
                }
            }

            fn app() -> OpenApiRouter {
                OpenApiRouter::new()
                    .routes(routes!(list, pets::remove, pets::admin::tidy,))
                    .routes(utoipa_axum::routes![
                        self::live, // both verbs
                        root
                    ])
            }
        """)
        assert found == {
            ("http::GET::/settings", "list"),
            ("http::DELETE::/pets/{param}", "pets::remove"),
            ("http::PATCH::/pets/all", "pets::admin::tidy"),
            ("http::GET::/v1/live", "live"),
            ("http::HEAD::/v1/live", "live"),
            ("http::PUT::/", "root"),
        }

    @pytest.mark.parametrize(
        ("imported", "registered", "expected"),
        [
            pytest.param("use super::*;", "list", {"http::GET::/root"}, id="glob"),
            pytest.param("use super::list;", "list", {"http::GET::/root"}, id="named"),
            pytest.param("use super::{v1::list, x};", "list", {"http::GET::/v1"}, id="group"),
            pytest.param("use crate::v1::list;", "list", {"http::GET::/v1"}, id="from-the-crate"),
            pytest.param("use crate::v1::list as all;", "all", {"http::GET::/v1"}, id="renamed"),
            pytest.param("use super::v1;", "v1::list", {"http::GET::/v1"}, id="module"),
            pytest.param("", "super::list", {"http::GET::/root"}, id="written-out"),
            pytest.param("use other::list;", "list", set(), id="from-elsewhere"),
            pytest.param("mod w { use super::super::*; }", "list", set(), id="in-another-module"),
            pytest.param("", "list", set(), id="not-imported"),
        ],
    )
    def test_rust_utoipa_axum_handler_is_the_one_its_module_sees(
        self, tmp_path: Path, imported: str, registered: str, expected: set[str]
    ) -> None:
        found = self._utoipa_routes(tmp_path, f"""
            #[utoipa::path(get, path = "/root")]
            async fn list() {{}}
            mod v1 {{
                #[utoipa::path(get, path = "/v1")]
                pub async fn list() {{}}
            }}
            mod v2 {{
                {imported}
                fn router() -> OpenApiRouter {{ OpenApiRouter::new().routes(routes!({registered})) }}
            }}
        """)
        assert {contract_id for contract_id, _ in found} == expected

    def test_rust_utoipa_axum_handler_is_not_a_method_of_the_same_name(
        self, tmp_path: Path
    ) -> None:
        found = self._utoipa_routes(tmp_path, """
            #[utoipa::path(get, path = "/free")]
            async fn list() {}
            impl Api {
                #[utoipa::path(post, path = "/method")]
                async fn list() {}
                fn router() -> OpenApiRouter { OpenApiRouter::new().routes(routes!(list)) }
            }
        """)
        assert found == {("http::GET::/free", "list")}

    @pytest.mark.parametrize(
        "source",
        [
            pytest.param(
                '#[utoipa::path(get, path = "/x")]\nasync fn x() {}\n', id="only-documented"
            ),
            pytest.param(
                '#[utoipa::path(get, path = "/x")]\nasync fn x() {}\n'
                "// .routes(routes!(x))\n/* routes!(x) */\n"
                'const HELP: &str = "routes!(x)";\n',
                id="macro-in-a-comment-or-string",
            ),
            pytest.param(
                '// #[utoipa::path(get, path = "/x")]\nasync fn x() {}\n'
                "fn app() { OpenApiRouter::new().routes(routes!(x)) }\n",
                id="attribute-in-a-comment",
            ),
            pytest.param(
                "#[utoipa::path(get, path = X_PATH)]\nasync fn x() {}\n"
                '#[utoipa::path(get, path = concat!("/", "y"))]\nasync fn y() {}\n'
                '#[utoipa::path(get, path = "/z", context_path = BASE)]\nasync fn z() {}\n'
                'const X_PATH: &str = "/x";\n'
                "fn app() { OpenApiRouter::new().routes(routes!(x, y, z)) }\n",
                id="path-not-a-literal",
            ),
            pytest.param(
                '#[utoipa::path(get, path = "/x")]\nasync fn x() {}\n'
                "mod users;\n"
                "fn app() { OpenApiRouter::new().routes(routes!(users::x, y)) }\n",
                id="handler-of-another-file",
            ),
            pytest.param(
                '#[cfg(a)]\n#[utoipa::path(get, path = "/x")]\nasync fn x() {}\n'
                '#[cfg(not(a))]\n#[utoipa::path(get, path = "/y")]\nasync fn x() {}\n'
                "fn app() { OpenApiRouter::new().routes(routes!(x)) }\n",
                id="two-attributes-that-differ",
            ),
        ],
    )
    def test_rust_utoipa_axum_reads_no_route(self, tmp_path: Path, source: str) -> None:
        assert self._utoipa_routes(tmp_path, source) == set()

    def test_rust_utoipa_axum_counts_the_paths_it_cannot_read(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "src/main.rs", """
            #[utoipa::path(get, path = X_PATH)]
            async fn x() {}
            #[utoipa::path(get, path = "/documented")]
            async fn y() {}
            fn app() -> OpenApiRouter { OpenApiRouter::new().routes(routes!(x)) }
        """)
        stats: dict[str, int] = {}
        assert HttpExtractor().extract(tmp_path, "rust-svc", stats=stats) == []
        assert stats == {ROUTES_UNRESOLVED_STAT: 1}

    def test_rocket_routes_macro_is_not_utoipa_axum(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "src/main.rs", """
            use rocket::{get, routes};

            #[utoipa::path(get, path = "/documented")]
            #[get("/served")]
            fn show() {}

            fn app() { rocket::build().mount("/api", routes![show]) }
        """)
        contracts = HttpExtractor().extract(tmp_path, "rust-svc")
        assert {c.contract_id for c in contracts} == {"http::GET::/api/served"}

    def test_rust_axum_chained_methods(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "src/routes.rs", """
            .route("/users", get(list_users).post(create_user))
        """)
        contracts = HttpExtractor().extract(tmp_path, "rust-svc")
        ids = {c.contract_id for c in contracts if c.role == "provider"}
        assert "http::GET::/users" in ids
        assert "http::POST::/users" in ids

    def test_rust_attribute_macro_provider(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "src/handlers.rs", """
            #[get("/systems/nearby")]
            async fn get_nearby_systems() -> impl Responder { ... }
        """)
        contracts = HttpExtractor().extract(tmp_path, "rust-svc")
        providers = [c for c in contracts if c.role == "provider"]
        assert len(providers) == 1
        assert providers[0].contract_id == "http::GET::/systems/nearby"

    @pytest.mark.parametrize(
        ("source", "framework"),
        [
            ('use actix_web::get;\n#[get("/x")]', "actix"),
            ('use rocket::State;\n#[get("/x")]', "rocket"),
            ('#[rocket::get("/x", data = "<form>")]', "rocket"),
            ('// not rocket\n#[get("/x")]', "rust-attr"),
        ],
    )
    def test_a_rust_route_macro_is_named_by_its_crate(
        self, tmp_path: Path, source: str, framework: str
    ) -> None:
        self._write_file(tmp_path, "src/handlers.rs", source + "\nasync fn x() {}\n")
        (route,) = HttpExtractor().extract(tmp_path, "rust-svc")
        assert (route.contract_id, route.meta["framework"]) == ("http::GET::/x", framework)

    def test_rust_reqwest_literal_consumer(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "src/client.rs", """
            let resp = client.post("http://backend:8000/api/data").send().await?;
            let r = reqwest::get("http://svc/health").await?;
        """)
        contracts = HttpExtractor().extract(tmp_path, "rust-client")
        ids = {c.contract_id for c in contracts if c.role == "consumer"}
        assert "http::POST::/api/data" in ids
        assert "http::GET::/health" in ids

    def test_rust_reqwest_format_consumer(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "src/client.rs", """
            let r = client.get(format!("{}/systems/{}", base, id)).send().await?;
        """)
        contracts = HttpExtractor().extract(tmp_path, "rust-client")
        consumers = [c for c in contracts if c.role == "consumer"]
        assert len(consumers) == 1
        assert consumers[0].contract_id == "http::GET::/systems/{param}"
        assert consumers[0].meta.get("base_stripped") is True

    def test_rust_reqwest_ignores_map_get(self, tmp_path: Path) -> None:
        # A HashMap-style .get("key") has no slash and must not look like a route.
        self._write_file(tmp_path, "src/lookup.rs", """
            let v = config.get("database_url");
        """)
        contracts = HttpExtractor().extract(tmp_path, "rust-client")
        assert [c for c in contracts if c.role == "consumer"] == []

    def test_csharp_wrapper_interpolated_consumer(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "ApiClient.cs", """
            public class ApiClient {
                public async Task Bids() {
                    return await GetRequest<Response>($"{_baseUrl}/vix/my/bids");
                }
            }
        """)
        contracts = HttpExtractor().extract(tmp_path, "unity-game")
        consumers = [c for c in contracts if c.role == "consumer"]
        assert len(consumers) == 1
        assert consumers[0].contract_id == "http::GET::/vix/my/bids"
        assert consumers[0].meta.get("base_stripped") is True

    def test_csharp_wrapper_interior_param(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "ApiClient.cs", """
            await PostRequest<Response>($"{_baseUrl}/vix/listings/{id}/bid", payload);
            GetAsync<Response>($"{_config.ApiBaseUrl}/fleet/summary/{playerId}", token);
        """)
        contracts = HttpExtractor().extract(tmp_path, "unity-game")
        ids = {c.contract_id for c in contracts if c.role == "consumer"}
        assert "http::POST::/vix/listings/{param}/bid" in ids
        assert "http::GET::/fleet/summary/{param}" in ids

    def test_csharp_unitywebrequest_consumer(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "Net.cs", """
            UnityWebRequest.Post($"{_baseUrl}/vix/my/bids", form);
            var req = UnityWebRequest.Get(url);
        """)
        contracts = HttpExtractor().extract(tmp_path, "unity-game")
        consumers = [c for c in contracts if c.role == "consumer"]
        # The literal Post call is captured; Get(url) with a variable URL is not.
        assert len(consumers) == 1
        assert consumers[0].contract_id == "http::POST::/vix/my/bids"
        assert consumers[0].meta["client"] == "unitywebrequest"

    def test_js_wrapper_consumer_with_method(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "src/api.ts", """
            fetchJSON(`${BASE}/path`, { method: "POST" });
        """)
        contracts = HttpExtractor().extract(tmp_path, "client")
        consumers = [c for c in contracts if c.role == "consumer"]
        assert len(consumers) == 1
        assert consumers[0].contract_id == "http::POST::/path"
        assert consumers[0].meta["client"] == "wrapper"

    def test_js_wrapper_consumer_default_get_and_interior_param(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "src/api.ts", """
            fetchJSON(`${BASE}/health`);
            fetchJSON(`${BASE}/systems/${Number(id)}`);
        """)
        contracts = HttpExtractor().extract(tmp_path, "client")
        ids = {c.contract_id for c in contracts if c.role == "consumer"}
        assert "http::GET::/health" in ids
        assert "http::GET::/systems/{param}" in ids

    def test_js_wrapper_method_signal_without_http_name(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "src/api.ts", """
            send("/orders", { method: "PUT" });
        """)
        contracts = HttpExtractor().extract(tmp_path, "client")
        ids = {c.contract_id for c in contracts if c.role == "consumer"}
        assert ids == {"http::PUT::/orders"}

    def test_js_wrapper_ignores_navigation_and_keys(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "src/app.tsx", """
            navigate("/dashboard");
            router.push("/home");
            t("/some/i18n/key");
        """)
        contracts = HttpExtractor().extract(tmp_path, "client")
        consumers = [c for c in contracts if c.role == "consumer"]
        assert consumers == []

    def test_empty_file(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "empty.py", "")
        contracts = HttpExtractor().extract(tmp_path, "svc")
        assert contracts == []

    def test_no_patterns(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "utils.py", "def add(a, b): return a + b")
        contracts = HttpExtractor().extract(tmp_path, "svc")
        assert contracts == []

    def test_quote_inside_a_template_hole_reads_the_whole_literal(self, tmp_path: Path) -> None:
        # A quote inside the hole stops the regex capture; the literal is read
        # to its real end and the query hole is dropped.
        self._write_file(tmp_path, "src/api.ts", """
            fetchJSON(`/repos/explore${qs ? '?' + qs : ''}`);
        """)
        consumers = [
            c for c in HttpExtractor().extract(tmp_path, "frontend") if c.role == "consumer"
        ]
        assert [c.contract_id for c in consumers] == ["http::GET::/repos/explore"]

    def test_unclosed_template_literal_dropped(self, tmp_path: Path) -> None:
        # A template that never closes leaves an unbalanced ``${``: noise, not emitted.
        self._write_file(tmp_path, "src/api.ts", """
            fetchJSON(`/repos/explore${qs ? '?' + qs
        """)
        consumers = [
            c for c in HttpExtractor().extract(tmp_path, "frontend") if c.role == "consumer"
        ]
        assert consumers == []

    def test_bare_param_path_dropped(self, tmp_path: Path) -> None:
        # fetch(`${x}`) collapses to a single {param} segment — no concrete path
        # to match on, so it is dropped rather than linked indiscriminately.
        self._write_file(tmp_path, "src/api.ts", """
            await fetch(`${endpoint}`);
        """)
        consumers = [
            c for c in HttpExtractor().extract(tmp_path, "frontend") if c.role == "consumer"
        ]
        assert consumers == []

    def test_absolute_host_recorded_in_meta(self, tmp_path: Path) -> None:
        # An absolute third-party URL keeps its host so the matcher can exclude it.
        self._write_file(tmp_path, "src/api.ts", """
            fetch('https://formspree.io/f/mkopzvak', { method: 'POST' });
        """)
        consumers = [
            c for c in HttpExtractor().extract(tmp_path, "frontend") if c.role == "consumer"
        ]
        assert len(consumers) == 1
        assert consumers[0].meta.get("host") == "formspree.io"

    def test_test_directory_files_excluded(self, tmp_path: Path) -> None:
        # A route defined only under tests/ is a fixture, not a service contract.
        self._write_file(tmp_path, "tests/test_routes.py", """
            @app.get("/fixture-only")
            def fixture(): ...
        """)
        self._write_file(tmp_path, "app/routes.py", """
            @app.get("/real")
            def real(): ...
        """)
        from repowise.core.workspace.extractors.base import make_exclude_predicate

        ids = {
            c.contract_id
            for c in HttpExtractor().extract(tmp_path, "svc", make_exclude_predicate())
            if c.role == "provider"
        }
        assert "http::GET::/real" in ids
        assert "http::GET::/fixture-only" not in ids


# ---------------------------------------------------------------------------
# GrpcExtractor
# ---------------------------------------------------------------------------


class TestGrpcExtractor:
    def _write_file(self, repo: Path, rel: str, content: str) -> None:
        fpath = repo / rel
        fpath.parent.mkdir(parents=True, exist_ok=True)
        fpath.write_text(content, encoding="utf-8")

    def test_proto_parsing(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "auth.proto", """
            syntax = "proto3";
            package auth;

            service AuthService {
                rpc Login(LoginRequest) returns (LoginResponse);
                rpc Logout(LogoutRequest) returns (Empty);
            }
        """)
        contracts = GrpcExtractor().extract(tmp_path, "auth")
        providers = [c for c in contracts if c.role == "provider"]
        assert len(providers) == 2
        ids = {c.contract_id for c in providers}
        assert "grpc::auth.AuthService/Login" in ids
        assert "grpc::auth.AuthService/Logout" in ids

    def test_proto_multiple_services(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "api.proto", """
            syntax = "proto3";
            package api;

            service UserService {
                rpc GetUser(GetUserReq) returns (User);
            }

            service OrderService {
                rpc CreateOrder(CreateOrderReq) returns (Order);
            }
        """)
        contracts = GrpcExtractor().extract(tmp_path, "api")
        providers = [c for c in contracts if c.role == "provider"]
        assert len(providers) == 2

    def test_proto_nested_braces(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "svc.proto", """
            syntax = "proto3";
            package svc;

            service MyService {
                rpc DoThing(Req) returns (Resp) {
                    option (google.api.http) = {
                        post: "/api/thing"
                        body: "*"
                    };
                }
            }
        """)
        contracts = GrpcExtractor().extract(tmp_path, "svc")
        providers = [c for c in contracts if c.role == "provider"]
        assert len(providers) == 1
        assert providers[0].contract_id == "grpc::svc.MyService/DoThing"

    def test_go_provider(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "server.go", """
            pb.RegisterPaymentServer(grpcServer, &impl{})
        """)
        contracts = GrpcExtractor().extract(tmp_path, "payment")
        providers = [c for c in contracts if c.role == "provider"]
        assert len(providers) == 1
        assert providers[0].contract_id == "grpc::Payment/*"

    def test_go_consumer(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "client.go", """
            import pb "example.com/shop/genproto"

            client := pb.NewPaymentClient(conn)
        """)
        contracts = GrpcExtractor().extract(tmp_path, "gateway")
        consumers = [c for c in contracts if c.role == "consumer"]
        assert len(consumers) == 1
        assert consumers[0].contract_id == "grpc::Payment/*"

    def test_java_provider(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "AuthImpl.java", """
            @GrpcService
            public class AuthImpl extends AuthGrpc.AuthImplBase {
                @Override
                public void login(LoginRequest req, StreamObserver<LoginReply> resp) {}
            }
        """)
        contracts = GrpcExtractor().extract(tmp_path, "auth")
        providers = [c for c in contracts if c.role == "provider"]
        assert len(providers) == 1
        assert providers[0].contract_id == "grpc::Auth/*"

    def test_java_consumer(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "Client.java", """
            var stub = AuthGrpc.newBlockingStub(channel);
        """)
        contracts = GrpcExtractor().extract(tmp_path, "gateway")
        consumers = [c for c in contracts if c.role == "consumer"]
        assert len(consumers) == 1
        assert consumers[0].contract_id == "grpc::Auth/*"

    def test_python_provider(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "server.py", """
            add_GreeterServicer_to_server(GreeterServicer(), server)
        """)
        contracts = GrpcExtractor().extract(tmp_path, "greeter")
        providers = [c for c in contracts if c.role == "provider"]
        assert len(providers) == 1
        assert providers[0].contract_id == "grpc::Greeter/*"

    def test_python_consumer_filters_mock(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "test_client.py", """
            stub = MockGreeterStub(channel)
            real = GreeterStub(channel)
        """)
        contracts = GrpcExtractor().extract(tmp_path, "test")
        consumers = [c for c in contracts if c.role == "consumer"]
        # MockGreeterStub should be filtered, only GreeterStub remains
        assert len(consumers) == 1
        assert "Greeter" in consumers[0].contract_id

    def test_ts_provider(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "auth.controller.ts", """
            @GrpcMethod('AuthService', 'Login')
            login(data: LoginRequest): LoginResponse { ... }
        """)
        contracts = GrpcExtractor().extract(tmp_path, "auth")
        providers = [c for c in contracts if c.role == "provider"]
        assert len(providers) == 1
        assert providers[0].contract_id == "grpc::AuthService/Login"

    def test_csharp_consumer_requires_grpc_context(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "Caller.cs", """
            using Grpc.Net.Client;
            public class Caller {
                public void Go() {
                    var channel = GrpcChannel.ForAddress("https://api");
                    var client = new GreeterClient(channel);
                }
            }
        """)
        contracts = GrpcExtractor().extract(tmp_path, "web")
        consumers = [c for c in contracts if c.role == "consumer"]
        assert len(consumers) == 1
        assert consumers[0].contract_id == "grpc::Greeter/*"

    def test_csharp_consumer_skips_non_grpc_clients(self, tmp_path: Path) -> None:
        # TLS/crypto client classes with no gRPC context must not be emitted as
        # gRPC consumers (the false positives reported in #474).
        self._write_file(tmp_path, "Tls.cs", """
            public class Security {
                public void Setup() {
                    var tls = new TlsClient(config);
                    var sodium = new SodiumClient();
                }
            }
        """)
        contracts = GrpcExtractor().extract(tmp_path, "game")
        consumers = [c for c in contracts if c.role == "consumer"]
        assert consumers == []


# ---------------------------------------------------------------------------
# normalize_contract_id
# ---------------------------------------------------------------------------


class TestNormalizeContractId:
    def test_http_normalizes(self) -> None:
        assert normalize_contract_id("http::get::/Api/Users") == "http::GET::/api/users"

    def test_http_strips_trailing_slash(self) -> None:
        assert normalize_contract_id("http::GET::/api/") == "http::GET::/api"

    def test_grpc_preserves_method_case(self) -> None:
        result = normalize_contract_id("grpc::PKG.Service/GetUser")
        assert result == "grpc::pkg.service/GetUser"

    def test_socket_normalizes(self) -> None:
        assert normalize_contract_id("socket::/Game/State/") == "socket::/game/state"

    def test_topic_lowercases(self) -> None:
        assert normalize_contract_id("topic::Orders") == "topic::orders"

class TestSocketExtractor:
    def _write_file(self, repo: Path, rel: str, content: str) -> None:
        fpath = repo / rel
        fpath.parent.mkdir(parents=True, exist_ok=True)
        fpath.write_text(content, encoding="utf-8")

    def test_csharp_clientwebsocket_consumer(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "Net.cs", """
            using System.Net.WebSockets;
            var socket = new ClientWebSocket();
            await socket.ConnectAsync(new Uri("wss://backend.example.com/game/state"), token);
        """)
        consumers = [c for c in SocketExtractor().extract(tmp_path, "unity") if c.role == "consumer"]
        assert len(consumers) == 1
        assert consumers[0].contract_id == "socket::/game/state"
        assert consumers[0].meta["transport"] == "clientwebsocket"

    def test_signalr_consumer_strips_base_expr(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "HubClient.cs", """
            using Microsoft.AspNetCore.SignalR.Client;
            var connection = new HubConnectionBuilder()
                .WithUrl($"{baseUrl}/hubs/game")
                .Build();
        """)
        consumers = [c for c in SocketExtractor().extract(tmp_path, "unity") if c.role == "consumer"]
        assert len(consumers) == 1
        assert consumers[0].contract_id == "socket::/hubs/game"
        assert consumers[0].meta["transport"] == "signalr"

    def test_native_websocket_consumer_requires_context(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "SocketClient.cs", """
            using NativeWebSocket;
            var ws = new WebSocket($"{baseUrl}/ws/lobby");
        """)
        consumers = [c for c in SocketExtractor().extract(tmp_path, "unity") if c.role == "consumer"]
        assert len(consumers) == 1
        assert consumers[0].contract_id == "socket::/ws/lobby"
        assert consumers[0].meta["transport"] == "nativewebsocket"

    def test_websocketsharp_fully_qualified_constructor(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "SocketClient.cs", """
            using WebSocketSharp;
            var ws = new WebSocketSharp.WebSocket("wss://backend.example.com/ws/lobby");
        """)
        consumers = [c for c in SocketExtractor().extract(tmp_path, "unity") if c.role == "consumer"]
        assert len(consumers) == 1
        assert consumers[0].contract_id == "socket::/ws/lobby"
        assert consumers[0].meta["transport"] == "websocketsharp"

    def test_signalr_provider(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "Program.cs", """
            app.MapHub<GameHub>("/hubs/game");
        """)
        providers = [c for c in SocketExtractor().extract(tmp_path, "backend") if c.role == "provider"]
        assert len(providers) == 1
        assert providers[0].contract_id == "socket::/hubs/game"
        assert providers[0].meta["transport"] == "signalr"

    def test_fastapi_websocket_provider(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "main.py", """
            @app.websocket("/ws/chat/{room_id}")
            async def room_socket(): ...
        """)
        providers = [c for c in SocketExtractor().extract(tmp_path, "backend") if c.role == "provider"]
        assert len(providers) == 1
        assert providers[0].contract_id == "socket::/ws/chat/{param}"

    def test_fastapi_unknown_websocket_decorator_not_a_provider(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "main.py", """
            @metrics.websocket("/ws/chat/{room_id}")
            async def room_socket(): ...
        """)
        providers = [c for c in SocketExtractor().extract(tmp_path, "backend") if c.role == "provider"]
        assert providers == []

    def test_signalr_provider_file_does_not_emit_consumer_from_unrelated_withurl(self, tmp_path: Path) -> None:
        self._write_file(tmp_path, "Program.cs", """
            app.MapHub<GameHub>("/hubs/game");
            client.WithUrl("/not-a-socket-provider");
        """)
        consumers = [c for c in SocketExtractor().extract(tmp_path, "backend") if c.role == "consumer"]
        providers = [c for c in SocketExtractor().extract(tmp_path, "backend") if c.role == "provider"]
        assert consumers == []
        assert len(providers) == 1
        assert providers[0].contract_id == "socket::/hubs/game"

    def test_same_path_matches_exactly(self) -> None:
        contracts = [
            Contract(
                repo="backend",
                contract_id="socket::/hubs/game",
                contract_type="socket",
                role="provider",
                file_path="Program.cs",
                symbol_name="MapHub",
                confidence=0.85,
            ),
            Contract(
                repo="unity",
                contract_id="socket::/hubs/game",
                contract_type="socket",
                role="consumer",
                file_path="HubClient.cs",
                symbol_name="WithUrl",
                confidence=0.8,
            ),
        ]
        links = match_contracts(contracts)
        assert len(links) == 1
        assert links[0].contract_type == "socket"


# ---------------------------------------------------------------------------
# match_contracts
# ---------------------------------------------------------------------------


class TestMatchContracts:
    def _contract(self, **kwargs) -> Contract:
        defaults = {
            "repo": "a",
            "contract_id": "http::GET::/api",
            "contract_type": "http",
            "role": "provider",
            "file_path": "f.py",
            "symbol_name": "handler",
            "confidence": 0.85,
            "service": None,
            "meta": {},
        }
        defaults.update(kwargs)
        return Contract(**defaults)

    def test_exact_match_creates_link(self) -> None:
        contracts = [
            self._contract(repo="backend", role="provider", contract_id="http::GET::/api/users"),
            self._contract(repo="frontend", role="consumer", contract_id="http::GET::/api/users", file_path="client.ts"),
        ]
        links = match_contracts(contracts)
        assert len(links) == 1
        assert links[0].provider_repo == "backend"
        assert links[0].consumer_repo == "frontend"

    def test_same_repo_same_service_filtered(self) -> None:
        contracts = [
            self._contract(repo="mono", role="provider", service="svc-a"),
            self._contract(repo="mono", role="consumer", service="svc-a", file_path="c.py"),
        ]
        links = match_contracts(contracts)
        assert len(links) == 0

    def test_same_repo_different_service_allowed(self) -> None:
        contracts = [
            self._contract(repo="mono", role="provider", service="svc-a"),
            self._contract(repo="mono", role="consumer", service="svc-b", file_path="c.py"),
        ]
        links = match_contracts(contracts)
        assert len(links) == 1

    def test_http_wildcard_method(self) -> None:
        contracts = [
            self._contract(repo="backend", role="provider", contract_id="http::GET::/api/orders"),
            self._contract(repo="frontend", role="consumer", contract_id="http::*::/api/orders", file_path="c.ts"),
        ]
        links = match_contracts(contracts)
        assert len(links) == 1

    def test_grpc_wildcard_service(self) -> None:
        contracts = [
            self._contract(repo="auth", role="provider", contract_id="grpc::auth.AuthService/Login", contract_type="grpc"),
            self._contract(repo="gateway", role="consumer", contract_id="grpc::auth.AuthService/*", contract_type="grpc", file_path="gw.go"),
        ]
        links = match_contracts(contracts)
        assert len(links) == 1

    def test_no_match(self) -> None:
        contracts = [
            self._contract(repo="backend", role="provider", contract_id="http::GET::/api/users"),
            self._contract(repo="frontend", role="consumer", contract_id="http::GET::/api/orders", file_path="c.ts"),
        ]
        links = match_contracts(contracts)
        assert len(links) == 0

    def test_multiple_consumers_for_one_provider(self) -> None:
        contracts = [
            self._contract(repo="backend", role="provider", contract_id="http::GET::/api/users"),
            self._contract(repo="frontend", role="consumer", contract_id="http::GET::/api/users", file_path="c1.ts"),
            self._contract(repo="mobile", role="consumer", contract_id="http::GET::/api/users", file_path="c2.ts"),
        ]
        links = match_contracts(contracts)
        assert len(links) == 2

    def test_consumer_served_by_own_service_exact_does_not_fall_through_to_candidate(self) -> None:
        contracts = [
            self._contract(repo="web", role="provider", contract_id="http::GET::/api/orders", file_path="server.ts"),
            self._contract(repo="web", role="consumer", contract_id="http::GET::/api/orders", file_path="client.ts"),
            self._contract(repo="legacy", role="provider", contract_id="http::GET::/orders", file_path="routes.py"),
        ]
        links = match_contracts(contracts)
        assert len(links) == 0

    def test_consumer_without_internal_provider_still_matches_candidate(self) -> None:
        contracts = [
            self._contract(repo="web", role="consumer", contract_id="http::GET::/api/orders", file_path="client.ts"),
            self._contract(repo="legacy", role="provider", contract_id="http::GET::/orders", file_path="routes.py"),
        ]
        links = match_contracts(contracts)
        assert len(links) == 1
        assert links[0].provider_repo == "legacy"
        assert links[0].consumer_repo == "web"
        assert links[0].match_type == "candidate"



# ---------------------------------------------------------------------------
# Candidate matching (mount / version / base-prefix tolerant)
# ---------------------------------------------------------------------------


class TestCandidateMatching:
    def _c(self, **kwargs) -> Contract:
        defaults = {
            "repo": "a",
            "contract_id": "http::GET::/api",
            "contract_type": "http",
            "role": "provider",
            "file_path": "f.py",
            "symbol_name": "handler",
            "confidence": 0.85,
            "service": None,
            "meta": {},
        }
        defaults.update(kwargs)
        return Contract(**defaults)

    def test_mount_prefix_creates_candidate_link(self) -> None:
        # Consumer hits /api/resource/search; provider mounts /resource/search.
        contracts = [
            self._c(repo="backend", role="provider", contract_id="http::GET::/resource/search"),
            self._c(repo="frontend", role="consumer", contract_id="http::GET::/api/resource/search",
                    file_path="c.ts", confidence=0.75),
        ]
        links = match_contracts(contracts)
        assert len(links) == 1
        assert links[0].match_type == "candidate"
        # Candidate confidence is strictly lower than an exact min() would give.
        assert links[0].confidence < 0.75

    def test_a_link_names_each_end_by_its_own_id(self) -> None:
        # The provider's page reads its links by contract_id and the consumer's
        # by consumer_contract_id or contract_id, so each must find this one.
        contracts = [
            self._c(repo="backend", role="provider", contract_id="http::GET::/resource/search"),
            self._c(repo="frontend", role="consumer", contract_id="http::GET::/api/resource/search",
                    file_path="c.ts"),
        ]
        [link] = match_contracts(contracts)
        assert link.contract_id == "http::GET::/resource/search"
        assert link.consumer_contract_id == "http::GET::/api/resource/search"

    def test_an_exact_match_spelled_differently_keeps_both_ids(self) -> None:
        contracts = [
            self._c(repo="backend", role="provider", contract_id="http::GET::/Users"),
            self._c(repo="frontend", role="consumer", contract_id="http::GET::/users",
                    file_path="c.ts"),
        ]
        [link] = match_contracts(contracts)
        assert link.match_type == "exact"
        assert link.contract_id == "http::GET::/Users"
        assert link.consumer_contract_id == "http::GET::/users"

    def test_a_link_spelled_alike_carries_no_consumer_id(self) -> None:
        contracts = [
            self._c(repo="backend", role="provider", contract_id="http::GET::/users"),
            self._c(repo="frontend", role="consumer", contract_id="http::GET::/users",
                    file_path="c.ts"),
        ]
        [link] = match_contracts(contracts)
        assert link.consumer_contract_id is None
        assert "consumer_contract_id" not in link.to_dict()

    def test_version_prefix_with_base_param(self) -> None:
        # Provider /v1/resource; consumer base resolved to a leading {param}.
        contracts = [
            self._c(repo="backend", role="provider", contract_id="http::POST::/v1/resource"),
            self._c(repo="frontend", role="consumer", contract_id="http::POST::/{param}/resource",
                    file_path="c.ts"),
        ]
        links = match_contracts(contracts)
        assert len(links) == 1
        assert links[0].match_type == "candidate"

    def test_base_stripped_consumer_unique_service_is_exact(self) -> None:
        # A stripped base whose full path matches exactly one provider service is
        # unambiguous: the base can only be that service, so the link is exact.
        contracts = [
            self._c(repo="backend", role="provider", contract_id="http::GET::/resource"),
            self._c(repo="frontend", role="consumer", contract_id="http::GET::/resource",
                    file_path="c.ts", meta={"base_stripped": True}),
        ]
        links = match_contracts(contracts)
        assert len(links) == 1
        assert links[0].match_type == "exact"

    def test_base_stripped_consumer_two_services_of_one_repo_is_candidate(self) -> None:
        # Two services of one repo serve the stripped path: the repo is known,
        # the service is not, so both links are candidates.
        contracts = [
            self._c(repo="backend", role="provider", contract_id="http::GET::/resource",
                    service="orders"),
            self._c(repo="backend", role="provider", contract_id="http::GET::/resource",
                    service="billing", file_path="g.py"),
            self._c(repo="frontend", role="consumer", contract_id="http::GET::/resource",
                    file_path="c.ts", meta={"base_stripped": True}),
        ]
        links = match_contracts(contracts)
        assert [lk.strategy for lk in links] == [LinkStrategy.AMBIGUOUS_PATH] * 2

    def test_base_stripped_consumer_two_repos_links_none(self) -> None:
        # Two repos serve the stripped path and the base names neither.
        contracts = [
            self._c(repo="backend", role="provider", contract_id="http::GET::/resource"),
            self._c(repo="payments", role="provider", contract_id="http::GET::/resource"),
            self._c(repo="frontend", role="consumer", contract_id="http::GET::/resource",
                    file_path="c.ts", meta={"base_stripped": True}),
        ]
        assert match_contracts(contracts) == []
        assert contracts[2].meta[AMBIGUOUS_PROVIDER] is True

    def test_base_stripped_consumer_resolved_by_service_bases(self) -> None:
        # An ambiguous stripped path is promoted to exact (and narrowed to the
        # configured repo) once a base token resolves the target service.
        contracts = [
            self._c(repo="backend", role="provider", contract_id="http::GET::/resource"),
            self._c(repo="payments", role="provider", contract_id="http::GET::/resource"),
            self._c(repo="frontend", role="consumer", contract_id="http::GET::/resource",
                    file_path="c.ts", meta={"base_stripped": True, "base_token": "API_BASE"}),
        ]
        annotate_consumer_targets(contracts, {"API_BASE": "backend"})
        links = match_contracts(contracts)
        assert len(links) == 1
        assert links[0].match_type == "exact"
        assert links[0].provider_repo == "backend"

    def test_exact_match_takes_precedence_over_candidate(self) -> None:
        contracts = [
            self._c(repo="backend", role="provider", contract_id="http::GET::/api/users"),
            self._c(repo="frontend", role="consumer", contract_id="http::GET::/api/users", file_path="c.ts"),
        ]
        links = match_contracts(contracts)
        assert len(links) == 1
        assert links[0].match_type == "exact"

    def test_static_asset_excluded_from_candidate(self) -> None:
        # /api/app.js reduces to the same core as /app.js, but static assets
        # must never produce contract links.
        contracts = [
            self._c(repo="backend", role="provider", contract_id="http::GET::/app.js"),
            self._c(repo="frontend", role="consumer", contract_id="http::GET::/api/app.js", file_path="c.ts"),
        ]
        links = match_contracts(contracts)
        assert links == []

    def test_external_host_consumer_excluded(self) -> None:
        # A consumer pointing at a literal third-party host (not a workspace
        # repo) is excluded from matching even when a path-equal provider exists.
        contracts = [
            self._c(repo="backend", role="provider", contract_id="http::POST::/f/mkopzvak"),
            self._c(repo="frontend", role="consumer", contract_id="http::POST::/f/mkopzvak",
                    file_path="c.ts", meta={"host": "formspree.io"}),
        ]
        annotate_consumer_targets(contracts)
        assert any(c.meta.get("external") for c in contracts if c.role == "consumer")
        assert match_contracts(contracts) == []

    def test_absolute_host_matching_repo_alias_links(self) -> None:
        # http://backend:8000/... resolves to the workspace 'backend' repo and
        # links normally (target host is a service, not a third party).
        contracts = [
            self._c(repo="backend", role="provider", contract_id="http::GET::/api/data"),
            self._c(repo="worker", role="consumer", contract_id="http::GET::/api/data",
                    file_path="c.py", meta={"host": "backend"}),
        ]
        annotate_consumer_targets(contracts)
        links = match_contracts(contracts)
        assert len(links) == 1
        assert links[0].provider_repo == "backend"

    def test_public_subdomain_not_mistaken_for_repo_alias(self) -> None:
        # backend.stripe.com must be external even though 'backend' is a repo —
        # only the full host or an internal-DNS leading label maps to an alias.
        contracts = [
            self._c(repo="backend", role="provider", contract_id="http::GET::/v1/charges"),
            self._c(repo="frontend", role="consumer", contract_id="http::GET::/v1/charges",
                    file_path="c.ts", meta={"host": "backend.stripe.com"}),
        ]
        annotate_consumer_targets(contracts)
        assert any(c.meta.get("external") for c in contracts if c.role == "consumer")
        assert match_contracts(contracts) == []

    def test_internal_dns_host_resolves_to_alias(self) -> None:
        # k8s service DNS backend.default.svc.cluster.local -> the 'backend' repo.
        contracts = [
            self._c(repo="backend", role="provider", contract_id="http::GET::/api/data"),
            self._c(repo="worker", role="consumer", contract_id="http::GET::/api/data",
                    file_path="c.py", meta={"host": "backend.default.svc.cluster.local"}),
        ]
        annotate_consumer_targets(contracts)
        links = match_contracts(contracts)
        assert len(links) == 1
        assert links[0].provider_repo == "backend"

    def test_base_stripped_stale_service_base_stays_ambiguous(self) -> None:
        # A service_bases target that matches no provider must fall back to the
        # ambiguity rule, not emit exact links to every service.
        contracts = [
            self._c(repo="backend", role="provider", contract_id="http::GET::/resource"),
            self._c(repo="payments", role="provider", contract_id="http::GET::/resource"),
            self._c(repo="frontend", role="consumer", contract_id="http::GET::/resource",
                    file_path="c.ts", meta={"base_stripped": True, "base_token": "API_BASE"}),
        ]
        annotate_consumer_targets(contracts, {"API_BASE": "typo_repo"})
        assert match_contracts(contracts) == []
        assert contracts[2].meta[AMBIGUOUS_PROVIDER] is True

    def test_method_mismatch_no_candidate(self) -> None:
        contracts = [
            self._c(repo="backend", role="provider", contract_id="http::POST::/v1/resource"),
            self._c(repo="frontend", role="consumer", contract_id="http::GET::/resource",
                    file_path="c.ts", meta={"base_stripped": True}),
        ]
        links = match_contracts(contracts)
        assert links == []

    def test_wildcard_provider_method_candidate(self) -> None:
        # Go HandleFunc providers carry method "*" — compatible with any method.
        contracts = [
            self._c(repo="backend", role="provider", contract_id="http::*::/v1/orders"),
            self._c(repo="frontend", role="consumer", contract_id="http::GET::/api/orders", file_path="c.ts"),
        ]
        links = match_contracts(contracts)
        assert len(links) == 1
        assert links[0].match_type == "candidate"

    def test_does_not_overcollapse_to_root(self) -> None:
        # Both sides reduce to "/" once prefixes are stripped — too generic to
        # link safely.
        contracts = [
            self._c(repo="backend", role="provider", contract_id="http::GET::/api/v1"),
            self._c(repo="frontend", role="consumer", contract_id="http::GET::/api", file_path="c.ts"),
        ]
        links = match_contracts(contracts)
        assert links == []

    def test_non_mount_segment_not_stripped(self) -> None:
        # `internal` is a legitimate resource name, not a mount prefix — it must
        # not be stripped, so /internal/users and /api/users stay distinct.
        contracts = [
            self._c(repo="backend", role="provider", contract_id="http::GET::/internal/users"),
            self._c(repo="frontend", role="consumer", contract_id="http::GET::/api/users", file_path="c.ts"),
        ]
        links = match_contracts(contracts)
        assert links == []

    def test_same_repo_same_service_filtered_in_candidate(self) -> None:
        contracts = [
            self._c(repo="mono", role="provider", contract_id="http::GET::/v1/resource", service="svc-a"),
            self._c(repo="mono", role="consumer", contract_id="http::GET::/api/resource",
                    file_path="c.py", service="svc-a"),
        ]
        links = match_contracts(contracts)
        assert links == []


# ---------------------------------------------------------------------------
# ContractStore persistence
# ---------------------------------------------------------------------------


class TestContractStorePersistence:
    def test_save_and_load_round_trip(self, tmp_path: Path) -> None:
        store = ContractStore(
            version=1,
            generated_at="2026-04-12T12:00:00Z",
            contracts=[
                Contract(
                    repo="backend",
                    contract_id="http::GET::/api/users",
                    contract_type="http",
                    role="provider",
                    file_path="routes.py",
                    symbol_name="get_users",
                    confidence=0.85,
                    service=None,
                    meta={"method": "GET"},
                ),
            ],
            contract_links=[
                ContractLink(
                    contract_id="http::GET::/api/users",
                    contract_type="http",
                    match_type="exact",
                    confidence=0.75,
                    provider_repo="backend",
                    provider_file="routes.py",
                    provider_symbol="get_users",
                    provider_service=None,
                    consumer_repo="frontend",
                    consumer_file="client.ts",
                    consumer_symbol="fetchUsers",
                    consumer_service=None,
                ),
            ],
        )
        save_contract_store(store, tmp_path)
        loaded = load_contract_store(tmp_path)
        assert loaded is not None
        assert loaded.version == 1
        assert len(loaded.contracts) == 1
        assert loaded.contracts[0].contract_id == "http::GET::/api/users"
        assert len(loaded.contract_links) == 1
        assert loaded.contract_links[0].provider_repo == "backend"

    def test_load_missing_file_returns_none(self, tmp_path: Path) -> None:
        assert load_contract_store(tmp_path) is None

    def test_load_corrupt_json_returns_none(self, tmp_path: Path) -> None:
        data_dir = tmp_path / ".repowise-workspace"
        data_dir.mkdir()
        (data_dir / CONTRACTS_FILENAME).write_text("not json!!!")
        assert load_contract_store(tmp_path) is None

    def test_empty_store_round_trip(self, tmp_path: Path) -> None:
        store = ContractStore()
        save_contract_store(store, tmp_path)
        loaded = load_contract_store(tmp_path)
        assert loaded is not None
        assert loaded.contracts == []
        assert loaded.contract_links == []


# ---------------------------------------------------------------------------
# Param-segment matching (a concrete value where the route declares a parameter)
# ---------------------------------------------------------------------------


class TestParamSegmentMatching:
    def _c(self, **kwargs) -> Contract:
        defaults = {
            "repo": "a",
            "contract_id": "http::GET::/api",
            "contract_type": "http",
            "role": "provider",
            "file_path": "f.py",
            "symbol_name": "handler",
            "confidence": 0.85,
            "service": None,
            "meta": {},
        }
        defaults.update(kwargs)
        return Contract(**defaults)

    def _provider(self, path: str, repo: str = "render") -> Contract:
        return self._c(repo=repo, role="provider", contract_id=f"http::GET::{path}")

    def _consumer(self, path: str, **meta) -> Contract:
        return self._c(
            repo="web",
            role="consumer",
            contract_id=f"http::GET::{path}",
            file_path="client.py",
            confidence=0.75,
            meta=meta,
        )

    def test_concrete_segment_links_to_param_route(self) -> None:
        [link] = match_contracts(
            [self._provider("/api/render/{param}"), self._consumer("/api/render/1")]
        )
        assert link.strategy == LinkStrategy.PARAM_SEGMENT
        assert link.match_type == "candidate"
        assert link.provider_repo == "render"
        assert link.contract_id == "http::GET::/api/render/{param}"
        assert link.consumer_contract_id == "http::GET::/api/render/1"
        assert link.confidence < 0.75

    def test_a_declared_literal_route_wins_over_the_param_route(self) -> None:
        links = match_contracts(
            [
                self._provider("/api/users/{param}"),
                self._provider("/api/users/me", repo="render"),
                self._consumer("/api/users/me"),
            ]
        )
        assert [(lk.strategy, lk.contract_id) for lk in links] == [
            (LinkStrategy.EXACT_ID, "http::GET::/api/users/me")
        ]

    def test_the_most_literal_param_route_stands(self) -> None:
        links = match_contracts(
            [
                self._provider("/api/orders/{param}/items"),
                self._provider("/api/orders/{param}/{param}"),
                self._consumer("/api/orders/7/items"),
            ]
        )
        assert [lk.contract_id for lk in links] == ["http::GET::/api/orders/{param}/items"]

    def test_different_segment_counts_do_not_link(self) -> None:
        assert (
            match_contracts(
                [self._provider("/api/render/{param}"), self._consumer("/api/render/1/extra")]
            )
            == []
        )
        assert (
            match_contracts([self._provider("/api/render/{param}"), self._consumer("/api/render")])
            == []
        )

    def test_a_differing_literal_segment_does_not_link(self) -> None:
        assert (
            match_contracts([self._provider("/api/render/{param}"), self._consumer("/api/other/1")])
            == []
        )

    def test_two_repos_serving_the_route_refuse(self) -> None:
        consumer = self._consumer("/api/render/1")
        links = match_contracts(
            [
                self._provider("/api/render/{param}", repo="render"),
                self._provider("/api/render/{param}", repo="render2"),
                consumer,
            ]
        )
        assert links == []
        assert consumer.meta.get(AMBIGUOUS_PROVIDER) is True

    def test_a_catch_all_route_is_never_a_target(self) -> None:
        for path in ("/{param}", "/api/{param}", "/api/v1/{param}", "/{param}/status"):
            assert (
                match_contracts(
                    [self._provider(path), self._consumer(path.replace("{param}", "x"))]
                )
                == []
            ), path

    def test_a_generic_call_path_is_still_held_back(self) -> None:
        assert (
            match_contracts([self._provider("/health/{param}"), self._consumer("/health/1")]) == []
        )

    def test_static_assets_do_not_link(self) -> None:
        assert (
            match_contracts([self._provider("/static/{param}"), self._consumer("/static/app.js")])
            == []
        )

    def test_method_must_fit(self) -> None:
        post = self._c(
            repo="render", role="provider", contract_id="http::POST::/api/render/{param}"
        )
        assert match_contracts([post, self._consumer("/api/render/1")]) == []

    def test_a_param_in_the_call_does_not_meet_a_literal_in_the_route(self) -> None:
        assert (
            match_contracts(
                [self._provider("/api/render/latest"), self._consumer("/api/render/{param}")]
            )
            == []
        )

    def test_same_repo_is_not_linked(self) -> None:
        consumer = self._c(
            repo="render", role="consumer", contract_id="http::GET::/api/render/1", file_path="c.py"
        )
        assert match_contracts([self._provider("/api/render/{param}"), consumer]) == []
