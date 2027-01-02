"""Unit tests for the Rust workspace-aware import resolver."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import networkx as nx
import pytest

from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import ASTParser
from repowise.core.ingestion.resolvers.context import ResolverContext
from repowise.core.ingestion.resolvers.rust import (
    _crate_root_file,
    _items,
    resolve_rust_import,
)
from repowise.core.ingestion.resolvers.rust_workspace import (
    get_or_build_cargo_workspace_index,
)


def _ctx(repo: Path, paths: list[str]) -> ResolverContext:
    path_set = set(paths)
    stem_map: dict[str, list[str]] = {}
    for p in paths:
        stem = p.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower()
        stem_map.setdefault(stem, []).append(p)
    return ResolverContext(
        path_set=path_set,
        stem_map=stem_map,
        graph=nx.DiGraph(),
        repo_path=repo,
    )


def _write_workspace(repo: Path, members: list[str]) -> None:
    members_str = ", ".join(f'"{m}"' for m in members)
    (repo / "Cargo.toml").write_text(
        f"[workspace]\nmembers = [{members_str}]\n"
    )


def _write_member_crate(repo: Path, member_dir: str, name: str) -> None:
    crate_dir = repo / member_dir
    crate_dir.mkdir(parents=True, exist_ok=True)
    (crate_dir / "Cargo.toml").write_text(
        f"[package]\nname = \"{name}\"\nversion = \"0.1.0\"\n"
    )
    src_dir = crate_dir / "src"
    src_dir.mkdir(exist_ok=True)
    (src_dir / "lib.rs").write_text("// crate root\n")


class TestCargoWorkspaceIndex:
    def test_member_lookup(self, tmp_path: Path) -> None:
        _write_workspace(tmp_path, ["crates/foo", "crates/bar"])
        _write_member_crate(tmp_path, "crates/foo", "foo")
        _write_member_crate(tmp_path, "crates/bar", "bar-utils")
        ctx = _ctx(tmp_path, [
            "crates/foo/src/lib.rs",
            "crates/bar/src/lib.rs",
        ])
        idx = get_or_build_cargo_workspace_index(ctx)
        assert idx is not None
        assert idx.lookup("foo") == "crates/foo/src"
        # Hyphen → underscore in import identifier
        assert idx.lookup("bar_utils") == "crates/bar/src"
        # Bare hyphenated name should not match
        assert idx.lookup("bar-utils") is None

    def test_no_workspace_returns_none(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, [])
        assert get_or_build_cargo_workspace_index(ctx) is None

    def test_a_workspace_below_the_repo_root(self, tmp_path: Path) -> None:
        _write_member_crate(tmp_path / "native", "crates/foo", "foo")
        _write_workspace(tmp_path / "native", ["crates/foo"])
        idx = get_or_build_cargo_workspace_index(
            _ctx(tmp_path, ["native/crates/foo/tests/t.rs", "native/crates/foo/src/lib.rs"])
        )
        assert idx is not None
        assert idx.lookup("foo") == "native/crates/foo/src"

    def test_a_crate_name_two_workspaces_use_is_no_answer(self, tmp_path: Path) -> None:
        for name in ("a", "b"):
            (tmp_path / name).mkdir()
            (tmp_path / name / "Cargo.toml").write_text(
                '[package]\nname = "shared"\n', encoding="utf-8"
            )
        idx = get_or_build_cargo_workspace_index(
            _ctx(tmp_path, ["a/src/lib.rs", "b/src/lib.rs"])
        )
        assert idx is not None
        assert idx.lookup("shared") is None

    def test_a_renamed_lib_is_found_by_its_lib_name(self, tmp_path: Path) -> None:
        """``[lib] name`` is the import name Cargo uses (issue #5991)."""
        _write_workspace(tmp_path, ["crates/core"])
        crate_dir = tmp_path / "crates/core"
        (crate_dir / "src").mkdir(parents=True)
        (crate_dir / "src/lib.rs").write_text("pub mod engine;\n")
        (crate_dir / "Cargo.toml").write_text(
            '[package]\nname = "lev-core"\nversion = "0.1.0"\n\n'
            '[lib]\nname = "leviathan"\npath = "src/lib.rs"\n'
        )
        ctx = _ctx(tmp_path, ["crates/core/src/lib.rs"])
        idx = get_or_build_cargo_workspace_index(ctx)
        assert idx is not None
        assert idx.lookup("leviathan") == "crates/core/src"
        assert idx.lookup("lev_core") == "crates/core/src"

    def test_two_crates_claiming_one_lib_name_resolve_to_the_first_in_both_resolvers(
        self, tmp_path: Path
    ) -> None:
        from repowise.core.ingestion.call_language_strategies import LanguageStrategiesMixin

        _write_workspace(tmp_path, ["crates/a", "crates/b"])
        for member, package in (("crates/a", "a-pkg"), ("crates/b", "b-pkg")):
            (tmp_path / member / "src").mkdir(parents=True)
            (tmp_path / member / "src/lib.rs").write_text("pub mod engine;\n")
            (tmp_path / member / "Cargo.toml").write_text(
                f'[package]\nname = "{package}"\nversion = "0.1.0"\n\n[lib]\nname = "shared"\n'
            )
        paths = ["crates/a/src/lib.rs", "crates/b/src/lib.rs"]
        idx = get_or_build_cargo_workspace_index(_ctx(tmp_path, paths))
        assert idx is not None
        first = idx.lookup("shared")

        calls = object.__new__(LanguageStrategiesMixin)
        calls._cargo_index_built = False
        calls._repo_path = tmp_path
        calls._parsed_files = {p: None for p in paths}
        assert calls._rust_crate_source("shared", paths[0]) == first


class TestCargoWorkspaceGlobExpansion:
    def test_glob_member_pattern(self, tmp_path: Path) -> None:
        """Glob pattern members = ["crates/*"] should discover all crate directories."""
        _write_workspace(tmp_path, ["crates/*"])
        _write_member_crate(tmp_path, "crates/foo", "foo")
        _write_member_crate(tmp_path, "crates/bar", "bar-utils")
        ctx = _ctx(tmp_path, [
            "crates/foo/src/lib.rs",
            "crates/bar/src/lib.rs",
        ])
        idx = get_or_build_cargo_workspace_index(ctx)
        assert idx is not None
        assert idx.lookup("foo") == "crates/foo/src"
        assert idx.lookup("bar_utils") == "crates/bar/src"

    def test_exclude_pattern(self, tmp_path: Path) -> None:
        """Workspace exclude patterns should skip matching crates."""
        (tmp_path / "Cargo.toml").write_text(
            '[workspace]\nmembers = ["crates/*"]\nexclude = ["crates/ignored"]\n'
        )
        _write_member_crate(tmp_path, "crates/foo", "foo")
        _write_member_crate(tmp_path, "crates/ignored", "ignored")
        ctx = _ctx(tmp_path, [
            "crates/foo/src/lib.rs",
            "crates/ignored/src/lib.rs",
        ])
        idx = get_or_build_cargo_workspace_index(ctx)
        assert idx is not None
        assert idx.lookup("foo") == "crates/foo/src"
        assert idx.lookup("ignored") is None

    def test_root_member_dot(self, tmp_path: Path) -> None:
        """members = ["."] should index the root crate without crashing.

        Python 3.14+ rejects ``pathlib.Path.glob(".")`` with
        ``ValueError: Unacceptable pattern``. Cargo workspaces commonly
        declare ``"."`` as a member to include the root crate.
        """
        (tmp_path / "Cargo.toml").write_text(
            '[workspace]\nmembers = [".", "crates/foo"]\n'
            '[package]\nname = "root_crate"\nversion = "0.1.0"\n'
        )
        _write_member_crate(tmp_path, "crates/foo", "foo")
        (tmp_path / "src").mkdir(exist_ok=True)
        (tmp_path / "src" / "lib.rs").write_text("// root crate\n")
        ctx = _ctx(tmp_path, [
            "src/lib.rs",
            "crates/foo/src/lib.rs",
        ])
        idx = get_or_build_cargo_workspace_index(ctx)
        assert idx is not None
        assert idx.lookup("root_crate") == "src"
        assert idx.lookup("foo") == "crates/foo/src"

    def test_exclude_dot(self, tmp_path: Path) -> None:
        """exclude = ["."] should not crash (root pkg still indexed via [package])."""
        (tmp_path / "Cargo.toml").write_text(
            '[workspace]\nmembers = [".", "crates/foo"]\nexclude = ["."]\n'
            '[package]\nname = "root_crate"\nversion = "0.1.0"\n'
        )
        _write_member_crate(tmp_path, "crates/foo", "foo")
        (tmp_path / "src").mkdir(exist_ok=True)
        (tmp_path / "src" / "lib.rs").write_text("// root crate\n")
        ctx = _ctx(tmp_path, [
            "src/lib.rs",
            "crates/foo/src/lib.rs",
        ])
        idx = get_or_build_cargo_workspace_index(ctx)
        assert idx is not None
        assert idx.lookup("foo") == "crates/foo/src"


def test_rust_visibility_levels():
    from repowise.core.ingestion.extractors.visibility import rust_visibility
    assert rust_visibility("foo", ["pub"]) == "public"
    assert rust_visibility("foo", ["pub(crate)"]) == "internal"
    assert rust_visibility("foo", ["pub(super)"]) == "protected"
    assert rust_visibility("foo", ["pub(in crate::module)"]) == "protected"
    assert rust_visibility("foo", []) == "private"


class TestRustWorkspaceResolution:
    def test_use_sibling_crate_resolves_to_module_file(self, tmp_path: Path) -> None:
        _write_workspace(tmp_path, ["crates/foo", "crates/bar"])
        _write_member_crate(tmp_path, "crates/foo", "foo")
        _write_member_crate(tmp_path, "crates/bar", "bar")
        # Add a module under bar to import
        (tmp_path / "crates/bar/src/baz.rs").write_text("pub fn hello(){}")

        ctx = _ctx(tmp_path, [
            "crates/foo/src/lib.rs",
            "crates/foo/src/main.rs",
            "crates/bar/src/lib.rs",
            "crates/bar/src/baz.rs",
        ])
        ctx.parsed_files = {p: None for p in ctx.path_set}
        result = resolve_rust_import("bar::baz", "crates/foo/src/main.rs", ctx)
        assert result == "crates/bar/src/baz.rs"

    def test_use_sibling_crate_root_only(self, tmp_path: Path) -> None:
        _write_workspace(tmp_path, ["crates/foo", "crates/bar"])
        _write_member_crate(tmp_path, "crates/foo", "foo")
        _write_member_crate(tmp_path, "crates/bar", "bar")

        ctx = _ctx(tmp_path, [
            "crates/foo/src/lib.rs",
            "crates/foo/src/main.rs",
            "crates/bar/src/lib.rs",
        ])
        ctx.parsed_files = {p: None for p in ctx.path_set}
        result = resolve_rust_import("bar::SomeType", "crates/foo/src/main.rs", ctx)
        assert result == "crates/bar/src/lib.rs"

    def test_unknown_crate_falls_through_to_external(self, tmp_path: Path) -> None:
        _write_workspace(tmp_path, ["crates/foo"])
        _write_member_crate(tmp_path, "crates/foo", "foo")

        ctx = _ctx(tmp_path, ["crates/foo/src/lib.rs", "crates/foo/src/main.rs"])
        ctx.parsed_files = {p: None for p in ctx.path_set}
        result = resolve_rust_import("serde::Serialize", "crates/foo/src/main.rs", ctx)
        assert result is not None and result.startswith("external:")

    def test_root_crate_with_a_renamed_lib_resolves_its_own_use(self, tmp_path: Path) -> None:
        """Issue #5991's repro: a single-crate manifest whose binary uses its lib."""
        (tmp_path / "Cargo.toml").write_text(
            '[package]\nname = "lev-core"\nversion = "0.1.0"\n\n'
            '[lib]\nname = "leviathan"\npath = "src/lib.rs"\n'
        )
        (tmp_path / "src").mkdir()
        (tmp_path / "src/lib.rs").write_text("pub mod engine;\n")
        (tmp_path / "src/engine.rs").write_text("pub fn start() {}\n")
        (tmp_path / "src/main.rs").write_text("use leviathan::engine::start;\n")

        ctx = _ctx(tmp_path, ["src/lib.rs", "src/engine.rs", "src/main.rs"])
        ctx.parsed_files = {p: None for p in ctx.path_set}
        result = resolve_rust_import("leviathan::engine::start", "src/main.rs", ctx)
        assert result == "src/engine.rs"

    def test_member_crate_with_a_renamed_lib_resolves_from_a_sibling(
        self, tmp_path: Path
    ) -> None:
        _write_workspace(tmp_path, ["crates/app", "crates/core"])
        _write_member_crate(tmp_path, "crates/app", "app")
        core = tmp_path / "crates/core"
        (core / "src").mkdir(parents=True)
        (core / "src/lib.rs").write_text("pub mod engine;\n")
        (core / "src/engine.rs").write_text("pub fn start() {}\n")
        (core / "Cargo.toml").write_text(
            '[package]\nname = "lev-core"\nversion = "0.1.0"\n\n[lib]\nname = "leviathan"\n'
        )
        ctx = _ctx(tmp_path, [
            "crates/app/src/lib.rs",
            "crates/app/src/main.rs",
            "crates/core/src/lib.rs",
            "crates/core/src/engine.rs",
        ])
        ctx.parsed_files = {p: None for p in ctx.path_set}
        result = resolve_rust_import("leviathan::engine::start", "crates/app/src/main.rs", ctx)
        assert result == "crates/core/src/engine.rs"

    def test_no_workspace_unaffected(self, tmp_path: Path) -> None:
        # Single-crate Cargo.toml without [workspace] — existing path still wins
        ctx = _ctx(tmp_path, ["src/lib.rs", "src/main.rs"])
        ctx.parsed_files = {p: None for p in ctx.path_set}
        result = resolve_rust_import("serde::Serialize", "src/main.rs", ctx)
        assert result is not None and result.startswith("external:")


class TestAliasedAndBraceImports:
    def test_aliased_import_strips_as_suffix(self, tmp_path: Path) -> None:
        """``use typst_syntax as syntax`` should resolve the same as ``typst_syntax``."""
        _write_workspace(tmp_path, ["crates/typst", "crates/typst-syntax"])
        _write_member_crate(tmp_path, "crates/typst", "typst")
        _write_member_crate(tmp_path, "crates/typst-syntax", "typst-syntax")

        ctx = _ctx(tmp_path, [
            "crates/typst/src/lib.rs",
            "crates/typst-syntax/src/lib.rs",
        ])
        ctx.parsed_files = {p: None for p in ctx.path_set}

        # Aliased form should resolve to the same target as the bare form
        aliased = resolve_rust_import(
            "typst_syntax as syntax", "crates/typst/src/lib.rs", ctx
        )
        bare = resolve_rust_import(
            "typst_syntax", "crates/typst/src/lib.rs", ctx
        )
        assert aliased == bare
        assert aliased == "crates/typst-syntax/src/lib.rs"

    def test_brace_import_resolves_base_module(self, tmp_path: Path) -> None:
        """``use crate::diag::{A, B}`` should resolve to ``diag.rs``."""
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "lib.rs").write_text("// root\n")
        (tmp_path / "src" / "diag.rs").write_text("pub struct A; pub struct B;\n")

        ctx = _ctx(tmp_path, ["src/lib.rs", "src/diag.rs"])
        ctx.parsed_files = {p: None for p in ctx.path_set}

        result = resolve_rust_import("crate::diag::{A, B}", "src/lib.rs", ctx)
        assert result == "src/diag.rs"

    def test_brace_only_import_returns_none(self, tmp_path: Path) -> None:
        """``{A, B}`` (no base path) should return None gracefully without crashing."""
        ctx = _ctx(tmp_path, ["src/lib.rs"])
        ctx.parsed_files = {p: None for p in ctx.path_set}

        result = resolve_rust_import("{A, B}", "src/lib.rs", ctx)
        # After stripping the brace segment all parts are gone — None is correct.
        assert result is None


