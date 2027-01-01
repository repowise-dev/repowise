"""collect_build_units over small on-disk repos, one ecosystem at a time."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import networkx as nx
import pytest
from structlog.testing import capture_logs

from repowise.core.build_units import BuildUnit
from repowise.core.build_units import collect as collect_mod
from repowise.core.build_units.adapters import Found
from repowise.core.build_units.adapters import cargo as cargo_adapter
from repowise.core.build_units.adapters import cmake as cmake_adapter
from repowise.core.build_units.adapters import dart as dart_adapter
from repowise.core.build_units.adapters import dotnet as dotnet_adapter
from repowise.core.build_units.adapters import go as go_adapter
from repowise.core.build_units.adapters import maven as maven_adapter
from repowise.core.build_units.adapters import pascal as pascal_adapter
from repowise.core.build_units.adapters import php as php_adapter
from repowise.core.build_units.adapters import python as python_adapter
from repowise.core.build_units.adapters import scala as scala_adapter
from repowise.core.build_units.adapters import swift as swift_adapter
from repowise.core.build_units.adapters import xcode as xcode_adapter
from repowise.core.build_units.collect import collect_build_units
from repowise.core.ingestion.graph import build_stem_map
from repowise.core.ingestion.resolvers.context import ResolverContext
from repowise.core.ingestion.resolvers.rust_workspace import get_or_build_cargo_workspace_index
from tests.unit.ingestion.test_xcode_project import _FILES, _PROJECT


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _ctx(root: Path) -> ResolverContext:
    paths = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    return ResolverContext(path_set=paths, stem_map={}, graph=nx.DiGraph(), repo_path=root)


def _collect(root: Path, files: dict[str, str]):
    _write(root, files)
    return collect_build_units(_ctx(root))


def _deps(index) -> dict[str, tuple[str, ...]]:
    return {uid: unit.deps for uid, unit in index.units.items()}


def _owners(index, path: str) -> list[str]:
    return [u.id for u in index.units_owning(path)]


_CSPROJ = '<Project Sdk="Microsoft.NET.Sdk"><ItemGroup>{refs}</ItemGroup></Project>'


def test_dotnet_projects_references_and_listed_files(tmp_path):
    index = _collect(tmp_path, {
        "src/App/App.csproj": _CSPROJ.format(refs='<ProjectReference Include="..\\Lib\\Lib.csproj" />'),
        "src/App/Program.cs": "namespace App; class Program {}",
        "src/Lib/Lib.csproj": _CSPROJ.format(refs=""),
        "src/Lib/Util.cs": "namespace Lib; class Util {}",
    })
    assert _deps(index) == {
        "dotnet:src/App/App.csproj": ("dotnet:src/Lib/Lib.csproj",),
        "dotnet:src/Lib/Lib.csproj": (),
    }
    app = index.unit("dotnet:src/App/App.csproj")
    assert (app.root, app.manifest, app.name, app.source) == ("src/App", "src/App/App.csproj", "App", "msbuild")
    assert _owners(index, "src/App/Program.cs") == ["dotnet:src/App/App.csproj"]
    assert [u.id for u in index.dependents("dotnet:src/Lib/Lib.csproj")] == ["dotnet:src/App/App.csproj"]


def test_cargo_path_and_workspace_inherited_deps(tmp_path):
    index = _collect(tmp_path, {
        "Cargo.toml": (
            '[workspace]\nmembers = ["crates/*"]\n'
            '[workspace.dependencies]\ncore = { path = "crates/core" }\nserde = "1"\n'
        ),
        "crates/core/Cargo.toml": '[package]\nname = "core"\n',
        "crates/core/src/lib.rs": "",
        "crates/util/Cargo.toml": '[package]\nname = "util"\n',
        "crates/util/src/lib.rs": "",
        "crates/app/Cargo.toml": (
            '[package]\nname = "app"\n[dependencies]\n'
            'core = { workspace = true }\nutil = { path = "../util" }\nserde = { workspace = true }\n'
        ),
        "crates/app/src/main.rs": "fn main() {}",
    })
    assert _deps(index) == {
        "cargo:app": ("cargo:core", "cargo:util"),
        "cargo:core": (),
        "cargo:util": (),
    }
    assert index.unit("cargo:app").manifest == "crates/app/Cargo.toml"
    assert _owners(index, "crates/app/src/main.rs") == ["cargo:app"]


def test_gradle_projects_project_deps_and_source_set_files(tmp_path):
    index = _collect(tmp_path, {
        "settings.gradle.kts": 'include("core", "app")\n',
        "core/build.gradle.kts": "plugins { `java-library` }\n",
        "core/src/main/java/c/Core.java": "package c; public class Core {}",
        "app/build.gradle.kts": (
            "dependencies {\n    implementation(project(\":core\"))\n"
            "    // implementation(project(\":gone\"))\n}\n"
        ),
        "app/src/main/java/a/App.java": "package a; public class App {}",
        "app/src/test/java/a/AppTest.java": "package a; public class AppTest {}",
    })
    assert _deps(index) == {"gradle::app": ("gradle::core",), "gradle::core": ()}
    app = index.unit("gradle::app")
    assert (app.root, app.manifest, app.name) == ("app", "app/build.gradle.kts", "app")
    assert _owners(index, "app/src/test/java/a/AppTest.java") == ["gradle::app"]
    assert _owners(index, "app/build.gradle.kts") == ["gradle::app"]


def test_npm_workspace_member_deps(tmp_path):
    index = _collect(tmp_path, {
        "package.json": json.dumps({"name": "root", "private": True, "workspaces": ["packages/*"]}),
        "packages/a/package.json": json.dumps(
            {"name": "@x/a", "dependencies": {"@x/b": "*", "react": "18"}, "devDependencies": {"@x/c": "*"}}
        ),
        "packages/a/index.ts": "",
        "packages/b/package.json": json.dumps({"name": "@x/b"}),
        "packages/c/package.json": json.dumps({"name": "@x/c", "peerDependencies": {"@x/b": "*"}}),
        "fixtures/demo/package.json": json.dumps({"name": "demo"}),
        "tools/pyproject.toml": "[project]\nname = 'tools'\n",
    })
    assert _deps(index) == {
        "manifest:tools": (),
        "npm:@x/a": ("npm:@x/b", "npm:@x/c"),
        "npm:@x/b": (),
        "npm:@x/c": ("npm:@x/b",),
    }
    assert _owners(index, "packages/a/index.ts") == ["npm:@x/a"]
    # The workspace declaration rules on every package.json: the root and a
    # fixture are no members, and the fallback does not bring them back.
    assert _owners(index, "package.json") == []
    assert _owners(index, "fixtures/demo/package.json") == []


def test_go_modules_and_in_repo_requires(tmp_path):
    index = _collect(tmp_path, {
        "go.mod": (
            "module example.com/root\n\ngo 1.22\n\nrequire (\n\texample.com/lib v0.0.0\n"
            "\tgithub.com/pkg/errors v0.9.1\n)\n\nreplace example.com/lib => ./lib\n"
        ),
        "main.go": "package main\nfunc main() {}\n",
        "lib/go.mod": "module example.com/lib\n\ngo 1.22\n",
        "lib/lib.go": "package lib\n",
    })
    assert _deps(index) == {"go:example.com/lib": (), "go:example.com/root": ("go:example.com/lib",)}
    assert index.unit("go:example.com/lib").root == "lib"
    assert _owners(index, "lib/lib.go") == ["go:example.com/lib"]
    assert _owners(index, "main.go") == ["go:example.com/root"]


def test_go_modules_replace_only_dependency(tmp_path):
    index = _collect(tmp_path, {
        "a/go.mod": "module example.com/a\n\ngo 1.22\n\nreplace example.com/b => ../b\n",
        "a/main.go": "package main\nfunc main() {}\n",
        "b/go.mod": "module example.com/b\n\ngo 1.22\n",
        "b/b.go": "package b\n",
    })
    assert _deps(index) == {"go:example.com/a": ("go:example.com/b",), "go:example.com/b": ()}


def test_go_modules_replace_alias_dependency(tmp_path):
    index = _collect(tmp_path, {
        "a/go.mod": (
            "module example.com/a\n\ngo 1.22\n\n"
            "require example.com/old v0.0.0\n"
            "replace example.com/old => ../b\n"
        ),
        "a/main.go": "package main\nfunc main() {}\n",
        "b/go.mod": "module example.com/b\n\ngo 1.22\n",
        "b/b.go": "package b\n",
    })
    assert _deps(index) == {"go:example.com/a": ("go:example.com/b",), "go:example.com/b": ()}


def test_go_modules_replace_does_not_leak_across_modules(tmp_path):
    index = _collect(tmp_path, {
        "a/go.mod": "module example.com/a\n\ngo 1.22\n\nrequire example.com/x v1.0.0\n",
        "a/main.go": "package main\nfunc main() {}\n",
        "b/go.mod": "module example.com/b\n\ngo 1.22\n",
        "b/b.go": "package b\n",
        "c/go.mod": "module example.com/c\n\ngo 1.22\n\nreplace example.com/x => ../b\n",
        "c/c.go": "package c\n",
    })
    assert _deps(index) == {
        "go:example.com/a": (),
        "go:example.com/b": (),
        "go:example.com/c": ("go:example.com/b",),
    }


def test_go_replace_of_a_dropped_duplicate_links_its_manifest(tmp_path):
    index = _collect(tmp_path, {
        "a/go.mod": "module example.com/dup\n\ngo 1.22\n",
        "a/a.go": "package dup\n",
        "b/go.mod": "module example.com/dup\n\ngo 1.22\n",
        "b/b.go": "package dup\n",
        "app/go.mod": "module example.com/app\n\ngo 1.22\n\nreplace example.com/dup => ../b\n",
        "app/main.go": "package main\n",
        "web/go.mod": "module example.com/web\n\ngo 1.22\n\nreplace example.com/dup => ../a\n",
        "web/web.go": "package web\n",
    })
    assert index.unit("go:example.com/dup").root == "a"
    assert index.unit("go:example.com/app").deps == ("manifest:b",)
    assert index.unit("go:example.com/web").deps == ("go:example.com/dup",)
    assert _owners(index, "b/b.go") == ["manifest:b"]


def test_go_modules_outside_repo_replace_does_not_fall_back_to_same_named_module(tmp_path):
    index = _collect(tmp_path, {
        "a/go.mod": "module example.com/a\n\ngo 1.22\n\nreplace example.com/b => ../../outside/b\n",
        "a/main.go": "package main\nfunc main() {}\n",
        "b/go.mod": "module example.com/b\n\ngo 1.22\n",
        "b/b.go": "package b\n",
    })
    assert _deps(index) == {"go:example.com/a": (), "go:example.com/b": ()}


def test_go_modules_replace_target_without_go_mod_is_not_attributed_to_root(tmp_path):
    index = _collect(tmp_path, {
        "go.mod": "module example.com/root\n\ngo 1.22\n",
        "main.go": "package main\nfunc main() {}\n",
        "a/go.mod": "module example.com/a\n\ngo 1.22\n\nreplace example.com/missing => ../missing_dir\n",
        "a/a.go": "package a\n",
        "missing_dir/data.txt": "no go.mod here\n",
    })
    assert _deps(index) == {"go:example.com/root": (), "go:example.com/a": ()}


def test_two_units_at_one_root_both_own_unlisted_files(tmp_path):
    index = _collect(tmp_path, {
        "package.json": json.dumps({"name": "root", "workspaces": ["web"]}),
        "web/package.json": json.dumps({"name": "web"}),
        "web/Web.csproj": _CSPROJ.format(refs=""),
        "web/Program.cs": "class Program {}",
        "web/index.ts": "",
    })
    assert _owners(index, "web/index.ts") == ["dotnet:web/Web.csproj", "npm:web"]
    # The .NET index lists the C# file, so only its project owns it.
    assert _owners(index, "web/Program.cs") == ["dotnet:web/Web.csproj"]


def test_adapter_beats_fallback_and_nested_roots_deepest_wins(tmp_path):
    index = _collect(tmp_path, {
        "package.json": json.dumps({"name": "root", "workspaces": ["packages/*"]}),
        "packages/a/package.json": json.dumps({"name": "a"}),
        # Not all of this root's manifests are npm's, but npm's unit holds the root.
        "packages/a/Gemfile": "",
        "rb/Gemfile": "",
        "rb/y.rb": "",
        "rb/sub/Gemfile": "",
        "rb/sub/x.rb": "",
    })
    assert set(index.units) == {"npm:a", "ruby:a", "ruby:rb", "ruby:sub"}
    assert index.unit("ruby:sub").manifest == "rb/sub/Gemfile"
    assert _owners(index, "rb/sub/x.rb") == ["ruby:sub"]
    assert _owners(index, "rb/y.rb") == ["ruby:rb"]


def _cmake_target(monkeypatch, root: str = "") -> None:
    """Register a stand-in adapter declaring ``cmake:core`` at *root*, listing its ``c.cpp``."""
    prefix = f"{root}/" if root else ""
    unit = BuildUnit(
        id="cmake:core", ecosystem="cmake", name="core", root=root,
        manifest=f"{prefix}CMakeLists.txt", source="t",
    )
    monkeypatch.setattr(
        collect_mod, "_ADAPTERS",
        (*collect_mod._ADAPTERS, ("cmake", lambda ctx: Found([(unit, (f"{prefix}c.cpp",))]))),
    )


def test_build_file_unit_keeps_the_same_root_fallback(tmp_path, monkeypatch):
    # #6141: a CMakeLists.txt is no package manifest, so the root Gemfile
    # keeps its gem unit and the Ruby files stay out of the C++ target.
    _cmake_target(monkeypatch)
    index = _collect(tmp_path, {
        "CMakeLists.txt": "", "c.cpp": "", "util.h": "", "Gemfile": "", "lib/x.rb": "",
    })
    assert set(index.units) == {"cmake:core", "ruby:."}
    assert _owners(index, "c.cpp") == ["cmake:core"]
    assert _owners(index, "lib/x.rb") == ["ruby:."]
    assert _owners(index, "CMakeLists.txt") == ["cmake:core", "ruby:."]
    # The gem is a package root, so like any two units at one root it
    # shares the unlisted C/C++ files with the target (a gem's C extension).
    assert _owners(index, "util.h") == ["cmake:core", "ruby:."]


def test_build_file_unit_does_not_co_own_a_same_root_package(tmp_path, monkeypatch):
    _cmake_target(monkeypatch)
    index = _collect(tmp_path, {
        "CMakeLists.txt": "", "c.cpp": "",
        "pyproject.toml": "[project]\nname = 'pkg'\n", "pkg/__init__.py": "",
    })
    assert set(index.units) == {"cmake:core", "python:pkg"}
    assert _owners(index, "pkg/__init__.py") == ["python:pkg"]
    assert _owners(index, "c.cpp") == ["cmake:core"]


def test_build_file_unit_nested_in_a_package_root(tmp_path, monkeypatch):
    # A CMake extension inside a Python package: its C++ and build files are
    # the target's, a Python file beside them walks up to the package.
    _cmake_target(monkeypatch, root="pkg/native")
    index = _collect(tmp_path, {
        "pyproject.toml": "[project]\nname = 'pkg'\n",
        "pkg/__init__.py": "",
        "pkg/native/CMakeLists.txt": "",
        "pkg/native/c.cpp": "",
        "pkg/native/src/impl.cpp": "",
        "pkg/native/cmake/flags.cmake": "",
        "pkg/native/build.py": "",
    })
    assert set(index.units) == {"cmake:core", "python:pkg"}
    for path in ("pkg/native/CMakeLists.txt", "pkg/native/src/impl.cpp", "pkg/native/cmake/flags.cmake"):
        assert _owners(index, path) == ["cmake:core"], path
    assert _owners(index, "pkg/native/build.py") == ["python:pkg"]
    assert _owners(index, "pkg/__init__.py") == ["python:pkg"]


def test_absent_ecosystems_never_build_their_index(tmp_path, monkeypatch):
    def boom(_ctx):
        raise AssertionError("index built for an absent ecosystem")

    monkeypatch.setattr(dotnet_adapter, "get_or_build_index", boom)
    monkeypatch.setattr(go_adapter, "get_or_build_go_index", boom)
    monkeypatch.setattr(python_adapter, "package_manifests", boom)
    monkeypatch.setattr(maven_adapter, "load_maven_reactor", boom)
    monkeypatch.setattr(scala_adapter, "get_or_build_scala_index", boom)
    monkeypatch.setattr(cmake_adapter, "get_or_build_cpp_index", boom)
    monkeypatch.setattr(dart_adapter, "package_manifests", boom)
    monkeypatch.setattr(swift_adapter, "package_manifests", boom)
    monkeypatch.setattr(php_adapter, "repo_composer_manifests", boom)
    monkeypatch.setattr(xcode_adapter, "glob_via", boom)
    index = _collect(tmp_path, {
        # A Gemfile wakes the ruby adapter, which builds no index: it reads
        # path_set and the Gemfile itself.
        "pkg/Gemfile": "",
        "pkg/m.rb": "",
        # Manifests alone do not wake an adapter: there is no source for it to own.
        "pyproject.toml": "[project]\nname = 'root'\n",
        "pom.xml": "<project><groupId>g</groupId><artifactId>a</artifactId></project>",
        "pkg/pubspec.yaml": "name: pkg\n",
        "spm/Package.swift": _PACKAGE_SWIFT_LIB,
        "composer.json": '{"name": "acme/test"}',
    })
    assert list(index.units) == ["manifest:.", "manifest:spm", "ruby:pkg"]
    assert _owners(index, "pkg/m.rb") == ["ruby:pkg"]
    assert index.failed_ecosystems == frozenset()


def test_failing_index_is_skipped_and_its_roots_fall_back(tmp_path, monkeypatch):
    def broken(_ctx):
        raise ValueError("unreadable")

    monkeypatch.setattr(cargo_adapter, "get_or_build_cargo_workspace_index", broken)
    index = _collect(tmp_path, {
        "Cargo.toml": '[workspace]\nmembers = ["crates/*"]\n',
        "crates/app/Cargo.toml": '[package]\nname = "app"\n',
        "crates/app/src/main.rs": "",
        "go.mod": "module example.com/m\n",
        "m.go": "package m\n",
    })
    assert set(index.units) == {"go:example.com/m", "manifest:crates/app"}
    assert _owners(index, "crates/app/src/main.rs") == ["manifest:crates/app"]
    assert index.failed_ecosystems == frozenset({"cargo"})
    # A run that failed compares equal to the same units read back without the flag.
    assert index == type(index)(units=index.units, file_owners=index.file_owners)


def test_clean_run_reports_no_failed_ecosystem(tmp_path):
    index = _collect(tmp_path, {"go.mod": "module example.com/m\n", "m.go": "package m\n"})
    assert index.failed_ecosystems == frozenset()


def test_unparseable_cargo_manifest_keeps_its_files(tmp_path):
    index = _collect(tmp_path, {
        "Cargo.toml": '[workspace]\nmembers = ["crates/app"]\n',
        "crates/app/Cargo.toml": '[package]\nname = "app"\n',
        "crates/app/src/main.rs": "",
        "broken/Cargo.toml": "[package\nname = ",
        "broken/src/lib.rs": "",
    })
    assert set(index.units) == {"cargo:app", "manifest:broken"}
    assert _owners(index, "broken/src/lib.rs") == ["manifest:broken"]


def test_malformed_csproj_keeps_its_files_beside_a_good_one(tmp_path):
    index = _collect(tmp_path, {
        "src/Good/Good.csproj": _CSPROJ.format(refs=""),
        "src/Good/A.cs": "class A {}",
        "src/Bad/Bad.csproj": "<Project><ItemGroup>",
        "src/Bad/B.cs": "class B {}",
    })
    assert set(index.units) == {"dotnet:src/Good/Good.csproj", "manifest:src/Bad"}
    assert _owners(index, "src/Bad/B.cs") == ["manifest:src/Bad"]


def test_unreadable_package_json_keeps_its_root(tmp_path):
    index = _collect(tmp_path, {
        "package.json": json.dumps({"name": "root", "workspaces": ["packages/*"]}),
        "packages/a/package.json": json.dumps({"name": "a"}),
        "tools/broken/package.json": "{ not json",
        "tools/broken/x.js": "",
    })
    assert set(index.units) == {"npm:a", "manifest:tools/broken"}
    assert _owners(index, "tools/broken/x.js") == ["manifest:tools/broken"]


def test_two_runs_give_the_same_index(tmp_path):
    _write(tmp_path, {
        "package.json": json.dumps({"name": "root", "workspaces": ["packages/*"]}),
        "packages/b/package.json": json.dumps({"name": "b", "dependencies": {"a": "*"}}),
        "packages/a/package.json": json.dumps({"name": "a"}),
        "packages/a/i.ts": "",
    })
    first, second = collect_build_units(_ctx(tmp_path)), collect_build_units(_ctx(tmp_path))
    assert first == second
    assert list(first.units) == sorted(first.units)
    assert list(first.file_owners) == sorted(first.file_owners)


@pytest.mark.parametrize("root_manifest", ["pyproject.toml", "setup.py"])
def test_root_manifest_is_a_unit(tmp_path, root_manifest):
    index = _collect(tmp_path, {root_manifest: "", "src/x.py": ""})
    assert index.unit("manifest:.").manifest == root_manifest
    assert _owners(index, "src/x.py") == ["manifest:."]


def test_duplicate_id_keeps_the_shallowest_root(tmp_path):
    index = _collect(tmp_path, {
        "a/go.mod": "module example.com/same\n",
        "a/a.go": "package a\n",
        "b/copy/go.mod": "module example.com/same\n",
        "b/copy/b.go": "package b\n",
    })
    assert list(index.units) == ["go:example.com/same", "manifest:b/copy"]
    assert index.unit("go:example.com/same").root == "a"
    assert _owners(index, "b/copy/b.go") == ["manifest:b/copy"]


def test_cargo_crates_outside_the_workspace_get_units(tmp_path):
    index = _collect(tmp_path, {
        "Cargo.toml": '[workspace]\nmembers = ["crates/app"]\nexclude = ["fuzz"]\n',
        "crates/app/Cargo.toml": '[package]\nname = "app"\n',
        "crates/app/src/main.rs": "",
        # Excluded from the workspace, no explicit targets.
        "fuzz/Cargo.toml": '[package]\nname = "fuzz"\n',
        "fuzz/src/lib.rs": "",
        # Standalone, never listed by the workspace.
        "tools/gen/Cargo.toml": '[package]\nname = "gen"\n',
        "tools/gen/src/main.rs": "",
        # A nested virtual workspace is no unit either.
        "tools/ws/Cargo.toml": '[workspace]\nmembers = []\n',
        "tools/ws/build.rs": "",
    })
    # The virtual workspace root is no unit.
    assert set(index.units) == {"cargo:app", "cargo:fuzz", "cargo:gen"}
    assert _owners(index, "fuzz/src/lib.rs") == ["cargo:fuzz"]
    assert _owners(index, "tools/gen/src/main.rs") == ["cargo:gen"]
    assert _owners(index, "Cargo.toml") == []
    assert _owners(index, "tools/ws/build.rs") == []


def test_cargo_crate_with_no_root_manifest(tmp_path):
    index = _collect(tmp_path, {
        "native/Cargo.toml": '[package]\nname = "native"\n',
        "native/src/lib.rs": "",
        "pyproject.toml": "[project]\nname = 'host'\n",
    })
    assert set(index.units) == {"cargo:native", "manifest:."}
    assert _owners(index, "native/src/lib.rs") == ["cargo:native"]


def test_gradle_root_project_and_quoted_configurations(tmp_path):
    index = _collect(tmp_path, {
        "settings.gradle.kts": 'include("lib", "gen", "app")\n',
        "build.gradle.kts": 'dependencies {\n    dokka(project(":lib"))\n}\n',
        "lib/build.gradle.kts": 'dependencies {\n    "kspTest"(project(":gen"))\n}\n',
        "lib/src/main/kotlin/l/Lib.kt": "package l\n",
        "gen/build.gradle.kts": "",
        "gen/src/main/kotlin/g/Gen.kt": "package g\n",
        "app/build.gradle": (
            "dependencies {\n    testImplementation project(':gen')\n"
            "    'kapt' project(path: ':lib')\n}\n"
        ),
        "app/src/main/java/a/App.java": "package a;\n",
    })
    assert _deps(index) == {
        "gradle::": ("gradle::lib",),
        "gradle::app": ("gradle::gen", "gradle::lib"),
        "gradle::gen": (),
        "gradle::lib": ("gradle::gen",),
    }
    root = index.unit("gradle::")
    assert (root.root, root.manifest, root.name) == ("", "build.gradle.kts", ":")
    assert _owners(index, "lib/src/main/kotlin/l/Lib.kt") == ["gradle::lib"]


def _renamed_gradle(tmp_path, settings: str, *deps: str, extra: str = "") -> tuple[str, ...]:
    """The deps stored for ``:app`` in a build of ``core``, ``rest`` and ``app``."""
    script = "".join(f"    implementation project('{dep}')\n" for dep in deps)
    index = _collect(tmp_path, {
        "settings.gradle": f"include 'core', 'rest', 'app'{extra}\n{settings}\n",
        "core/build.gradle": "",
        "rest/build.gradle": "",
        "acme-core/build.gradle": "",
        "tools/gen/build.gradle": "",
        "app/build.gradle": "dependencies {\n" + script + "}\n",
    })
    return _deps(index)["gradle::app"]


@pytest.mark.parametrize(
    "settings",
    [
        "rootProject.children.each {it.name=\"acme-${it.name}\"}",
        "rootProject.name = 'acme'\n"
        "rootProject.children.each { p -> p.name = \"${rootProject.name}-${p.name}\" }",
        "rootProject.name = 'acme'\n"
        "for (project in rootProject.children) {\n"
        "  project.name = rootProject.name + \"-\" + project.name\n}",
        "project(':core').name = 'acme-core'\nproject(':rest').name = \"acme-rest\"",
        "rootProject.name = 'acme'\n"
        "rootProject.children.each { it.name = \"$rootProject.name-$it.name\" }",
    ],
)
def test_gradle_reads_a_reference_to_a_renamed_project(tmp_path, settings):
    assert _renamed_gradle(tmp_path, settings, ":acme-core", ":acme-rest") == (
        "gradle::core",
        "gradle::rest",
    )


def test_gradle_reads_a_renamed_project_below_a_group(tmp_path):
    settings = "for (tool in project(':tools').children) { tool.name = \"acme-${tool.name}\" }"
    deps = _renamed_gradle(tmp_path, settings, ":tools:acme-gen", extra=", 'tools:gen'")
    assert deps == ("gradle::tools:gen",)


@pytest.mark.parametrize(
    "settings",
    [
        "",
        "// rootProject.children.each {it.name=\"acme-${it.name}\"}",
        "rootProject.children.each {it.name = it.name + '_' + scalaVersion}",
        "rootProject.children.each {it.name = \"${prefix}-${it.name}\"}",
        "rootProject.children.each {it.name = dirOf(it).name}",
        "rootProject.children.each {it.name = \"other-${it.name}\"}",
        "project(':core').name = 'acme-core'.replace('core', 'x')",
    ],
)
def test_gradle_leaves_a_reference_no_declared_name_explains(tmp_path, settings):
    assert _renamed_gradle(tmp_path, settings, ":acme-core") == ()


def test_gradle_leaves_a_new_name_two_projects_fit(tmp_path):
    settings = (
        "rootProject.children.each {it.name=\"acme-${it.name}\"}\n"
        "project(':rest').name = 'acme-core'"
    )
    assert _renamed_gradle(tmp_path, settings, ":acme-core") == ()


def test_gradle_tries_two_renaming_loops_one_after_the_other(tmp_path):
    settings = (
        "rootProject.children.each {it.name=\"acme-${it.name}\"}\n"
        "rootProject.children.each {it.name=\"${it.name}-lib\"}"
    )
    assert _renamed_gradle(tmp_path, settings, ":acme-core-lib") == ("gradle::core",)
    # With an ``acme-core`` beside ``core``, the name may be either's.
    both = _renamed_gradle(tmp_path, settings, ":acme-core-lib", extra=", 'acme-core'")
    assert both == ()


def test_gradle_reads_two_projects_that_swap_names(tmp_path):
    settings = "project(':core').name = 'rest'\nproject(':rest').name = 'old'"
    assert _renamed_gradle(tmp_path, settings, ":rest") == ("gradle::core",)


def test_gradle_included_path_wins_over_a_new_name(tmp_path):
    settings = "rootProject.children.each {it.name=\"acme-${it.name}\"}"
    deps = _renamed_gradle(tmp_path, settings, ":acme-core", ":core", extra=", 'acme-core'")
    assert deps == ("gradle::acme-core", "gradle::core")


def test_cargo_crate_outside_the_workspace_reads_its_path_deps(tmp_path):
    index = _collect(tmp_path, {
        "Cargo.toml": '[workspace]\nmembers = ["crates/globset"]\nexclude = ["fuzz"]\n',
        "crates/globset/Cargo.toml": '[package]\nname = "globset"\n',
        "crates/globset/src/lib.rs": "",
        "fuzz/Cargo.toml": (
            '[package]\nname = "fuzz"\n[workspace]\nmembers = ["."]\n'
            '[dependencies]\nglobset = { path = "../crates/globset" }\n'
            'other = { path = "../../outside/other" }\n'
        ),
        "fuzz/src/lib.rs": "",
    })
    assert index.unit("cargo:fuzz").deps == ("cargo:globset",)
    assert [u.id for u in index.dependents("cargo:globset")] == ["cargo:fuzz"]


def test_excluded_crate_with_explicit_targets_keeps_its_deps(tmp_path):
    index = _collect(tmp_path, {
        "Cargo.toml": (
            '[package]\nname = "app"\nversion = "0.1.0"\n'
            '[workspace]\nmembers = ["a"]\nexclude = ["fuzz"]\n'
        ),
        "src/main.rs": "fn main() {}",
        "a/Cargo.toml": '[package]\nname = "a"\nversion = "0.1.0"\n',
        "a/src/lib.rs": "",
        "fuzz/Cargo.toml": (
            '[package]\nname = "fuzz"\nversion = "0.0.1"\n'
            '[dependencies]\na = { path = "../a" }\n'
            '[workspace]\nmembers = ["."]\n'
            '[[bin]]\nname = "x"\npath = "fuzz_targets/x.rs"\n'
        ),
        "fuzz/fuzz_targets/x.rs": "fn main() {}",
    })
    assert _deps(index) == {"cargo:a": (), "cargo:app": (), "cargo:fuzz": ("cargo:a",)}
    assert _owners(index, "fuzz/fuzz_targets/x.rs") == ["cargo:fuzz"]


def test_root_binary_outside_src_is_one_crate(tmp_path):
    files = {
        "Cargo.toml": (
            '[package]\nname = "rg"\n[[bin]]\nname = "rg"\npath = "crates/core/main.rs"\n'
            '[workspace]\nmembers = ["crates/globset"]\n'
            '[dependencies]\nglobset = { path = "crates/globset" }\n'
        ),
        "crates/core/main.rs": "fn main() {}",
        "crates/globset/Cargo.toml": '[package]\nname = "globset"\n',
        "crates/globset/src/lib.rs": "",
    }
    _write(tmp_path, files)
    crates = get_or_build_cargo_workspace_index(_ctx(tmp_path)).crates
    assert sorted(crate.name for crate in crates) == ["globset", "rg"]
    index = collect_build_units(_ctx(tmp_path))
    assert index.unit("cargo:rg").deps == ("cargo:globset",)
    assert _owners(index, "crates/core/main.rs") == ["cargo:rg"]


def test_cargo_path_dep_on_a_dropped_duplicate_links_its_manifest(tmp_path):
    index = _collect(tmp_path, {
        "a/dup/Cargo.toml": '[package]\nname = "dup"\n',
        "a/dup/src/lib.rs": "",
        "b/dup/Cargo.toml": '[package]\nname = "dup"\n',
        "b/dup/src/lib.rs": "",
        "app/Cargo.toml": (
            '[package]\nname = "app"\n[dependencies]\n'
            'other = { path = "../b/dup" }\n'
            'kept = { path = "../a/dup" }\n'
        ),
        "app/src/main.rs": "",
    })
    assert index.unit("cargo:dup").root == "a/dup"
    assert index.unit("cargo:app").deps == ("cargo:dup", "manifest:b/dup")
    assert _owners(index, "b/dup/src/lib.rs") == ["manifest:b/dup"]


def test_cargo_path_dep_on_a_dropped_root_keeps_manifest_beside_go(tmp_path):
    index = _collect(tmp_path, {
        "a/dup/Cargo.toml": '[package]\nname = "dup"\n',
        "a/dup/src/lib.rs": "",
        "b/dup/Cargo.toml": '[package]\nname = "dup"\n',
        "b/dup/src/lib.rs": "",
        "b/dup/go.mod": "module example.com/bdup\n\ngo 1.22\n",
        "b/dup/dup.go": "package bdup\n",
        "app/Cargo.toml": (
            '[package]\nname = "app"\n[dependencies]\n'
            'other = { path = "../b/dup" }\n'
        ),
        "app/src/main.rs": "",
    })
    assert index.unit("cargo:dup").root == "a/dup"
    assert index.unit("go:example.com/bdup").root == "b/dup"
    assert index.unit("manifest:b/dup").manifest == "b/dup/Cargo.toml"
    assert index.unit("cargo:app").deps == ("manifest:b/dup",)
    assert _owners(index, "b/dup/src/lib.rs") == ["go:example.com/bdup", "manifest:b/dup"]


def test_cargo_path_dep_outside_the_repo_links_no_same_named_crate(tmp_path):
    repo = tmp_path / "repo"
    index = _collect(repo, {
        "Cargo.toml": '[workspace]\nmembers = ["crates/*"]\n',
        "crates/core/Cargo.toml": '[package]\nname = "core"\n',
        "crates/core/src/lib.rs": "",
        "crates/app/Cargo.toml": (
            '[package]\nname = "app"\n[dependencies]\ncore = { path = "../../../elsewhere/core" }\n'
        ),
        "crates/app/src/main.rs": "",
    })
    assert index.unit("cargo:app").deps == ()


def test_python_uv_workspace_and_path_sources(tmp_path):
    index = _collect(tmp_path, {
        # A virtual workspace root names no distribution: the fallback keeps it.
        "pyproject.toml": '[tool.uv.workspace]\nmembers = ["packages/*"]\n',
        "scripts/run.py": "",
        "packages/core/pyproject.toml": '[project]\nname = "Acme_Core"\n',
        "packages/core/src/acme/core.py": "",
        "packages/cli/pyproject.toml": (
            '[project]\nname = "acme-cli"\ndependencies = ["acme-core>=1", "acme-tools", "requests"]\n'
            # uv's list form: one source per marker.
            '[tool.uv.sources]\nacme-core = [{ workspace = true, marker = "python_version >= \'3.11\'" }]\n'
            'acme-tools = { git = "https://example.com/tools.git" }\n'
        ),
        "packages/cli/main.py": "",
        "packages/server/pyproject.toml": (
            '[project]\nname = "acme-server"\n'
            '[tool.uv.sources]\nlib = { path = "../../libs/renamed", editable = true }\n'
        ),
        "libs/renamed/pyproject.toml": '[project]\nname = "acme-lib"\n',
        "libs/tools/pyproject.toml": '[project]\nname = "acme-tools"\n',
    })
    assert _deps(index) == {
        "manifest:.": (),
        "python:acme-cli": ("python:acme-core",),
        "python:acme-core": (),
        "python:acme-lib": (),
        # A git source names an outside distribution, whatever the repo holds.
        "python:acme-tools": (),
        "python:acme-server": ("python:acme-lib",),
    }
    core = index.unit("python:acme-core")
    assert (core.name, core.root, core.manifest, core.source) == (
        "Acme_Core", "packages/core", "packages/core/pyproject.toml", "pyproject",
    )
    assert _owners(index, "packages/core/src/acme/core.py") == ["python:acme-core"]
    assert _owners(index, "scripts/run.py") == ["manifest:."]
    assert [u.id for u in index.dependents("python:acme-core")] == ["python:acme-cli"]


def test_python_poetry_path_deps_and_name_matched_deps(tmp_path):
    index = _collect(tmp_path, {
        "app/pyproject.toml": (
            '[tool.poetry]\nname = "app"\n'
            '[tool.poetry.dependencies]\npython = "^3.11"\nlib = { path = "../lib", develop = true }\n'
            '[tool.poetry.group.dev.dependencies]\ntestkit = { path = "../testkit" }\n'
            'tooling = { path = ".." }\n'
            # Outside the repo: links nothing, even though a unit has this name.
            'lib-utils = { path = "../../elsewhere/utils" }\n'
        ),
        "pyproject.toml": '[project]\nname = "root-tools"\n',
        "app/app.py": "",
        "lib/pyproject.toml": '[tool.poetry]\nname = "lib"\n',
        "testkit/pyproject.toml": '[tool.poetry]\nname = "testkit"\n',
        "web/pyproject.toml": (
            '[project]\nname = "web"\n'
            'dependencies = ["Lib.Utils @ file:///${PROJECT_ROOT}/../utils"]\n'
            '[project.optional-dependencies]\ntest = ["testkit[extra]>=1"]\n'
        ),
        "utils/pyproject.toml": '[project]\nname = "lib-utils"\n',
    })
    assert _deps(index) == {
        "python:app": ("python:lib", "python:root-tools", "python:testkit"),
        "python:lib": (),
        "python:lib-utils": (),
        "python:root-tools": (),
        "python:testkit": (),
        "python:web": ("python:lib-utils", "python:testkit"),
    }


def test_python_unit_beats_fallback_at_its_root(tmp_path):
    index = _collect(tmp_path, {
        "pkg/pyproject.toml": '[project]\nname = "pkg"\n',
        "pkg/setup.py": "",
        "pkg/m.py": "",
        "legacy/setup.py": "",
        "legacy/l.py": "",
        "bare/pyproject.toml": "[tool.ruff]\nline-length = 100\n",
    })
    assert set(index.units) == {"manifest:bare", "manifest:legacy", "python:pkg"}
    assert _owners(index, "pkg/m.py") == ["python:pkg"]


_POM = (
    '<project xmlns="http://maven.apache.org/POM/4.0.0">'
    "<modelVersion>4.0.0</modelVersion>{body}</project>"
)


def _parent(artifact: str, group: str = "com.acme") -> str:
    return f"<parent><groupId>{group}</groupId><artifactId>{artifact}</artifactId><version>1</version></parent>"


def _dep(coordinate: str, scope: str = "") -> str:
    group, artifact = coordinate.split(":")
    scope_tag = f"<scope>{scope}</scope>" if scope else ""
    return f"<dependency><groupId>{group}</groupId><artifactId>{artifact}</artifactId>{scope_tag}</dependency>"


def test_maven_reactor_modules_inherited_group_and_test_scope_deps(tmp_path):
    index = _collect(tmp_path, {
        "pom.xml": _POM.format(body=(
            "<groupId>com.acme</groupId><artifactId>parent</artifactId><version>1</version>"
            "<packaging>pom</packaging>"
            "<modules><module>core</module><module>app</module>"
            "<module>testkit</module><module>services</module></modules>"
        )),
        "core/pom.xml": _POM.format(body=_parent("parent") + "<artifactId>core</artifactId>"),
        "core/src/main/java/a/Core.java": "package a; class Core {}",
        "testkit/pom.xml": _POM.format(body=_parent("parent") + "<artifactId>testkit</artifactId>"),
        "app/pom.xml": _POM.format(body=(
            _parent("parent") + "<artifactId>app</artifactId><dependencies>"
            + _dep("com.acme:core") + _dep("com.acme:testkit", "test") + _dep("junit:junit", "test")
            + "</dependencies>"
        )),
        "services/pom.xml": _POM.format(body=(
            _parent("parent") + "<groupId>com.acme.svc</groupId><artifactId>services</artifactId>"
            "<packaging>pom</packaging><modules><module>api</module></modules>"
        )),
        "services/api/pom.xml": _POM.format(body=(
            _parent("services", "com.acme.svc") + "<artifactId>api</artifactId>"
            "<dependencies>" + _dep("com.acme:core") + "</dependencies>"
        )),
        "services/api/src/main/java/s/Api.java": "package s; class Api {}",
        # Outside the reactor: no unit, and the fallback leaves it too.
        "examples/demo/pom.xml": _POM.format(body="<groupId>x</groupId><artifactId>demo</artifactId>"),
        "examples/demo/Demo.java": "class Demo {}",
    })
    assert _deps(index) == {
        "maven:com.acme.svc:api": ("maven:com.acme:core",),
        "maven:com.acme.svc:services": (),
        "maven:com.acme:app": ("maven:com.acme:core", "maven:com.acme:testkit"),
        "maven:com.acme:core": (),
        "maven:com.acme:parent": (),
        "maven:com.acme:testkit": (),
    }
    api = index.unit("maven:com.acme.svc:api")
    assert (api.name, api.root, api.manifest, api.source) == (
        "api", "services/api", "services/api/pom.xml", "maven",
    )
    assert index.unit("maven:com.acme:parent").root == ""
    assert _owners(index, "services/api/src/main/java/s/Api.java") == ["maven:com.acme.svc:api"]
    assert _owners(index, "examples/demo/Demo.java") == ["maven:com.acme:parent"]


def test_maven_without_root_pom_falls_back(tmp_path):
    index = _collect(tmp_path, {
        "lib/pom.xml": _POM.format(body="<groupId>g</groupId><artifactId>lib</artifactId>"),
        "lib/src/main/java/L.java": "class L {}",
    })
    assert list(index.units) == ["manifest:lib"]


def test_python_unreadable_pyproject_falls_back_alone(tmp_path):
    _write(tmp_path, {
        "good/pyproject.toml": '[project]\nname = "good"\n',
        "good/g.py": "",
    })
    (tmp_path / "bad").mkdir()
    (tmp_path / "bad" / "pyproject.toml").write_bytes(b'[project]\nname = "caf\xe9"\n')
    (tmp_path / "bad" / "b.py").write_text("", encoding="utf-8")
    index = collect_build_units(_ctx(tmp_path))
    assert set(index.units) == {"manifest:bad", "python:good"}


def test_python_path_source_to_a_dropped_duplicate_links_its_manifest(tmp_path):
    index = _collect(tmp_path, {
        "a/dup/pyproject.toml": '[project]\nname = "dup"\n',
        "b/dup/pyproject.toml": '[project]\nname = "Dup"\n',
        "b/dup/d.py": "",
        "app/pyproject.toml": (
            '[project]\nname = "app"\n[tool.uv.sources]\nother = { path = "../b/dup" }\n'
        ),
        "web/pyproject.toml": (
            '[project]\nname = "web"\n[tool.uv.sources]\nkept = { path = "../a/dup" }\n'
        ),
    })
    assert index.unit("python:dup").root == "a/dup"
    assert index.unit("python:app").deps == ("manifest:b/dup",)
    assert index.unit("python:web").deps == ("python:dup",)
    assert _owners(index, "b/dup/d.py") == ["manifest:b/dup"]


def test_ruby_path_linked_gems(tmp_path):
    index = _collect(tmp_path, {
        "app/Gemfile": 'source "https://rubygems.org"\ngem "lib", path: "../lib"\n',
        "app/app.rb": "",
        "lib/lib.gemspec": (
            'Gem::Specification.new do |spec|\n  spec.name = "lib"\nend\n'
        ),
        "lib/Gemfile": 'source "https://rubygems.org"\ngemspec\n',
        "lib/lib.rb": "",
    })
    assert _deps(index) == {
        "ruby:app": ("ruby:lib",),
        "ruby:lib": (),
    }
    app = index.unit("ruby:app")
    assert (app.name, app.root, app.manifest, app.source) == (
        "app", "app", "app/Gemfile", "gemfile",
    )
    lib = index.unit("ruby:lib")
    assert (lib.name, lib.root, lib.manifest, lib.source) == (
        "lib", "lib", "lib/lib.gemspec", "gemspec",
    )
    assert _owners(index, "lib/lib.rb") == ["ruby:lib"]
    assert [u.id for u in index.dependents("ruby:lib")] == ["ruby:app"]


def test_ruby_path_dep_outside_the_repo_links_nothing(tmp_path):
    index = _collect(tmp_path, {
        "app/Gemfile": (
            "gem 'lib', path: '../lib'\n"
            "gem 'gone', :path => '../../elsewhere'\n"
        ),
        "lib/lib.gemspec": 'Gem::Specification.new "lib", "1.0" do |s|\nend\n',
        "lib/lib.rb": "",
    })
    assert _deps(index) == {"ruby:app": ("ruby:lib",), "ruby:lib": ()}
    assert index.unit("ruby:lib").name == "lib"


def test_ruby_unreadable_gemfile_and_gemspec_fall_back(tmp_path):
    _write(tmp_path, {
        "good/good.gemspec": (
            'Gem::Specification.new do |spec|\n  spec.name = "good"\nend\n'
        ),
        "good/g.rb": "",
    })
    (tmp_path / "bad").mkdir()
    (tmp_path / "bad" / "bad.gemspec").write_bytes(
        b'Gem::Specification.new do |spec|\n  spec.name = "caf\xe9"\nend\n'
    )
    (tmp_path / "bad" / "Gemfile").write_text("", encoding="utf-8")
    (tmp_path / "bad" / "b.rb").write_text("", encoding="utf-8")
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "Gemfile").write_bytes(b'gem "x", path: "../go\xffod"\n')
    (tmp_path / "broken" / "k.rb").write_text("", encoding="utf-8")
    index = collect_build_units(_ctx(tmp_path))
    assert set(index.units) == {"manifest:bad", "manifest:broken", "ruby:good"}


def test_ruby_duplicate_gem_name_keeps_first_root(tmp_path):
    index = _collect(tmp_path, {
        "a/dup/dup.gemspec": (
            'Gem::Specification.new do |spec|\n  spec.name = "dup"\nend\n'
        ),
        "a/dup/Gemfile": 'source "https://rubygems.org"\ngemspec\n',
        "a/dup/d.rb": "",
        "b/dup/dup.gemspec": (
            'Gem::Specification.new do |spec|\n  spec.name = "dup"\nend\n'
        ),
        "b/dup/Gemfile": 'source "https://rubygems.org"\ngemspec\n',
        "b/dup/d.rb": "",
        "app/Gemfile": 'gem "dup", path: "../a/dup"\ngem "dup", path: "../b/dup"\n',
    })
    assert index.unit("ruby:dup").root == "a/dup"
    assert index.unit("ruby:app").deps == ("ruby:dup",)
    assert _owners(index, "b/dup/d.rb") == ["manifest:b/dup"]


def test_ruby_multiline_path_dep_links(tmp_path):
    index = _collect(tmp_path, {
        "app/Gemfile": (
            'source "https://rubygems.org"\n'
            'gem "lib",\n'
            '  path: "../lib"\n'
            'gem "gone",\n'
            '  git: "https://example.com/gone.git"\n'
        ),
        "app/app.rb": "",
        "lib/lib.gemspec": (
            'Gem::Specification.new do |spec|\n  spec.name = "lib"\nend\n'
        ),
        "lib/lib.rb": "",
    })
    assert _deps(index) == {"ruby:app": ("ruby:lib",), "ruby:lib": ()}


def test_ruby_interpolated_spec_name_falls_back_to_stem(tmp_path):
    index = _collect(tmp_path, {
        "lib/railsy.gemspec": (
            'Gem::Specification.new do |spec|\n  spec.name = "rails_#{x}"\nend\n'
        ),
        "lib/lib.rb": "",
    })
    assert index.unit("ruby:railsy").name == "railsy"
    assert index.unit("ruby:railsy").manifest == "lib/railsy.gemspec"


def test_ruby_files_without_manifests_get_no_unit(tmp_path):
    index = _collect(tmp_path, {
        "lib/a.rb": "",
        "Gemfile.lock": "GEM\n  specs:\n    rake (13.0.0)\n",
    })
    assert set(index.units) == set()


def test_python_poetry_legacy_dev_dependencies(tmp_path):
    index = _collect(tmp_path, {
        "app/pyproject.toml": (
            '[tool.poetry]\nname = "app"\n'
            '[tool.poetry.dev-dependencies]\ntestkit = { path = "../testkit", develop = true }\n'
            'helpers = "*"\n'
        ),
        "app/app.py": "",
        "testkit/pyproject.toml": '[tool.poetry]\nname = "testkit"\n',
        "helpers/pyproject.toml": '[tool.poetry]\nname = "helpers"\n',
    })
    assert index.unit("python:app").deps == ("python:helpers", "python:testkit")


def test_python_marker_split_uv_source_keeps_the_workspace_edge(tmp_path):
    index = _collect(tmp_path, {
        "core/pyproject.toml": '[project]\nname = "core"\n',
        "core/c.py": "",
        "cli/pyproject.toml": (
            '[project]\nname = "cli"\ndependencies = ["core", "ext"]\n[tool.uv.sources]\n'
            'core = [\n  { workspace = true, marker = "sys_platform == \'linux\'" },\n'
            '  { index = "mirror", marker = "sys_platform != \'linux\'" },\n]\n'
            'ext = [{ index = "mirror" }, { url = "https://example.com/ext.whl" }]\n'
        ),
        "ext/pyproject.toml": '[project]\nname = "ext"\n',
    })
    assert index.unit("python:cli").deps == ("python:core",)


def test_maven_unparsed_or_unresolved_module_falls_back(tmp_path):
    _write(tmp_path, {
        "pom.xml": _POM.format(body=(
            "<groupId>g</groupId><artifactId>root</artifactId><packaging>pom</packaging>"
            "<modules><module>a</module><module>bad</module><module>prop</module></modules>"
        )),
        "a/pom.xml": _POM.format(body=_parent("root", "g") + "<artifactId>a</artifactId>"),
        "a/src/main/java/A.java": "class A {}",
        "prop/pom.xml": _POM.format(body=_parent("root", "g") + "<artifactId>${missing}</artifactId>"),
        "prop/src/main/java/P.java": "class P {}",
    })
    (tmp_path / "bad").mkdir()
    (tmp_path / "bad" / "pom.xml").write_bytes(b"<project><artifactId>caf\xe9</artifactId><oops></project>")
    index = collect_build_units(_ctx(tmp_path))
    assert set(index.units) == {"manifest:bad", "manifest:prop", "maven:g:a", "maven:g:root"}
    assert _owners(index, "prop/src/main/java/P.java") == ["manifest:prop"]


def test_sbt_projects_with_depends_on(tmp_path):
    index = _collect(tmp_path, {
        "build.sbt": (
            'lazy val core = project.in(file("core"))\n'
            'lazy val app = project.in(file("app")).dependsOn(core)\n'
        ),
        "core/src/main/scala/Core.scala": "package core; class Core {}",
        "app/src/main/scala/App.scala": "package app; class App {}",
    })
    assert _deps(index) == {"manifest:.": (), "scala:core": (), "scala:app": ("scala:core",)}
    app = index.unit("scala:app")
    assert (app.root, app.manifest, app.name, app.source) == ("app", "build.sbt", "app", "sbt")
    assert _owners(index, "app/src/main/scala/App.scala") == ["scala:app"]
    assert _owners(index, "core/src/main/scala/Core.scala") == ["scala:core"]


def test_sbt_depends_on_multiple_dependencies(tmp_path):
    index = _collect(tmp_path, {
        "build.sbt": (
            'lazy val core = project.in(file("core"))\n'
            'lazy val util = project.in(file("util"))\n'
            'lazy val app = project.in(file("app")).dependsOn(core, util)\n'
        ),
        "core/src/main/scala/Core.scala": "package core; class Core {}",
        "util/src/main/scala/Util.scala": "package util; class Util {}",
        "app/src/main/scala/App.scala": "package app; class App {}",
    })
    assert _deps(index) == {
        "manifest:.": (),
        "scala:core": (),
        "scala:util": (),
        "scala:app": ("scala:core", "scala:util"),
    }
    assert [u.id for u in index.dependents("scala:core")] == ["scala:app"]


def test_sbt_depends_on_with_configuration_mapping(tmp_path):
    """Test dependsOn with configuration mappings like core % Test."""
    index = _collect(tmp_path, {
        "build.sbt": (
            'lazy val core = project.in(file("core"))\n'
            'lazy val app = project.in(file("app")).dependsOn(core % "test->test")\n'
        ),
        "core/src/main/scala/Core.scala": "package core; class Core {}",
        "app/src/main/scala/App.scala": "package app; class App {}",
    })
    assert _deps(index) == {"manifest:.": (), "scala:core": (), "scala:app": ("scala:core",)}


def test_sbt_aggregate_from_issue_5807(tmp_path):
    """Root aggregate without own sources gives no scala:root; with sources it does."""
    index = _collect(tmp_path, {
        "build.sbt": (
            'lazy val root = project.in(file(".")).aggregate(core, app)\n'
            'lazy val core = project.in(file("core"))\n'
            'lazy val app = project.in(file("app")).dependsOn(core)\n'
        ),
        "core/src/main/scala/Core.scala": "package core; class Core {}",
        "app/src/main/scala/App.scala": "package app; class App {}",
    })
    assert _deps(index) == {"manifest:.": (), "scala:app": ("scala:core",), "scala:core": ()}
    assert "scala:root" not in index.units  # aggregate-only root without sources
    # The aggregate-only root keeps a manifest:. unit so root-level files have an owner.
    assert set(index.units) == {"scala:core", "scala:app", "manifest:."}
    assert index.unit("scala:app") is not None


def test_sbt_aggregate_root_owns_root_level_files(tmp_path):
    index = _collect(tmp_path, {
        "build.sbt": (
            'lazy val root = project.in(file(".")).aggregate(core)\n'
            'lazy val core = project.in(file("core"))\n'
        ),
        "project/Deps.scala": "object Deps",
        "core/src/main/scala/Core.scala": "package core; class Core {}",
    })
    assert _owners(index, "project/Deps.scala") == ["manifest:."]
    assert _owners(index, "core/src/main/scala/Core.scala") == ["scala:core"]


def test_sbt_root_project_with_own_sources_is_a_unit(tmp_path):
    """Root project with src/main/scala files gives scala:root."""
    index = _collect(tmp_path, {
        "build.sbt": (
            'lazy val root = project.in(file("."))\n'
        ),
        "src/main/scala/R.scala": "package r\nclass R",
    })
    assert "scala:root" in index.units
    root = index.unit("scala:root")
    assert root.root == ""
    assert root.manifest == "build.sbt"


def test_sbt_single_project_build_falls_back(tmp_path):
    """Single-project build falls back to manifest:. when no subprojects."""
    index = _collect(tmp_path, {
        "build.sbt": "ThisBuild / scalaVersion := \"3.3.0\"\n",  # No subproject definitions
        "src/main/scala/x/X.scala": "package x; class X {}",
    })
    assert set(index.units) == {"manifest:."}
    assert _owners(index, "src/main/scala/x/X.scala") == ["manifest:."]


def test_sbt_depends_on_self_not_included(tmp_path):
    """A project's self-dependency is not included in its deps."""
    index = _collect(tmp_path, {
        "build.sbt": (
            'lazy val app = project.in(file("app")).dependsOn(app)\n'
        ),
        "app/src/main/scala/App.scala": "package app; class App {}",
    })
    assert _deps(index) == {"manifest:.": (), "scala:app": ()}


