"""Non-callable symbols (``module`` and ``property``) must never be call targets.

Regression tests for issue #1886: ``_NON_CALLABLE_KINDS`` includes ``module``
alongside ``property``, and every resolution tier (``same_file``,
``import_scoped``, ``import_merged``, ``global_unique``, ``module_alias``,
``crate_root``) refuses non-callable targets without silently falling through
to an unrelated same-named symbol.
"""

from __future__ import annotations

from pathlib import Path

from repowise.core.ingestion.call_resolver import CallResolver
from repowise.core.ingestion.models import ParsedFile
from tests.unit.ingestion.test_bare_name_index_kinds import _edges_with_imports, _kinds, _parse_all


def _resolved(
    parsed: dict[str, ParsedFile],
    tmp_path: Path,
    import_targets: dict[str, set[str]],
) -> list[tuple[str, str, str]]:
    return _edges_with_imports(parsed, tmp_path, import_targets)


class TestRustModuleIsNotCallable:
    def test_repro_use_crate_warn_does_not_resolve_to_module(self, tmp_path: Path) -> None:
        """Issue #1886 repro: ``warn!(...)`` must not resolve to ``pub mod warn;``."""
        (tmp_path / "Cargo.toml").write_text('[package]\nname = "demo"\n')
        parsed = _parse_all(
            tmp_path,
            {
                "src/lib.rs": ("rust", "pub mod warn;\n"),
                "src/warn/mod.rs": ("rust", "pub fn helper() {}\n"),
                "src/user.rs": (
                    "rust",
                    'use crate::warn;\n\nfn run() {\n    warn!("something happened");\n}\n',
                ),
            },
        )
        assert _kinds(parsed, "warn") == {"module"}
        parsed["src/user.rs"].imports[0].resolved_file = "src/warn/mod.rs"
        edges = _resolved(
            parsed,
            tmp_path,
            {"src/lib.rs": set(), "src/warn/mod.rs": set(), "src/user.rs": {"src/warn/mod.rs"}},
        )
        assert not [e for e in edges if e[1] == "src/lib.rs::warn"]

    def test_control_ordinary_calls_and_module_path_calls_still_resolve(
        self, tmp_path: Path
    ) -> None:
        """Control: ``warn::helper()`` and ``helper()`` still resolve normally."""
        (tmp_path / "Cargo.toml").write_text('[package]\nname = "demo"\n')
        parsed = _parse_all(
            tmp_path,
            {
                "src/lib.rs": ("rust", "pub mod warn;\n"),
                "src/warn/mod.rs": ("rust", "pub fn helper() {}\n"),
                "src/user.rs": (
                    "rust",
                    "use crate::warn;\n\n"
                    "fn run() {\n"
                    '    warn!("something happened");\n'
                    "    warn::helper();\n"
                    "    helper();\n"
                    "}\n",
                ),
            },
        )
        parsed["src/user.rs"].imports[0].resolved_file = "src/warn/mod.rs"
        edges = _resolved(
            parsed,
            tmp_path,
            {"src/lib.rs": set(), "src/warn/mod.rs": set(), "src/user.rs": {"src/warn/mod.rs"}},
        )
        assert ("src/user.rs::run", "src/warn/mod.rs::helper", "module_alias") in edges
        assert ("src/user.rs::run", "src/warn/mod.rs::helper", "global_unique") in edges
        assert not [e for e in edges if e[1] == "src/lib.rs::warn"]

    def test_import_merged_refuses_module_target(self, tmp_path: Path) -> None:
        """Wildcard ``import_merged`` must not resolve ``warn!(...)`` to ``pub mod warn;``."""
        parsed = _parse_all(
            tmp_path,
            {
                "src/lib.rs": ("rust", "pub mod warn;\n"),
                "src/other.rs": ("rust", "pub mod warn;\n"),
                "src/user.rs": (
                    "rust",
                    'use crate::*;\n\nfn run() {\n    warn!("msg");\n}\n',
                ),
            },
        )
        parsed["src/user.rs"].imports[0].resolved_file = "src/lib.rs"
        edges = _resolved(
            parsed,
            tmp_path,
            {"src/lib.rs": set(), "src/other.rs": set(), "src/user.rs": {"src/lib.rs"}},
        )
        assert not [e for e in edges if e[1].endswith("::warn")]

    def test_import_scoped_refuses_module_without_fallthrough(self, tmp_path: Path) -> None:
        """Named ``import_scoped`` refuses ``module`` and does not fall through to another file."""
        parsed = _parse_all(
            tmp_path,
            {
                "src/lib.rs": ("rust", "pub mod warn;\n"),
                "src/macros.rs": ("rust", "pub fn warn() {}\n"),
                "src/user.rs": (
                    "rust",
                    'use crate::warn;\nuse crate::macros::*;\n\nfn run() {\n    warn!("msg");\n}\n',
                ),
            },
        )
        parsed["src/user.rs"].imports[0].resolved_file = "src/lib.rs"
        parsed["src/user.rs"].imports[1].resolved_file = "src/macros.rs"
        edges = _resolved(
            parsed,
            tmp_path,
            {
                "src/lib.rs": set(),
                "src/macros.rs": set(),
                "src/user.rs": {"src/lib.rs", "src/macros.rs"},
            },
        )
        assert not [e for e in edges if e[0] == "src/user.rs::run"]

    def test_named_import_fallback_refuses_module_without_fallthrough(self, tmp_path: Path) -> None:
        """Plain ``_import_names`` fallback (no ``NamedBinding``) refuses ``module`` without fallthrough."""
        parsed = _parse_all(
            tmp_path,
            {
                "src/lib.rs": ("rust", "pub mod warn;\n"),
                "src/macros.rs": ("rust", "pub fn warn() {}\n"),
                "src/user.rs": (
                    "rust",
                    'use crate::warn;\nuse crate::macros::*;\n\nfn run() {\n    warn!("msg");\n}\n',
                ),
            },
        )
        parsed["src/user.rs"].imports[0].resolved_file = "src/lib.rs"
        parsed["src/user.rs"].imports[0].bindings = []
        parsed["src/user.rs"].imports[1].resolved_file = "src/macros.rs"
        edges = _resolved(
            parsed,
            tmp_path,
            {
                "src/lib.rs": set(),
                "src/macros.rs": set(),
                "src/user.rs": {"src/lib.rs", "src/macros.rs"},
            },
        )
        assert not [e for e in edges if e[0] == "src/user.rs::run"]

    def test_same_file_and_module_path_calls_refuse_module_targets(self, tmp_path: Path) -> None:
        """``same_file``, ``crate::mod!()``, and inline ``outer::inner!()`` refuse modules."""
        (tmp_path / "Cargo.toml").write_text('[package]\nname = "demo"\n')
        parsed = _parse_all(
            tmp_path,
            {
                "src/lib.rs": (
                    "rust",
                    "pub mod warn;\n"
                    "pub mod outer {\n"
                    "    pub mod inner {}\n"
                    "    pub fn inner_fn() {}\n"
                    "}\n"
                    "fn local() {\n"
                    '    warn!("a");\n'
                    '    outer::inner!("b");\n'
                    "    outer::inner_fn();\n"
                    "}\n",
                ),
                "src/user.rs": (
                    "rust",
                    "fn remote() {\n"
                    '    crate::warn!("c");\n'
                    '    crate::outer::inner!("d");\n'
                    "    crate::outer::inner_fn();\n"
                    "}\n",
                ),
            },
        )
        edges = _resolved(parsed, tmp_path, {"src/lib.rs": set(), "src/user.rs": set()})
        assert not [
            e
            for e in edges
            if e[1] in {"src/lib.rs::warn", "src/lib.rs::outer", "src/lib.rs::outer::inner"}
        ]
        assert ("src/lib.rs::local", "src/lib.rs::outer::inner_fn", "receiver_same_file") in edges
        assert ("src/user.rs::remote", "src/lib.rs::outer::inner_fn", "module_alias") in edges