class TestSuperChainedResolution:
    def test_single_super(self, tmp_path: Path) -> None:
        (tmp_path / "a").mkdir(parents=True)
        (tmp_path / "a/b").mkdir(parents=True)
        (tmp_path / "a/foo.rs").write_text("pub fn hello(){}")
        ctx = _ctx(tmp_path, ["a/foo.rs", "a/b/bar.rs"])
        ctx.parsed_files = {p: None for p in ctx.path_set}
        result = resolve_rust_import("super::foo", "a/b/bar.rs", ctx)
        assert result == "a/foo.rs"

    def test_double_super(self, tmp_path: Path) -> None:
        (tmp_path / "a/b").mkdir(parents=True)
        (tmp_path / "foo.rs").write_text("pub fn hello(){}")
        ctx = _ctx(tmp_path, ["foo.rs", "a/b/deep.rs"])
        ctx.parsed_files = {p: None for p in ctx.path_set}
        result = resolve_rust_import("super::super::foo", "a/b/deep.rs", ctx)
        assert result == "foo.rs"

    def test_bare_super_returns_none(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, ["a/b/bar.rs"])
        ctx.parsed_files = {p: None for p in ctx.path_set}
        result = resolve_rust_import("super::super", "a/b/bar.rs", ctx)
        assert result is None