def test_sbt_depends_on_missing_project_not_included(tmp_path):
    """dependsOn to a project not in the repo doesn't create a missing dep."""
    index = _collect(tmp_path, {
        "build.sbt": (
            'lazy val app = project.in(file("app")).dependsOn(missing)\n'
        ),
        "app/src/main/scala/App.scala": "package app; class App {}",
    })
    assert _deps(index) == {"manifest:.": (), "scala:app": ()}


def test_sbt_multiple_depends_on_calls(tmp_path):
    """Test multiple dependsOn calls in the same project."""
    index = _collect(tmp_path, {
        "build.sbt": (
            'lazy val core = project.in(file("core"))\n'
            'lazy val util = project.in(file("util"))\n'
            'lazy val app = project.in(file("app"))'
            '.dependsOn(core)'
            '.dependsOn(util)\n'
        ),
        "core/src/main/scala/Core.scala": "package core; class Core {}",
        "util/src/main/scala/Util.scala": "package util; class Util {}",
        "app/src/main/scala/App.scala": "package app; class App {}",
    })
    assert _deps(index) == {"manifest:.": (), "scala:core": (), "scala:util": (), "scala:app": ("scala:core", "scala:util")}


_SBT_THREE = (
    'lazy val core = project.in(file("core"))\n'
    'lazy val util = project.in(file("util"))\n'
)


