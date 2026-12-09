"""Calls through a field or parameter typed from another package or crate.

``b.engine.Reconfig()`` with a field ``engine eng.Engine``, ``self.store.list()``
with a field ``store: Arc<Store>`` and ``task.run()`` with ``task: &dyn Task``
name their type only at the declaration. Each must bind to the method the
declared type owns, and every negative removes one proof and must leave the
call unresolved rather than guessed.
"""

from __future__ import annotations

from pathlib import Path

from tests.unit.ingestion.test_chained_receiver_calls import _edges

_ENG_ENGINE = (
    "go",
    "package eng\n\ntype Engine interface {\n\tReconfig(n int) error\n}\n\ntype Store struct{}\n",
)
# The method sits in another file of its type's package.
_ENG_STORE_OPS = ("go", "package eng\n\nfunc (s *Store) Load() {}\n")
_GO_LINKS = {"app/backend.go": {"m/eng": "eng/engine.go"}}


def _go_edges(tmp_path: Path, app: str, extra: dict | None = None) -> set[tuple[str, str]]:
    files = {
        "eng/engine.go": _ENG_ENGINE,
        "eng/store_ops.go": _ENG_STORE_OPS,
        "app/backend.go": ("go", app),
        **(extra or {}),
    }
    return {(caller, callee) for caller, callee, _, _ in _edges(tmp_path, files, _GO_LINKS)}


_GO_BACKEND = (
    'package app\n\nimport "m/eng"\n\ntype Backend struct {\n\te eng.Engine\n\tst *eng.Store\n}\n\n'
)