class TestPropertyNotReturnedByImportTiers:
    def test_import_scoped_refuses_property_without_fallthrough(self, tmp_path: Path) -> None:
        """An explicit import of a ``property`` must not resolve or fall through to ``import_merged``."""
        parsed = _parse_all(
            tmp_path,
            {
                "models.rs": ("rust", "pub struct Box {\n    pub prop: u8,\n}\n"),
                "helpers.rs": ("rust", "pub fn prop() -> u8 {\n    2\n}\n"),
                "caller.rs": (
                    "rust",
                    "use crate::models::prop;\n"
                    "use crate::helpers::*;\n\n"
                    "pub fn run() -> u8 {\n    prop()\n}\n",
                ),
            },
        )
        assert _kinds(parsed, "prop") == {"property", "function"}
        parsed["caller.rs"].imports[0].resolved_file = "models.rs"
        parsed["caller.rs"].imports[1].resolved_file = "helpers.rs"
        edges = _resolved(
            parsed,
            tmp_path,
            {
                "models.rs": set(),
                "helpers.rs": set(),
                "caller.rs": {"models.rs", "helpers.rs"},
            },
        )
        assert not [e for e in edges if e[0] == "caller.rs::run"]

    def test_module_star_import_refuses_property_target(self, tmp_path: Path) -> None:
        """``_module_star_import_call`` refuses a ``property`` target."""
        parsed = _parse_all(
            tmp_path,
            {
                "models.rs": ("rust", "pub struct Box {\n    pub prop: u8,\n}\n"),
                "other.py": ("python", "def other_fn():\n    pass\n"),
                "caller.py": (
                    "python",
                    "from models import *\n\n"
                    "def elsewhere():\n    from other import prop\n    return prop\n\n"
                    "def run():\n    return prop()\n",
                ),
            },
        )
        parsed["caller.py"].imports[0].resolved_file = "models.rs"
        parsed["caller.py"].imports[1].resolved_file = "models.rs"
        resolver = CallResolver(
            parsed,
            {"models.rs": set(), "other.py": set(), "caller.py": {"models.rs"}},
            repo_path=str(tmp_path),
        )
        edges = resolver.resolve_file("caller.py", parsed["caller.py"].calls)
        assert not [e for e in edges if e.caller_id == "caller.py::run"]