def _sbt_app_deps(tmp_path, tail: str):
    index = _collect(tmp_path, {
        "build.sbt": _SBT_THREE + tail,
        "core/src/main/scala/Core.scala": "package core; class Core {}",
        "util/src/main/scala/Util.scala": "package util; class Util {}",
        "app/src/main/scala/App.scala": "package app; class App {}",
    })
    return index.unit("scala:app").deps


def test_sbt_depends_on_seq_keeps_every_dependency(tmp_path):
    deps = _sbt_app_deps(
        tmp_path, 'lazy val app = project.in(file("app")).dependsOn(Seq(core, util): _*)\n'
    )
    assert deps == ("scala:core", "scala:util")


def test_sbt_depends_on_seq_with_configuration_mapping(tmp_path):
    deps = _sbt_app_deps(
        tmp_path,
        'lazy val app = project.in(file("app"))\n'
        '  .dependsOn(Seq(core % "test->test", util): _*)\n',
    )
    assert deps == ("scala:core", "scala:util")


def test_sbt_depends_on_of_unmatched_declaration_is_not_attributed(tmp_path):
    deps = _sbt_app_deps(
        tmp_path,
        'lazy val app = project.in(file("app"))\n'
        'lazy val other = (project in file("other")).dependsOn(core)\n',
    )
    assert deps == ()


