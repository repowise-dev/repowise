"""Rust routes under the prefix their router, scope or handler is mounted at."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from repowise.core.workspace.contracts import ROUTES_UNRESOLVED_STAT
from repowise.core.workspace.extractors import HttpExtractor


def _paths(root: Path, files: dict[str, str]) -> set[str]:
    """The paths served by a repository of *files*."""
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    found = HttpExtractor().extract(root, "app")
    return {c.meta["path"] for c in found if c.role == "provider"}


AXUM_USERS = """use axum::{routing::get, Router};

pub fn router(state: AppState) -> Router {
    Router::new().route("/", get(list)).route("/{id}", get(show))
}
"""


def test_a_nested_router_of_another_file(tmp_path: Path) -> None:
    assert _paths(
        tmp_path,
        {
            "src/main.rs": """mod api;
fn main() { serve(api::create_router()); }
""",
            "src/api/mod.rs": """pub mod users;
pub mod health;
use health::router as health_router;

pub fn create_router() -> Router {
    Router::new()
        .nest(
            // everything about users
            "/users",
            users::router(state.clone()).layer(auth()),
        )
        .merge(health_router())
        .route("/version", get(version))
}
""",
            "src/api/users.rs": AXUM_USERS,
            "src/api/health.rs": 'pub fn router() -> Router { Router::new().route("/live", get(live)) }',
        },
    ) == {"/users", "/users/{param}", "/live", "/version"}


def test_routes_of_utoipa_axum_have_the_prefix_of_their_router(tmp_path: Path) -> None:
    assert _paths(
        tmp_path,
        {
            "src/main.rs": """mod pets;
use utoipa_axum::router::OpenApiRouter;
fn app() {
    let (router, api) = OpenApiRouter::new().nest("/api", v1()).split_for_parts();
}
fn v1() -> OpenApiRouter { OpenApiRouter::new().nest("/v1", all()) }
fn all() -> OpenApiRouter { pets::router() }
""",
            "src/pets.rs": """use utoipa_axum::{router::OpenApiRouter, routes};
pub fn router() -> OpenApiRouter { base().routes(routes!(show)) }
fn base() -> OpenApiRouter { OpenApiRouter::new().routes(routes!(list)) }

#[utoipa::path(get, path = "/pets")]
async fn list() {}
#[utoipa::path(get, path = "/pets/{id}")]
async fn show() {}
""",
        },
    ) == {"/api/v1/pets", "/api/v1/pets/{param}"}


def test_prefixes_add_up_through_files_and_variables(tmp_path: Path) -> None:
    assert _paths(
        tmp_path,
        {
            "src/main.rs": """mod v1;
mod users;
const BASE: &str = "/api";

fn app() -> Router {
    let mut public = Router::new().route("/login", post(login));
    if signup {
        public = public.route("/signup", post(signup));
    }
    let api = v1::routes().route("/me", get(me));
    let app = Router::new().nest(BASE, api).nest("/public", public);
    app.route("/ping", get(ping))
}
""",
            "src/v1.rs": """use crate::users;
pub fn routes() -> Router { Router::new().nest("/v1", Router::new().nest("/users", users::router(s))) }
""",
            "src/users.rs": AXUM_USERS,
        },
    ) == {
        "/public/login",
        "/public/signup",
        "/api/me",
        "/ping",
        "/api/v1/users",
        "/api/v1/users/{param}",
    }


def test_an_actix_scope_holds_its_chain_and_its_services(tmp_path: Path) -> None:
    assert _paths(
        tmp_path,
        {
            "src/main.rs": """use actix_web::{web, App};
mod users;

fn main() {
    HttpServer::new(move || {
        let mut api = web::scope("/api/v1")
            .route("/user", web::get().to(user))
            .service(web::scope("/task").route("", web::post().to(create)));
        if billing {
            api = api.service(web::scope("/bill").route("/pay", web::get().to(pay)));
        }
        App::new()
            .route("/health", web::get().to(health))
            .service(api)
            .service(web::scope("/admin").configure(users::config).service(users::remove))
    });
}
""",
            "src/users.rs": """use actix_web::{delete, web};

pub fn config(cfg: &mut web::ServiceConfig) {
    cfg.route("/users", web::get().to(list));
}

