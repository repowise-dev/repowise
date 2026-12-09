"""One answer to "is this directory a package", read off disk.

Three lists used to answer it and disagree: the traverser's hardcoded four, the
registry's every-manifest union, and health's own six. The registry is now the
single source, and package roots are scanned from the filesystem rather than
inferred from the indexed file list — because the traverser drops manifest
names it cannot language-detect, which silently cost Go, Maven, Groovy-Gradle,
Scala, Clojure and Erlang monorepos any package attribution at all.

.NET's package file is the ``.csproj`` glob, which an exact-filename list
cannot express: the scan matches it in the same walk and records each project's
file name, while every exact name C# declares stays build configuration.
"""

from __future__ import annotations

from pathlib import Path

from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.core.ingestion.package_roots import (
    module_for,
    package_manifest_names,
    package_roots_above,
    package_roots_from_paths,
    scan_package_manifests,
    scan_package_roots,
)
from repowise.core.ingestion.traverser import FileTraverser

# Names the traverser drops as files but which unambiguously declare a package.
# Measured by running FileTraverser over a directory holding one of each.
DROPPED_BUT_REAL = ("go.mod", "pom.xml", "build.gradle", "build.sbt")


def _write(root: Path, rel: str, body: str = "x = 1\n") -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body, encoding="utf-8")


# ---------------------------------------------------------------------------
# The single source of truth
# ---------------------------------------------------------------------------


def test_registering_a_language_grants_monorepo_bucketing():
    """A new spec's manifests count as package roots with no second edit.

    The gap this closes: the traverser's list was four hardcoded names, so
    adding a language to the registry did nothing for monorepo detection and
    the omission was invisible. ``build_config_manifests`` defaults to empty
    precisely so the default is "works".
    """
    names = package_manifest_names()
    for spec in REGISTRY._specs.values():
        expected = set(spec.manifest_files) - set(spec.build_config_manifests)
        assert expected <= names, spec.tag


def test_build_config_is_excluded_because_it_is_not_a_package():
    """The registry union is not usable directly, which is why this subtracts.

    ``vite.config.js`` is the entry usually cited, but the measured offender is
    the .NET family: 135 directories across the repos censused hold a
    ``Directory.Build.props`` / ``global.json`` / ``nuget.config`` and no
    package at all. Each would be a false root, and a false root fragments the
    module rollup.
    """
    names = package_manifest_names()
    for config_only in (
        "vite.config.js",
        "nuxt.config.ts",
        "svelte.config.js",
        "Directory.Build.props",
        "Directory.Packages.props",
        "global.json",
        "nuget.config",
        "lean-toolchain",
        "Setup.hs",
    ):
        assert config_only in REGISTRY.manifest_filenames(), config_only
        assert config_only not in names, config_only


def test_the_traverser_reads_the_same_list():
    """Not a third copy: monorepo detection and health share one source."""
    from repowise.core.ingestion.traverser import _MANIFEST_FILES

    assert package_manifest_names() == _MANIFEST_FILES


_CMAKE_BAZEL = (
    "CMakeLists.txt",
    "BUILD",
    "BUILD.bazel",
    "MODULE.bazel",
    "WORKSPACE",
    "WORKSPACE.bazel",
)


def test_cmake_and_bazel_files_are_manifests_but_never_package_roots(tmp_path):
    """Every CMake subdirectory has a ``CMakeLists.txt`` and every Bazel package
    a ``BUILD``: recognised as build config, they mark no unit, so monorepo
    detection, the package-root scan and health's module column all ignore them."""
    for name in _CMAKE_BAZEL:
        assert REGISTRY.is_manifest(f"lib/{name}"), name
        assert not REGISTRY.is_package_manifest(f"lib/{name}"), name
        assert name not in package_manifest_names(), name

    for i, name in enumerate(_CMAKE_BAZEL):
        _write(tmp_path, f"src/mod{i}/{name}", "x\n")
        _write(tmp_path, f"src/mod{i}/a.cpp", "int a();\n")
    _write(tmp_path, "CMakeLists.txt", "project(x)\n")
    _write(tmp_path, "web/package.json", '{"name":"web"}')

    roots = scan_package_roots(tmp_path)
    assert roots == {"web"}
    assert module_for("src/mod0/a.cpp", roots) != "src/mod0"
    structure = FileTraverser(tmp_path).get_repo_structure()
    assert [p.path for p in structure.packages] == ["web"]