def test_sbt_modifier_prefixed_declaration_ends_the_previous_project(tmp_path):
    index = _collect(tmp_path, {
        "build.sbt": (
            'lazy val core = project.in(file("core"))\n'
            'lazy val app = project.in(file("app"))\n'
            'private lazy val util = project.in(file("util"))\n'
            '  .dependsOn(core)\n'
        ),
        "core/src/main/scala/Core.scala": "package core; class Core {}",
        "util/src/main/scala/Util.scala": "package util; class Util {}",
        "app/src/main/scala/App.scala": "package app; class App {}",
    })
    assert _deps(index) == {
        "manifest:.": (),
        "scala:core": (),
        "scala:app": (),
        "scala:util": ("scala:core",),
    }


def test_sbt_infix_depends_on(tmp_path):
    deps = _sbt_app_deps(
        tmp_path, 'lazy val app = project.in(file("app")) dependsOn core dependsOn (util)\n'
    )
    assert deps == ("scala:core", "scala:util")


def test_sbt_commented_out_depends_on_adds_no_edge(tmp_path):
    deps = _sbt_app_deps(
        tmp_path,
        'lazy val app = project.in(file("app"))\n'
        '  // .dependsOn(core)\n'
        '  /* .dependsOn(util) */\n',
    )
    assert deps == ()


def test_sbt_parent_relative_project_claims_nothing_in_the_repo(tmp_path):
    index = _collect(tmp_path, {
        "build.sbt": (
            'lazy val common = project.in(file("../common"))\n'
            'lazy val app = project.in(file("app")).dependsOn(common)\n'
        ),
        "common/src/main/scala/C.scala": "package c; class C {}",
        "app/src/main/scala/App.scala": "package app; class App {}",
    })
    assert "scala:common" not in index.units
    assert index.unit("scala:app").deps == ()
    assert _owners(index, "common/src/main/scala/C.scala") == ["manifest:."]


def test_sbt_implicit_root_sources_keep_an_owner(tmp_path):
    index = _collect(tmp_path, {
        "build.sbt": 'lazy val core = project.in(file("core"))\n',
        "src/main/scala/R.scala": "package r; class R {}",
        "core/src/main/scala/Core.scala": "package core; class Core {}",
    })
    assert _owners(index, "src/main/scala/R.scala") == ["manifest:."]
    assert _owners(index, "core/src/main/scala/Core.scala") == ["scala:core"]


def test_sbt_unreadable_build_sbt_falls_back(tmp_path, monkeypatch):
    """Unreadable build.sbt falls back to manifest:."""
    # Monkeypatch Path.read_text to raise OSError for build.sbt files
    original_read = Path.read_text

    def mock_read(self, *args, **kwargs):
        if self.name == "build.sbt":
            raise OSError("Permission denied")
        return original_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", mock_read)

    index = _collect(tmp_path, {
        "build.sbt": (
            'lazy val core = project.in(file("core"))\n'
            'lazy val app = project.in(file("app")).dependsOn(core)\n'
        ),
        "core/src/main/scala/Core.scala": "package core; class Core {}",
        "app/src/main/scala/App.scala": "package app; class App {}",
    })
    # Unreadable build.sbt falls back to manifest:.
    assert set(index.units) == {"manifest:."}
    assert _owners(index, "core/src/main/scala/Core.scala") == ["manifest:."]
    assert _owners(index, "app/src/main/scala/App.scala") == ["manifest:."]


_CMAKE_FIXTURE = Path(__file__).parents[2] / "fixtures" / "cmake_build_units"


def test_cmake_targets_link_deps_and_shared_library(tmp_path):
    # Issue #5775's layout: An -> Bn -> Cn slices, A1-A3 sharing ACommon.
    shutil.copytree(_CMAKE_FIXTURE, tmp_path, dirs_exist_ok=True)
    index = collect_build_units(_ctx(tmp_path))
    deps = _deps(index)

    assert deps["cmake:ACommon"] == ()
    assert deps["cmake:A1"] == ("cmake:ACommon", "cmake:B1")
    assert deps["cmake:A2"] == ("cmake:ACommon", "cmake:B2")
    assert deps["cmake:B1"] == ("cmake:C1",)
    assert deps["cmake:C1"] == ()  # Threads::Threads is third-party
    assert deps["cmake:app"] == ("cmake:A1", "cmake:A2", "cmake:A3")
    assert "cmake:B1" not in deps["cmake:A2"]
    assert _owners(index, "A/A2/src/a2_model.cpp") == ["cmake:A2"]
    assert _owners(index, "A/ACommon/include/acommon/acommon.h") == ["cmake:ACommon"]
    assert index.unit("cmake:A1").manifest == "A/A1/CMakeLists.txt"


def test_cmake_targets_at_the_repo_root_own_only_their_sources(tmp_path):
    index = _collect(tmp_path, {
        "CMakeLists.txt": (
            "add_library(core src/core/a.cpp)\n"
            "add_executable(tool src/tool/main.cpp)\n"
            "target_link_libraries(tool PRIVATE core)\n"
        ),
        "src/core/a.cpp": "",
        "src/tool/main.cpp": "",
        "src/core/a.h": "",
    })
    assert index.unit("cmake:core").manifest == "CMakeLists.txt"
    assert index.unit("cmake:core").root == ""
    assert _deps(index)["cmake:tool"] == ("cmake:core",)
    assert _owners(index, "src/core/a.cpp") == ["cmake:core"]
    assert _owners(index, "src/tool/main.cpp") == ["cmake:tool"]
    # A file no target lists falls to the root, which both targets share.
    assert _owners(index, "src/core/a.h") == ["cmake:core", "cmake:tool"]


def test_cmake_adapter_leaves_bazel_targets_out(tmp_path):
    index = _collect(tmp_path, {
        "CMakeLists.txt": "add_library(core a.cpp)\n",
        "a.cpp": "",
        "MODULE.bazel": "",
        "lib/BUILD": 'cc_library(name = "util", srcs = ["u.cc"])\n',
        "lib/u.cc": "",
    })
    assert [u.id for u in index.units.values() if u.ecosystem == "cmake"] == ["cmake:core"]
    assert _owners(index, "lib/u.cc") == ["cmake:core"]


def test_cmake_headers_under_a_public_include_dir_outside_the_root(tmp_path):
    index = _collect(tmp_path, {
        "CMakeLists.txt": "add_subdirectory(src/foo)\nadd_subdirectory(src/bar)\n",
        "src/foo/CMakeLists.txt": (
            "add_library(foo foo.cpp)\n"
            "target_include_directories(foo PUBLIC ../../include)\n"
        ),
        "src/foo/foo.cpp": "",
        "src/bar/CMakeLists.txt": "add_library(bar bar.cpp)\n",
        "src/bar/bar.cpp": "",
        "include/foo/foo.h": "",
        "include/foo/detail/impl.hpp": "",
        "include/README.md": "",
    })
    assert _owners(index, "include/foo/foo.h") == ["cmake:foo"]
    assert _owners(index, "include/foo/detail/impl.hpp") == ["cmake:foo"]
    assert _owners(index, "include/README.md") == []  # not a header


def test_cmake_include_dir_two_targets_declare_gives_both_its_headers(tmp_path):
    index = _collect(tmp_path, {
        "CMakeLists.txt": "add_subdirectory(src/foo)\nadd_subdirectory(src/bar)\n",
        "src/foo/CMakeLists.txt": (
            "add_library(foo foo.cpp)\n"
            "target_include_directories(foo PUBLIC ../../include/)\n"
        ),
        "src/foo/foo.cpp": "",
        "src/bar/CMakeLists.txt": (
            "add_library(bar bar.cpp)\n"
            "target_include_directories(bar INTERFACE ../../include)\n"
        ),
        "src/bar/bar.cpp": "",
        "include/shared.h": "",
    })
    assert _owners(index, "include/shared.h") == ["cmake:bar", "cmake:foo"]
    assert _owners(index, "src/foo/foo.cpp") == ["cmake:foo"]


_CORE_AND_UTIL = {
    "src/core/CMakeLists.txt": "add_library(core core.cpp)\ntarget_link_libraries(core PUBLIC util)\n",
    "src/core/core.cpp": "",
    "src/util/CMakeLists.txt": "add_library(util u.cpp)\n",
    "src/util/u.cpp": "",
    "src/fmt/CMakeLists.txt": "add_library(fmt f.cpp)\n",
    "src/fmt/f.cpp": "",
}


_SUBDIRS = "add_subdirectory(src/core)\nadd_subdirectory(src/util)\nadd_subdirectory(src/fmt)\n"
_EXTEND_CORE = "target_sources(core PRIVATE extra.cpp)\ntarget_link_libraries(core PRIVATE fmt)\n"


@pytest.mark.parametrize(
    ("files", "extra"),
    [
        # The stub's root "" sorts before "src/core".
        ({"CMakeLists.txt": _SUBDIRS + _EXTEND_CORE, "extra.cpp": ""}, "extra.cpp"),
        # The stub's root "tests" sorts after "src/core".
        (
            {
                "CMakeLists.txt": _SUBDIRS + "add_subdirectory(tests)\n",
                "tests/CMakeLists.txt": _EXTEND_CORE,
                "tests/extra.cpp": "",
            },
            "tests/extra.cpp",
        ),
    ],
    ids=["stub-sorts-first", "stub-sorts-last"],
)
def test_cmake_target_sources_from_another_file_merge_into_the_declared_target(
    tmp_path, files, extra
):
    index = _collect(tmp_path, {**_CORE_AND_UTIL, **files})
    core = index.unit("cmake:core")
    assert (core.root, core.manifest) == ("src/core", "src/core/CMakeLists.txt")
    assert core.deps == ("cmake:fmt", "cmake:util")
    assert _owners(index, "src/core/core.cpp") == ["cmake:core"]
    assert _owners(index, extra) == ["cmake:core"]


def test_cmake_stub_without_a_declaring_file_gives_no_unit(tmp_path):
    index = _collect(tmp_path, {
        "CMakeLists.txt": "add_library(core core.cpp)\ntarget_sources(ghost PRIVATE g.cpp)\n",
        "core.cpp": "",
        "g.cpp": "",
    })
    assert list(index.units) == ["cmake:core"]


def test_cmake_duplicate_target_name_keeps_the_root_that_sorts_first(tmp_path):
    index = _collect(tmp_path, {
        "z/CMakeLists.txt": "add_library(core z.cpp)\n",
        "z/z.cpp": "",
        "a/b/CMakeLists.txt": "add_library(core ab.cpp)\n",
        "a/b/ab.cpp": "",
    })
    # Not the shallower one: "a/b" sorts before "z".
    assert index.unit("cmake:core").root == "a/b"


def test_cmake_half_written_file_keeps_its_target_and_its_siblings(tmp_path):
    index = _collect(tmp_path, {
        "CMakeLists.txt": "add_subdirectory(good)\nadd_subdirectory(bad)\n",
        "good/CMakeLists.txt": "add_library(good g.cpp)\n",
        "good/g.cpp": "",
        # Unclosed calls: the tokenizer recovers what it can.
        "bad/CMakeLists.txt": "add_library(bad b.cpp\n  target_link_libraries(\n",
        "bad/b.cpp": "",
    })
    assert set(index.units) == {"cmake:bad", "cmake:good"}
    assert _owners(index, "good/g.cpp") == ["cmake:good"]
    assert _owners(index, "bad/b.cpp") == ["cmake:bad"]
    assert index.failed_ecosystems == frozenset()


def test_cmake_file_declaring_no_target_gives_no_unit(tmp_path):
    index = _collect(tmp_path, {"CMakeLists.txt": "))((( $<\n", "a.cpp": ""})
    assert list(index.units) == []
    assert index.failed_ecosystems == frozenset()


def test_cmake_deps_outside_the_repo_are_dropped(tmp_path):
    outside = tmp_path / "outside"
    _write(outside, {"CMakeLists.txt": "add_library(ext e.cpp)\n", "e.cpp": ""})
    index = _collect(tmp_path / "repo", {
        "CMakeLists.txt": (
            "add_subdirectory(../outside outside)\n"
            "add_executable(app main.cpp)\n"
            "target_link_libraries(app PRIVATE ext fmt::fmt -lm)\n"
        ),
        "main.cpp": "",
    })
    assert list(index.units) == ["cmake:app"]
    assert _deps(index)["cmake:app"] == ()


def test_cmake_target_declared_in_if_and_else_arms_owns_both_arms(tmp_path):
    index = _collect(tmp_path, {
        "CMakeLists.txt": (
            "if(WIN32)\n  add_executable(tool win.cpp)\n"
            "else()\n  add_executable(tool posix.cpp)\nendif()\n"
            "target_link_libraries(tool PRIVATE core)\n"
            "add_library(core c.cpp)\n"
        ),
        "win.cpp": "",
        "posix.cpp": "",
        "c.cpp": "",
    })
    assert _owners(index, "win.cpp") == ["cmake:tool"]
    assert _owners(index, "posix.cpp") == ["cmake:tool"]
    assert _deps(index)["cmake:tool"] == ("cmake:core",)


def test_cmake_include_dir_with_a_colon_is_read_and_a_drive_path_is_not():
    # In-memory: Windows cannot create a directory named ``a:b``.
    headers = ["C/x.h", "third_party/a:b/include/x.h"]
    assert cmake_adapter._headers_under(["third_party/a:b/include"], headers) == [
        "third_party/a:b/include/x.h"
    ]
    assert cmake_adapter._headers_under(["C:/x", "C:"], headers) == []


def test_cmake_consumer_include_dir_leaves_a_nested_library_its_headers(tmp_path):
    index = _collect(tmp_path, {
        "CMakeLists.txt": (
            "add_subdirectory(src/lib)\n"
            "add_executable(app src/main.cpp)\n"
            "target_include_directories(app PUBLIC src)\n"
            "target_link_libraries(app PRIVATE lib)\n"
        ),
        "src/main.cpp": "",
        "src/app.h": "",
        "src/lib/CMakeLists.txt": "add_library(lib lib.cpp)\n",
        "src/lib/lib.cpp": "",
        "src/lib/lib.h": "",
    })
    assert _owners(index, "src/lib/lib.h") == ["cmake:lib"]
    assert _owners(index, "src/app.h") == ["cmake:app"]