#[delete("/users/{id}")]
pub async fn remove() {}
""",
        },
    ) == {
        "/api/v1/user",
        "/api/v1/task",
        "/api/v1/bill/pay",
        "/health",
        "/admin/users",
        "/admin/users/{param}",
    }


def test_rocket_mounts_each_handler(tmp_path: Path) -> None:
    assert _paths(
        tmp_path,
        {
            "src/main.rs": """mod api;
fn rocket() {
    rocket::build()
        .mount("/api", routes![api::list, api::show])
        .mount("/admin", api::admin_routes())
}
""",
            "src/api/mod.rs": """mod items;
pub use items::{list, show as show};
mod admin;
pub use admin::*;
""",
            "src/api/items.rs": """use rocket::get;
#[get("/items?<page>")]
pub fn list(page: u32) {}
#[get("/items/<id>")]
pub fn show(id: u32) {}
""",
            "src/api/admin.rs": """use rocket::{post, Route};
pub fn admin_routes() -> Vec<Route> {
    let mut routes = routes![reload];
    routes.append(&mut crate::api::logs::routes());
    routes
}
#[post("/reload/<path..>")]
fn reload(path: PathBuf) {}
""",
            "src/api/logs.rs": """use rocket::{get, Route};
pub fn routes() -> Vec<Route> { routes![tail] }
#[get("/logs")]
fn tail() {}
""",
        },
    ) == {"/api/items", "/api/items/{param}", "/admin/reload/{param}", "/admin/logs"}


@pytest.mark.parametrize(
    "main",
    [
        # Known only when the program runs.
        "pub fn app(cfg: C) -> Router { Router::new().nest(&cfg.prefix, users::router(s)) }",
        'pub fn app() -> Router { Router::new().nest(&format!("/{}", tenant()), users::router(s)) }',
        # Served at both, and one of them cannot be picked.
        'pub fn app() -> Router { Router::new().nest("/v1", users::router(s))'
        '.nest("/v2", users::router(s)) }',
    ],
)
def test_a_path_that_cannot_be_told_is_left_out(tmp_path: Path, main: str) -> None:
    files = {"src/main.rs": f"mod users;\n{main}\n", "src/users.rs": AXUM_USERS}
    assert _paths(tmp_path, files) == set()


@pytest.mark.parametrize(
    "main",
    [
        # Only a test mounts it.
        '#[cfg(test)]\nmod tests { fn app() { Router::new().nest("/t", users::router(s)) } }',
        # Another module's function of the same name.
        'pub fn app() -> Router { Router::new().nest("/x", teams::router(s)) }',
    ],
)
def test_a_router_nothing_is_known_to_mount_stays_as_written(tmp_path: Path, main: str) -> None:
    files = {"src/main.rs": f"mod users;\n{main}\n", "src/users.rs": AXUM_USERS}
    assert _paths(tmp_path, files) == {"/", "/{param}"}


def test_a_router_put_inside_itself_ends(tmp_path: Path) -> None:
    main = """pub fn a() -> Router { Router::new().nest("/a", b()).route("/x", get(x)) }
pub fn b() -> Router { Router::new().nest("/b", a()).route("/y", get(y)) }
"""
    assert _paths(tmp_path, {"src/main.rs": main}) == set()


def test_an_actix_resource_gives_its_routes_their_path(tmp_path: Path) -> None:
    assert _paths(
        tmp_path,
        {
            "src/app.rs": """
const LIST: &str = "/list";
pub fn server(state: AppState) -> Scope {
    let mut route = web::scope("/payments").app_data(web::Data::new(state));
    route = route
        .service(web::resource("").route(web::post().to(create)))
        .service(
            web::resource("/{id}")
                .route(web::get().to(show))
                .route(web::delete().to(|| gone())),
        )
        .service(web::resource(LIST).route(web::get().to(list)))
        .service(web::resource(path()).route(web::get().to(unread)));
    route
}
fn other(cfg: &mut ServiceConfig) {
    cfg.service(web::scope(base()).service(web::resource("/late").route(web::get().to(late))));
    cfg.route("/plain", web::get().to(plain)).route(web::get().to(nowhere));
}
""",
        },
    ) == {"/payments", "/payments/{param}", "/payments/list", "/plain"}


def test_a_router_that_goes_on_with_another_functions(tmp_path: Path) -> None:
    assert _paths(
        tmp_path,
        {
            "src/main.rs": """mod users;
