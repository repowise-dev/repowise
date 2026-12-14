"""Go and Rust override dispatch: an interface or trait method -> its implementations.

Go is structural, so a type answers for an interface only when the repo spells
out the interface's whole method set, the type declares each method with the
same parameter and result types (anywhere in its package), and the two packages
can see each other. Rust is nominal: a method answers for a trait only when it
is written inside that trait's ``impl Trait for Type`` block.

The tests weigh toward the refusals: a dispatch edge to code that never runs
through the interface reads as a caller that does not exist.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import ASTParser

_PARSER = ASTParser()
_GO_MOD = "module example.com/app\n\ngo 1.22\n"


def _build(tmp_path: Path, sources: dict[str, str]):
    builder = GraphBuilder(repo_path=tmp_path)
    for rel, text in sources.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    for rel, text in sources.items():
        language = {"go": "go", "rs": "rust"}.get(rel.rpartition(".")[2])
        if language is None:
            continue
        info = FileInfo(
            path=rel,
            abs_path=str((tmp_path / rel).resolve()),
            language=language,
            size_bytes=len(text),
            git_hash="",
            last_modified=datetime.now(),
            is_test=rel.endswith("_test.go"),
            is_config=False,
            is_api_contract=False,
            is_entry_point=False,
        )
        builder.add_file(_PARSER.parse_file(info, text.encode("utf-8")))
    return builder.build()


def _dispatch(graph) -> set[tuple[str, str]]:
    return {(u, v) for u, v, d in graph.edges(data=True) if d.get("edge_type") == "dispatches_to"}


def _go(iface: str, impl: str, *, impl_imports_iface: bool = True, extra=None) -> dict[str, str]:
    """An interface package and an implementation package."""
    head = 'package impl\n\nimport "example.com/app/api"\n\nvar _ = api.Marker\n\n'
    sources = {
        "go.mod": _GO_MOD,
        "api/api.go": "package api\n\nvar Marker = 1\n\n" + iface,
        "impl/impl.go": (head if impl_imports_iface else "package impl\n\n") + impl,
    }
    sources.update(extra or {})
    return sources


_ROUTER = (
    "type Config struct{}\n\n"
    "type Router interface {\n"
    "\tUp() error\n"
    "\tSet(cfg *Config) error\n"
    "}\n"
)


def test_a_go_type_answers_for_an_interface_with_methods_spread_over_its_package(
    tmp_path: Path,
) -> None:
    sources = _go(
        _ROUTER,
        "type linuxRouter struct{}\n\nfunc (r *linuxRouter) Up() error { return nil }\n",
        extra={
            "impl/set_linux.go": (
                'package impl\n\nimport "example.com/app/api"\n\n'
                "func (r *linuxRouter) Set(cfg *api.Config) error { return nil }\n"
            )
        },
    )
    assert _dispatch(_build(tmp_path, sources)) == {
        ("api/api.go::Router::Up", "impl/impl.go::linuxRouter::Up"),
        ("api/api.go::Router::Set", "impl/set_linux.go::linuxRouter::Set"),
    }


def test_a_go_method_with_other_parameter_types_answers_for_nothing(tmp_path: Path) -> None:
    impl = (
        "type wrong struct{}\n\n"
        "func (w wrong) Up() error { return nil }\n"
        "func (w wrong) Set(n int) error { return nil }\n"
    )
    graph = _build(tmp_path, _go(_ROUTER, impl))
    assert _dispatch(graph) == set()


def test_a_go_method_with_other_result_types_answers_for_nothing(tmp_path: Path) -> None:
    impl = (
        "type wrong struct{}\n\n"
        "func (w wrong) Up() string { return \"\" }\n"
        "func (w wrong) Set(cfg *api.Config) error { return nil }\n"
    )
    assert _dispatch(_build(tmp_path, _go(_ROUTER, impl))) == set()


def test_a_go_interface_embedding_an_outside_interface_dispatches_nowhere(
    tmp_path: Path,
) -> None:
    iface = 'type ReadCloser interface {\n\tio.Reader\n\tClose() error\n\tName() string\n}\n'
    iface = iface.replace("type", 'import "io"\n\ntype', 1)
    impl = (
        "type file struct{}\n\n"
        "func (f file) Close() error { return nil }\n"
        "func (f file) Name() string { return \"\" }\n"
    )
    assert _dispatch(_build(tmp_path, _go(iface, impl))) == set()


def test_a_same_package_embedded_interface_dispatches_through_the_outer_one(
    tmp_path: Path,
) -> None:
    sources = {
        "go.mod": _GO_MOD,
        "store/store.go": (
            "package store\n\n"
            "type Getter interface {\n\tGet(k string) string\n}\n\n"
            "type Store interface {\n\tGetter\n\tPut(k, v string)\n}\n\n"
            "type mem struct{}\n\n"
            "func (m *mem) Get(k string) string { return k }\n"
            "func (m *mem) Put(k, v string) {}\n"
        ),
    }
    assert _dispatch(_build(tmp_path, sources)) == {
        ("store/store.go::Getter::Get", "store/store.go::mem::Get"),
        ("store/store.go::Store::Put", "store/store.go::mem::Put"),
    }


def test_a_one_method_go_interface_dispatches_only_inside_its_package(tmp_path: Path) -> None:
    iface = "type Closer interface {\n\tClose() error\n}\n\ntype own struct{}\n\nfunc (o own) Close() error { return nil }\n"
    impl = "type conn struct{}\n\nfunc (c conn) Close() error { return nil }\n"
    assert _dispatch(_build(tmp_path, _go(iface, impl))) == {
        ("api/api.go::Closer::Close", "api/api.go::own::Close"),
    }


def test_go_packages_that_never_import_each_other_are_not_linked(tmp_path: Path) -> None:
    impl = (
        "type router struct{}\n\n"
        "func (r router) Up() error { return nil }\n"
        "func (r router) Set(cfg *Config) error { return nil }\n\n"
        "type Config struct{}\n"
    )
    graph = _build(tmp_path, _go(_ROUTER, impl, impl_imports_iface=False))
    assert _dispatch(graph) == set()


def test_an_unexported_go_interface_reaches_only_packages_its_own_imports(
    tmp_path: Path,
) -> None:
    # The type's package imports the interface's, never the other way: code
    # that names the unexported interface cannot be handed one of its values.
    iface = "type pair interface {\n\tLeft() int\n\tRight() int\n}\n"
    impl = "type p struct{}\n\nfunc (p p) Left() int { return 0 }\nfunc (p p) Right() int { return 0 }\n"
    assert _dispatch(_build(tmp_path, _go(iface, impl))) == set()


def test_an_interface_in_a_go_test_file_reaches_only_its_own_package(tmp_path: Path) -> None:
    sources = _go(
        "",
        "type p struct{}\n\nfunc (p p) Left() int { return 0 }\nfunc (p p) Right() int { return 0 }\n",
        extra={
            "api/api_test.go": (
                'package api\n\nimport "example.com/app/impl"\n\nvar _ = impl.Marker\n\n'
                "type Pair interface {\n\tLeft() int\n\tRight() int\n}\n"
            ),
        },
    )
    sources["impl/impl.go"] += "\nvar Marker = 1\n"
    assert _dispatch(_build(tmp_path, sources)) == set()


def test_a_generic_go_receiver_answers_for_nothing(tmp_path: Path) -> None:
    iface = "type Box interface {\n\tLoad() int\n\tStore(v int)\n}\n"
    impl = (
        "type cell[T any] struct{ v T }\n\n"
        "func (c *cell[T]) Load() T { return c.v }\n"
        "func (c *cell[T]) Store(v T) { c.v = v }\n"
    )
    assert _dispatch(_build(tmp_path, _go(iface, impl))) == set()


def test_a_go_struct_embed_is_shadowed_not_overridden(tmp_path: Path) -> None:
    sources = {
        "go.mod": _GO_MOD,
        "a/a.go": (
            "package a\n\n"
            "type Base struct{}\n\nfunc (b Base) Run() int { return 0 }\n\n"
            "type Outer struct {\n\tBase\n}\n\nfunc (o Outer) Run() int { return 1 }\n"
        ),
    }
    assert _dispatch(_build(tmp_path, sources)) == set()


_TRAIT = "pub trait Store {\n    fn get(&self) -> u8;\n    fn put(&self, v: u8);\n}\n"


def test_a_rust_method_in_the_trait_impl_block_answers_for_the_trait(tmp_path: Path) -> None:
    sources = {
        "src/lib.rs": "pub mod mem;\n" + _TRAIT,
        "src/mem.rs": (
            "use crate::Store;\n\npub struct Mem;\n\n"
            "impl Store for Mem {\n"
            "    fn get(&self) -> u8 { 0 }\n"
            "    fn put(&self, v: u8) {}\n"
            "}\n"
        ),
    }
    assert _dispatch(_build(tmp_path, sources)) == {
        ("src/lib.rs::Store::get", "src/mem.rs::Mem::get"),
        ("src/lib.rs::Store::put", "src/mem.rs::Mem::put"),
    }


def test_a_rust_inherent_method_sharing_a_trait_method_name_answers_for_nothing(
    tmp_path: Path,
) -> None:
    # ``get`` comes from the trait's default body; the inherent ``get`` is
    # another method that a call through ``dyn Store`` never runs.
    sources = {
        "src/lib.rs": (
            "pub trait Store {\n    fn get(&self) -> u8 { 0 }\n    fn put(&self, v: u8);\n}\n\n"
            "pub struct Mem;\n\n"
            "impl Mem {\n    fn get(&self) -> u8 { 1 }\n}\n\n"
            "impl Store for Mem {\n    fn put(&self, v: u8) {}\n}\n"
        ),
    }
    assert _dispatch(_build(tmp_path, sources)) == {
        ("src/lib.rs::Store::put", "src/lib.rs::Mem::put"),
    }


def test_two_rust_traits_sharing_a_method_name_each_keep_their_own(tmp_path: Path) -> None:
    sources = {
        "src/lib.rs": (
            "pub trait Sensor {\n    fn name(&self) -> u8;\n}\n\n"
            "pub trait Control {\n    fn name(&self) -> u8;\n}\n\n"
            "pub struct Fan;\n\n"
            "impl Sensor for Fan {\n    fn name(&self) -> u8 { 0 }\n}\n\n"
            "impl Control for Fan {\n    fn name(&self) -> u8 { 1 }\n}\n"
        ),
    }
    # Both ``name`` bodies share one id; the node keeps the first, Sensor's,
    # so Control's ``name`` is left without a target rather than given it.
    assert _dispatch(_build(tmp_path, sources)) == {
        ("src/lib.rs::Sensor::name", "src/lib.rs::Fan::name"),
    }


def _template_sources(impl_import: str) -> dict[str, str]:
    return {
        "go.mod": _GO_MOD,
        "api/api.go": (
            'package api\n\nimport "html/template"\n\n'
            "type Renderer interface {\n\tUse(t *template.Template)\n\tName() string\n}\n"
        ),
        "impl/impl.go": (
            f'package impl\n\nimport (\n\t"example.com/app/api"\n\t"{impl_import}"\n)\n\n'
            "var _ api.Renderer\n\n"
            "type r struct{}\n\n"
            "func (r) Use(t *template.Template) {}\n"
            'func (r) Name() string { return "" }\n'
        ),
    }


def test_go_types_of_two_packages_sharing_a_name_stay_apart(tmp_path: Path) -> None:
    # ``*template.Template`` from html/template is not text/template's.
    same = _build(tmp_path / "same", _template_sources("html/template"))
    assert ("api/api.go::Renderer::Use", "impl/impl.go::r::Use") in _dispatch(same)
    other = _build(tmp_path / "other", _template_sources("text/template"))
    assert _dispatch(other) == set()


def test_go_build_variants_that_disagree_certify_neither(tmp_path: Path) -> None:
    sources = {
        "go.mod": _GO_MOD,
        "p/p.go": "package p\n\ntype I interface {\n\tM(n int)\n\tN()\n}\n\ntype X struct{}\n\nfunc (X) N() {}\n",
        "p/x_linux.go": "package p\n\nfunc (X) M(n int) {}\n",
        "p/x_windows.go": "package p\n\nfunc (X) M(s string) {}\n",
    }
    assert _dispatch(_build(tmp_path, sources)) == set()


def test_a_go_external_test_package_type_is_not_the_package_type(tmp_path: Path) -> None:
    sources = {
        "go.mod": _GO_MOD,
        "p/p.go": "package p\n\ntype I interface {\n\tA()\n\tB()\n}\n\ntype X struct{}\n\nfunc (X) A() {}\n",
        "p/p_test.go": "package p_test\n\ntype X struct{}\n\nfunc (X) B() {}\n",
    }
    assert _dispatch(_build(tmp_path, sources)) == set()


def test_a_go_interface_declared_in_a_function_does_not_replace_the_package_one(
    tmp_path: Path,
) -> None:
    sources = {
        "go.mod": _GO_MOD,
        "p/p.go": (
            "package p\n\n"
            "type I interface {\n\tM(n int)\n\tExtra()\n}\n\n"
            "type X struct{}\n\nfunc (X) M(n int) {}\n\n"
            "func f() {\n\ttype I interface {\n\t\tM(n int)\n\t}\n}\n"
        ),
    }
    assert _dispatch(_build(tmp_path, sources)) == set()


def test_a_go_interface_embedding_a_deep_chain_needs_every_method(tmp_path: Path) -> None:
    chain = "".join(
        f"type I{n} interface {{\n\tI{n + 1}\n\tM{n}()\n}}\n\n" for n in range(9)
    ) + "type I9 interface {\n\tDeep()\n}\n\n"
    methods = "".join(f"func (X) M{n}() {{}}\n" for n in range(9))
    sources = {"go.mod": _GO_MOD, "p/p.go": "package p\n\n" + chain + "type X struct{}\n\n" + methods}
    assert _dispatch(_build(tmp_path, sources)) == set()


def test_a_go_interface_embedding_an_instantiated_generic_is_not_known(tmp_path: Path) -> None:
    sources = {
        "go.mod": _GO_MOD,
        "p/p.go": (
            "package p\n\n"
            "type T string\n\n"
            "type Base[V any] interface {\n\tM(v V)\n}\n\n"
            "type I interface {\n\tBase[int]\n\tN()\n}\n\n"
            "type X struct{}\n\nfunc (X) M(v T) {}\nfunc (X) N() {}\n"
        ),
    }
    assert _dispatch(_build(tmp_path, sources)) == set()


def test_go_interface_variants_that_disagree_are_not_known(tmp_path: Path) -> None:
    sources = {
        "go.mod": _GO_MOD,
        "p/i_linux.go": "package p\n\ntype I interface {\n\tM()\n\tN()\n}\n",
        "p/i_windows.go": "package p\n\ntype I interface {\n\tM()\n}\n",
        "p/x.go": "package p\n\ntype X struct{}\n\nfunc (X) M() {}\n",
    }
    assert _dispatch(_build(tmp_path, sources)) == set()
    sources["p/i_windows.go"] = "package p\n\ntype I interface {\n\tM()\n\tN()\n}\n"
    sources["p/x.go"] += "func (X) N() {}\n"
    assert len(_dispatch(_build(tmp_path / "agree", sources))) == 2


def test_go_methods_only_separate_builds_declare_certify_nothing(tmp_path: Path) -> None:
    sources = {
        "go.mod": _GO_MOD,
        "p/p.go": "package p\n\ntype I interface {\n\tM()\n\tN()\n}\n\ntype X struct{}\n",
        "p/x_linux.go": "package p\n\nfunc (X) M() {}\n",
        "p/x_windows.go": "package p\n\nfunc (X) N() {}\n",
    }
    assert _dispatch(_build(tmp_path, sources)) == set()
    sources["p/x_windows.go"] = "package p\n\nfunc (X) M() {}\n"
    sources["p/x.go"] = "package p\n\nfunc (X) N() {}\n"
    # M in each build, N in every build: three targets.
    assert len(_dispatch(_build(tmp_path / "shared", sources))) == 3


def test_go_types_named_through_an_unresolved_import_certify_nothing(tmp_path: Path) -> None:
    sources = {
        "go.mod": _GO_MOD,
        "p/p.go": (
            'package p\n\nimport yaml "gopkg.in/yaml.v2"\n\n'
            "type I interface {\n\tM(d *yaml.Decoder)\n\tN()\n}\n"
        ),
        "p/x.go": (
            'package p\n\nimport "gopkg.in/yaml.v3"\n\n'
            "type X struct{}\n\nfunc (X) M(d *yaml.Decoder) {}\nfunc (X) N() {}\n"
        ),
    }
    assert ("p/p.go::I::N", "p/x.go::X::N") not in _dispatch(_build(tmp_path, sources))


def test_go_predeclared_aliases_match(tmp_path: Path) -> None:
    sources = {
        "go.mod": _GO_MOD,
        "p/p.go": (
            "package p\n\ntype I interface {\n\tM(v any) byte\n\tN(r rune)\n}\n\n"
            "type X struct{}\n\nfunc (X) M(v interface{}) uint8 { return 0 }\nfunc (X) N(r int32) {}\n"
        ),
    }
    assert len(_dispatch(_build(tmp_path, sources))) == 2


def test_a_generic_go_receiver_variant_withholds_the_other_variant(tmp_path: Path) -> None:
    sources = {
        "go.mod": _GO_MOD,
        "p/p.go": "package p\n\ntype I interface {\n\tM(n int)\n\tN()\n}\n\nfunc (X) N() {}\n",
        "p/x_linux.go": "package p\n\ntype X struct{}\n\nfunc (X) M(n int) {}\n",
        "p/x_windows.go": "package p\n\ntype X[T any] struct{}\n\nfunc (X[T]) M(v T) {}\n",
    }
    assert _dispatch(_build(tmp_path, sources)) == set()


def test_an_external_test_package_never_answers_for_unexported_methods(tmp_path: Path) -> None:
    sources = {
        "go.mod": _GO_MOD,
        "p/p.go": "package p\n\ntype I interface {\n\tA()\n\tb()\n}\n",
        "p/p_test.go": "package p_test\n\ntype X struct{}\n\nfunc (X) A() {}\nfunc (X) b() {}\n",
    }
    assert _dispatch(_build(tmp_path, sources)) == set()