def test_cmake_target_call_before_its_declaration_keeps_the_target(tmp_path):
    index = _collect(tmp_path, {
        "CMakeLists.txt": (
            "if(X)\n  target_include_directories(foo PUBLIC inc)\nendif()\n"
            "add_library(foo a.cpp)\n"
        ),
        "a.cpp": "",
    })
    assert list(index.units) == ["cmake:foo"]
    assert _owners(index, "a.cpp") == ["cmake:foo"]


def test_cmake_root_target_keeps_the_root_gem_unit(tmp_path):
    index = _collect(tmp_path, {
        "CMakeLists.txt": "add_library(core c.cpp)\n",
        "c.cpp": "",
        "Gemfile": "",
        "lib/x.rb": "",
    })
    assert set(index.units) == {"cmake:core", "ruby:."}
    assert _owners(index, "c.cpp") == ["cmake:core"]
    assert _owners(index, "lib/x.rb") == ["ruby:."]


@pytest.mark.xfail(
    strict=True,
    reason="the CMake parser reads add_library(<name> ALIAS <target>) as a library of its own",
)
def test_cmake_dep_on_an_alias_links_the_aliased_target(tmp_path):
    index = _collect(tmp_path, {
        "CMakeLists.txt": (
            "add_library(core c.cpp)\n"
            "add_library(proj::core ALIAS core)\n"
            "add_executable(app m.cpp)\n"
            "target_link_libraries(app PRIVATE proj::core)\n"
        ),
        "c.cpp": "",
        "m.cpp": "",
    })
    assert set(index.units) == {"cmake:app", "cmake:core"}
    assert _deps(index)["cmake:app"] == ("cmake:core",)


def test_dart_path_deps_and_dev_deps_linked(tmp_path):
    index = _collect(tmp_path, {
        "app/pubspec.yaml": (
            "name: app\n"
            "dependencies:\n"
            "  lib:\n"
            "    path: ../lib\n"
            "dev_dependencies:\n"
            "  testkit:\n"
            "    path: ../testkit\n"
        ),
        "app/lib/main.dart": "void main() {}",
        "lib/pubspec.yaml": "name: lib\n",
        "lib/lib/lib.dart": "class Lib {}\n",
        "testkit/pubspec.yaml": "name: testkit\n",
        "testkit/test_test.dart": "",
    })
    assert _deps(index) == {
        "dart:app": ("dart:lib", "dart:testkit"),
        "dart:lib": (),
        "dart:testkit": (),
    }
    app = index.unit("dart:app")
    assert (app.root, app.manifest, app.name, app.source) == (
        "app", "app/pubspec.yaml", "app", "pubspec"
    )
    assert _owners(index, "app/lib/main.dart") == ["dart:app"]
    assert _owners(index, "lib/lib/lib.dart") == ["dart:lib"]


def test_dart_path_dep_outside_repo_links_nothing(tmp_path):
    index = _collect(tmp_path, {
        "app/pubspec.yaml": (
            "name: app\n"
            "dependencies:\n"
            "  other: {path: ../../elsewhere}\n"
        ),
        "elsewhere/pubspec.yaml": "name: other\n",
        "elsewhere/other.dart": "",
        "app/main.dart": "void main() {}",
    })
    # The path dep points outside the repo (../../elsewhere from app/),
    # so it links nothing even though there's a package with that name
    assert _deps(index) == {"dart:app": (), "dart:other": ()}


def test_dart_hosted_dep_named_like_in_repo_links_nothing(tmp_path):
    index = _collect(tmp_path, {
        "app/pubspec.yaml": (
            "name: app\n"
            "dependencies:\n"
            "  http: ^1.0.0\n"
        ),
        "http/pubspec.yaml": "name: http\n",
        "http/http.dart": "",
        "app/main.dart": "void main() {}",
    })
    assert _deps(index) == {"dart:app": (), "dart:http": ()}


def test_dart_unparseable_pubspec_falls_back(tmp_path):
    index = _collect(tmp_path, {
        "good/pubspec.yaml": "name: good\n",
        "good/g.dart": "class Good {}\n",
        "bad/pubspec.yaml": "name: [broken\n",
        "bad/b.dart": "class Bad {}\n",
    })
    assert set(index.units) == {"dart:good", "manifest:bad"}
    assert _owners(index, "bad/b.dart") == ["manifest:bad"]


def test_dart_non_utf8_pubspec_falls_back_alone(tmp_path):
    _write(tmp_path, {"good/pubspec.yaml": "name: good\n", "good/g.dart": "class Good {}\n",
                      "bad/b.dart": "class Bad {}\n"})
    (tmp_path / "bad").mkdir(exist_ok=True)
    (tmp_path / "bad/pubspec.yaml").write_bytes(b"name: bad\n# \xff\xfe\n")
    index = collect_build_units(_ctx(tmp_path))
    assert set(index.units) == {"dart:good", "manifest:bad"}
    assert "dart" not in index.failed_ecosystems


def test_dart_pubspec_with_an_impossible_date_falls_back_alone(tmp_path):
    index = _collect(tmp_path, {
        "good/pubspec.yaml": "name: good\n", "good/g.dart": "class Good {}\n",
        "bad/pubspec.yaml": "name: bad\ncreated: 2023-02-30\n", "bad/b.dart": "class Bad {}\n",
    })
    assert set(index.units) == {"dart:good", "manifest:bad"}
    assert "dart" not in index.failed_ecosystems


def test_dart_pub_workspace_root_ruled_out(tmp_path):
    index = _collect(tmp_path, {
        "pubspec.yaml": (
            "environment:\n"
            "  sdk: '>=3.0.0'\n"
            "workspace:\n"
            "  - pkgs/a\n"
            "  - pkgs/b\n"
        ),
        "pkgs/a/pubspec.yaml": (
            "name: a\n"
            "dependencies:\n"
            "  b: {path: ../b}\n"
        ),
        "pkgs/a/a.dart": "class A {}\n",
        "pkgs/b/pubspec.yaml": "name: b\n",
        "pkgs/b/b.dart": "class B {}\n",
    })
    assert set(index.units) == {"dart:a", "dart:b"}
    assert _owners(index, "pubspec.yaml") == []
    assert index.unit("dart:a").deps == ("dart:b",)


def test_dart_duplicate_name_keeps_first_root(tmp_path):
    index = _collect(tmp_path, {
        "a/pubspec.yaml": "name: same\n",
        "a/a.dart": "class A {}\n",
        "b/pubspec.yaml": "name: same\n",
        "b/b.dart": "class B {}\n",
    })
    assert set(index.units) == {"dart:same", "manifest:b"}
    assert index.unit("dart:same").root == "a"
    assert _owners(index, "b/b.dart") == ["manifest:b"]


def test_dart_path_dep_on_a_dropped_duplicate_links_its_manifest(tmp_path):
    index = _collect(tmp_path, {
        "a/dup/pubspec.yaml": "name: dup\n",
        "a/dup/dup.dart": "",
        "b/dup/pubspec.yaml": "name: dup\n",
        "b/dup/dup.dart": "",
        "app/pubspec.yaml": (
            "name: app\n"
            "dependencies:\n"
            "  other:\n"
            "    path: ../b/dup\n"
            "  kept:\n"
            "    path: ../a/dup\n"
        ),
        "app/main.dart": "",
    })
    assert index.unit("dart:dup").root == "a/dup"
    assert index.unit("dart:app").deps == ("dart:dup", "manifest:b/dup")
    assert _owners(index, "b/dup/dup.dart") == ["manifest:b/dup"]


def test_dart_adapter_beats_fallback(tmp_path):
    index = _collect(tmp_path, {
        "pkg/pubspec.yaml": "name: pkg\n",
        "pkg/lib.dart": "class Pkg {}\n",
    })
    assert set(index.units) == {"dart:pkg"}
    assert _owners(index, "pkg/lib.dart") == ["dart:pkg"]


def test_dart_absolute_path_dep_links_nothing(tmp_path):
    index = _collect(tmp_path, {
        "app/pubspec.yaml": (
            "name: app\n"
            "dependencies:\n"
            "  lib: {path: /opt/lib}\n"
        ),
        "app/main.dart": "void main() {}",
    })
    assert _deps(index) == {"dart:app": ()}


def test_dart_root_pubspec_with_path_dep(tmp_path):
    index = _collect(tmp_path, {
        "pubspec.yaml": (
            "name: root\n"
            "dependencies:\n"
            "  core: {path: packages/core}\n"
        ),
        "packages/core/pubspec.yaml": "name: core\n",
        "packages/core/core.dart": "",
        "main.dart": "void main() {}",
    })
    assert _deps(index) == {"dart:root": ("dart:core",), "dart:core": ()}
    root_unit = index.unit("dart:root")
    assert (root_unit.root, root_unit.manifest) == ("", "pubspec.yaml")


_PACKAGE_SWIFT_APP = (
    '// swift-tools-version:5.9\n'
    'import PackageDescription\n\n'
    'let package = Package(\n'
    '    name: "App",\n'
    '    dependencies: [\n'
    '        .package(path: "../Lib"),\n'
    '        .package(url: "https://github.com/apple/swift-log.git", from: "1.0.0"),\n'
    '    ],\n'
    '    targets: [\n'
    '        .executableTarget(name: "App", dependencies: [.product(name: "Lib", package: "Lib")]),\n'
    '    ]\n'
    ')'
)

_PACKAGE_SWIFT_LIB = (
    '// swift-tools-version:5.9\n'
    'import PackageDescription\n\n'
    'let package = Package(\n'
    '    name: "Lib",\n'
    '    targets: [\n'
    '        .target(name: "Lib"),\n'
    '    ]\n'
    ')'
)

_PACKAGE_SWIFT_OTHER = (
    '// swift-tools-version:5.9\n'
    'import PackageDescription\n\n'
    'let package = Package(\n'
    '    name: "Other",\n'
    '    targets: [\n'
    '        .target(name: "Other"),\n'
    '    ]\n'
    ')'
)


def test_swift_packages_and_path_deps(tmp_path):
    index = _collect(tmp_path, {
        "App/Package.swift": _PACKAGE_SWIFT_APP,
        "App/Sources/App/main.swift": "",
        "Lib/Package.swift": _PACKAGE_SWIFT_LIB,
        "Lib/Sources/Lib/Lib.swift": "",
    })
    assert _deps(index) == {"swift:App": ("swift:Lib",), "swift:Lib": ()}
    app = index.unit("swift:App")
    assert (app.root, app.manifest, app.name, app.source) == ("App", "App/Package.swift", "App", "swiftpm")
    assert _owners(index, "App/Sources/App/main.swift") == ["swift:App"]
    # No manifest:App fallback at the same root.
    assert "manifest:App" not in index.units


def test_swift_path_dep_outside_repo_links_nothing(tmp_path):
    repo = tmp_path / "repo"
    index = _collect(repo, {
        "App/Package.swift": (
            'let package = Package(name: "App", dependencies: ['
            '.package(path: "../../../elsewhere/Lib")], targets: [])'
        ),
        "App/Sources/App/main.swift": "",
        "Lib/Package.swift": _PACKAGE_SWIFT_LIB,
        "Lib/Sources/Lib/Lib.swift": "",
    })
    assert index.unit("swift:App").deps == ()


def test_swift_absolute_path_dep_outside_repo_links_nothing(tmp_path):
    index = _collect(tmp_path, {
        "App/Package.swift": (
            'let package = Package(name: "App", dependencies: [\n'
            '    .package(path: "/opt/Lib"),\n'
            '    .package(path: "C:/Lib"),\n'
            '], targets: [])'
        ),
        "App/Sources/App/main.swift": "",
        "Lib/Package.swift": _PACKAGE_SWIFT_LIB,
        "Lib/Sources/Lib/Lib.swift": "",
    })
    assert index.unit("swift:App").deps == ()


def test_swift_older_name_path_form_and_commented_out(tmp_path):
    index = _collect(tmp_path, {
        "App/Package.swift": (
            'let package = Package(name: "App", dependencies: [\n'
            '    .package(name: "Lib", path: "../Lib"),\n'
            '    // .package(path: "../Other"),\n'
            '], targets: [])'
        ),
        "App/Sources/App/main.swift": "",
        "Lib/Package.swift": _PACKAGE_SWIFT_LIB,
        "Lib/Sources/Lib/Lib.swift": "",
        "Other/Package.swift": _PACKAGE_SWIFT_OTHER,
        "Other/Sources/Other/Other.swift": "",
    })
    assert _deps(index) == {"swift:App": ("swift:Lib",), "swift:Lib": (), "swift:Other": ()}
    assert index.unit("swift:Other").root == "Other"


def test_swift_trailing_and_block_comments_hide_deps(tmp_path):
    index = _collect(tmp_path, {
        "App/Package.swift": (
            'let package = Package(name: "App", dependencies: [\n'
            '    .package(path: "../Lib"), // .package(path: "../Legacy")\n'
            '    /* .package(path: "../Old") */\n'
            '], targets: [])'
        ),
        "App/Sources/App/main.swift": "",
        "Lib/Package.swift": _PACKAGE_SWIFT_LIB,
        "Lib/Sources/Lib/Lib.swift": "",
        "Legacy/Package.swift": 'let package = Package(name: "Legacy", targets: [])',
        "Legacy/Sources/Legacy/Legacy.swift": "",
        "Old/Package.swift": _PACKAGE_SWIFT_OTHER,
        "Old/Sources/Other/Other.swift": "",
    })
    assert index.unit("swift:App").deps == ("swift:Lib",)


def test_swift_url_slashes_in_a_string_are_not_a_comment(tmp_path):
    index = _collect(tmp_path, {
        "App/Package.swift": (
            'let package = Package(name: "App", dependencies: [\n'
            '    .package(url: "https://example.com/x.git", from: "1.0.0"), .package(path: "../Lib"),\n'
            '], targets: [])'
        ),
        "App/Sources/App/main.swift": "",
        "Lib/Package.swift": _PACKAGE_SWIFT_LIB,
        "Lib/Sources/Lib/Lib.swift": "",
    })
    assert index.unit("swift:App").deps == ("swift:Lib",)


def test_swift_unreadable_package_swift_falls_back(tmp_path):
    _write(tmp_path, {
        "Good/Package.swift": _PACKAGE_SWIFT_LIB,
        "Good/Sources/Good/Good.swift": "",
    })
    (tmp_path / "Bad").mkdir()
    (tmp_path / "Bad" / "Package.swift").write_bytes(b'let package = Package(name: "caf\xe9")\n')
    (tmp_path / "Bad" / "Sources" / "Bad").mkdir(parents=True)
    (tmp_path / "Bad" / "Sources" / "Bad" / "Bad.swift").write_text("")
    (tmp_path / "NoName").mkdir()
    (tmp_path / "NoName" / "Package.swift").write_text('// No Package() call\n')
    (tmp_path / "NoName" / "Sources" / "NoName").mkdir(parents=True)
    (tmp_path / "NoName" / "Sources" / "NoName" / "NoName.swift").write_text("")
    index = collect_build_units(_ctx(tmp_path))
    assert set(index.units) == {"manifest:Bad", "manifest:NoName", "swift:Lib"}
    assert _owners(index, "Bad/Sources/Bad/Bad.swift") == ["manifest:Bad"]
    assert _owners(index, "NoName/Sources/NoName/NoName.swift") == ["manifest:NoName"]


def test_swift_root_package_with_subpackage_dep(tmp_path):
    index = _collect(tmp_path, {
        "Package.swift": (
            'let package = Package(name: "Root", dependencies: ['
            '.package(path: "Packages/Core")], targets: [])'
        ),
        "Sources/Root/main.swift": "",
        "Packages/Core/Package.swift": (
            'let package = Package(name: "Core", targets: ['
            '.target(name: "Core")])'
        ),
        "Packages/Core/Sources/Core/Core.swift": "",
    })
    assert _deps(index) == {"swift:Core": (), "swift:Root": ("swift:Core",)}
    root = index.unit("swift:Root")
    assert (root.root, root.manifest) == ("", "Package.swift")


def test_swift_duplicate_name_keeps_first_root(tmp_path):
    index = _collect(tmp_path, {
        "a/Dup/Package.swift": (
            'let package = Package(name: "Dup", targets: ['
            '.target(name: "Dup")])'
        ),
        "a/Dup/Sources/Dup/Dup.swift": "",
        "b/Dup/Package.swift": (
            'let package = Package(name: "Dup", targets: ['
            '.target(name: "Dup")])'
        ),
        "b/Dup/Sources/Dup/Dup.swift": "",
        "App/Package.swift": (
            'let package = Package(name: "App", dependencies: ['
            '.package(path: "../b/Dup")], targets: [.target(name: "App")])'
        ),
        "App/Sources/App/main.swift": "",
    })
    assert index.unit("swift:Dup").root == "a/Dup"
    assert index.unit("swift:App").deps == ("manifest:b/Dup",)
    assert _owners(index, "b/Dup/Sources/Dup/Dup.swift") == ["manifest:b/Dup"]


def test_php_composer_path_repository_deps(tmp_path):
    index = _collect(tmp_path, {
        "app/composer.json": json.dumps({
            "name": "acme/app",
            "require": {"acme/lib": "*"},
            "repositories": [{"type": "path", "url": "../lib"}],
        }),
        "app/src/App.php": "<?php namespace Acme\\App; class App {}",
        "lib/composer.json": json.dumps({"name": "acme/lib"}),
        "lib/src/Lib.php": "<?php namespace Acme\\Lib; class Lib {}",
    })
    assert _deps(index) == {
        "php:acme/app": ("php:acme/lib",),
        "php:acme/lib": (),
    }
    app = index.unit("php:acme/app")
    assert (app.root, app.manifest, app.name, app.source) == ("app", "app/composer.json", "acme/app", "composer")
    assert _owners(index, "app/src/App.php") == ["php:acme/app"]
    assert _owners(index, "lib/src/Lib.php") == ["php:acme/lib"]


def test_php_require_matches_package_name_in_any_case(tmp_path):
    index = _collect(tmp_path, {
        "app/composer.json": json.dumps({
            "name": "acme/app",
            "require": {"Acme/Lib": "*"},
            "repositories": [{"type": "path", "url": "../lib"}],
        }),
        "app/src/App.php": "<?php namespace Acme\App; class App {}",
        "lib/composer.json": json.dumps({"name": "acme/lib"}),
        "lib/src/Lib.php": "<?php namespace Acme\Lib; class Lib {}",
    })
    assert _deps(index)["php:acme/app"] == ("php:acme/lib",)