mod admin;
mod base;
fn main() {
    serve(Router::new().nest("/users", users::service()).nest("/admin", admin::service()));
}
""",
            "src/users.rs": """pub fn service() -> Router {
    crate::base::users().route("/me", get(me))
}
""",
            "src/admin.rs": """pub fn service() -> Router {
    let router = crate::base::admins();
    let router = router.route("/root", get(root));
    router
}
""",
            "src/base.rs": """
pub fn users() -> Router { Router::new().route("/list", get(list)) }
pub fn admins() -> Router { Router::new().route("/all", get(all)) }
""",
        },
    ) == {"/users/me", "/users/list", "/admin/root", "/admin/all"}


def test_a_router_nested_only_when_a_base_path_is_set(tmp_path: Path) -> None:
    main = """pub fn app(cfg: Config) -> Router {
    let routes = Router::new().route("/health", get(health));
    let base = cfg.path.as_str();
    let routes = if base.is_empty() { routes } else { Router::new().nest(base, routes) };
    routes.with_state(cfg)
}
"""
    assert _paths(tmp_path, {"src/main.rs": main}) == {"/health"}


ME = 'Router::new().route("/me", get(me))'


@pytest.mark.parametrize(
    "files",
    [
        # A test helper of the same name, and one function per build.
        {
            "src/main.rs": "mod users;\nfn app() -> Router { NEST(users::router()) }",
            "src/users.rs": f"pub fn router() -> Router {{ {ME} }}\n"
            "#[cfg(test)]\nmod tests { fn router() -> Router { Router::new() } }",
        },
        {
            "src/main.rs": "mod users;\nfn app() -> Router { NEST(users::router()) }",
            "src/users.rs": f'#[cfg(feature = "a")]\npub fn router() -> Router {{ {ME} }}\n'
            '#[cfg(not(feature = "a"))]\npub fn router() -> Router { Router::new() }',
        },
        # Functions of a type and of a module written in place, in one file and in two.
        {
            "src/main.rs": f"struct Api;\nimpl Api {{ fn router() -> Router {{ {ME} }} }}\n"
            "impl Other { fn router() -> Router { Router::new() } }\n"
            "fn app() -> Router { NEST(Api::router()) }",
        },
        {
            "src/main.rs": f"mod users {{ pub fn router() -> Router {{ {ME} }} }}\n"
            "fn app() -> Router { NEST(users::router()) }",
        },
        {
            "src/main.rs": "mod api;\nuse api::Users;\nfn app() -> Router { NEST(Users::router()) }",
            "src/api.rs": f"impl<S: Store> Routed for Users<S> {{ fn router() -> Router {{ {ME} }} }}",
        },
        {
            "src/main.rs": f"fn router() -> Router {{ {ME} }}\n"
            "fn app() -> Router { NEST(crate::router()) }",
        },
        # Behind a function that takes it and one that hands it on.
        {
            "src/main.rs": f"fn users() -> Router {{ {ME} }}\nfn all() -> Router {{ users() }}\n"
            "fn app() -> Router { NEST(with_auth(all(), state)) }",
        },
    ],
)
def test_the_function_a_mount_names(tmp_path: Path, files: dict[str, str]) -> None:
    files = {
        rel: text.replace("NEST(", 'Router::new().nest("/users", ') for rel, text in files.items()
    }
    assert _paths(tmp_path, files) == {"/users/me"}


@pytest.mark.parametrize(
    ("code", "served"),
    [
        # A parameter and a variable named as a function.
        (
            f"fn users() -> Router {{ {ME} }}\n"
            'fn app(users: Router) -> Router { Router::new().nest("/int", users) }',
            {"/me"},
        ),
        (
            f"fn users() -> Router {{ {ME} }}\nfn main() {{ serve(Router::new().merge(users())); }}\n"
            "fn app() -> Router {\n"
            'let users = Router::new().route("/z", get(z)); Router::new().nest("/int", users) }',
            {"/me", "/int/z"},
        ),
        (
            f"fn admin() -> Router {{ {ME} }}\n"
            "fn app(o: Option<Router>) -> Router { let r = Router::new();"
            ' if let Some(admin) = o { return r.nest("/int", admin); } r }',
            {"/me"},
        ),
        # A list that has nothing to do with routes.
        (
            '#[get("/list")]\nfn list() {}\n'
            'fn app(cfg: &mut ServiceConfig) { cfg.service(web::scope("/a").service(list)); }\n'
            "fn other(mut all: Vec<u8>, list: Vec<u8>) { all.extend(list) }",
            {"/a/list"},
        ),
        # A name used again in a block of its own.
        (
            "fn app() -> Router {\n"
            'let api = Router::new().route("/a", get(a));\n'
            'let admin = { let api = Router::new().route("/b", get(b));'
            ' Router::new().nest("/admin", api) };\n'
            'Router::new().nest("/x", api).merge(admin) }',
            {"/x/a", "/admin/b"},
        ),
        # Two prefixes, one of them unread.
        (
            'fn app(c: C) -> Router { let r = Router::new().route("/a", get(a));\n'
            'if c.x { Router::new().nest(&c.base, r) } else { Router::new().nest("/v1", r) } }',
            set(),
        ),
    ],
)
def test_what_a_name_means(tmp_path: Path, code: str, served: set[str]) -> None:
    assert _paths(tmp_path, {"src/main.rs": code}) == served


def test_a_variable_continued_many_times(tmp_path: Path) -> None:
    steps = "\n".join(f'    s = s.route("/r{i}", web::get().to(h));' for i in range(400))
    main = f"""fn app() -> Scope {{
    let mut s = web::scope("/api").route("/first", web::get().to(h));
{steps}
    s
}}
"""
    assert _paths(tmp_path, {"src/main.rs": main}) == {
        "/api/first",
        *(f"/api/r{i}" for i in range(400)),
    }


@pytest.mark.parametrize(
    ("main", "left_out"),
    [
        # One site, however many verbs it serves.
        ('Router::new().nest(c::API, Router::new().route("/a", get(a).post(b)))', 1),
        ('Router::new().nest("/api", Router::new().route("/a", get(a)))', 0),
    ],
)
def test_a_route_left_out_is_counted(tmp_path: Path, main: str, left_out: int) -> None:
    (tmp_path / "main.rs").write_text(
        f"fn app() -> Router {{ {main} }}\n\n#[cfg(test)]\nmod tests {{\n"
        '    fn app() -> Router { Router::new().nest(c::T, Router::new().route("/t", get(t))) }\n'
        "}\n",
        encoding="utf-8",
    )
    stats: dict[str, int] = {}
    HttpExtractor().extract(tmp_path, "app", stats=stats)
    assert stats.get(ROUTES_UNRESOLVED_STAT, 0) == left_out


def test_a_macro_route_left_out_is_counted(tmp_path: Path) -> None:
    (tmp_path / "main.rs").write_text(
        """#[get("/a")]