class TestGoFieldOfAnotherPackage:
    def test_an_interface_field_binds_the_interface_method(self, tmp_path: Path) -> None:
        app = _GO_BACKEND + "func (b *Backend) Run() {\n\tb.e.Reconfig(1)\n}\n"
        assert ("app/backend.go::Backend::Run", "eng/engine.go::Engine::Reconfig") in _go_edges(
            tmp_path, app
        )

    def test_a_struct_field_binds_a_method_in_another_file_of_its_package(
        self, tmp_path: Path
    ) -> None:
        app = _GO_BACKEND + "func (b *Backend) Run() {\n\tb.st.Load()\n}\n"
        assert ("app/backend.go::Backend::Run", "eng/store_ops.go::Store::Load") in _go_edges(
            tmp_path, app
        )

    def test_a_same_named_local_type_is_not_what_the_field_names(self, tmp_path: Path) -> None:
        """``eng.Engine`` is never the caller package's own ``Engine``."""
        app = (
            _GO_BACKEND
            + "type Engine struct{}\n\nfunc (x *Engine) Reconfig(n int) error { return nil }\n\n"
            + "func (b *Backend) Run() {\n\tb.e.Reconfig(1)\n}\n"
        )
        edges = _go_edges(tmp_path, app)
        assert ("app/backend.go::Backend::Run", "app/backend.go::Engine::Reconfig") not in edges
        assert ("app/backend.go::Backend::Run", "eng/engine.go::Engine::Reconfig") in edges

    def test_a_package_outside_the_repository_yields_no_edge(self, tmp_path: Path) -> None:
        app = (
            'package app\n\nimport "github.com/x/eng"\n\n'
            "type Backend struct {\n\te eng.Engine\n}\n\n"
            "func (b *Backend) Run() {\n\tb.e.Reconfig(1)\n}\n"
        )
        assert _go_edges(tmp_path, app) == set()

    def test_an_import_whose_package_clause_differs_yields_no_edge(self, tmp_path: Path) -> None:
        """An unaliased import's name is a guess from its path until the package confirms it."""
        files = {
            "eng/engine.go": (
                "go",
                "package engine\n\ntype Engine interface {\n\tReconfig(n int) error\n}\n",
            ),
            "app/backend.go": (
                "go",
                'package app\n\nimport "m/eng"\n\n'
                "type Backend struct {\n\te eng.Engine\n}\n\n"
                "func (b *Backend) Run() {\n\tb.e.Reconfig(1)\n}\n",
            ),
        }
        assert _edges(tmp_path, files, _GO_LINKS) == []

    def test_an_aliased_import_binds_through_its_alias(self, tmp_path: Path) -> None:
        app = (
            'package app\n\nimport e2 "m/eng"\n\n'
            "type Backend struct {\n\te e2.Engine\n}\n\n"
            "func (b *Backend) Run() {\n\tb.e.Reconfig(1)\n}\n"
        )
        assert _go_edges(tmp_path, app) == {
            ("app/backend.go::Backend::Run", "eng/engine.go::Engine::Reconfig")
        }

    def test_a_type_in_an_external_test_file_is_not_imported(self, tmp_path: Path) -> None:
        extra = {
            "eng/fake_test.go": (
                "go",
                "package eng_test\n\ntype Cache struct{}\n\nfunc (c *Cache) Load() {}\n",
            )
        }
        app = (
            'package app\n\nimport "m/eng"\n\n'
            "type Backend struct {\n\tc *eng.Cache\n}\n\n"
            "func (b *Backend) Run() {\n\tb.c.Load()\n}\n"
        )
        assert _go_edges(tmp_path, app, extra) == set()

    def test_a_generic_field_of_another_package_is_not_followed(self, tmp_path: Path) -> None:
        extra = {
            "eng/inner.go": (
                "go",
                "package eng\n\ntype Inner[V any] struct {\n\tV V\n}\n\n"
                "type V struct{}\n\nfunc (v V) Run() {}\n",
            )
        }
        app = (
            'package app\n\nimport "m/eng"\n\n'
            "type Backend struct {\n\tE eng.Inner[int]\n}\n\n"
            "func (b *Backend) Run() {\n\tb.E.V.Run()\n}\n"
        )
        assert _go_edges(tmp_path, app, extra) == set()

    def test_a_type_in_a_file_go_ignores_is_not_imported(self, tmp_path: Path) -> None:
        extra = {
            "eng/_draft.go": (
                "go",
                "package eng\n\ntype Cache struct{}\n\nfunc (c *Cache) Load() {}\n",
            )
        }
        app = (
            'package app\n\nimport "m/eng"\n\n'
            "type Backend struct {\n\tc *eng.Cache\n}\n\n"
            "func (b *Backend) Run() {\n\tb.c.Load()\n}\n"
        )
        assert _go_edges(tmp_path, app, extra) == set()

    def test_a_method_the_field_type_lacks_yields_no_edge(self, tmp_path: Path) -> None:
        app = _GO_BACKEND + "func (b *Backend) Run() {\n\tb.st.Reconfig(1)\n}\n"
        assert _go_edges(tmp_path, app) == set()


_RS_STORE = (
    "rust",
    "pub struct Store {}\n\nimpl Store {\n    pub fn list(&self) -> u32 { 1 }\n}\n\n"
    "impl Clone for Store {\n    fn clone(&self) -> Self { Store {} }\n}\n",
)
_RS_TASK = ("rust", "pub trait Task {\n    fn activate(&mut self) -> u32;\n}\n")
_RS_LINKS = {
    "src/runner.rs": {"crate::store::Store": "src/store.rs", "crate::task::Task": "src/task.rs"}
}
_RS_HEAD = (
    "use std::sync::Arc;\nuse crate::store::Store;\nuse crate::task::Task;\n\n"
    "pub struct Runner {\n    store: Arc<Store>,\n    imp: Box<dyn Task + Send>,\n"
    "    plain: Store,\n}\n\n"
)


def _rs_edges(tmp_path: Path, body: str) -> list[tuple[str, str]]:
    files = {
        "src/store.rs": _RS_STORE,
        "src/task.rs": _RS_TASK,
        "src/runner.rs": ("rust", _RS_HEAD + body),
    }
    return [(caller, callee) for caller, callee, _, _ in _edges(tmp_path, files, _RS_LINKS)]