def test_php_glob_never_names_the_repo_root(tmp_path):
    index = _collect(tmp_path, {
        "composer.json": json.dumps({"name": "acme/root"}),
        "src/Root.php": "<?php namespace Acme\Root; class Root {}",
        "app/composer.json": json.dumps({
            "name": "acme/app",
            "require": {"acme/root": "*"},
            "repositories": [{"type": "path", "url": "../*"}],
        }),
        "app/src/App.php": "<?php namespace Acme\App; class App {}",
    })
    assert _deps(index)["php:acme/app"] == ()


def test_php_case_variant_name_is_a_duplicate(tmp_path):
    index = _collect(tmp_path, {
        "a/composer.json": json.dumps({"name": "acme/lib"}),
        "a/src/A.php": "<?php namespace Acme\A; class A {}",
        "b/composer.json": json.dumps({"name": "Acme/Lib"}),
        "b/src/B.php": "<?php namespace Acme\B; class B {}",
    })
    assert [u for u in index.units if u.startswith("php:")] == ["php:acme/lib"]


def test_php_unnamed_dirs_differing_in_case_stay_apart(tmp_path):
    (tmp_path / "Probe").mkdir()
    if (tmp_path / "probe").exists():
        pytest.skip("case-insensitive filesystem")
    (tmp_path / "Probe").rmdir()
    index = _collect(tmp_path, {
        "Lib/composer.json": json.dumps({}),
        "Lib/src/A.php": "<?php namespace A; class A {}",
        "lib/composer.json": json.dumps({}),
        "lib/src/B.php": "<?php namespace B; class B {}",
    })
    assert sorted(u for u in index.units if u.startswith("php:")) == ["php:Lib", "php:lib"]


def test_php_path_repository_outside_repo_links_nothing(tmp_path):
    repo = tmp_path / "repo"
    index = _collect(repo, {
        "app/composer.json": json.dumps({
            "name": "acme/app",
            "require": {"acme/lib": "*"},
            "repositories": [{"type": "path", "url": "../../elsewhere/lib"}],
        }),
        "app/src/App.php": "<?php namespace Acme\\App; class App {}",
        "lib/composer.json": json.dumps({"name": "acme/lib"}),
        "lib/src/Lib.php": "<?php namespace Acme\\Lib; class Lib {}",
    })
    assert _deps(index) == {
        "php:acme/app": (),
        "php:acme/lib": (),
    }
    assert set(index.units) == {"php:acme/app", "php:acme/lib"}


def test_php_required_without_path_repo_links_nothing(tmp_path):
    index = _collect(tmp_path, {
        "app/composer.json": json.dumps({
            "name": "acme/app",
            "require": {"acme/lib": "*"},
        }),
        "app/src/App.php": "<?php namespace Acme\\App; class App {}",
        "lib/composer.json": json.dumps({"name": "acme/lib"}),
        "lib/src/Lib.php": "<?php namespace Acme\\Lib; class Lib {}",
    })
    assert _deps(index) == {
        "php:acme/app": (),
        "php:acme/lib": (),
    }


def test_php_glob_path_repository(tmp_path):
    index = _collect(tmp_path, {
        "composer.json": json.dumps({
            "name": "acme/root",
            "require": {"acme/a": "*", "acme/b": "*"},
            "repositories": [{"type": "path", "url": "packages/*"}],
        }),
        "src/Root.php": "<?php namespace Acme\\Root; class Root {}",
        "packages/a/composer.json": json.dumps({"name": "acme/a"}),
        "packages/a/src/A.php": "<?php namespace Acme\\A; class A {}",
        "packages/b/composer.json": json.dumps({"name": "acme/b"}),
        "packages/b/src/B.php": "<?php namespace Acme\\B; class B {}",
        "packages/c/composer.json": json.dumps({"name": "acme/c"}),
        "packages/c/src/C.php": "<?php namespace Acme\\C; class C {}",
    })
    assert _deps(index) == {
        "php:acme/root": ("php:acme/a", "php:acme/b"),
        "php:acme/a": (),
        "php:acme/b": (),
        "php:acme/c": (),
    }
    assert _owners(index, "packages/a/src/A.php") == ["php:acme/a"]
    assert _owners(index, "packages/c/src/C.php") == ["php:acme/c"]


def test_php_glob_character_class(tmp_path):
    index = _collect(tmp_path, {
        "composer.json": json.dumps({
            "name": "acme/root",
            "require": {"acme/a": "*", "acme/b": "*", "acme/c": "*"},
            "repositories": [{"type": "path", "url": "packages/[ab]"}],
        }),
        "src/Root.php": "<?php namespace Acme\\Root; class Root {}",
        "packages/a/composer.json": json.dumps({"name": "acme/a"}),
        "packages/a/src/A.php": "<?php namespace Acme\\A; class A {}",
        "packages/b/composer.json": json.dumps({"name": "acme/b"}),
        "packages/b/src/B.php": "<?php namespace Acme\\B; class B {}",
        "packages/c/composer.json": json.dumps({"name": "acme/c"}),
        "packages/c/src/C.php": "<?php namespace Acme\\C; class C {}",
    })
    assert index.unit("php:acme/root").deps == ("php:acme/a", "php:acme/b")


def test_php_glob_star_stays_in_one_segment(tmp_path):
    index = _collect(tmp_path, {
        "composer.json": json.dumps({
            "name": "acme/root",
            "require": {"acme/nested": "*", "acme/deeper": "*"},
            "repositories": [{"type": "path", "url": "packages/*"}],
        }),
        "src/Root.php": "<?php namespace Acme\\Root; class Root {}",
        "packages/nested/composer.json": json.dumps({"name": "acme/nested"}),
        "packages/nested/src/Nested.php": "<?php namespace Acme\\Nested; class Nested {}",
        "packages/nested/deeper/composer.json": json.dumps({"name": "acme/deeper"}),
        "packages/nested/deeper/src/Deep.php": "<?php namespace Acme\\Deep; class Deep {}",
    })
    assert index.unit("php:acme/root").deps == ("php:acme/nested",)
    assert "php:acme/deeper" in index.units


def test_php_unparseable_composer_falls_back(tmp_path):
    index = _collect(tmp_path, {
        "good/composer.json": json.dumps({"name": "acme/good"}),
        "good/Good.php": "<?php namespace Acme\\Good; class Good {}",
        "bad/composer.json": "{not json",
        "bad/Bad.php": "<?php namespace Acme\\Bad; class Bad {}",
    })
    assert set(index.units) == {"php:acme/good", "manifest:bad"}
    assert _owners(index, "good/Good.php") == ["php:acme/good"]
    assert _owners(index, "bad/Bad.php") == ["manifest:bad"]


def test_php_unnamed_composer_gets_dir_id(tmp_path):
    index = _collect(tmp_path, {
        "composer.json": json.dumps({"require": {}}),
        "src/Main.php": "<?php class Main {}",
        "packages/pkg/composer.json": json.dumps({"require": {}}),
        "packages/pkg/Pkg.php": "<?php class Pkg {}",
    })
    assert set(index.units) == {"php:.", "php:packages/pkg"}
    assert index.unit("php:.").name == "."
    assert index.unit("php:packages/pkg").name == "pkg"
    assert _owners(index, "src/Main.php") == ["php:."]
    assert _owners(index, "packages/pkg/Pkg.php") == ["php:packages/pkg"]


def test_php_unnamed_package_never_becomes_dep(tmp_path):
    index = _collect(tmp_path, {
        "app/composer.json": json.dumps({
            "name": "acme/app",
            "require": {"pkg": "*"},
            "repositories": [{"type": "path", "url": "../packages/pkg"}],
        }),
        "app/App.php": "<?php class App {}",
        "packages/pkg/composer.json": json.dumps({"require": {}}),
        "packages/pkg/Pkg.php": "<?php class Pkg {}",
    })
    # An unnamed package has no name a require can use.
    assert index.unit("php:acme/app").deps == ()
    assert set(index.units) == {"php:acme/app", "php:packages/pkg"}


def test_php_duplicate_name_keeps_the_first_root(tmp_path):
    index = _collect(tmp_path, {
        "a/composer.json": json.dumps({"name": "acme/dup"}),
        "a/A.php": "<?php class A {}",
        "b/dup/composer.json": json.dumps({"name": "acme/dup"}),
        "b/dup/B.php": "<?php class B {}",
        "app/composer.json": json.dumps({
            "name": "acme/app",
            "require": {"acme/dup": "*"},
            "repositories": [{"type": "path", "url": "../b/dup"}],
        }),
        "app/App.php": "<?php class App {}",
    })
    # The first (in sorted order by rel_dir) root "a" wins the id "php:acme/dup"
    assert index.unit("php:acme/dup").root == "a"
    # Sorted by root, "a" comes first; "b/dup" falls back, and the path
    # repository that points at it links that unit.
    assert "manifest:b/dup" in index.units
    assert index.unit("php:acme/app").deps == ("manifest:b/dup",)
    assert _owners(index, "b/dup/B.php") == ["manifest:b/dup"]


_MIX_UMBRELLA_ROOT = (
    "defmodule Umbrella.MixProject do\n"
    "  use Mix.Project\n\n"
    "  def project do\n"
    "    [apps_path: \"apps\", version: \"0.1.0\"]\n"
    "  end\n"
    "end\n"
)

_MIX_CORE = (
    "defmodule Core.MixProject do\n"
    "  use Mix.Project\n\n"
    "  def project do\n"
    "    [app: :core, version: \"0.1.0\", elixir: \"~> 1.14\"]\n"
    "  end\n"
    "end\n"
)

_MIX_WEB = (
    "defmodule Web.MixProject do\n"
    "  use Mix.Project\n\n"
    "  def project do\n"
    "    [\n"
    "      app: :web,\n"
    "      version: \"0.1.0\",\n"
    "      deps: deps()\n"
    "    ]\n"
    "  end\n\n"
    "  defp deps do\n"
    "    [\n"
    "      {:core, in_umbrella: true, only: :test},\n"
    "      {:missing, in_umbrella: true},\n"
    "      {:ecto, \"~> 3.9\"}\n"
    "    ]\n"
    "  end\n"
    "end\n"
)


def test_elixir_umbrella_apps_linked_by_in_umbrella(tmp_path):
    index = _collect(tmp_path, {
        "mix.exs": _MIX_UMBRELLA_ROOT,
        "apps/web/mix.exs": _MIX_WEB,
        "apps/web/lib/web.ex": "defmodule Web do\nend\n",
        "apps/core/mix.exs": _MIX_CORE,
        "apps/core/lib/core.ex": "defmodule Core do\nend\n",
    })
    assert _deps(index) == {"elixir:web": ("elixir:core",), "elixir:core": ()}
    web = index.unit("elixir:web")
    assert (web.root, web.manifest, web.name, web.source) == (
        "apps/web", "apps/web/mix.exs", "web", "mix",
    )
    # The umbrella root is ruled out, not a unit; no manifest: fallback anywhere.
    assert "manifest:." not in index.units
    assert "manifest:apps/web" not in index.units
    assert "manifest:apps/core" not in index.units
    assert _owners(index, "apps/web/lib/web.ex") == ["elixir:web"]
    assert [u.id for u in index.dependents("elixir:core")] == ["elixir:web"]


@pytest.mark.parametrize("apps_path", ["apps/", "./apps"])
def test_elixir_umbrella_apps_path_written_loosely(tmp_path, apps_path):
    index = _collect(tmp_path, {
        "mix.exs": _MIX_UMBRELLA_ROOT.replace('"apps"', f'"{apps_path}"'),
        "apps/web/mix.exs": _MIX_WEB,
        "apps/core/mix.exs": _MIX_CORE,
    })
    assert _deps(index) == {"elixir:web": ("elixir:core",), "elixir:core": ()}


def test_elixir_path_dep_links_in_repo_app(tmp_path):
    index = _collect(tmp_path, {
        "app/mix.exs": (
            "defmodule App.MixProject do\n"
            "  use Mix.Project\n\n"
            "  def project do\n"
            "    [app: :app, deps: deps()]\n"
            "  end\n\n"
            "  defp deps do\n"
            "    [\n"
            "      {:shared, \"~> 1.0\", path: \"../shared\"},\n"
            "      {:core, in_umbrella: true}\n"
            "    ]\n"
            "  end\n"
            "end\n"
        ),
        "app/lib/app.ex": "",
        "shared/mix.exs": (
            "defmodule Shared.MixProject do\n"
            "  use Mix.Project\n\n"
            "  def project do\n"
            "    [app: :shared, version: \"0.1.0\"]\n"
            "  end\n"
            "end\n"
        ),
        "shared/lib/shared.ex": "",
    })
    # in_umbrella: true with no umbrella root links nothing.
    assert _deps(index) == {"elixir:app": ("elixir:shared",), "elixir:shared": ()}


def test_elixir_path_dep_outside_repo_links_nothing(tmp_path):
    index = _collect(tmp_path, {
        "app/mix.exs": (
            "defmodule App.MixProject do\n"
            "  use Mix.Project\n\n"
            "  def project do\n"
            "    [\n"
            "      app: :app,\n"
            "      deps: [\n"
            "        {:gone, path: \"../../elsewhere\"},\n"
            "        {:abs, path: \"/opt/shared\"}\n"
            "      ]\n"
            "    ]\n"
            "  end\n"
            "end\n"
        ),
        "app/lib/app.ex": "",
    })
    assert index.unit("elixir:app").deps == ()


def test_elixir_unreadable_mix_exs_falls_back(tmp_path):
    _write(tmp_path, {
        "good/mix.exs": _MIX_CORE,
        "good/lib/core.ex": "",
    })
    (tmp_path / "bad").mkdir()
    (tmp_path / "bad" / "mix.exs").write_bytes(
        b"defmodule Bad.MixProject do\n  app: :caf\xe9\nend\n"
    )
    (tmp_path / "bad" / "lib").mkdir()
    (tmp_path / "bad" / "lib" / "bad.ex").write_text("")
    (tmp_path / "noname").mkdir()
    (tmp_path / "noname" / "mix.exs").write_text("# Nothing Mix can read here\n")
    (tmp_path / "noname" / "lib").mkdir()
    (tmp_path / "noname" / "lib" / "noname.ex").write_text("")
    index = collect_build_units(_ctx(tmp_path))
    assert set(index.units) == {"elixir:core", "manifest:bad", "manifest:noname"}
    assert _owners(index, "bad/lib/bad.ex") == ["manifest:bad"]
    assert _owners(index, "noname/lib/noname.ex") == ["manifest:noname"]


def test_elixir_duplicate_app_name_keeps_first_root(tmp_path):
    index = _collect(tmp_path, {
        "a/dup/mix.exs": _MIX_CORE,
        "a/dup/lib/dup.ex": "",
        "b/dup/mix.exs": _MIX_CORE,
        "b/dup/lib/dup.ex": "",
    })
    assert index.unit("elixir:core").root == "a/dup"
    assert "manifest:b/dup" in index.units
    assert _owners(index, "b/dup/lib/dup.ex") == ["manifest:b/dup"]


def test_elixir_repo_without_mix_exs_has_no_elixir_units(tmp_path):
    index = _collect(tmp_path, {
        "lib/app.ex": "defmodule App do\nend\n",
        "lib/other.ex": "defmodule Other do\nend\n",
    })
    assert index.units == {}


def test_elixir_standalone_app_at_root(tmp_path):
    index = _collect(tmp_path, {
        "mix.exs": _MIX_CORE,
        "lib/core.ex": "",
    })
    assert _deps(index) == {"elixir:core": ()}
    core = index.unit("elixir:core")
    assert (core.root, core.manifest) == ("", "mix.exs")
    assert "manifest:." not in index.units


_PAS = "unit U;\ninterface\nimplementation\nend.\n"
_DPR = "program P;\nbegin\nend.\n"


def _dpk(requires: str = "rtl", contains: str = "U") -> str:
    return f"package P;\nrequires\n  {requires};\ncontains\n  {contains};\nend.\n"


def _lpk(name: str, files: str = "", required: str = "") -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?><CONFIG><Package Version="5">'
        f'<PathDelim Value="\\"/><Name Value="{name}"/>'
        f"<Files>{files}</Files><RequiredPkgs>{required}</RequiredPkgs>"
        "</Package></CONFIG>"
    )


def _pascal_ctx(root: Path, files: dict[str, str]) -> ResolverContext:
    """A context indexing what the traverser indexes: no project option files, no ``.lpk``."""
    _write(root, files)
    indexed = {rel for rel in files if not rel.lower().endswith((".dproj", ".lpi", ".lpk"))}
    return ResolverContext(
        path_set=indexed, stem_map=build_stem_map(indexed), graph=nx.DiGraph(), repo_path=root
    )


def _collect_pascal(root: Path, files: dict[str, str]):
    return collect_build_units(_pascal_ctx(root, files))


def test_pascal_projects_packages_requires_and_listed_files(tmp_path):
    index = _collect_pascal(tmp_path, {
        "core/CoreLib.dpk": _dpk(contains="Core.Utils"),
        "core/Core.Utils.pas": _PAS,
        "ui/UiKit.dpk": _dpk(requires="rtl, vcl, CoreLib", contains="Ui.Forms"),
        "ui/Ui.Forms.pas": _PAS,
        "app/App.dpr": "program App;\nuses\n  Main,\n  Core.Utils in '..\\core\\Core.Utils.pas';\nbegin\nend.\n",
        "app/App.dproj": "<Project/>",
        "app/Main.pas": _PAS,
    })
    assert _deps(index) == {
        "pascal:App": (),
        "pascal:CoreLib": (),
        "pascal:UiKit": ("pascal:CoreLib",),
    }
    app = index.unit("pascal:App")
    assert (app.ecosystem, app.name, app.root, app.manifest, app.source) == (
        "pascal", "App", "app", "app/App.dpr", "pascal",
    )
    assert _owners(index, "core/Core.Utils.pas") == ["pascal:App", "pascal:CoreLib"]
    assert _owners(index, "app/Main.pas") == ["pascal:App"]
    assert _owners(index, "app/App.dpr") == ["pascal:App"]
    assert [u.id for u in index.dependents("pascal:CoreLib")] == ["pascal:UiKit"]