class TestCargoDependencyParsing:
    def test_dependencies_parsed(self, tmp_path: Path) -> None:
        (tmp_path / "Cargo.toml").write_text(
            '[workspace]\nmembers = ["crates/foo"]\n'
        )
        crate_dir = tmp_path / "crates" / "foo"
        crate_dir.mkdir(parents=True)
        (crate_dir / "Cargo.toml").write_text(
            '[package]\nname = "foo"\nversion = "0.1.0"\n\n'
            '[dependencies]\nserde = "1.0"\n\n'
            '[dependencies.bar]\npath = "../bar"\npackage = "bar-impl"\n'
        )
        (crate_dir / "src").mkdir()
        (crate_dir / "src" / "lib.rs").write_text("// root\n")
        ctx = _ctx(tmp_path, ["crates/foo/src/lib.rs"])
        idx = get_or_build_cargo_workspace_index(ctx)
        assert idx is not None
        # Find the "foo" crate
        foo = next(c for c in idx.crates if c.name == "foo")
        assert any(d.name == "serde" and not d.is_path for d in foo.dependencies)
        assert any(
            d.name == "bar" and d.is_path and d.package == "bar-impl"
            for d in foo.dependencies
        )

    def test_dev_dependencies_parsed(self, tmp_path: Path) -> None:
        (tmp_path / "Cargo.toml").write_text(
            '[workspace]\nmembers = ["crates/foo"]\n'
        )
        crate_dir = tmp_path / "crates" / "foo"
        crate_dir.mkdir(parents=True)
        (crate_dir / "Cargo.toml").write_text(
            '[package]\nname = "foo"\nversion = "0.1.0"\n\n'
            '[dev-dependencies]\ntokio = "1.0"\n'
        )
        (crate_dir / "src").mkdir()
        (crate_dir / "src" / "lib.rs").write_text("// root\n")
        ctx = _ctx(tmp_path, ["crates/foo/src/lib.rs"])
        idx = get_or_build_cargo_workspace_index(ctx)
        assert idx is not None
        foo = next(c for c in idx.crates if c.name == "foo")
        assert any(d.name == "tokio" for d in foo.dependencies)

    def test_workspace_dependencies(self, tmp_path: Path) -> None:
        (tmp_path / "Cargo.toml").write_text(
            '[workspace]\nmembers = []\n\n'
            '[workspace.dependencies]\nserde = "1.0"\n'
        )
        ctx = _ctx(tmp_path, [])
        idx = get_or_build_cargo_workspace_index(ctx)
        # No crates means None is returned (empty workspace)
        # We need at least one crate to get a non-None result
        assert idx is None

    def test_workspace_dependencies_with_member(self, tmp_path: Path) -> None:
        (tmp_path / "Cargo.toml").write_text(
            '[workspace]\nmembers = ["crates/foo"]\n\n'
            '[workspace.dependencies]\nserde = "1.0"\n'
        )
        crate_dir = tmp_path / "crates" / "foo"
        crate_dir.mkdir(parents=True)
        (crate_dir / "Cargo.toml").write_text(
            '[package]\nname = "foo"\nversion = "0.1.0"\n'
        )
        (crate_dir / "src").mkdir()
        (crate_dir / "src" / "lib.rs").write_text("// root\n")
        ctx = _ctx(tmp_path, ["crates/foo/src/lib.rs"])
        idx = get_or_build_cargo_workspace_index(ctx)
        assert idx is not None
        assert any(d.name == "serde" for d in idx.workspace_dependencies)