def test_registry_manifest_queries_follow_one_matching_rule():
    """Exact names compare as the tool spells them; the ``*.csproj`` glob ignores case."""
    assert REGISTRY.is_package_manifest("services/api/go.mod")
    assert REGISTRY.is_package_manifest("Package.swift")
    assert REGISTRY.is_package_manifest("app\\pubspec.yaml")
    assert REGISTRY.is_package_manifest("src/Shop/Shop.CSPROJ")
    assert REGISTRY.is_package_manifest("backend/requirements-dev.txt")
    assert REGISTRY.is_package_manifest("Requirements.TXT")
    assert not REGISTRY.is_package_manifest("requirements/base.txt")
    assert not REGISTRY.is_package_manifest("Cargo.TOML")
    assert not REGISTRY.is_package_manifest("vite.config.js")
    assert REGISTRY.is_manifest("vite.config.js")
    assert not REGISTRY.is_manifest("src/main.py")
    assert REGISTRY.package_manifest_filenames() <= REGISTRY.manifest_filenames()


# ---------------------------------------------------------------------------
# The disk scan
# ---------------------------------------------------------------------------


def test_the_scan_finds_parsed_and_unparsed_manifests(tmp_path):
    """Package roots do not depend on whether a manifest can be parsed."""
    for i, name in enumerate(DROPPED_BUT_REAL):
        _write(tmp_path, f"pkg{i}/{name}", "<x/>\n")
        _write(tmp_path, f"pkg{i}/code.py", "y = 1\n")
    _write(tmp_path, "ruby/Gemfile", "gem 'rack'\n")

    emitted = {fi.path.replace("\\", "/") for fi in FileTraverser(tmp_path).traverse()}
    for i, name in enumerate(DROPPED_BUT_REAL):
        assert f"pkg{i}/{name}" not in emitted, name
    assert "ruby/Gemfile" in emitted

    assert scan_package_roots(tmp_path) == {
        f"pkg{i}" for i in range(len(DROPPED_BUT_REAL))
    } | {"ruby"}


def test_a_repo_root_manifest_is_not_a_package_root(tmp_path):
    """Otherwise a plain single-package repo puts every file in one bucket."""
    _write(tmp_path, "go.mod", "module x\n")
    _write(tmp_path, "main.go", "package main\n")
    assert scan_package_roots(tmp_path) == set()


def test_a_directory_with_only_build_config_is_not_a_root(tmp_path):
    _write(tmp_path, "solution/Directory.Build.props", "<Project/>\n")
    _write(tmp_path, "solution/global.json", "{}\n")
    _write(tmp_path, "app/pom.xml", "<project/>\n")
    assert scan_package_roots(tmp_path) == {"app"}


def test_a_csproj_directory_is_a_root_holding_its_project_file(tmp_path):
    """The glob is matched in the same walk, ignoring case, and records the file
    name, which is what a ``dotnet test`` command needs."""
    _write(tmp_path, "src/Shop/Shop.csproj", "<Project/>")
    _write(tmp_path, "tests/Shop.Tests/Shop.Tests.CSPROJ", "<Project/>")
    _write(tmp_path, "solution/Directory.Build.props", "<Project/>")
    _write(tmp_path, "Root.csproj", "<Project/>")
    assert scan_package_manifests(tmp_path) == {
        "src/Shop": frozenset({"Shop.csproj"}),
        "tests/Shop.Tests": frozenset({"Shop.Tests.CSPROJ"}),
    }
    assert module_for("src/Shop/Models/Cart.cs", scan_package_roots(tmp_path)) == "src/Shop"
    assert package_roots_from_paths({"src/Shop/Shop.csproj", "src/Shop/Cart.cs"}) == {"src/Shop"}
    assert not any("csproj" in name for name in package_manifest_names())