def test_pascal_requires_ignores_case_comments_and_conditional_markers(tmp_path):
    index = _collect_pascal(tmp_path, {
        "a/Base.dpk": _dpk(),
        "a/U.pas": _PAS,
        "b/Off.dpk": _dpk(),
        "b/U.pas": _PAS,
        "c/Top.dpk": _dpk(requires="rtl, {$IFDEF X} BASE, {$ENDIF} // Off,\n  { Off, } (* Off *) vcl"),
        "c/U.pas": _PAS,
    })
    assert index.unit("pascal:Top").deps == ("pascal:Base",)


def test_lazarus_package_is_named_by_its_manifest_and_lists_its_files(tmp_path):
    index = _collect_pascal(tmp_path, {
        "base/base.lpk": _lpk(
            "BaseLib",
            '<Item><Filename Value="src\\Base.pas"/><UnitName Value="Base"/></Item>',
            '<Item><PackageName Value="LCL"/></Item>',
        ),
        "base/src/Base.pas": _PAS,
        "base/src/Loose.pas": _PAS,
        "top/Top.lpk": _lpk(
            "Top",
            '<Item1><Filename Value="..\\shared\\Top.pas"/></Item1>',
            '<Item1><PackageName Value="baselib"/></Item1><Item2><PackageName Value="FCL"/></Item2>',
        ),
        "shared/Top.pas": _PAS,
    })
    assert _deps(index) == {"pascal:BaseLib": (), "pascal:Top": ("pascal:BaseLib",)}
    assert index.unit("pascal:BaseLib").manifest == "base/base.lpk"
    assert _owners(index, "shared/Top.pas") == ["pascal:Top"]
    # Not in the package's file list, so owned through the package root.
    assert _owners(index, "base/src/Loose.pas") == ["pascal:BaseLib"]


def test_lazarus_package_without_indexed_files_is_no_unit(tmp_path):
    index = _collect_pascal(tmp_path, {
        "ignored/Old.lpk": _lpk("Old", '<Item><Filename Value="Gone.pas"/></Item>'),
        "app/App.lpr": _DPR,
    })
    assert list(index.units) == ["pascal:App"]


def test_lpk_paths_that_hold_no_package_are_no_units(tmp_path):
    (tmp_path / "a/Folder.lpk").mkdir(parents=True)
    index = _collect_pascal(tmp_path, {
        "a/App.lpr": _DPR,
        "a/NoPackage.lpk": "<CONFIG/>",
    })
    assert list(index.units) == ["pascal:App"]


def test_lazarus_package_lists_its_non_pascal_files(tmp_path):
    index = _collect_pascal(tmp_path, {
        "laz/Laz.lpk": _lpk(
            "Laz",
            '<Item><Filename Value="forms\\Main.lfm"/></Item>'
            '<Item><Filename Value="Main.pas"/></Item>',
        ),
        "laz/forms/Main.lfm": "object Main: TForm\nend\n",
        "laz/Main.pas": _unit(),
        "other/Main.lfm": "object Main: TForm\nend\n",
    })
    assert _owners(index, "laz/forms/Main.lfm") == ["pascal:Laz"]
    assert _owners(index, "other/Main.lfm") == []


def test_pascal_projects_sharing_a_name_all_stay_units(tmp_path):
    index = _collect_pascal(tmp_path, {
        "demo1/Project1.dpr": _DPR,
        "demo1/One.pas": _PAS,
        "demo2/project1.dpr": _DPR,
        "demo2/Two.pas": _PAS,
        "tool/Tool.dpr": "program Tool;\nuses\n  A in 'delphi\\A.pas';\nbegin\nend.\n",
        "tool/delphi/A.pas": _PAS,
        "tool/Tool.lpr": "program Tool;\nuses\n  B in 'fpc\\B.pas';\nbegin\nend.\n",
        "tool/fpc/B.pas": _PAS,
    })
    assert set(index.units) == {
        "pascal:demo1/Project1.dpr",
        "pascal:demo2/project1.dpr",
        "pascal:tool/Tool.dpr",
        "pascal:tool/Tool.lpr",
    }
    assert index.unit("pascal:demo2/project1.dpr").name == "project1"
    assert _owners(index, "demo2/Two.pas") == ["pascal:demo2/project1.dpr"]
    assert _owners(index, "tool/delphi/A.pas") == ["pascal:tool/Tool.dpr"]
    assert _owners(index, "tool/fpc/B.pas") == ["pascal:tool/Tool.lpr"]


def test_pascal_requires_prefers_the_same_kind_then_the_same_directory(tmp_path):
    index = _collect_pascal(tmp_path, {
        "d10/Base.dpk": _dpk(),
        "d10/Top.dpk": _dpk(requires="Base"),
        "d10/U.pas": _PAS,
        "d11/Base.dpk": _dpk(),
        "d11/Top.dpk": _dpk(requires="Base"),
        "d11/U.pas": _PAS,
        "fpc/Base.lpk": _lpk("Base", '<Item><Filename Value="U.pas"/></Item>'),
        "fpc/Top.lpk": _lpk(
            "Top", '<Item><Filename Value="U.pas"/></Item>', '<Item><PackageName Value="Base"/></Item>'
        ),
        "fpc/U.pas": _PAS,
        "other/Use.dpk": _dpk(requires="Base"),
        "other/U.pas": _PAS,
    })
    assert index.unit("pascal:d10/Top.dpk").deps == ("pascal:d10/Base.dpk",)
    assert index.unit("pascal:d11/Top.dpk").deps == ("pascal:d11/Base.dpk",)
    assert index.unit("pascal:fpc/Top.lpk").deps == ("pascal:fpc/Base.lpk",)
    # No package of that name beside it: every same-kind candidate may be the one built.
    assert index.unit("pascal:Use").deps == ("pascal:d10/Base.dpk", "pascal:d11/Base.dpk")


def test_unreadable_pascal_project_leaves_its_files_to_the_deepest_other_unit(tmp_path):
    ctx = _pascal_ctx(tmp_path, {
        "a/Good.dpr": _DPR,
        "a/bad/U.pas": _PAS,
        "a/broken/U.pas": _PAS,
        "a/broken/Broken.lpk": "<CONFIG><Package>",
    })
    ctx.path_set.add("a/bad/Gone.dpr")
    index = collect_build_units(ctx)
    assert list(index.units) == ["pascal:Good"]
    assert index.failed_ecosystems == frozenset()
    assert _owners(index, "a/bad/U.pas") == ["pascal:Good"]
    assert _owners(index, "a/broken/U.pas") == ["pascal:Good"]


def test_pascal_project_files_are_read_in_their_own_encoding(tmp_path):
    ctx = _pascal_ctx(tmp_path, {
        "base/Base.dpk": _dpk(),
        "base/U.pas": _PAS,
        "wide/Wide.dpk": "",
        "wide/U.pas": _PAS,
        "be/Be.dpk": "",
        "be/U.pas": _PAS,
        "bom/Bom.dpk": "",
        "bom/U.pas": _PAS,
    })
    text = _dpk(requires="rtl, Base")
    (tmp_path / "wide/Wide.dpk").write_bytes(text.encode("utf-16"))
    (tmp_path / "be/Be.dpk").write_bytes(b"\xfe\xff" + text.encode("utf-16-be"))
    (tmp_path / "bom/Bom.dpk").write_bytes(b"\xef\xbb\xbf" + text.encode("utf-8"))
    index = collect_build_units(ctx)
    for unit_id in ("pascal:Wide", "pascal:Be", "pascal:Bom"):
        assert index.unit(unit_id).deps == ("pascal:Base",)


_DPROJ_PACKAGES = (
    "<Project><PropertyGroup>{flag}<DCC_UsePackage>rtl;CoreLib;$(DCC_UsePackage)</DCC_UsePackage>"
    "</PropertyGroup></Project>"
)


def test_delphi_program_links_packages_only_when_built_with_them(tmp_path):
    index = _collect_pascal(tmp_path, {
        "core/CoreLib.dpk": _dpk(),
        "core/U.pas": _PAS,
        "dyn/Dyn.dpr": _DPR,
        "dyn/Dyn.dproj": _DPROJ_PACKAGES.format(flag="<UsePackages>true</UsePackages>"),
        "off/Off.dpr": _DPR,
        "off/Off.dproj": _DPROJ_PACKAGES.format(flag="<UsePackages>false</UsePackages>"),
        "plain/Plain.dpr": _DPR,
        "plain/Plain.dproj": _DPROJ_PACKAGES.format(flag=""),
    })
    assert index.unit("pascal:Dyn").deps == ("pascal:CoreLib",)
    assert index.unit("pascal:Off").deps == ()
    assert index.unit("pascal:Plain").deps == ()


def test_lazarus_program_links_the_packages_its_project_requires(tmp_path):
    index = _collect_pascal(tmp_path, {
        "lib/base.lpk": _lpk("BaseLib", '<Item><Filename Value="U.pas"/></Item>'),
        "lib/U.pas": _PAS,
        "delphi/BaseLib.dpk": _dpk(),
        "delphi/U.pas": _PAS,
        "app/App.lpr": _DPR,
        "app/App.lpi": (
            '<CONFIG><ProjectOptions><RequiredPackages Count="2">'
            '<Item1><PackageName Value="LCL"/></Item1>'
            '<Item2><PackageName Value="baselib"/></Item2>'
            "</RequiredPackages></ProjectOptions></CONFIG>"
        ),
    })
    assert index.unit("pascal:App").deps == ("pascal:lib/base.lpk",)


def _program(uses: str) -> str:
    return f"program P;\nuses\n  {uses};\nbegin\nend.\n"


def _unit(uses: str = "", implementation_uses: str = "") -> str:
    interface = f"uses {uses};\n" if uses else ""
    implementation = f"uses {implementation_uses};\n" if implementation_uses else ""
    return f"unit U;\ninterface\n{interface}implementation\n{implementation}end.\n"


def test_pascal_projects_list_only_the_units_they_reach_through_uses(tmp_path):
    index = _collect_pascal(tmp_path, {
        "src/One.dpr": _program("A"),
        "src/Two.dpr": _program("B"),
        "src/A.pas": _unit("Shared"),
        "src/B.pas": _unit(implementation_uses="Shared"),
        "src/Shared.pas": _unit(),
        "src/Unused.pas": _unit(),
    })
    assert _owners(index, "src/A.pas") == ["pascal:One"]
    assert _owners(index, "src/B.pas") == ["pascal:Two"]
    assert _owners(index, "src/Shared.pas") == ["pascal:One", "pascal:Two"]
    # Nothing reaches it, so it is owned through the shared root.
    assert _owners(index, "src/Unused.pas") == ["pascal:One", "pascal:Two"]


def test_pascal_project_reaches_units_outside_its_search_paths(tmp_path):
    index = _collect_pascal(tmp_path, {
        "src/App.dpr": _program("Core"),
        "src/core/Core.pas": _unit(implementation_uses="Deep"),
        "src/core/deep/Deep.pas": _unit(),
        "src/tests/Tests.dpr": _program("Core"),
    })
    assert _owners(index, "src/core/Core.pas") == ["pascal:App", "pascal:Tests"]
    assert _owners(index, "src/core/deep/Deep.pas") == ["pascal:App", "pascal:Tests"]


def test_pascal_search_path_picks_a_variant_and_an_unplaced_name_keeps_all(tmp_path):
    index = _collect_pascal(tmp_path, {
        "app/Win.dpr": _program("uPty"),
        "app/Win.dproj": (
            "<Project><PropertyGroup><DCC_UnitSearchPath>..\\win</DCC_UnitSearchPath>"
            "</PropertyGroup></Project>"
        ),
        "tool/Any.dpr": _program("uPty"),
        "win/uPty.pas": _unit(),
        "posix/uPty.pas": _unit(),
    })
    assert _owners(index, "win/uPty.pas") == ["pascal:Any", "pascal:Win"]
    assert _owners(index, "posix/uPty.pas") == ["pascal:Any"]


def test_pascal_unique_unit_settles_which_same_named_variant_a_project_builds(tmp_path):
    index = _collect_pascal(tmp_path, {
        "app/App.dpr": _program("uPty, OnlyPosix"),
        "platform/posix/OnlyPosix.pas": _unit(),
        "platform/posix/uPty.pas": _unit("uChained"),
        "platform/posix/uChained.pas": _unit(),
        "platform/win/uPty.pas": _unit("OnlyWin, uChained"),
        "platform/win/uChained.pas": _unit(),
        "platform/win/OnlyWin.pas": _unit(),
    })
    assert _owners(index, "platform/posix/uPty.pas") == ["pascal:App"]
    assert _owners(index, "platform/posix/uChained.pas") == ["pascal:App"]
    for name in ("uPty", "uChained", "OnlyWin"):
        assert _owners(index, f"platform/win/{name}.pas") == []


def test_pascal_project_reaching_both_variant_directories_keeps_both(tmp_path):
    index = _collect_pascal(tmp_path, {
        "app/App.dpr": _program("uPty, OnlyPosix, OnlyWin"),
        "posix/OnlyPosix.pas": _unit(),
        "posix/uPty.pas": _unit(),
        "win/OnlyWin.pas": _unit(),
        "win/uPty.pas": _unit(),
    })
    assert _owners(index, "posix/uPty.pas") == ["pascal:App"]
    assert _owners(index, "win/uPty.pas") == ["pascal:App"]


def test_pascal_uses_walk_survives_cycles_and_ignores_text_that_only_looks_like_uses(tmp_path):
    index = _collect_pascal(tmp_path, {
        "app/App.dpr": _program("A"),
        "app/A.pas": (
            "unit A;\ninterface\nuses B;\nimplementation\n"
            "// uses InLine;\n{ uses InBrace; }\n"
            "const S = 'uses InString;';\nvar Uses: Integer;\nbegin\n  Uses := 1;\nend.\n"
        ),
        "app/B.pas": _unit(implementation_uses="A"),
        "other/InLine.pas": _unit(),
        "other/InBrace.pas": _unit(),
        "other/InString.pas": _unit(),
    })
    assert _owners(index, "app/B.pas") == ["pascal:App"]
    for name in ("InLine", "InBrace", "InString"):
        assert _owners(index, f"other/{name}.pas") == []


def test_pascal_uses_keeps_every_unit_of_a_clause_with_conditional_branches(tmp_path):
    index = _collect_pascal(tmp_path, {
        "app/App.dpr": _program("{$IFDEF WIN} WinSide {$ELSE} PosixSide {$ENDIF}, Common"),
        "lib/WinSide.pas": _unit(),
        "lib/PosixSide.pas": _unit(),
        "lib/Common.pas": _unit(),
    })
    for name in ("WinSide", "PosixSide", "Common"):
        assert _owners(index, f"lib/{name}.pas") == ["pascal:App"]


def test_pascal_uses_keeps_the_clause_around_an_in_path_with_an_apostrophe(tmp_path):
    index = _collect_pascal(tmp_path, {
        "app/App.dpr": _program("Quoted in 'O''Brien.pas', Plain"),
        "app/O'Brien.pas": _unit(),
        "lib/Plain.pas": _unit(),
    })
    assert _owners(index, "app/O'Brien.pas") == ["pascal:App"]
    assert _owners(index, "lib/Plain.pas") == ["pascal:App"]


def test_pascal_in_path_needs_no_space_after_the_keyword(tmp_path):
    index = _collect_pascal(tmp_path, {
        "app/App.dpr": _program("Named in'sub\\Named.pas', Plain"),
        "app/sub/Named.pas": _unit(),
        "other/Named.pas": _unit(),
        "lib/Plain.pas": _unit(),
    })
    assert _owners(index, "app/sub/Named.pas") == ["pascal:App"]
    assert _owners(index, "other/Named.pas") == []
    assert _owners(index, "lib/Plain.pas") == ["pascal:App"]


def test_pascal_expressions_on_identifiers_named_uses_link_nothing(tmp_path):
    index = _collect_pascal(tmp_path, {
        "app/App.dpr": (
            "program P;\nvar Uses, Contains: Integer;\nbegin\n"
            "  if Contains then InThen;\n  Run(Uses - InMinus);\n  Uses := Contains + InPlus;\nend.\n"
        ),
        "lib/InThen.pas": _unit(),
        "lib/InMinus.pas": _unit(),
        "lib/InPlus.pas": _unit(),
    })
    for name in ("InThen", "InMinus", "InPlus"):
        assert _owners(index, f"lib/{name}.pas") == []


def test_pascal_package_walks_its_contains_and_lazarus_its_file_list(tmp_path):
    index = _collect_pascal(tmp_path, {
        "pkg/Lib.dpk": _dpk(contains="Api"),
        "pkg/Api.pas": _unit("Inner"),
        "src/Inner.pas": _unit(),
        "laz/Laz.lpk": _lpk("Laz", '<Item><Filename Value="Front.pas"/></Item>'),
        "laz/Front.pas": _unit("Back"),
        "shared/Back.pas": _unit(),
    })
    assert _owners(index, "src/Inner.pas") == ["pascal:Lib"]
    assert _owners(index, "shared/Back.pas") == ["pascal:Laz"]


def test_repo_without_pascal_never_builds_the_pascal_index(tmp_path, monkeypatch):
    def boom(_ctx):
        raise AssertionError("index built for an absent ecosystem")

    monkeypatch.setattr(pascal_adapter, "get_pascal_index", boom)
    index = _collect_pascal(tmp_path, {"pkg/Gemfile": "", "pkg/Stray.lpk": _lpk("Stray")})
    # The empty Gemfile is a Ruby root, not a manifest fallback.
    assert list(index.units) == ["ruby:pkg"]
    assert index.failed_ecosystems == frozenset()