class TestFileToCrateMapping:
    def test_lookup_crate_for_file(self, tmp_path: Path) -> None:
        _write_workspace(tmp_path, ["crates/*"])
        _write_member_crate(tmp_path, "crates/foo", "foo")
        _write_member_crate(tmp_path, "crates/bar", "bar")
        ctx = _ctx(tmp_path, ["crates/foo/src/lib.rs", "crates/bar/src/lib.rs"])
        idx = get_or_build_cargo_workspace_index(ctx)
        assert idx is not None
        foo_crate = idx.lookup_crate_for_file("crates/foo/src/lib.rs")
        assert foo_crate is not None
        assert foo_crate.name == "foo"
        bar_crate = idx.lookup_crate_for_file("crates/bar/src/lib.rs")
        assert bar_crate is not None
        assert bar_crate.name == "bar"

    def test_lookup_nested_file(self, tmp_path: Path) -> None:
        _write_workspace(tmp_path, ["crates/*"])
        _write_member_crate(tmp_path, "crates/foo", "foo")
        ctx = _ctx(tmp_path, ["crates/foo/src/lib.rs", "crates/foo/src/utils/helper.rs"])
        idx = get_or_build_cargo_workspace_index(ctx)
        assert idx is not None
        crate = idx.lookup_crate_for_file("crates/foo/src/utils/helper.rs")
        assert crate is not None
        assert crate.name == "foo"

    def test_lookup_unknown_file(self, tmp_path: Path) -> None:
        _write_workspace(tmp_path, ["crates/*"])
        _write_member_crate(tmp_path, "crates/foo", "foo")
        ctx = _ctx(tmp_path, ["crates/foo/src/lib.rs"])
        idx = get_or_build_cargo_workspace_index(ctx)
        assert idx is not None
        assert idx.lookup_crate_for_file("unknown/path/file.rs") is None


class TestBareIdentifierProbesImporterDir:
    """Fix 2: single-segment bare identifiers (from ``mod foo;``) should probe
    the importer's directory before the crate root."""

    def test_mod_in_subdir_resolves_locally(self, tmp_path: Path) -> None:
        """``mod foo;`` in ``crates/typst/src/eval/mod.rs`` should find
        ``crates/typst/src/eval/foo.rs``, not ``crates/typst/src/foo.rs``."""
        (tmp_path / "crates/typst/src/eval").mkdir(parents=True)
        (tmp_path / "crates/typst/src/lib.rs").write_text("// root\n")
        (tmp_path / "crates/typst/src/eval/mod.rs").write_text("mod foo;\n")
        (tmp_path / "crates/typst/src/eval/foo.rs").write_text("pub fn run(){}\n")
        # Also create foo.rs at crate root so both candidates exist
        (tmp_path / "crates/typst/src/foo.rs").write_text("pub fn other(){}\n")

        ctx = _ctx(tmp_path, [
            "crates/typst/src/lib.rs",
            "crates/typst/src/eval/mod.rs",
            "crates/typst/src/eval/foo.rs",
            "crates/typst/src/foo.rs",
        ])
        ctx.parsed_files = {p: None for p in ctx.path_set}
        result = resolve_rust_import("foo", "crates/typst/src/eval/mod.rs", ctx)
        assert result == "crates/typst/src/eval/foo.rs"

    def test_mod_in_crate_root_still_works(self, tmp_path: Path) -> None:
        """``mod foo;`` in ``crates/typst/src/lib.rs`` should find
        ``crates/typst/src/foo.rs``."""
        (tmp_path / "crates/typst/src").mkdir(parents=True)
        (tmp_path / "crates/typst/src/lib.rs").write_text("mod foo;\n")
        (tmp_path / "crates/typst/src/foo.rs").write_text("pub fn hello(){}\n")

        ctx = _ctx(tmp_path, [
            "crates/typst/src/lib.rs",
            "crates/typst/src/foo.rs",
        ])
        ctx.parsed_files = {p: None for p in ctx.path_set}
        result = resolve_rust_import("foo", "crates/typst/src/lib.rs", ctx)
        assert result == "crates/typst/src/foo.rs"

    def test_mod_resolves_to_mod_rs_variant(self, tmp_path: Path) -> None:
        """``mod foo;`` should also match ``foo/mod.rs``."""
        (tmp_path / "src/foo").mkdir(parents=True)
        (tmp_path / "src/lib.rs").write_text("mod foo;\n")
        (tmp_path / "src/foo/mod.rs").write_text("pub fn hello(){}\n")

        ctx = _ctx(tmp_path, [
            "src/lib.rs",
            "src/foo/mod.rs",
        ])
        ctx.parsed_files = {p: None for p in ctx.path_set}
        result = resolve_rust_import("foo", "src/lib.rs", ctx)
        assert result == "src/foo/mod.rs"


class TestPathAttributeResolution:
    """Fix 3: ``#[path = "custom.rs"] mod foo;`` should resolve the path
    relative to the importer's directory."""

    def test_rs_suffix_resolves_relative_to_importer(self, tmp_path: Path) -> None:
        (tmp_path / "crates/foo/src").mkdir(parents=True)
        (tmp_path / "crates/foo/src/lib.rs").write_text("// root\n")
        (tmp_path / "crates/foo/src/custom.rs").write_text("pub fn hello(){}\n")

        ctx = _ctx(tmp_path, [
            "crates/foo/src/lib.rs",
            "crates/foo/src/custom.rs",
        ])
        ctx.parsed_files = {p: None for p in ctx.path_set}
        result = resolve_rust_import("custom.rs", "crates/foo/src/lib.rs", ctx)
        assert result == "crates/foo/src/custom.rs"

    def test_rs_suffix_nonexistent_returns_none(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, ["src/lib.rs"])
        ctx.parsed_files = {p: None for p in ctx.path_set}
        result = resolve_rust_import("nonexistent.rs", "src/lib.rs", ctx)
        assert result is None

    def test_rs_suffix_in_subdir(self, tmp_path: Path) -> None:
        """Path attribute from a file in a subdirectory."""
        (tmp_path / "src/sub").mkdir(parents=True)
        (tmp_path / "src/lib.rs").write_text("// root\n")
        (tmp_path / "src/sub/mod.rs").write_text("// mod\n")
        (tmp_path / "src/sub/impl_file.rs").write_text("pub fn run(){}\n")

        ctx = _ctx(tmp_path, [
            "src/lib.rs",
            "src/sub/mod.rs",
            "src/sub/impl_file.rs",
        ])
        ctx.parsed_files = {p: None for p in ctx.path_set}
        result = resolve_rust_import("impl_file.rs", "src/sub/mod.rs", ctx)
        assert result == "src/sub/impl_file.rs"