class TestRustSharedAndTraitObjectReceivers:
    def test_an_arc_field_binds_the_held_type(self, tmp_path: Path) -> None:
        body = "impl Runner {\n    pub fn run(&self) {\n        self.store.list();\n    }\n}\n"
        assert _rs_edges(tmp_path, body) == [
            ("src/runner.rs::Runner::run", "src/store.rs::Store::list")
        ]

    def test_a_boxed_trait_object_field_binds_the_trait_method(self, tmp_path: Path) -> None:
        body = (
            "impl Runner {\n    pub fn run(&mut self) {\n        self.imp.activate();\n    }\n}\n"
        )
        assert _rs_edges(tmp_path, body) == [
            ("src/runner.rs::Runner::run", "src/task.rs::Task::activate")
        ]

    def test_trait_object_and_shared_parameters_bind(self, tmp_path: Path) -> None:
        body = (
            "pub fn drive(t: &mut dyn Task, s: Arc<Store>, i: impl Task) {\n"
            "    t.activate();\n    s.list();\n    i.activate();\n}\n"
        )
        assert sorted(set(_rs_edges(tmp_path, body))) == [
            ("src/runner.rs::drive", "src/store.rs::Store::list"),
            ("src/runner.rs::drive", "src/task.rs::Task::activate"),
        ]

    def test_cloning_an_arc_is_not_the_held_types_clone(self, tmp_path: Path) -> None:
        body = (
            "impl Runner {\n    pub fn run(&self) {\n        let a = self.store.clone();\n    }\n}\n"
            "pub fn copy(s: Arc<Store>, o: Arc<Store>) {\n    s.clone();\n    s.clone_from(&o);\n}\n"
        )
        assert _rs_edges(tmp_path, body) == []

    def test_cloning_a_plain_field_is_the_types_clone(self, tmp_path: Path) -> None:
        body = "impl Runner {\n    pub fn run(&self) {\n        let p = self.plain.clone();\n    }\n}\n"
        assert _rs_edges(tmp_path, body) == [
            ("src/runner.rs::Runner::run", "src/store.rs::Store::clone")
        ]

    def test_a_wrappers_own_trait_methods_are_not_the_held_types(self, tmp_path: Path) -> None:
        """``Arc``'s ``PartialEq`` and ``Box``'s ``AsRef`` answer before auto-deref."""
        files = {
            "src/store.rs": (
                "rust",
                "pub struct Store {}\n\nimpl Store {\n"
                "    pub fn eq(&self, o: &Store) -> bool { true }\n"
                "    pub fn as_ref(&self) -> &Store { self }\n}\n",
            ),
            "src/runner.rs": (
                "rust",
                "use std::sync::Arc;\nuse crate::store::Store;\n\n"
                "pub fn cmp(a: Arc<Store>, b: Box<Store>) {\n    a.eq(&a);\n    b.as_ref();\n}\n",
            ),
        }
        links = {"src/runner.rs": {"crate::store::Store": "src/store.rs"}}
        assert _edges(tmp_path, files, links) == []

    def test_a_trait_no_line_names_is_not_read(self, tmp_path: Path) -> None:
        """A glob import may bring in a library trait of the same name."""
        files = {
            "src/term.rs": (
                "rust",
                "pub trait IsTerminal {\n    fn is_terminal(&self) -> bool;\n}\n",
            ),
            "src/runner.rs": (
                "rust",
                "use std::io::*;\n\npub fn check(t: &dyn IsTerminal) {\n    t.is_terminal();\n}\n",
            ),
        }
        assert _edges(tmp_path, files, {}) == []

    def test_a_standard_trait_named_by_a_use_is_not_read(self, tmp_path: Path) -> None:
        files = {
            "src/io.rs": ("rust", "pub trait Write {\n    fn flush(&mut self);\n}\n"),
            "src/runner.rs": (
                "rust",
                "use std::io::Write;\n\npub fn out(w: &mut dyn Write) {\n    w.flush();\n}\n",
            ),
        }
        assert _edges(tmp_path, files, {}) == []
