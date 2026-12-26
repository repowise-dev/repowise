"""Unit tests for the Swift Package.swift-aware import resolver."""

from __future__ import annotations

from pathlib import Path

import networkx as nx

from repowise.core.ingestion.resolvers.context import ResolverContext
from repowise.core.ingestion.resolvers.swift import resolve_swift_import
from repowise.core.ingestion.resolvers.swift_spm import (
    build_swift_targets,
    parse_package_manifest,
    parse_package_swift,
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


_PACKAGE_SWIFT = """
// swift-tools-version:5.9
import PackageDescription

let package = Package(
    name: "MyPkg",
    targets: [
        .target(name: "Core"),
        .target(name: "Helpers", path: "Custom/Helpers"),
        .executableTarget(name: "App"),
        .testTarget(name: "CoreTests"),
    ]
)
"""


class TestPackageSwiftParsing:
    def test_default_sources_path(self, tmp_path: Path) -> None:
        pkg = tmp_path / "Package.swift"
        pkg.write_text(_PACKAGE_SWIFT)
        targets = parse_package_swift(pkg)
        assert targets["Core"] == "Sources/Core"
        assert targets["App"] == "Sources/App"

    def test_explicit_path(self, tmp_path: Path) -> None:
        pkg = tmp_path / "Package.swift"
        pkg.write_text(_PACKAGE_SWIFT)
        targets = parse_package_swift(pkg)
        assert targets["Helpers"] == "Custom/Helpers"

    def test_test_target_uses_tests_root(self, tmp_path: Path) -> None:
        pkg = tmp_path / "Package.swift"
        pkg.write_text(_PACKAGE_SWIFT)
        targets = parse_package_swift(pkg)
        assert targets["CoreTests"] == "Tests/CoreTests"

    def test_missing_file(self, tmp_path: Path) -> None:
        assert parse_package_swift(tmp_path / "missing.swift") == {}


class TestParsePackageManifest:
    def test_name_and_path_deps(self, tmp_path: Path) -> None:
        pkg = tmp_path / "Package.swift"
        pkg.write_text("""
            // swift-tools-version:5.9
            import PackageDescription

            let package = Package(
                name: "App",
                dependencies: [
                    .package(path: "../Lib"),
                    .package(url: "https://github.com/apple/swift-log.git", from: "1.0.0"),
                ],
                targets: [
                    .executableTarget(name: "App", dependencies: [.product(name: "Lib", package: "Lib")]),
                ]
            )
        """)
        result = parse_package_manifest(pkg)
        assert result is not None
        assert result.name == "App"
        assert result.path_deps == ("../Lib",)

    def test_older_name_path_form(self, tmp_path: Path) -> None:
        pkg = tmp_path / "Package.swift"
        pkg.write_text("""
            let package = Package(
                name: "App",
                dependencies: [
                    .package(name: "Lib", path: "../Lib"),
                ],
                targets: []
            )
        """)
        result = parse_package_manifest(pkg)
        assert result is not None
        assert result.name == "App"
        assert result.path_deps == ("../Lib",)

    def test_commented_out_package_path_ignored(self, tmp_path: Path) -> None:
        pkg = tmp_path / "Package.swift"
        pkg.write_text("""
            let package = Package(
                name: "App",
                dependencies: [
                    // .package(path: "../Other"),
                    .package(path: "../Lib"),
                ],
                targets: []
            )
        """)
        result = parse_package_manifest(pkg)
        assert result is not None
        assert result.name == "App"
        assert result.path_deps == ("../Lib",)

    def test_url_dependency_ignored(self, tmp_path: Path) -> None:
        pkg = tmp_path / "Package.swift"
        pkg.write_text("""
            let package = Package(
                name: "App",
                dependencies: [
                    .package(url: "https://github.com/apple/swift-log.git", from: "1.0.0"),
                    .package(url: "https://example.com/foo.git", .upToNextMajor(from: "2.0.0")),
                    .package(url: "https://example.com/bar.git", branch: "main"),
                    .package(url: "https://example.com/baz.git", exact: "1.0.0"),
                ],
                targets: []
            )
        """)
        result = parse_package_manifest(pkg)
        assert result is not None
        assert result.name == "App"
        assert result.path_deps == ()

    def test_nested_parens_in_url_version(self, tmp_path: Path) -> None:
        pkg = tmp_path / "Package.swift"
        pkg.write_text("""
            let package = Package(
                name: "App",
                dependencies: [
                    .package(url: "https://example.com/foo.git", .upToNextMajor(from: "1.0.0")),
                    .package(path: "../Lib"),
                ],
                targets: []
            )
        """)
        result = parse_package_manifest(pkg)
        assert result is not None
        assert result.name == "App"
        assert result.path_deps == ("../Lib",)

    def test_no_package_name_returns_none(self, tmp_path: Path) -> None:
        pkg = tmp_path / "Package.swift"
        pkg.write_text("""
            // swift-tools-version:5.9
            import PackageDescription
            // No Package(...) call
        """)
        assert parse_package_manifest(pkg) is None

    def test_name_not_first_argument_returns_none(self, tmp_path: Path) -> None:
        pkg = tmp_path / "Package.swift"
        pkg.write_text("""
            let package = Package(
                platforms: [.iOS(.v15)],
                targets: [.target(name: "X")]
            )
        """)
        assert parse_package_manifest(pkg) is None

    def test_unreadable_file_returns_none(self, tmp_path: Path) -> None:
        pkg = tmp_path / "Package.swift"
        pkg.write_bytes(b'let package = Package(name: "caf\xe9")\n')  # invalid utf-8
        assert parse_package_manifest(pkg) is None

    def test_missing_file_returns_none(self, tmp_path: Path) -> None:
        assert parse_package_manifest(tmp_path / "missing.swift") is None


class TestSwiftResolverIntegration:
    def test_resolves_via_target_dir(self, tmp_path: Path) -> None:
        (tmp_path / "Package.swift").write_text(_PACKAGE_SWIFT)
        ctx = _ctx(
            tmp_path,
            ["Sources/Core/Engine.swift", "Sources/App/main.swift"],
        )
        # Trigger build_swift_targets via the lazy accessor in swift.py.
        result = resolve_swift_import("Core.Engine", "Sources/App/main.swift", ctx)
        assert result == "Sources/Core/Engine.swift"

    def test_falls_through_when_no_package_swift(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, ["Sources/Foo/Foo.swift"])
        # No Package.swift → swift_targets empty → falls through to stem.
        result = resolve_swift_import("Foo", "src/main.swift", ctx)
        assert result == "Sources/Foo/Foo.swift"

    def test_an_sdk_framework_is_not_a_folder_or_file_of_its_name(self, tmp_path: Path) -> None:
        ctx = _ctx(
            tmp_path,
            ["App/CoreData/Store.swift", "App/Helpers/SwiftUI.swift", "App/Ext/UIFont.swift"],
        )
        for module in ("CoreData", "SwiftUI", "UIKit.UIFont"):
            result = resolve_swift_import(module, "App/main.swift", ctx)
            assert result == f"external:{module}"

    def test_a_target_named_like_an_sdk_framework_is_the_repos_own(self, tmp_path: Path) -> None:
        (tmp_path / "Package.swift").write_text(
            'let package = Package(name: "Charts", targets: [.target(name: "Charts")])'
        )
        ctx = _ctx(tmp_path, ["Sources/Charts/Axis.swift", "Demo/main.swift"])
        result = resolve_swift_import("Charts", "Demo/main.swift", ctx)
        assert result == "Sources/Charts/Axis.swift"


class TestLookupsAreBuiltOnce:
    def test_folder_names_ignore_case_and_the_first_path_wins(self, tmp_path: Path) -> None:
        paths = ["b/network/Beta.swift", "a/Network/Zeta.swift", "a/Network/Gamma.swift"]
        ctx = _ctx(tmp_path, [*paths, "a/Network/Alpha.m"])
        for module in ("Network", "network", "NETWORK"):
            assert resolve_swift_import(module, "App.swift", ctx) == "a/Network/Gamma.swift"

    def test_a_target_gives_its_first_stem_match_or_its_first_file(self, tmp_path: Path) -> None:
        (tmp_path / "Package.swift").write_text(
            """
            let package = Package(name: "P", targets: [
                .target(name: "Core"),
                .target(name: "Inner", path: "Sources/Core/Inner"),
                .target(name: "Empty"),
            ])
            """
        )
        ctx = _ctx(
            tmp_path,
            [
                "Sources/Core/b/engine.swift",
                "Sources/Core/a/Engine.swift",
                "Sources/Core/Inner/Part.swift",
                "Sources/CoreExtras/Aaa.swift",
            ],
        )
        expected = {
            "Core.Engine": "Sources/Core/a/Engine.swift",
            "Core.Missing": "Sources/Core/Inner/Part.swift",
            "Inner": "Sources/Core/Inner/Part.swift",
            "Empty": "external:Empty",
        }
        for module, target in expected.items():
            assert resolve_swift_import(module, "App.swift", ctx) == target

    def test_many_imports_walk_the_paths_once_per_lookup(self, tmp_path: Path) -> None:
        (tmp_path / "Package.swift").write_text(_PACKAGE_SWIFT)
        ctx = _ctx(tmp_path, ["Sources/Core/Engine.swift", "Sources/App/main.swift"])
        walks = 0

        class CountedPaths(tuple):
            def __iter__(self):
                nonlocal walks
                walks += 1
                return super().__iter__()

        ctx._sorted_paths_cache = CountedPaths(sorted(ctx.path_set))
        for _ in range(50):
            assert resolve_swift_import("Foundation", "a.swift", ctx) == "external:Foundation"
            assert resolve_swift_import("Core", "a.swift", ctx) == "Sources/Core/Engine.swift"
        assert walks == 2  # one per folder, one per target


class TestBuildSwiftTargets:
    def test_merges_multiple_packages(self, tmp_path: Path) -> None:
        (tmp_path / "pkg-a").mkdir()
        (tmp_path / "pkg-a" / "Package.swift").write_text(
            'let package = Package(name: "A", targets: [.target(name: "Alpha")])'
        )
        (tmp_path / "pkg-b").mkdir()
        (tmp_path / "pkg-b" / "Package.swift").write_text(
            'let package = Package(name: "B", targets: [.target(name: "Beta")])'
        )
        merged = build_swift_targets(tmp_path)
        assert merged["Alpha"] == "pkg-a/Sources/Alpha"
        assert merged["Beta"] == "pkg-b/Sources/Beta"