fn a() {}
fn rocket() -> Rocket { rocket::build().mount(c::API, routes![a]) }
""",
        encoding="utf-8",
    )
    stats: dict[str, int] = {}
    assert HttpExtractor().extract(tmp_path, "app", stats=stats) == []
    assert stats[ROUTES_UNRESOLVED_STAT] == 1


def test_calls_nested_very_deep_leave_the_files_other_mounts(tmp_path: Path) -> None:
    deep = "f(" * 3_000 + "x" + ")" * 3_000
    assert _paths(
        tmp_path,
        {
            "src/main.rs": "mod users;\nfn app() -> Router {\n"
            f'    Router::new().nest("/api", users::router()).nest("/x", {deep})\n}}\n',
            "src/users.rs": 'pub fn router() -> Router { Router::new().route("/me", get(me)) }\n',
        },
    ) == {"/api/me"}


def test_a_very_long_path_is_read_in_time(tmp_path: Path) -> None:
    routes = "a::" * 5_000 + "b"
    started = time.perf_counter()
    paths = _paths(
        tmp_path,
        {
            "src/main.rs": f'fn app() {{ build().mount("/", routes![{routes}]).route("/ok", get(ok)); }}'
        },
    )
    assert time.perf_counter() - started < 20  # 0.1 s; minutes when each prefix is built
    assert paths == {"/ok"}
