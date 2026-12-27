"""Which file a Rust router is linked to: the one of the function the handler names."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.ingestion.parser import ASTParser
from repowise.core.ingestion.traverser import FileTraverser

_AXUM = "use axum::{Router, routing::get};\n"


def _links(repo: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    """Every (file, file) framework edge, a pair the imports hold already included."""
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")
    parser = ASTParser()
    builder = GraphBuilder(repo)
    for info in FileTraverser(repo).traverse():
        builder.add_file(parser.parse_file(info, Path(info.abs_path).read_bytes()))
    graph = builder.build()
    # One edge per pair: without the import edges every framework link is visible.
    files_only = [
        (u, v)
        for u, v, d in graph.edges(data=True)
        if d.get("edge_type") in ("imports", "type_use")
    ]
    graph.remove_edges_from(files_only)
    builder.add_framework_edges([])
    return {(u, v) for u, v, d in graph.edges(data=True) if d.get("edge_type") == "framework"}


def _app(body: str, head: str = "") -> str:
    return f"{_AXUM}{head}pub fn app() -> Router {{ Router::new(){body} }}\n"


_CRATES = {
    "Cargo.toml": '[workspace]\nmembers = ["alpha", "beta"]\n',
    "alpha/Cargo.toml": '[package]\nname = "alpha"\nversion = "0.1.0"\n'
    '[dependencies]\nbeta = { path = "../beta" }\n',
    "beta/Cargo.toml": '[package]\nname = "beta"\nversion = "0.1.0"\n',
}


class TestWhichFunction:
    def test_own_function_wins_over_other_crates(self, tmp_path: Path) -> None:
        files = {
            **_CRATES,
            "alpha/src/lib.rs": _app('.route("/a", get(read))') + "async fn read() {}\n",
            "beta/src/lib.rs": "pub struct S;\nimpl S { pub fn read(&self) {} }\n"
            "pub fn read() {}\n",
        }
        assert _links(tmp_path, files) == set()

    @pytest.mark.parametrize("held", ["let read = 1;", ""])
    def test_undecided_name_has_no_link(self, tmp_path: Path, held: str) -> None:
        files = {
            "src/main.rs": f"{_AXUM}mod other;\nfn app() {{ {held} Router::new()"
            '.route("/a", get(read)).with_state(read); }\n',
            "src/other.rs": "pub struct S;\nimpl S { pub fn read(&self) {} }\npub fn read() {}\n",
        }
        assert _links(tmp_path, files) == set()

    @pytest.mark.parametrize(
        "body",
        [
            'a::read(); Router::new().route("/a", get(read))',
            'hold(a::read); Router::new().route("/a", get(read))',
            'let read = || async {}; a::read(); Router::new().route("/a", get(read))',
            's.read(); Router::new().route("/a", get(read))',
            'Router::new().route("/a", get(|| async { a::read() }))',
        ],
    )
    def test_another_use_of_the_name_beside_the_router(self, tmp_path: Path, body: str) -> None:
        files = {
            "src/main.rs": f"{_AXUM}mod a;\nfn hold<T>(t: T) {{}}\nfn read() {{}}\n"
            f"fn app(s: a::S) -> Router {{ {body} }}\n",
            "src/a.rs": "pub struct S;\nimpl S { pub fn read(&self) {} }\npub fn read() {}\n",
        }
        assert _links(tmp_path, files) == set()

    def test_offsets_past_other_alphabets_and_line_ends(self, tmp_path: Path) -> None:
        files = {
            "src/main.rs": "// \u00e9\u4e16\U0001f600\r\n"
            + _app('\r\n.route("/\u00e9",\r\n get(a::read))', "mod a;\r\n"),
            "src/a.rs": "pub fn read() {}\n",
        }
        assert _links(tmp_path, files) == {("src/main.rs", "src/a.rs")}

    def test_handler_named_in_another_alphabet(self, tmp_path: Path) -> None:
        files = {
            "src/main.rs": _app('.route("/é", get(a::café))', "mod a;\n"),
            "src/a.rs": "pub async fn café() {}\n",
        }
        assert _links(tmp_path, files) == {("src/main.rs", "src/a.rs")}

    def test_router_inside_a_macro(self, tmp_path: Path) -> None:
        files = {
            "src/main.rs": f"{_AXUM}mod a;\nfn app() {{ tokio::join!(serve(Router::new()"
            '.route("/a", get(a::read)))); }\n',
            "src/a.rs": "pub fn read() {}\n",
        }
        assert _links(tmp_path, files) == {("src/main.rs", "src/a.rs")}

    @pytest.mark.parametrize(
        ("head", "handler"),
        [
            ("mod a;\nmod b;\nuse crate::a::read;\n", "read"),
            ("mod a;\nmod b;\nuse a::*;\n", "read"),
            ("mod a;\nmod b;\nuse a::read as list;\n", "list"),
            ("mod a;\nmod b;\n", "a::read"),
            ("mod a;\nmod b;\n", "crate::a::read"),
            ("mod a;\nmod b;\n", "self::a::read"),
            ("mod a;\nmod b;\n", "a::read::<u8>"),
        ],
    )
    def test_the_named_module(self, tmp_path: Path, head: str, handler: str) -> None:
        files = {
            "src/main.rs": _app(f'.route("/a", get({handler}))', head),
            "src/a.rs": "pub async fn read() {}\n",
            "src/b.rs": "pub async fn read() {}\n",
        }
        assert _links(tmp_path, files) == {("src/main.rs", "src/a.rs")}

    def test_super_path_and_each_handler_of_a_chain(self, tmp_path: Path) -> None:
        files = {
            "src/main.rs": "mod api;\nfn main() {}\n",
            "src/api/mod.rs": "pub mod routes;\npub mod users;\npub mod posts;\n"
            "pub async fn read() {}\n",
            "src/api/routes.rs": _app(
                '\n.route("/u", get(super::users::list)\n.post(super::posts::list))'
                '\n.route("/r", get(super::read))'
            ),
            "src/api/users.rs": "pub async fn list() {}\n",
            "src/api/posts.rs": "pub async fn list() {}\n",
        }
        assert _links(tmp_path, files) == {
            ("src/api/routes.rs", "src/api/users.rs"),
            ("src/api/routes.rs", "src/api/posts.rs"),
            ("src/api/routes.rs", "src/api/mod.rs"),
        }

    @pytest.mark.parametrize("name", ["read", "get_one as read"])
    def test_reexport_names_the_file_that_declares_it(self, tmp_path: Path, name: str) -> None:
        files = {
            "src/main.rs": _app('.route("/a", get(handlers::read))', "mod handlers;\n"),
            "src/handlers/mod.rs": f"mod inner;\npub use inner::{name};\n",
            "src/handlers/inner.rs": "pub async fn read() {}\npub async fn get_one() {}\n",
        }
        assert _links(tmp_path, files) == {("src/main.rs", "src/handlers/inner.rs")}

    @pytest.mark.parametrize("head,handler", [("", "beta::read"), ("use beta::read;\n", "read")])
    def test_handler_of_another_crate(self, tmp_path: Path, head: str, handler: str) -> None:
        files = {
            **_CRATES,
            "alpha/src/lib.rs": _app(f'.route("/a", get({handler}))', head),
            "beta/src/lib.rs": "pub async fn read() {}\n",
        }
        assert _links(tmp_path, files) == {("alpha/src/lib.rs", "beta/src/lib.rs")}

    def test_use_inside_the_function_and_inline_module(self, tmp_path: Path) -> None:
        files = {
            "src/main.rs": f"mod a;\nmod b;\n{_AXUM}fn one() -> Router "
            '{ use crate::a::read; Router::new().route("/a", get(read)) }\n'
            f"mod inner {{ {_AXUM} async fn read() {{}}\n"
            'pub fn two() -> Router { Router::new().route("/b", get(read)) } }\n',
            "src/a.rs": "pub async fn read() {}\n",
            "src/b.rs": "pub async fn read() {}\n",
        }
        assert _links(tmp_path, files) == {("src/main.rs", "src/a.rs")}


@pytest.mark.parametrize(
    "body",
    [
        '.nest("/api", a::it)',
        ".layer(a::it)",
        ".layer(axum::middleware::from_fn(a::it))",
        ".fallback(a::it)",
    ],
)
def test_axum_builder_calls(tmp_path: Path, body: str) -> None:
    files = {"src/main.rs": _app(body, "mod a;\n"), "src/a.rs": "pub fn it() {}\n"}
    assert _links(tmp_path, files) == {("src/main.rs", "src/a.rs")}


@pytest.mark.parametrize(
    "call", ["service(it)", 'route("/", web::get().to(it))', "configure(it)"]
)
def test_actix_calls(tmp_path: Path, call: str) -> None:
    files = {
        "src/main.rs": "use actix_web::{web, App};\nmod a;\nmod b;\nuse a::it;\n"
        f"fn app() {{ App::new().{call}; }}\n",
        "src/a.rs": "pub fn it() {}\n",
        "src/b.rs": "pub fn it() {}\n",
    }
    assert _links(tmp_path, files) == {("src/main.rs", "src/a.rs")}


def test_rocket_routes_macro(tmp_path: Path) -> None:
    files = {
        "src/main.rs": "#[macro_use] extern crate rocket;\nuse rocket::Build;\n"
        "mod a;\nmod b;\nmod c;\nuse b::about;\n"
        "#[get(\"/own\")] fn index() {}\n"
        'fn launch() { rocket::build().mount("/", routes![index, a::index,\n about]); }\n',
        "src/a.rs": "pub fn index() {}\n",
        "src/b.rs": "pub fn about() {}\n",
        "src/c.rs": "pub fn index() {}\npub fn about() {}\n",
    }
    assert _links(tmp_path, files) == {("src/main.rs", "src/a.rs"), ("src/main.rs", "src/b.rs")}


def test_repo_without_a_router(tmp_path: Path) -> None:
    assert _links(tmp_path, {"src/main.rs": "fn main() {}\n"}) == set()