class TestTrailingUnderscoreFallback:
    """#[path]-renamed modules use trailing-underscore names (e.g. ``export_``)
    backed by files without the underscore (e.g. ``export.rs``)."""

    def test_self_import_with_trailing_underscore(self, tmp_path: Path) -> None:
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "lib.rs").write_text("// root\n")
        (tmp_path / "src" / "export.rs").write_text("pub struct BundleOptions;\n")

        ctx = _ctx(tmp_path, ["src/lib.rs", "src/export.rs"])
        ctx.parsed_files = {p: None for p in ctx.path_set}
        result = resolve_rust_import("self::export_", "src/lib.rs", ctx)
        assert result == "src/export.rs"

    def test_crate_import_with_trailing_underscore(self, tmp_path: Path) -> None:
        (tmp_path / "src/model").mkdir(parents=True)
        (tmp_path / "src" / "lib.rs").write_text("// root\n")
        (tmp_path / "src/model" / "enum.rs").write_text("pub enum MyEnum {}\n")

        ctx = _ctx(tmp_path, ["src/lib.rs", "src/model/enum.rs"])
        ctx.parsed_files = {p: None for p in ctx.path_set}
        result = resolve_rust_import("crate::model::enum_", "src/lib.rs", ctx)
        assert result == "src/model/enum.rs"

    def test_no_false_positive_on_regular_module(self, tmp_path: Path) -> None:
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "lib.rs").write_text("// root\n")
        (tmp_path / "src" / "my_module.rs").write_text("pub fn hello(){}\n")

        ctx = _ctx(tmp_path, ["src/lib.rs", "src/my_module.rs"])
        ctx.parsed_files = {p: None for p in ctx.path_set}
        result = resolve_rust_import("crate::my_module", "src/lib.rs", ctx)
        assert result == "src/my_module.rs"

    def test_trailing_underscore_with_mod_rs(self, tmp_path: Path) -> None:
        (tmp_path / "src/export").mkdir(parents=True)
        (tmp_path / "src" / "lib.rs").write_text("// root\n")
        (tmp_path / "src/export" / "mod.rs").write_text("pub fn run(){}\n")

        ctx = _ctx(tmp_path, ["src/lib.rs", "src/export/mod.rs"])
        ctx.parsed_files = {p: None for p in ctx.path_set}
        result = resolve_rust_import("self::export_", "src/lib.rs", ctx)
        assert result == "src/export/mod.rs"

    def test_brace_import_with_trailing_underscore(self, tmp_path: Path) -> None:
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "lib.rs").write_text("// root\n")
        (tmp_path / "src" / "export.rs").write_text("pub struct BundleOptions;\n")

        ctx = _ctx(tmp_path, ["src/lib.rs", "src/export.rs"])
        ctx.parsed_files = {p: None for p in ctx.path_set}
        result = resolve_rust_import(
            "self::export_::{BundleOptions, export}", "src/lib.rs", ctx
        )
        assert result == "src/export.rs"


class TestWorkspaceDepInheritance:
    """Cargo 1.64+ ``{ workspace = true }`` dependency inheritance."""

    def test_member_inherits_workspace_dep(self, tmp_path: Path) -> None:
        (tmp_path / "Cargo.toml").write_text(
            '[workspace]\nmembers = ["crates/foo"]\n\n'
            '[workspace.dependencies]\n'
            'bar = { path = "../bar", package = "bar-impl" }\n'
        )
        crate_dir = tmp_path / "crates" / "foo"
        crate_dir.mkdir(parents=True)
        (crate_dir / "Cargo.toml").write_text(
            '[package]\nname = "foo"\nversion = "0.1.0"\n\n'
            '[dependencies]\nbar = { workspace = true }\n'
        )
        (crate_dir / "src").mkdir()
        (crate_dir / "src" / "lib.rs").write_text("// root\n")
        ctx = _ctx(tmp_path, ["crates/foo/src/lib.rs"])
        idx = get_or_build_cargo_workspace_index(ctx)
        assert idx is not None
        foo = next(c for c in idx.crates if c.name == "foo")
        assert any(
            d.name == "bar" and d.is_path and d.package == "bar-impl"
            for d in foo.dependencies
        )

    def test_member_inherits_simple_version(self, tmp_path: Path) -> None:
        (tmp_path / "Cargo.toml").write_text(
            '[workspace]\nmembers = ["crates/foo"]\n\n'
            '[workspace.dependencies]\nserde = "1.0"\n'
        )
        crate_dir = tmp_path / "crates" / "foo"
        crate_dir.mkdir(parents=True)
        (crate_dir / "Cargo.toml").write_text(
            '[package]\nname = "foo"\nversion = "0.1.0"\n\n'
            '[dependencies]\nserde = { workspace = true }\n'
        )
        (crate_dir / "src").mkdir()
        (crate_dir / "src" / "lib.rs").write_text("// root\n")
        ctx = _ctx(tmp_path, ["crates/foo/src/lib.rs"])
        idx = get_or_build_cargo_workspace_index(ctx)
        assert idx is not None
        foo = next(c for c in idx.crates if c.name == "foo")
        assert any(d.name == "serde" and not d.is_path for d in foo.dependencies)


class TestBinTargetDiscovery:
    """``[[bin]]`` section parsing in Cargo.toml."""

    def test_bin_paths_parsed(self, tmp_path: Path) -> None:
        (tmp_path / "Cargo.toml").write_text(
            '[workspace]\nmembers = ["crates/foo"]\n'
        )
        crate_dir = tmp_path / "crates" / "foo"
        crate_dir.mkdir(parents=True)
        (crate_dir / "Cargo.toml").write_text(
            '[package]\nname = "foo"\nversion = "0.1.0"\n\n'
            '[[bin]]\nname = "cli"\npath = "src/bin/cli.rs"\n\n'
            '[[bin]]\nname = "server"\npath = "src/bin/server.rs"\n'
        )
        (crate_dir / "src").mkdir()
        (crate_dir / "src" / "lib.rs").write_text("// root\n")
        ctx = _ctx(tmp_path, ["crates/foo/src/lib.rs"])
        idx = get_or_build_cargo_workspace_index(ctx)
        assert idx is not None
        foo = next(c for c in idx.crates if c.name == "foo")
        assert "crates/foo/src/bin/cli.rs" in foo.bin_paths
        assert "crates/foo/src/bin/server.rs" in foo.bin_paths

    def test_no_bin_section(self, tmp_path: Path) -> None:
        _write_workspace(tmp_path, ["crates/foo"])
        _write_member_crate(tmp_path, "crates/foo", "foo")
        ctx = _ctx(tmp_path, ["crates/foo/src/lib.rs"])
        idx = get_or_build_cargo_workspace_index(ctx)
        assert idx is not None
        foo = next(c for c in idx.crates if c.name == "foo")
        assert foo.bin_paths == ()


def _parsed_with_imports(
    import_specs: list[tuple[str, bool, list[str]]], declares: tuple[tuple[str, ...], ...] = ()
):
    """Fake ParsedFile carrying Import-shaped objects (module_path, is_reexport, names)
    and the ``(kind, name)`` symbols it *declares*, public unless a visibility follows."""
    from types import SimpleNamespace

    return SimpleNamespace(
        symbols=[
            SimpleNamespace(
                kind=kind, name=name, parent_name=None, visibility=(*visibility, "public")[0]
            )
            for kind, name, *visibility in declares
        ],
        imports=[
            SimpleNamespace(module_path=mp, is_reexport=rx, imported_names=names)
            for mp, rx, names in import_specs
        ]
    )