def test_a_csproj_is_not_a_monorepo_package(tmp_path):
    """Monorepo detection reads a manifest by its exact name; a project file
    adds a module root, never a package to the repo structure."""
    _write(tmp_path, "src/Shop/Shop.csproj", "<Project/>")
    _write(tmp_path, "src/Api/Api.csproj", "<Project/>")
    _write(tmp_path, "web/package.json", '{"name":"web"}')
    structure = FileTraverser(tmp_path).get_repo_structure()
    assert [p.path for p in structure.packages] == ["web"]
    assert structure.is_monorepo is False


def test_a_nested_package_is_found_at_any_depth(tmp_path):
    """``RepoStructure.packages`` stops at depth 2; module attribution must not.

    ``packages/vscode/webview`` on this repo is depth 3, and a Go module under
    ``services/api/internal/tools`` is depth 4.
    """
    _write(tmp_path, "services/api/go.mod", "module api\n")
    _write(tmp_path, "services/api/internal/tools/go.mod", "module tools\n")
    roots = scan_package_roots(tmp_path)
    assert roots == {"services/api", "services/api/internal/tools"}
    assert module_for("services/api/internal/tools/t.go", roots) == "services/api/internal/tools"
    assert module_for("services/api/main.go", roots) == "services/api"


def test_a_package_with_no_manifest_falls_back_to_its_top_level_directory(tmp_path):
    _write(tmp_path, "libs/billing/pom.xml", "<project/>\n")
    roots = scan_package_roots(tmp_path)
    assert module_for("scripts/deploy/run.py", roots) == "scripts"


def test_the_scan_stops_where_traversal_stops(tmp_path):
    """A vendored or ignored tree must not contribute roots.

    Cost, mostly: a root under ``node_modules`` can never match an analyzed
    file, but walking one is the difference between milliseconds and minutes.
    """
    _write(tmp_path, "app/go.mod", "module app\n")
    _write(tmp_path, "node_modules/dep/package.json", '{"name":"dep"}\n')
    _write(tmp_path, "vendor/lib/go.mod", "module lib\n")
    assert scan_package_roots(tmp_path) == {"app"}


def test_a_nested_gitignore_prunes_the_scan(tmp_path):
    """``dir_chain_skipped`` used to ignore per-directory ignore files.

    It passes ``_should_skip_dir`` the containing directory's spec, and got
    ``None``, so a directory ignored by a nested ``.gitignore`` was reported as
    walkable even though ``_walk`` prunes it. On this repo that admitted
    ``packages/vscode/.vscode-test`` — a downloaded VS Code archive ignored by
    ``packages/vscode/.gitignore`` — and the 500 vendored ``package.json``
    files inside it, taking the scanned-root count from 9 to 512.
    """
    _write(tmp_path, "packages/tool/package.json", '{"name":"tool"}\n')
    _write(tmp_path, "packages/tool/.gitignore", ".test-fixtures/\n")
    _write(tmp_path, "packages/tool/.test-fixtures/vendored/package.json", '{"name":"v"}\n')

    traverser = FileTraverser(tmp_path)
    assert traverser.dir_chain_skipped(Path("packages/tool/.test-fixtures"))
    assert traverser.package_root_dirs() == {"packages/tool"}