def test_a_pip_application_in_a_subdirectory_is_a_unit(tmp_path):
    """A requirements file and no pyproject still makes its directory a unit."""
    index = _collect(tmp_path, {
        "backend/requirements.txt": "fastapi\n",
        "backend/requirements-dev.txt": "pytest\n",
        "backend/app.py": "",
        "frontend/package.json": json.dumps({"name": "web"}),
    })
    assert index.unit("manifest:backend").manifest == "backend/requirements-dev.txt"
    assert _owners(index, "backend/app.py") == ["manifest:backend"]


_APP = "xcode:ios/App.xcodeproj:App"
_KIT = "xcode:ios/App.xcodeproj:Kit"
_ISSUE_SOURCES = (
    "ios/A file.swift",
    "ios/Code/B.swift",
    "ios/Else/C.swift",
    "ios/Synced/Deep/D.swift",
    "ios/Synced/Sub/No.swift",
)
_ISSUE_APP = {**_FILES, **dict.fromkeys(_ISSUE_SOURCES, "")}


def _target(key: str, name: str, sources=(), resources=(), depends=(), kind="PBXNativeTarget") -> dict:
    return {
        "key": key, "name": name, "sources": sources, "resources": resources,
        "depends": depends, "kind": kind,
    }


def _pbxproj(*targets: dict, extra: str = "") -> str:
    ids: dict[str, str] = {}
    objects: list[str] = []
    for target in targets:
        key = target["key"]
        phases = []
        for phase, isa in (("sources", "PBXSourcesBuildPhase"), ("resources", "PBXResourcesBuildPhase")):
            entries = []
            for number, path in enumerate(target[phase]):
                file_id = ids.setdefault(path, f"F{len(ids)}")
                build_id = f"{key}{phase}{number}"
                objects.append(f"{build_id} = {{isa = PBXBuildFile; fileRef = {file_id}; }};")
                entries.append(build_id)
            phases.append(f"{key}{phase}")
            objects.append(f"{key}{phase} = {{isa = {isa}; files = ({', '.join(entries)}); }};")
        links = []
        for number, dependency in enumerate(target["depends"]):
            link = f"{key}dep{number}"
            links.append(link)
            fields = dependency if isinstance(dependency, dict) else {"target": dependency}
            written = "isa = PBXTargetDependency; "
            if "target" in fields:
                written += f"target = {fields['target']}; "
            if "proxy" in fields:
                portal, remote = fields["proxy"]
                written += f"targetProxy = {link}proxy; "
                objects.append(
                    f"{link}proxy = {{isa = PBXContainerItemProxy; containerPortal = {portal}; "
                    f"remoteGlobalIDString = {remote}; }};"
                )
            objects.append(f"{link} = {{{written}}};")
        objects.append(
            f"{key} = {{isa = {target['kind']}; name = {target['name']}; "
            f"buildPhases = ({', '.join(phases)}); dependencies = ({', '.join(links)}); }};"
        )
    objects.extend(
        f'{file_id} = {{isa = PBXFileReference; path = "{path}"; sourceTree = SOURCE_ROOT; }};'
        for path, file_id in ids.items()
    )
    listed = ", ".join(target["key"] for target in targets)
    return (
        "{ objects = { R = {isa = PBXProject; mainGroup = G; targets = (" + listed + "); }; "
        f"G = {{isa = PBXGroup; children = ({', '.join(ids.values())}); }}; "
        + " ".join(objects) + extra + " }; rootObject = R; }"
    )


def _one_target(source: str = "A.swift", name: str = "App") -> str:
    return _pbxproj(_target("T", name, sources=(source,)))


def _xcode_ids(index) -> list[str]:
    return [uid for uid, unit in index.units.items() if unit.ecosystem == "xcode"]


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def test_xcode_targets_own_the_sources_they_compile(tmp_path):
    index = _collect(tmp_path, _ISSUE_APP)
    assert list(index.units) == [_APP, _KIT]
    app = index.unit(_APP)
    assert (app.ecosystem, app.source, app.name, app.root, app.manifest) == (
        "xcode", "xcodeproj", "App", "ios", "ios/App.xcodeproj/project.pbxproj",
    )
    assert _owners(index, "ios/Code/B.swift") == [_APP]
    assert _owners(index, "ios/A file.swift") == [_APP]
    assert _owners(index, "ios/Else/C.swift") == [_APP]
    assert _owners(index, "ios/Synced/Deep/D.swift") == [_KIT]
    assert _owners(index, "ios/Synced/Sub/No.swift") == []
    assert _owners(index, "ios/Config/U.xcconfig") == []
    assert _owners(index, "ios/Later.swift") == []
    assert index.failed_ecosystems == frozenset()


def test_xcode_resources_assets_headers_and_siblings_are_not_owned(tmp_path):
    text = _PROJECT.replace("buildPhases = (P, ); };", "buildPhases = (P, RES, ); };").replace(
        "BC = {isa = PBXBuildFile; fileRef = C; };",
        "BC = {isa = PBXBuildFile; fileRef = C; };\n"
        "  RES = {isa = PBXResourcesBuildPhase; files = (BX, ); }; BX = {isa = PBXBuildFile; fileRef = X; };",
    )
    others = ("ios/Synced/icon.png", "ios/Synced/Deep/D.h", "ios/Synced/data.json", "ios/Code/Unlisted.swift")
    index = _collect(tmp_path, {
        **_ISSUE_APP, "ios/App.xcodeproj/project.pbxproj": text, **dict.fromkeys(others, ""),
        "ios/Synced/Deep/Upper.SWIFT": "", "ios/Synced/m.mm": "",
    })
    for path in (*others, "ios/Config/U.xcconfig"):
        assert _owners(index, path) == [], path
    assert _owners(index, "ios/Synced/Deep/Upper.SWIFT") == [_KIT]
    assert _owners(index, "ios/Synced/m.mm") == [_KIT]


def test_xcode_listed_source_wins_over_an_exception(tmp_path):
    text = _PROJECT.replace(
        "name = Kit; buildConfigurationList = UL;",
        "name = Kit; buildPhases = (Q, ); buildConfigurationList = UL;",
    ).replace(
        "BC = {isa = PBXBuildFile; fileRef = C; };",
        "BC = {isa = PBXBuildFile; fileRef = C; };\n"
        "  Q = {isa = PBXSourcesBuildPhase; files = (BN, ); }; BN = {isa = PBXBuildFile; fileRef = N; };\n"
        '  N = {isa = PBXFileReference; path = Synced/Sub/No.swift; sourceTree = SOURCE_ROOT; };',
    ).replace("children = (A, F /* folder */, S, X, )", "children = (A, F /* folder */, S, X, N, )")
    index = _collect(tmp_path, {**_ISSUE_APP, "ios/App.xcodeproj/project.pbxproj": text})
    assert _owners(index, "ios/Synced/Sub/No.swift") == [_KIT]


def test_xcode_dependencies_stay_inside_their_project(tmp_path):
    def project() -> str:
        return _pbxproj(
            _target("T", "App", sources=("A.swift",), depends=("U",)),
            _target("U", "Kit", sources=("K.swift",)),
        )

    index = _collect(tmp_path, {
        "ios/App.xcodeproj/project.pbxproj": project(), "ios/A.swift": "", "ios/K.swift": "",
        "mac/App.xcodeproj/project.pbxproj": project(), "mac/A.swift": "", "mac/K.swift": "",
    })
    assert _deps(index) == {
        _APP: (_KIT,),
        _KIT: (),
        "xcode:mac/App.xcodeproj:App": ("xcode:mac/App.xcodeproj:Kit",),
        "xcode:mac/App.xcodeproj:Kit": (),
    }


def test_xcode_shared_file_test_target_and_repeated_name(tmp_path):
    index = _collect(tmp_path, {
        "App.xcodeproj/project.pbxproj": _pbxproj(
            _target("T", "App", sources=("A.swift", "Shared.swift")),
            _target("U", "Tool", sources=("Shared.swift",)),
            _target("V", "AppTests", sources=("AT.swift",), depends=("T",)),
            _target("W", "Tool", sources=("W.swift",), depends=("U",)),
        ),
        "A.swift": "", "Shared.swift": "", "AT.swift": "", "W.swift": "",
    })
    prefix = "xcode:App.xcodeproj:"
    assert _deps(index) == {
        f"{prefix}App": (),
        f"{prefix}AppTests": (f"{prefix}App",),
        f"{prefix}Tool#U": (),
        f"{prefix}Tool#W": (f"{prefix}Tool#U",),
    }
    assert _owners(index, "Shared.swift") == [f"{prefix}App", f"{prefix}Tool#U"]
    assert _owners(index, "AT.swift") == [f"{prefix}AppTests"]
    assert index.unit(f"{prefix}App").root == ""


@pytest.mark.parametrize(
    ("dependency", "linked"),
    [
        ({"target": "U"}, True),
        ({"proxy": ("R", "U")}, True),
        ({"target": "U", "proxy": ("R", "U")}, True),
        ({"proxy": ("OTHER", "U")}, False),
        ({"target": "U", "proxy": ("OTHER", "U")}, False),
        ({"target": "U", "proxy": ("R", "V")}, False),
        ({"target": "GONE"}, False),
        ({"proxy": ("R", "Kit")}, False),
    ],
)
def test_xcode_dependency_links(tmp_path, dependency, linked):
    index = _collect(tmp_path, {
        "App.xcodeproj/project.pbxproj": _pbxproj(
            _target("T", "App", sources=("A.swift",), depends=(dependency,)),
            _target("U", "Kit", sources=("K.swift",)),
            _target("V", "Other", sources=("O.swift",)),
        ),
        "A.swift": "", "K.swift": "", "O.swift": "",
    })
    expected = ("xcode:App.xcodeproj:Kit",) if linked else ()
    assert index.unit("xcode:App.xcodeproj:App").deps == expected


def test_xcode_aggregate_and_sourceless_targets_are_no_units(tmp_path):
    index = _collect(tmp_path, {
        "App.xcodeproj/project.pbxproj": _pbxproj(
            _target("T", "App", sources=("A.swift",), depends=("AG", "E")),
            _target("AG", "Everything", sources=("G.swift",), depends=("U",), kind="PBXAggregateTarget"),
            _target("U", "Kit", sources=("K.swift",)),
            _target("E", "Assets", resources=("icon.png",)),
        ),
        "A.swift": "", "K.swift": "", "G.swift": "", "icon.png": "",
    })
    assert _deps(index) == {"xcode:App.xcodeproj:App": (), "xcode:App.xcodeproj:Kit": ()}
    assert _owners(index, "G.swift") == []
    assert _owners(index, "icon.png") == []


@pytest.mark.parametrize(
    ("manifest", "text", "unit", "unlisted"),
    [
        ("Package.swift", "", "manifest:ios", "ios/Extra.swift"),
        ("Gemfile", "", "ruby:ios", "ios/extra.rb"),
    ],
)
def test_xcode_target_keeps_the_same_root_package(tmp_path, manifest, text, unit, unlisted):
    index = _collect(tmp_path, {
        "ios/App.xcodeproj/project.pbxproj": _one_target(), "ios/A.swift": "",
        f"ios/{manifest}": text, unlisted: "",
    })
    assert set(index.units) == {_APP, unit}
    assert _owners(index, "ios/A.swift") == [_APP]
    assert _owners(index, unlisted) == [unit]


def test_xcode_target_inside_an_npm_package_owns_only_its_listed_files(tmp_path):
    index = _collect(tmp_path, {
        "package.json": json.dumps({"name": "native"}), "index.js": "",
        "ios/App.xcodeproj/project.pbxproj": _one_target(), "ios/A.swift": "",
        "ios/Loose.swift": "", "ios/Podfile": "", "ios/README.md": "",
    })
    assert _owners(index, "ios/A.swift") == [_APP]
    for path in ("index.js", "ios/Loose.swift", "ios/README.md"):
        assert _owners(index, path) == ["manifest:."], path


@pytest.mark.parametrize(("dependencies", "units"), [("flutter:\n    sdk: flutter", 0), ("http: any", 2)])
def test_xcode_flutter_host_projects_are_no_units(tmp_path, dependencies, units):
    index = _collect(tmp_path, {
        "app/pubspec.yaml": f"name: app\ndependencies:\n  {dependencies}\n",
        "app/ios/Runner.xcodeproj/project.pbxproj": _one_target(name="Runner"),
        "app/ios/A.swift": "",
        "app/ios/Pods/Pods.xcodeproj/project.pbxproj": _one_target(name="Pod"),
        "app/ios/Pods/A.swift": "",
    })
    assert len(_xcode_ids(index)) == units
    assert index.failed_ecosystems == frozenset()


def test_xcode_broken_project_gives_no_units_and_fails_nothing(tmp_path):
    index = _collect(tmp_path, {
        "bad/Bad.xcodeproj/project.pbxproj": _PROJECT[:900], "bad/A.swift": "",
        "App.xcodeproj/project.pbxproj": _one_target(), "A.swift": "",
    })
    assert _xcode_ids(index) == ["xcode:App.xcodeproj:App"]
    assert index.failed_ecosystems == frozenset()


def test_xcode_missing_settings_file_changes_nothing(tmp_path):
    files = {k: v for k, v in _ISSUE_APP.items() if not k.endswith(".xcconfig")}
    index = _collect(tmp_path, files)
    assert list(index.units) == [_APP, _KIT]
    assert _owners(index, "ios/Synced/Deep/D.swift") == [_KIT]
    assert index.failed_ecosystems == frozenset()


def test_xcode_project_in_a_gitignored_folder_gives_no_units(tmp_path):
    _git(tmp_path, "init", "-q")
    index = _collect(tmp_path, {
        ".gitignore": "Pods/\n",
        "Pods/Pods.xcodeproj/project.pbxproj": _one_target(name="Pod"), "Pods/A.swift": "",
        "App.xcodeproj/project.pbxproj": _one_target(), "A.swift": "",
    })
    assert _xcode_ids(index) == ["xcode:App.xcodeproj:App"]


@pytest.mark.parametrize(("tracked", "units"), [(False, 0), (True, 1)])
def test_xcode_project_file_in_an_ignored_folder_counts_only_when_tracked(tmp_path, tracked, units):
    files = {".gitignore": "gen/\n", "gen/App.xcodeproj/project.pbxproj": _one_target(), "gen/A.swift": ""}
    _write(tmp_path, files)
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-f", "gen/A.swift")
    if tracked:
        _git(tmp_path, "add", "-f", "gen/App.xcodeproj/project.pbxproj")
    assert len(_xcode_ids(collect_build_units(_ctx(tmp_path)))) == units


@pytest.mark.parametrize(("prune", "units"), [(True, 0), (False, 1)])
def test_xcode_project_in_a_nested_repo_follows_prune_nested_git(tmp_path, prune, units):
    _write(tmp_path, {
        "A.swift": "", "sub/App.xcodeproj/project.pbxproj": _one_target(), "sub/A.swift": "",
    })
    _git(tmp_path, "init", "-q")
    _git(tmp_path / "sub", "init", "-q")
    ctx = _ctx(tmp_path)
    ctx.prune_nested_git = prune
    index = collect_build_units(ctx)
    assert len(_xcode_ids(index)) == units
    assert index.failed_ecosystems == frozenset()


def test_xcode_malformed_build_settings_keep_both_projects(tmp_path):
    bad = _PROJECT.replace("buildSettings = { };", 'buildSettings = "nonsense";')
    index = _collect(tmp_path, {
        "bad/Bad.xcodeproj/project.pbxproj": bad, "bad/A file.swift": "",
        "App.xcodeproj/project.pbxproj": _one_target(), "A.swift": "",
    })
    assert sorted(_xcode_ids(index)) == ["xcode:App.xcodeproj:App", "xcode:bad/Bad.xcodeproj:App"]
    assert index.failed_ecosystems == frozenset()


def test_xcode_project_that_raises_does_not_drop_the_others(tmp_path, monkeypatch):
    read_targets = xcode_adapter.read_targets

    def raising(project, read):
        if project.startswith("bad/"):
            raise RuntimeError("boom")
        return read_targets(project, read)

    monkeypatch.setattr(xcode_adapter, "read_targets", raising)
    with capture_logs() as logs:
        index = _collect(tmp_path, {
            "bad/Bad.xcodeproj/project.pbxproj": _one_target(), "bad/A.swift": "",
            "z/App.xcodeproj/project.pbxproj": _one_target(), "z/A.swift": "",
        })
    assert _xcode_ids(index) == ["xcode:z/App.xcodeproj:App"]
    assert index.failed_ecosystems == frozenset()
    assert [
        (log["project"], log["error"])
        for log in logs
        if log["event"] == "build_units_xcode_project_unreadable"
    ] == [("bad/Bad.xcodeproj", "boom")]


@pytest.mark.parametrize("through", ["include", "base_reference"])
def test_xcode_absolute_settings_file_is_not_read(tmp_path, monkeypatch, through):
    outside = tmp_path / "outside.xcconfig"
    repo = tmp_path / "repo"
    _write(tmp_path, {"outside.xcconfig": "PRODUCT_NAME = Leaked\n"})
    project = _PROJECT
    files = {"A file.swift": "", "Synced/D.swift": ""}
    if through == "include":
        project = project.replace("path = Config/U.xcconfig;", "path = U.xcconfig;")
        files["U.xcconfig"] = f'#include "{outside.as_posix()}"\n'
    else:
        project = project.replace("path = Config/U.xcconfig;", f'path = "{outside.as_posix()}";')
    read_targets = xcode_adapter.read_targets
    modules: dict[str, tuple[str, ...]] = {}

    def recording(path, read):
        targets = read_targets(path, read)
        modules.update({target.name: target.modules for target in targets})
        return targets

    monkeypatch.setattr(xcode_adapter, "read_targets", recording)
    index = _collect(repo, {**files, "App.xcodeproj/project.pbxproj": project})
    assert modules == {"App": ("App",), "Kit": ("Kit",)}
    assert index.failed_ecosystems == frozenset()


def test_xcode_reader_reads_only_inside_the_repo(tmp_path):
    repo = tmp_path / "repo"
    _write(tmp_path, {"outside.xcconfig": "out", "repo/inside.xcconfig": "in"})
    assert xcode_adapter._text(repo, "inside.xcconfig") == "in"
    assert xcode_adapter._text(repo, (tmp_path / "outside.xcconfig").as_posix()) == ""
    assert xcode_adapter._text(repo, "../outside.xcconfig") == ""