class TestPubUseReexportFollowing:
    def test_prelude_pattern_within_crate(self, tmp_path: Path) -> None:
        # lib.rs: pub use crate::engine::Engine; app.rs: use crate::Engine
        paths = ["src/lib.rs", "src/engine.rs", "src/app.rs"]
        ctx = _ctx(tmp_path, paths)
        ctx.parsed_files = {
            "src/lib.rs": _parsed_with_imports(
                [("crate::engine::Engine", True, ["Engine"])]
            ),
            "src/engine.rs": _parsed_with_imports([]),
            "src/app.rs": _parsed_with_imports([]),
        }
        got = resolve_rust_import("crate::Engine", "src/app.rs", ctx)
        assert got == "src/engine.rs"

    def test_workspace_cross_crate_reexport(self, tmp_path: Path) -> None:
        _write_workspace(tmp_path, ["crates/core", "crates/app"])
        _write_member_crate(tmp_path, "crates/core", "my_core")
        _write_member_crate(tmp_path, "crates/app", "my_app")
        paths = [
            "crates/core/src/lib.rs",
            "crates/core/src/store.rs",
            "crates/app/src/lib.rs",
            "crates/app/src/main.rs",
        ]
        ctx = _ctx(tmp_path, paths)
        ctx.parsed_files = {
            "crates/core/src/lib.rs": _parsed_with_imports(
                [("crate::store::Store", True, ["Store"])]
            ),
            "crates/core/src/store.rs": _parsed_with_imports([]),
            "crates/app/src/lib.rs": _parsed_with_imports([]),
            "crates/app/src/main.rs": _parsed_with_imports([]),
        }
        got = resolve_rust_import("my_core::Store", "crates/app/src/main.rs", ctx)
        assert got == "crates/core/src/store.rs"

    def test_a_reexported_package_leaves_no_node_behind(self, tmp_path: Path) -> None:
        # lib.rs: pub use http; app.rs: use my_core::http::Uri
        _write_workspace(tmp_path, ["crates/core", "crates/app"])
        _write_member_crate(tmp_path, "crates/core", "my_core")
        _write_member_crate(tmp_path, "crates/app", "my_app")
        ctx = _ctx(tmp_path, ["crates/core/src/lib.rs", "crates/app/src/lib.rs"])
        ctx.parsed_files = {
            "crates/core/src/lib.rs": _parsed_with_imports([("http", True, ["http"])]),
            "crates/app/src/lib.rs": _parsed_with_imports([]),
        }
        got = resolve_rust_import("my_core::http::Uri", "crates/app/src/lib.rs", ctx)
        assert got == "crates/core/src/lib.rs"
        assert not ctx.graph.nodes

    def test_brace_group_reexport(self, tmp_path: Path) -> None:
        paths = ["src/lib.rs", "src/types.rs", "src/app.rs"]
        ctx = _ctx(tmp_path, paths)
        ctx.parsed_files = {
            "src/lib.rs": _parsed_with_imports(
                [("crate::types::{Foo, Bar}", True, ["Foo", "Bar"])]
            ),
            "src/types.rs": _parsed_with_imports([]),
            "src/app.rs": _parsed_with_imports([]),
        }
        got = resolve_rust_import("crate::Bar", "src/app.rs", ctx)
        assert got == "src/types.rs"

    def test_glob_reexport(self, tmp_path: Path) -> None:
        paths = ["src/lib.rs", "src/prelude.rs", "src/app.rs"]
        ctx = _ctx(tmp_path, paths)
        ctx.parsed_files = {
            "src/lib.rs": _parsed_with_imports([("crate::prelude::*", True, ["*"])]),
            "src/prelude.rs": _parsed_with_imports([]),
            "src/app.rs": _parsed_with_imports([]),
        }
        got = resolve_rust_import("crate::Anything", "src/app.rs", ctx)
        assert got == "src/prelude.rs"

    @staticmethod
    def _two_globs(tmp_path: Path, root=(), ci=(), prepare=(), prepare_uses=()) -> str | None:
        """What ``crate::Prepare`` is when ``main.rs`` globs ``ci`` and then ``prepare``."""
        ctx = _ctx(tmp_path, ["src/main.rs", "src/ci.rs", "src/prepare.rs", "src/test.rs"])
        globs = [("ci::*", True, ["*"]), ("prepare::*", True, ["*"])]
        ctx.parsed_files = {
            "src/main.rs": _parsed_with_imports(globs, root),
            "src/ci.rs": _parsed_with_imports([], ci),
            "src/prepare.rs": _parsed_with_imports(list(prepare_uses), prepare),
            "src/test.rs": _parsed_with_imports([]),
        }
        return resolve_rust_import("crate::Prepare", "src/test.rs", ctx)

    def test_of_two_globs_the_module_declaring_the_name_is_taken(self, tmp_path: Path) -> None:
        got = self._two_globs(tmp_path, ci=[("struct", "CI")], prepare=[("trait", "Prepare")])
        assert got == "src/prepare.rs"

    def test_an_impl_of_the_name_does_not_declare_it(self, tmp_path: Path) -> None:
        got = self._two_globs(tmp_path, ci=[("impl", "Prepare")], prepare=[("trait", "Prepare")])
        assert got == "src/prepare.rs"

    def test_a_globbed_module_can_reexport_the_name(self, tmp_path: Path) -> None:
        got = self._two_globs(tmp_path, prepare_uses=[("inner::Prepare", True, ["Prepare"])])
        assert got == "src/prepare.rs"

    def test_a_glob_brings_no_private_item(self, tmp_path: Path) -> None:
        got = self._two_globs(
            tmp_path, ci=[("struct", "Prepare", "private")], prepare=[("trait", "Prepare")]
        )
        assert got == "src/prepare.rs"

    def test_a_name_no_glob_is_known_to_hold_goes_to_the_root(self, tmp_path: Path) -> None:
        assert self._two_globs(tmp_path) == "src/main.rs"

    def test_a_glob_of_another_crate_may_hold_the_name(self, tmp_path: Path) -> None:
        # lib.rs: pub use rects::*; pub use glam::*; the module declares no Vec3.
        ctx = _ctx(tmp_path, ["src/lib.rs", "src/rects.rs", "src/app.rs"])
        ctx.parsed_files = {
            "src/lib.rs": _parsed_with_imports([("rects::*", True, ["*"]), ("glam::*", True, ["*"])]),
            "src/rects.rs": _parsed_with_imports([], (("struct", "Rect"),)),
            "src/app.rs": _parsed_with_imports([]),
        }
        assert resolve_rust_import("crate::Vec3", "src/app.rs", ctx) == "src/lib.rs"
        assert resolve_rust_import("crate::Rect", "src/app.rs", ctx) == "src/rects.rs"

    @pytest.mark.parametrize("glob", ["self::*", "crate::*"])
    def test_a_glob_of_the_root_itself_is_not_another_crate(
        self, tmp_path: Path, glob: str
    ) -> None:
        # lib.rs: pub use a::*; pub mod prelude { pub use super::*; }
        ctx = _ctx(tmp_path, ["src/lib.rs", "src/a.rs", "src/app.rs"])
        ctx.parsed_files = {
            "src/lib.rs": _parsed_with_imports([("a::*", True, ["*"]), (glob, True, ["*"])]),
            "src/a.rs": _parsed_with_imports([]),
            "src/app.rs": _parsed_with_imports([]),
        }
        assert resolve_rust_import("crate::Made", "src/app.rs", ctx) == "src/a.rs"

    def test_fields_and_variants_are_not_items(self) -> None:
        source = (
            "pub struct App { pub spawn: bool }\n"
            "pub enum Kind { Run { stop: u8 }, Idle }\n"
            "pub fn start() {}\npub const LIMIT: u8 = 1;\npub static NAME: u8 = 1;\n"
        )
        info = FileInfo(
            path="src/lib.rs",
            abs_path="/repo/src/lib.rs",
            language="rust",
            size_bytes=len(source),
            git_hash="",
            last_modified=datetime.now(),
            is_test=False,
            is_config=False,
            is_api_contract=False,
            is_entry_point=False,
        )
        parsed = ASTParser().parse_file(info, source.encode())
        names = ("App", "spawn", "Kind", "Run", "stop", "Idle", "start", "LIMIT", "NAME")
        assert [n for n in names if _items(parsed, n)] == ["App", "Kind", "start", "LIMIT", "NAME"]

    def test_a_reexport_of_the_root_itself_is_passed_over(self, tmp_path: Path) -> None:
        # lib.rs: pub use shader::*; pub mod prelude { pub use crate::Shader; }
        ctx = _ctx(tmp_path, ["src/lib.rs", "src/shader.rs", "src/app.rs"])
        root = [("crate::Shader", True, ["Shader"]), ("shader::*", True, ["*"])]
        ctx.parsed_files = {
            "src/lib.rs": _parsed_with_imports(root),
            "src/shader.rs": _parsed_with_imports([], (("struct", "Shader"),)),
            "src/app.rs": _parsed_with_imports([]),
        }
        assert resolve_rust_import("crate::Shader", "src/app.rs", ctx) == "src/shader.rs"

    def test_a_glob_of_the_root_names_the_root(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, ["src/lib.rs", "src/a.rs", "src/app.rs"])
        ctx.parsed_files = {
            "src/lib.rs": _parsed_with_imports([("a::*", True, ["*"])]),
            **{p: _parsed_with_imports([]) for p in ("src/a.rs", "src/app.rs")},
        }
        assert resolve_rust_import("crate::*", "src/app.rs", ctx) == "src/lib.rs"

    def test_an_item_of_the_root_hides_a_globbed_one(self, tmp_path: Path) -> None:
        got = self._two_globs(
            tmp_path, root=[("struct", "Prepare")], prepare=[("trait", "Prepare")]
        )
        assert got == "src/main.rs"

    def test_a_reexport_by_name_comes_before_an_earlier_glob(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, ["src/lib.rs", "src/a.rs", "src/b.rs", "src/app.rs"])
        root = [("a::*", True, ["*"]), ("b::Item", True, ["Item"])]
        ctx.parsed_files = {
            "src/lib.rs": _parsed_with_imports(root),
            **{p: _parsed_with_imports([]) for p in ("src/a.rs", "src/b.rs", "src/app.rs")},
        }
        assert resolve_rust_import("crate::Item", "src/app.rs", ctx) == "src/b.rs"

    def test_non_reexport_use_not_followed(self, tmp_path: Path) -> None:
        # A plain (non-pub) use in lib.rs is not part of the crate's API: the
        # name binds to the root file that holds the `use`, never past it.
        paths = ["src/lib.rs", "src/engine.rs", "src/app.rs"]
        ctx = _ctx(tmp_path, paths)
        ctx.parsed_files = {
            "src/lib.rs": _parsed_with_imports(
                [("crate::engine::Engine", False, ["Engine"])]
            ),
            "src/engine.rs": _parsed_with_imports([]),
            "src/app.rs": _parsed_with_imports([]),
        }
        got = resolve_rust_import("crate::Engine", "src/app.rs", ctx)
        assert got == "src/lib.rs"

    def test_reexport_cycle_does_not_recurse(self, tmp_path: Path) -> None:
        # lib.rs re-exporting an unresolvable name through itself must
        # terminate (depth cap), not recurse.
        paths = ["src/lib.rs", "src/app.rs"]
        ctx = _ctx(tmp_path, paths)
        ctx.parsed_files = {
            "src/lib.rs": _parsed_with_imports([("crate::Ghost", True, ["Ghost"])]),
            "src/app.rs": _parsed_with_imports([]),
        }
        got = resolve_rust_import("crate::Ghost", "src/app.rs", ctx)
        assert got == "src/lib.rs"

    def test_an_item_the_crate_root_declares(self, tmp_path: Path) -> None:
        # `use crate::Item` names an item lib.rs declares itself.
        paths = ["src/lib.rs", "src/app.rs"]
        ctx = _ctx(tmp_path, paths)
        ctx.parsed_files = {p: _parsed_with_imports([]) for p in paths}
        assert resolve_rust_import("crate::Item", "src/app.rs", ctx) == "src/lib.rs"

    def test_a_binary_crate_root(self, tmp_path: Path) -> None:
        paths = ["src/main.rs", "src/app.rs"]
        ctx = _ctx(tmp_path, paths)
        ctx.parsed_files = {p: _parsed_with_imports([]) for p in paths}
        assert resolve_rust_import("crate::Item", "src/app.rs", ctx) == "src/main.rs"

    def test_a_missing_module_path_stays_unresolved(self, tmp_path: Path) -> None:
        # Only a single segment after `crate::` can be a root item.
        paths = ["src/lib.rs", "src/app.rs"]
        ctx = _ctx(tmp_path, paths)
        ctx.parsed_files = {p: _parsed_with_imports([]) for p in paths}
        assert resolve_rust_import("crate::missing::Item", "src/app.rs", ctx) is None

    def test_crate_root_file_returns_none_without_lib_or_main(self) -> None:
        # _crate_root_file returns None when a crate has neither lib.rs nor main.rs
        assert _crate_root_file("crates/bar/src", {"crates/bar/src/bin/tool.rs"}) is None

    def test_crate_root_item_stays_unresolved_without_root_file(
        self, tmp_path: Path
    ) -> None:
        # When a crate has no root file (e.g. only src/util.rs), `use crate::Thing` stays unresolved
        paths = ["src/util.rs"]
        ctx = _ctx(tmp_path, paths)
        ctx.parsed_files = {p: _parsed_with_imports([]) for p in paths}
        assert resolve_rust_import("crate::Thing", "src/util.rs", ctx) is None

    def test_sibling_crate_without_root_file_falls_back_to_external(
        self, tmp_path: Path
    ) -> None:
        # Sibling workspace crate has only src/bin/tool.rs (no lib.rs/main.rs root)
        _write_workspace(tmp_path, ["crates/foo", "crates/bar"])
        _write_member_crate(tmp_path, "crates/foo", "foo")
        bar_dir = tmp_path / "crates/bar"
        bar_dir.mkdir(parents=True, exist_ok=True)
        (bar_dir / "Cargo.toml").write_text(
            '[package]\nname = "bar"\nversion = "0.1.0"\n'
        )
        bar_src_bin = bar_dir / "src" / "bin"
        bar_src_bin.mkdir(parents=True, exist_ok=True)
        (bar_src_bin / "tool.rs").write_text("// tool\n")

        paths = ["crates/foo/src/main.rs", "crates/bar/src/bin/tool.rs"]
        ctx = _ctx(tmp_path, paths)
        ctx.parsed_files = {p: _parsed_with_imports([]) for p in paths}
        assert (
            resolve_rust_import("bar::SomeType", "crates/foo/src/main.rs", ctx)
            == "external:bar::SomeType"
        )

    def test_submodule_of_reexported_module(self, tmp_path: Path) -> None:
        # THE control for carrying the path tail. lib.rs re-exports the module
        # `domain`; the import names a SUBMODULE of it. Matching only the first
        # segment resolves to domain.rs -- the parent -- and every symbol the
        # importer then calls binds against the wrong file.
        paths = [
            "src/lib.rs",
            "src/outer.rs",
            "src/outer/domain.rs",
            "src/outer/domain/inner.rs",
            "src/app.rs",
        ]
        ctx = _ctx(tmp_path, paths)
        ctx.parsed_files = {
            "src/lib.rs": _parsed_with_imports(
                [("crate::outer::{domain}", True, ["domain"])]
            ),
            "src/outer.rs": _parsed_with_imports([]),
            "src/outer/domain.rs": _parsed_with_imports([]),
            "src/outer/domain/inner.rs": _parsed_with_imports([]),
            "src/app.rs": _parsed_with_imports([]),
        }
        got = resolve_rust_import("crate::domain::inner::Thing", "src/app.rs", ctx)
        assert got == "src/outer/domain/inner.rs"

    def test_type_under_reexported_module_falls_back_to_module(
        self, tmp_path: Path
    ) -> None:
        # Same shape, but the tail names a TYPE rather than a submodule. There
        # is no inner file to find, so probing must walk back down to the
        # module file. This is what makes carrying the tail safe.
        paths = ["src/lib.rs", "src/outer.rs", "src/outer/domain.rs", "src/app.rs"]
        ctx = _ctx(tmp_path, paths)
        ctx.parsed_files = {
            "src/lib.rs": _parsed_with_imports(
                [("crate::outer::{domain}", True, ["domain"])]
            ),
            "src/outer.rs": _parsed_with_imports([]),
            "src/outer/domain.rs": _parsed_with_imports([]),
            "src/app.rs": _parsed_with_imports([]),
        }
        got = resolve_rust_import("crate::domain::Thing", "src/app.rs", ctx)
        assert got == "src/outer/domain.rs"

    def test_direct_reexport_carries_submodule_tail(self, tmp_path: Path) -> None:
        # The single-name branch, not the brace group: `pub use crate::a::b`
        # re-exports module `b`, and the import reaches through it.
        paths = ["src/lib.rs", "src/a.rs", "src/a/b.rs", "src/a/b/c.rs", "src/app.rs"]
        ctx = _ctx(tmp_path, paths)
        ctx.parsed_files = {
            "src/lib.rs": _parsed_with_imports([("crate::a::b", True, ["b"])]),
            "src/a.rs": _parsed_with_imports([]),
            "src/a/b.rs": _parsed_with_imports([]),
            "src/a/b/c.rs": _parsed_with_imports([]),
            "src/app.rs": _parsed_with_imports([]),
        }
        got = resolve_rust_import("crate::b::c::Thing", "src/app.rs", ctx)
        assert got == "src/a/b/c.rs"

    def test_glob_reexport_still_resolves_to_the_globbed_module(
        self, tmp_path: Path
    ) -> None:
        # A glob re-export names no member, so the matched segment is a member
        # of the globbed module rather than a path segment. Neither it nor the
        # tail is appended, and a multi-segment import still lands on the
        # module itself.
        paths = ["src/lib.rs", "src/prelude.rs", "src/app.rs"]
        ctx = _ctx(tmp_path, paths)
        ctx.parsed_files = {
            "src/lib.rs": _parsed_with_imports([("crate::prelude::*", True, ["*"])]),
            "src/prelude.rs": _parsed_with_imports([]),
            "src/app.rs": _parsed_with_imports([]),
        }
        got = resolve_rust_import("crate::Anything::deeper", "src/app.rs", ctx)
        assert got == "src/prelude.rs"

    def test_renamed_reexport_carries_tail_without_the_alias(
        self, tmp_path: Path
    ) -> None:
        # `pub use crate::a::b as c` puts the ALIAS in imported_names, and an
        # alias is another name for the module rather than a segment beneath
        # it. Appending it would probe a path nobody wrote.
        paths = ["src/lib.rs", "src/a.rs", "src/a/b.rs", "src/a/b/inner.rs", "src/app.rs"]
        ctx = _ctx(tmp_path, paths)
        ctx.parsed_files = {
            "src/lib.rs": _parsed_with_imports([("crate::a::b as c", True, ["c"])]),
            "src/a.rs": _parsed_with_imports([]),
            "src/a/b.rs": _parsed_with_imports([]),
            "src/a/b/inner.rs": _parsed_with_imports([]),
            "src/app.rs": _parsed_with_imports([]),
        }
        got = resolve_rust_import("crate::c::inner::Thing", "src/app.rs", ctx)
        assert got == "src/a/b/inner.rs"