def test_one_commit_is_walked_once_and_a_new_commit_again(tmp_path: Path, monkeypatch) -> None:
    import subprocess

    import repowise.core.ingestion.package_roots as package_roots

    _write(tmp_path, "web/package.json", '{"name":"web"}')
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run([*git, "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run([*git, "commit", "-qm", "a"], cwd=tmp_path, check=True)
    walks: list[Path] = []
    walk = package_roots._walk_manifests
    monkeypatch.setattr(package_roots, "_SCANS", {})
    monkeypatch.setattr(
        package_roots, "_walk_manifests", lambda root, *a: walks.append(root) or walk(root, *a)
    )
    assert package_roots.scan_package_roots(tmp_path) == {"web"}
    assert package_roots.scan_package_manifests(tmp_path) == {"web": frozenset({"package.json"})}
    assert len(walks) == 1
    _write(tmp_path, "api/package.json", '{"name":"api"}')
    subprocess.run([*git, "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run([*git, "commit", "-qm", "b"], cwd=tmp_path, check=True)
    assert package_roots.scan_package_roots(tmp_path) == {"web", "api"}
    assert len(walks) == 2


def test_roots_above_some_paths_agree_with_the_full_scan(tmp_path):
    """The narrow lookup must give every path the module the full scan gives it,
    across each way the walk prunes: a pruned name, an ignored directory, a
    nested checkout, and a vendored tree."""
    _write(tmp_path, "services/api/go.mod", "module api\n")
    _write(tmp_path, "services/api/internal/tools/go.mod", "module tools\n")
    _write(tmp_path, "web/Shop/Shop.csproj", "<Project/>\n")
    _write(tmp_path, "node_modules/dep/package.json", '{"name":"dep"}\n')
    _write(tmp_path, "vendor/lib/go.mod", "module lib\n")
    _write(tmp_path, "packages/tool/package.json", '{"name":"tool"}\n')
    _write(tmp_path, "packages/tool/.gitignore", ".fixtures/\n")
    _write(tmp_path, "packages/tool/.fixtures/v/package.json", '{"name":"v"}\n')
    _write(tmp_path, "nested/.git", "gitdir: elsewhere\n")
    _write(tmp_path, "nested/pkg/package.json", '{"name":"n"}\n')
    paths = [
        "services/api/main.go",
        "services/api/internal/tools/t.go",
        "web/Shop/Program.cs",
        "node_modules/dep/index.js",
        "vendor/lib/lib.go",
        "packages/tool/src/a.ts",
        "packages/tool/.fixtures/v/x.js",
        "nested/pkg/n.js",
        "scripts/run.py",
        "gone/deleted.py",
        "root.py",
    ]
    full = scan_package_roots(tmp_path)
    above = package_roots_above(tmp_path, paths)
    assert above == {"services/api", "services/api/internal/tools", "web/Shop", "packages/tool"}
    assert [module_for(p, above) for p in paths] == [module_for(p, full) for p in paths]


def test_cargo_manifest_publishes() -> None:
    from repowise.core.analysis.published_packages import cargo_manifest_publishes

    assert cargo_manifest_publishes({}) is False
    assert cargo_manifest_publishes({"package": "not-a-dict"}) is False
    assert cargo_manifest_publishes({"package": {"name": "foo"}}) is True
    assert cargo_manifest_publishes({"package": {"name": "foo", "publish": True}}) is True
    assert cargo_manifest_publishes({"package": {"name": "foo", "publish": ["crates-io"]}}) is True
    assert cargo_manifest_publishes({"package": {"name": "foo", "publish": ["none"]}}) is False
    assert cargo_manifest_publishes({"package": {"name": "foo", "publish": False}}) is False
    assert cargo_manifest_publishes({"package": {"name": "foo", "publish": []}}) is False


def test_traverser_package_root_cargo_published(tmp_path: Path) -> None:
    _write(tmp_path, "crates/pub/Cargo.toml", '[package]\nname = "pub"\nversion = "0.1.0"\n')
    _write(tmp_path, "crates/unpub/Cargo.toml", '[package]\nname = "unpub"\npublish = false\n')
    _write(tmp_path, "crates/unpub_list/Cargo.toml", '[package]\nname = "unpub_list"\npublish = []\n')
    _write(tmp_path, "crates/unpub_none/Cargo.toml", '[package]\nname = "unpub_none"\npublish = ["none"]\n')
    _write(tmp_path, "crates/virtual_ws/Cargo.toml", '[workspace]\nmembers = ["a", "b"]\n')
    _write(tmp_path, "crates/mixed/Cargo.toml", '[package]\nname = "mixed"\npublish = false\n')
    _write(tmp_path, "crates/mixed/package.json", '{"name": "mixed-node"}\n')
    _write(tmp_path, "crates/corrupt/Cargo.toml", "not valid toml ::: [[\n")

    traverser = FileTraverser(tmp_path)
    assert traverser._is_package_root_dir("crates/pub") is True
    assert traverser._is_package_root_dir("crates/unpub") is False
    assert traverser._is_package_root_dir("crates/unpub_list") is False
    assert traverser._is_package_root_dir("crates/unpub_none") is False
    assert traverser._is_package_root_dir("crates/virtual_ws") is True
    assert traverser._is_package_root_dir("crates/mixed") is True
    assert traverser._is_package_root_dir("crates/corrupt") is False


def test_traverser_rust_tests_harness_crate_is_test_origin(tmp_path: Path) -> None:
    _write(tmp_path, "tests-build/Cargo.toml", '[package]\nname = "tests-build"\npublish = false\n')
    _write(tmp_path, "tests-build/src/main.rs", "fn main() {}\n")
    _write(tmp_path, "tests-shipped/Cargo.toml", '[package]\nname = "tests-shipped"\n')
    _write(tmp_path, "tests-shipped/src/main.rs", "fn main() {}\n")

    traverser = FileTraverser(tmp_path)
    files = {f.path: f.is_test for f in traverser.traverse()}
    assert files["tests-build/src/main.rs"] is True
    assert files["tests-shipped/src/main.rs"] is False


def test_a_flutter_apps_platform_hosts_are_not_packages(tmp_path):
    """``flutter create`` writes Gradle and Xcode projects beside pubspec.yaml;
    they build the one app, so a single Flutter app is not a monorepo."""
    _write(tmp_path, "pubspec.yaml", "name: quiz\ndependencies:\n  flutter:\n    sdk: flutter\n")
    _write(tmp_path, "lib/main.dart", "void main() {}\n")
    _write(tmp_path, "android/settings.gradle.kts", 'include(":app")\n')
    _write(tmp_path, "android/build.gradle.kts", "\n")
    _write(tmp_path, "android/app/build.gradle.kts", "\n")
    _write(tmp_path, "packages/shared/pubspec.yaml", "name: shared\nflutter:\n")
    _write(tmp_path, "packages/shared/android/build.gradle", "\n")
    assert scan_package_roots(tmp_path) == {"packages/shared"}
    paths = ["android/app/src/A.kt", "packages/shared/android/B.kt", "packages/shared/lib/c.dart"]
    assert package_roots_above(tmp_path, paths) == {"packages/shared"}
    traverser = FileTraverser(tmp_path)
    assert not traverser.get_repo_structure(list(traverser.traverse())).is_monorepo


def test_an_android_dir_without_a_pubspec_beside_it_is_still_a_package(tmp_path):
    _write(tmp_path, "android/build.gradle.kts", "\n")
    _write(tmp_path, "server/go.mod", "module x\n")
    assert scan_package_roots(tmp_path) == {"android", "server"}


def test_a_plain_dart_packages_web_dir_can_be_a_package(tmp_path):
    _write(tmp_path, "pubspec.yaml", "name: tool\n")
    _write(tmp_path, "web/package.json", "{}\n")
    assert scan_package_roots(tmp_path) == {"web"}