class TestCargoCrateTypes:
    @pytest.mark.parametrize(
        ("lib", "expected"),
        [
            ('crate-type = ["staticlib", "rlib"]', ("staticlib", "rlib")),
            ('crate_type = ["cdylib"]', ("cdylib",)),
            ('crate-type = "staticlib"', ()),
            ('name = "x"', ()),
        ],
    )
    def test_the_crate_types_are_read(
        self, tmp_path: Path, lib: str, expected: tuple[str, ...]
    ) -> None:
        (tmp_path / "Cargo.toml").write_text(f'[package]\nname = "x"\n[lib]\n{lib}\n')
        idx = get_or_build_cargo_workspace_index(_ctx(tmp_path, ["src/lib.rs"]))
        assert idx is not None
        assert [c.crate_types for c in idx.crates] == [expected]

    @pytest.mark.parametrize(
        ("kind", "kept"), [("staticlib", True), ("cdylib", True), ("rlib", False)]
    )
    def test_a_standalone_foreign_library_beside_a_root_manifest_is_kept(
        self, tmp_path: Path, kind: str, kept: bool
    ) -> None:
        (tmp_path / "Cargo.toml").write_text('[package]\nname = "app"\n')
        _write_member_crate(tmp_path, "ffi", "app-ffi")
        with (tmp_path / "ffi/Cargo.toml").open("a") as manifest:
            manifest.write(f'[lib]\ncrate-type = ["{kind}"]\n')
        idx = get_or_build_cargo_workspace_index(
            _ctx(tmp_path, ["src/lib.rs", "ffi/src/lib.rs"])
        )
        assert idx is not None
        assert ("app-ffi" in {c.name for c in idx.crates}) is kept
