"""Code-API contracts — a library's published surface as a cross-repo contract.

The four transports that existed all cross a wire, so a repo that breaks its
consumers by deleting a public method or adding a required parameter to one
produced nothing. That is the reported .NET case, and the headline test drives
it end to end through the real parser and the real ``.csproj`` reader.

Two further claims are under test. The surface is what the *manifest* publishes,
not every public symbol under the package — an entry-file rule that also decides
which manifests count as publishing anything at all. And the whole thing is
additive: no breaking-change rule is added, so ``_removed_endpoint`` and the
three field rules do the work unchanged.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.external_systems import maven_model
from repowise.core.workspace.breaking_change import detect_breaking_changes
from repowise.core.workspace.code_api import (
    CODE_CONTRACT_TYPE,
    _consumed_exports,
    build_code_surface,
    find_published_packages,
)
from repowise.core.workspace.config import ContractConfig, RepoEntry, WorkspaceConfig
from repowise.core.workspace.contracts import ContractStore, run_contract_extraction
from repowise.core.workspace.extractors.base import make_exclude_predicate
from repowise.core.workspace.repo_index import RepoIndex, WorkspaceIndex

from ._repo_index import make_repo_index

# ---------------------------------------------------------------------------
# The .NET fixture — the reported case
# ---------------------------------------------------------------------------

CSPROJ = """<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <TargetFramework>net8.0</TargetFramework>
    <IsPackable>true</IsPackable>
    <PackageId>Contoso.Orders</PackageId>
  </PropertyGroup>
</Project>
"""

LIB_BEFORE = """namespace Contoso.Orders;

public class OrderService
{
    public void PlaceOrder(string sku)
    {
    }
}
"""
LIB_AFTER = LIB_BEFORE.replace("PlaceOrder(string sku)", "PlaceOrder(string sku, string tenant)")
LIB_REMOVED = LIB_BEFORE.replace("public void PlaceOrder(string sku)\n    {\n    }\n", "")


def _parse(repo: Path) -> dict[str, list]:
    """Real ingestion output for *repo*, so the test reads real signatures."""
    parser = ASTParser()
    out: dict[str, list] = {}
    for file_info in FileTraverser(repo).traverse():
        parsed = parser.parse_file(file_info, (repo / file_info.path).read_bytes())
        if parsed.symbols:
            out[file_info.path] = list(parsed.symbols)
    return out


async def _extract(root: Path, lib_source: str, monkeypatch) -> ContractStore:
    """A two-repo .NET workspace: `lib` publishes the package, `app` imports it."""
    lib = root / "lib"
    (lib / ".repowise").mkdir(parents=True, exist_ok=True)
    (lib / "Contoso.Orders.csproj").write_text(CSPROJ, encoding="utf-8")
    (lib / "OrderService.cs").write_text(lib_source, encoding="utf-8")

    app = root / "app"
    (app / ".repowise").mkdir(parents=True, exist_ok=True)

    lib_index = await make_repo_index(lib, _parse(lib), alias="lib")
    # The `nuget:` prefix and the child namespace are what `resolve_csharp_import`
    # actually writes for a `using` that matches a PackageReference — not the
    # bare package id, which is why the join strips and walks dotted prefixes.
    app_index = await make_repo_index(
        app,
        {},
        alias="app",
        external_edges=[
            ("Program.cs", "external:nuget:Contoso.Orders.Models", ["OrderService"])
        ],
    )
    return await _extract_both(root, lib_index, app_index, monkeypatch)


async def _extract_both(root: Path, lib_index, app_index, monkeypatch) -> ContractStore:
    from repowise.core.workspace import contracts as contracts_mod

    monkeypatch.setattr(contracts_mod, "save_contract_store", lambda store, path: path)
    config = WorkspaceConfig(
        repos=[RepoEntry(path="lib", alias="lib"), RepoEntry(path="app", alias="app")],
        contracts=ContractConfig(),
    )
    try:
        return await run_contract_extraction(
            config,
            root,
            [],
            workspace_index=WorkspaceIndex({"lib": lib_index, "app": app_index}),
        )
    finally:
        await lib_index.close()
        await app_index.close()


class TestTheReportedCase:
    """A required parameter added to a published method, on a two-repo fixture."""

    async def test_adding_a_required_parameter_names_the_impacted_consumer(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        previous = await _extract(tmp_path / "a", LIB_BEFORE, monkeypatch)
        current = await _extract(tmp_path / "b", LIB_AFTER, monkeypatch)

        method = "code::Contoso.Orders::OrderService.PlaceOrder"
        provider = next(c for c in previous.contracts if c.contract_id == method)
        assert provider.role == "provider" and provider.repo == "lib"
        # The schema is W4's mapper reading the parsed signature — not written here.
        assert provider.schema is not None
        assert [f.name for f in provider.schema.request_fields] == ["sku"]
        assert previous.contract_links, "the consumer must match for impact to resolve"

        report = detect_breaking_changes(previous, current)
        tightened = [c for c in report.changes if c.kind == "field_required"]
        assert [c.field_name for c in tightened] == ["tenant"], report.to_dict()
        change = tightened[0]
        assert change.severity == "breaking"
        assert change.contract_type == CODE_CONTRACT_TYPE
        assert change.provider_symbol_id
        assert [i.repo for i in change.impacted_consumers] == ["app"]

    async def test_deleting_a_published_method_reuses_the_removed_endpoint_rule(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        previous = await _extract(tmp_path / "a", LIB_BEFORE, monkeypatch)
        current = await _extract(tmp_path / "b", LIB_REMOVED, monkeypatch)

        report = detect_breaking_changes(previous, current)
        removed = [c for c in report.changes if c.kind == "removed_endpoint"]
        assert [c.contract_id for c in removed] == [
            "code::Contoso.Orders::OrderService.PlaceOrder"
        ], report.to_dict()
        assert [i.repo for i in removed[0].impacted_consumers] == ["app"]

    async def test_an_unchanged_library_reports_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        previous = await _extract(tmp_path / "a", LIB_BEFORE, monkeypatch)
        current = await _extract(tmp_path / "b", LIB_BEFORE, monkeypatch)
        assert detect_breaking_changes(previous, current).changes == []

    async def test_importing_a_type_consumes_the_members_it_owns(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """The v1 non-goal, stated positively: no call-site argument matching.

        ``app`` imports ``OrderService``, never ``PlaceOrder``, and is still
        impacted by a change to it — a package importer takes the whole type.
        """
        store = await _extract(tmp_path / "a", LIB_BEFORE, monkeypatch)
        consumed = sorted(
            c.contract_id for c in store.contracts if c.role == "consumer"
        )
        assert consumed == [
            "code::Contoso.Orders::OrderService",
            "code::Contoso.Orders::OrderService.PlaceOrder",
        ]


def test_the_exports_an_import_consumes_come_in_the_order_of_their_names() -> None:
    """The members of a type are a set; the contracts made from them keep one order."""
    members = {f"Adapter.{name}" for name in "hgfedcba"} | {"Adapter", "Adapter2.x", "Other.a"}

    assert _consumed_exports("Adapter", members) == [
        "Adapter",
        *(f"Adapter.{name}" for name in "abcdefgh"),
    ]


class TestPublishability:
    """Which manifests declare a package, and which only look like they do."""

    def _packages(self, repo: Path):
        packages, counts = find_published_packages("r", repo)
        return {p.name: p for p in packages}, counts

    def test_a_csproj_must_opt_in_to_being_packable(self, tmp_path: Path):
        # SDK-style projects are packable by default, so silence cannot mean
        # yes: every internal project in a solution would become a library.
        (tmp_path / "Silent.csproj").write_text(
            '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup>'
            "<TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>",
            encoding="utf-8",
        )
        packages, counts = self._packages(tmp_path)
        assert packages == {}
        assert counts["code_unpublished_manifest"] == 1

    @pytest.mark.parametrize(
        "properties",
        [
            "<IsPackable>true</IsPackable>",
            "<GeneratePackageOnBuild>true</GeneratePackageOnBuild>",
            "<PackageId>Contoso.Orders</PackageId>",
        ],
    )
    def test_any_explicit_publish_signal_counts(self, tmp_path: Path, properties: str):
        (tmp_path / "Contoso.Orders.csproj").write_text(
            f'<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup>{properties}'
            "</PropertyGroup></Project>",
            encoding="utf-8",
        )
        packages, _ = self._packages(tmp_path)
        assert set(packages) == {"Contoso.Orders"}
        assert packages["Contoso.Orders"].entry_files is None  # whole project

    def test_is_packable_false_overrides_a_package_id(self, tmp_path: Path):
        (tmp_path / "Internal.csproj").write_text(
            '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup>'
            "<PackageId>Contoso.Internal</PackageId>"
            "<IsPackable>false</IsPackable></PropertyGroup></Project>",
            encoding="utf-8",
        )
        assert self._packages(tmp_path)[0] == {}

    def test_an_npm_app_with_no_entry_point_publishes_nothing(self, tmp_path: Path):
        (tmp_path / "package.json").write_text('{"name": "my-app"}', encoding="utf-8")
        assert self._packages(tmp_path)[0] == {}

    def test_a_private_npm_package_still_publishes_into_the_workspace(self, tmp_path: Path):
        # `private` blocks the public registry, not workspace consumption.
        (tmp_path / "package.json").write_text(
            '{"name": "@scope/types", "private": true, "exports": {".": "./src/index.ts"}}',
            encoding="utf-8",
        )
        packages, _ = self._packages(tmp_path)
        assert packages["@scope/types"].entry_files == frozenset({"src/index.ts"})

    def test_npm_conditional_exports_all_count_as_entry_points(self, tmp_path: Path):
        (tmp_path / "package.json").write_text(
            '{"name": "p", "exports": {".": {"import": "./esm/i.js", "require": "./cjs/i.js"}},'
            ' "types": "./types/i.d.ts"}',
            encoding="utf-8",
        )
        packages, _ = self._packages(tmp_path)
        assert packages["p"].entry_files == frozenset(
            {"esm/i.js", "cjs/i.js", "types/i.d.ts"}
        )

    def test_a_python_entry_comes_from_the_build_backend_not_the_dist_name(
        self, tmp_path: Path
    ):
        # `repowise-core` ships `src/repowise`; deriving the module from the
        # distribution name would look for `src/repowise_core` and find nothing.
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname = "repowise-core"\n'
            '[tool.hatch.build.targets.wheel]\npackages = ["src/repowise"]\n',
            encoding="utf-8",
        )
        packages, _ = self._packages(tmp_path)
        assert packages["repowise-core"].entry_files == frozenset(
            {"src/repowise/__init__.py"}
        )

    def test_a_python_dunder_all_re_export_joins_the_surface(self, tmp_path: Path):
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname = "lib"\n', encoding="utf-8"
        )
        pkg = tmp_path / "lib"
        pkg.mkdir()
        (pkg / "__init__.py").write_text(
            'from .core import Widget\n\n__all__ = ["Widget"]\n', encoding="utf-8"
        )
        packages, _ = self._packages(tmp_path)
        assert packages["lib"].reexported == frozenset({"Widget"})

    def test_a_computed_dunder_all_is_refused_rather_than_half_read(self, tmp_path: Path):
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname = "lib"\n', encoding="utf-8"
        )
        pkg = tmp_path / "lib"
        pkg.mkdir()
        (pkg / "__init__.py").write_text(
            "__all__ = [*_generated(), 'Widget']\n", encoding="utf-8"
        )
        # The literal is still read; the computed half simply cannot be, and a
        # partial list is a surface, not a lie about one.
        assert self._packages(tmp_path)[0]["lib"].reexported == frozenset({"Widget"})

    def _crate(self, crate_dir: Path, manifest: str, *sources: str) -> None:
        (crate_dir / "src").mkdir(parents=True)
        (crate_dir / "Cargo.toml").write_text(manifest, encoding="utf-8")
        for source in sources:
            (crate_dir / "src" / source).write_text("", encoding="utf-8")

    def test_a_cargo_crate_publishes_its_lib_root(self, tmp_path: Path):
        self._crate(tmp_path, '[package]\nname = "widget"\n', "lib.rs")
        packages, _ = self._packages(tmp_path)
        assert packages["widget"].entry_files == frozenset({"src/lib.rs"})

    def test_a_bin_only_cargo_crate_is_counted_not_published(self, tmp_path: Path):
        self._crate(tmp_path / "app", '[package]\nname = "app"\n', "main.rs")
        self._crate(tmp_path / "lib", '[package]\nname = "corelib"\n', "lib.rs")
        packages, counts = self._packages(tmp_path)
        assert set(packages) == {"corelib"}
        assert counts["code_unpublished_manifest"] == 1

    def test_an_explicit_cargo_lib_path_wins(self, tmp_path: Path):
        self._crate(
            tmp_path, '[package]\nname = "widget"\n\n[lib]\npath = "src/api.rs"\n', "api.rs"
        )
        packages, _ = self._packages(tmp_path)
        assert packages["widget"].entry_files == frozenset({"src/api.rs"})

    def test_a_cargo_crate_with_lib_and_main_publishes_its_lib_root(self, tmp_path: Path):
        self._crate(tmp_path, '[package]\nname = "widget"\n', "lib.rs", "main.rs")
        packages, _ = self._packages(tmp_path)
        assert packages["widget"].entry_files == frozenset({"src/lib.rs"})

    def test_an_ecosystem_with_no_publish_opt_in_is_counted_not_guessed(
        self, tmp_path: Path
    ):
        (tmp_path / "go.mod").write_text("module example.com/widget\n", encoding="utf-8")
        packages, counts = self._packages(tmp_path)
        assert packages == {}
        assert counts["code_unsupported_ecosystem"] == 1


class TestManifestSpellings:
    """Shapes a real manifest uses that a happy-path reader silently loses."""

    def _packages(self, repo: Path):
        packages, counts = find_published_packages("r", repo)
        return {p.name: p for p in packages}, counts

    def test_a_bare_main_is_an_entry_point(self, tmp_path: Path):
        # `npm init` writes `"main": "index.js"`. Only `exports` values need `./`.
        (tmp_path / "package.json").write_text(
            '{"name": "@acme/sdk", "main": "index.js"}', encoding="utf-8"
        )
        packages, _ = self._packages(tmp_path)
        assert packages["@acme/sdk"].entry_files == frozenset({"index.js"})

    def test_an_exports_fallback_array_is_walked(self, tmp_path: Path):
        (tmp_path / "package.json").write_text(
            '{"name": "p", "exports": {".": [{"import": "./esm.js"}, "./cjs.js"]}}',
            encoding="utf-8",
        )
        packages, _ = self._packages(tmp_path)
        assert packages["p"].entry_files == frozenset({"esm.js", "cjs.js"})

    def test_setuptools_auto_discovery_is_a_table_not_a_package_list(
        self, tmp_path: Path
    ):
        # `packages = {find = {where = ["src"]}}` iterated as a list yields the
        # key "find", which both invents a directory and suppresses the guess.
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname = "mylib"\n[tool.setuptools.packages.find]\nwhere = ["src"]\n',
            encoding="utf-8",
        )
        packages, _ = self._packages(tmp_path)
        assert packages["mylib"].entry_files == frozenset(
            {"src/mylib/__init__.py", "mylib/__init__.py"}
        )

    def test_a_malformed_pyproject_cannot_abort_the_workspace(self, tmp_path: Path):
        # `tool` as a scalar is legal TOML; an unguarded .get() chain would
        # raise and take every other contract type down with it.
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname = "a"\ntool = "oops"\n', encoding="utf-8"
        )
        assert set(self._packages(tmp_path)[0]) == {"a"}

    def test_an_unevaluated_msbuild_property_is_unknown_not_no(self, tmp_path: Path):
        # <IsPackable>$(PublishLibraries)</IsPackable> is the normal way to
        # centralise the flag; reading it as false would drop a real library.
        (tmp_path / "Lib.csproj").write_text(
            '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup>'
            "<PackageId>Contoso.Lib</PackageId>"
            "<IsPackable>$(PublishLibraries)</IsPackable>"
            "</PropertyGroup></Project>",
            encoding="utf-8",
        )
        assert set(self._packages(tmp_path)[0]) == {"Contoso.Lib"}


class TestTheImportJoin:
    """What an importing source writes is not always the manifest's name."""

    @pytest.mark.parametrize(
        ("ecosystem", "manifest_name", "external_name"),
        [
            ("npm", "@scope/ui", "@scope/ui/lib/format"),
            ("nuget", "Contoso.Orders", "nuget:Contoso.Orders.Models"),
            ("cargo", "tokio-util", "tokio_util"),
            ("pypi", "repowise-core", "repowise.workspace"),
        ],
        ids=["npm-subpath", "nuget-prefixed-namespace", "cargo-underscore", "pypi-module"],
    )
    def test_a_reachable_spelling_resolves_to_its_package(
        self, ecosystem: str, manifest_name: str, external_name: str
    ):
        from repowise.core.workspace.code_api import (
            PublishedPackage,
            _import_names,
            _package_for,
        )

        entries = frozenset({"src/repowise/__init__.py"}) if ecosystem == "pypi" else None
        package = PublishedPackage(
            name=manifest_name,
            ecosystem=ecosystem,
            repo="lib",
            manifest="m",
            root="",
            entry_files=entries,
            import_names=_import_names(ecosystem, manifest_name, entries),
        )
        by_import = {n: package for n in package.import_names}
        assert _package_for(external_name, by_import) is package

    def test_a_sibling_name_sharing_a_prefix_does_not_match(self):
        from repowise.core.workspace.code_api import PublishedPackage, _package_for

        ui = PublishedPackage(
            name="@scope/ui", ecosystem="npm", repo="lib", manifest="m", root=""
        )
        assert _package_for("@scope/ui-icons", {"@scope/ui": ui}) is None

    def test_the_longest_import_name_wins(self):
        from repowise.core.workspace.code_api import PublishedPackage, _package_for

        names = ("Contoso", "Contoso.Orders")
        by_import = {n: PublishedPackage(n, "nuget", "lib", "m", "") for n in names}
        package = _package_for("nuget:Contoso.Orders.Models", by_import)
        assert package is by_import["Contoso.Orders"]


class TestSurfaceScope:
    """Published, not merely public."""

    async def test_a_public_symbol_outside_an_entry_file_is_not_published(
        self, tmp_path: Path
    ):
        repo = tmp_path / "lib"
        (repo / "src").mkdir(parents=True)
        (repo / ".repowise").mkdir()
        (repo / "package.json").write_text(
            '{"name": "@scope/lib", "exports": {".": "./src/index.ts"}}', encoding="utf-8"
        )
        (repo / "src" / "index.ts").write_text(
            "export function published(a: string) {}\n", encoding="utf-8"
        )
        (repo / "src" / "internal.ts").write_text(
            "export function hidden(a: string) {}\n", encoding="utf-8"
        )
        index = await make_repo_index(repo, _parse(repo), alias="lib")
        try:
            surface = build_code_surface(
                {"lib": repo}, WorkspaceIndex({"lib": index}), make_exclude_predicate()
            )
        finally:
            await index.close()
        assert [c.contract_id for c in surface.for_repo("lib")] == [
            "code::@scope/lib::published"
        ]

    async def test_an_ambiguous_dunder_all_name_is_refused_not_guessed(
        self, tmp_path: Path
    ):
        """A contract's ``symbol_id`` must not be decided by index row order."""
        repo = tmp_path / "lib"
        (repo / "pkg").mkdir(parents=True)
        (repo / ".repowise").mkdir()
        (repo / "pyproject.toml").write_text(
            '[project]\nname = "pkg"\n', encoding="utf-8"
        )
        (repo / "pkg" / "__init__.py").write_text(
            "__all__ = ['Widget', 'Gauge']\n", encoding="utf-8"
        )
        (repo / "pkg" / "a.py").write_text("class Widget:\n    pass\n", encoding="utf-8")
        (repo / "pkg" / "b.py").write_text(
            "class Widget:\n    pass\n\n\nclass Gauge:\n    pass\n", encoding="utf-8"
        )
        index = await make_repo_index(repo, _parse(repo), alias="lib")
        try:
            surface = build_code_surface(
                {"lib": repo}, WorkspaceIndex({"lib": index}), make_exclude_predicate()
            )
        finally:
            await index.close()
        # `Gauge` is unique and published; `Widget` names two symbols, so it is
        # not published at all rather than published as a coin flip.
        assert [c.contract_id for c in surface.for_repo("lib")] == ["code::pkg::Gauge"]

    async def test_an_import_of_an_unpublished_package_yields_no_consumer(
        self, tmp_path: Path
    ):
        app = tmp_path / "app"
        (app / ".repowise").mkdir(parents=True)
        index = await make_repo_index(
            app, {}, alias="app", external_edges=[("a.ts", "external:react", ["useState"])]
        )
        try:
            surface = build_code_surface(
                {"app": app}, WorkspaceIndex({"app": index}), make_exclude_predicate()
            )
        finally:
            await index.close()
        assert surface.for_repo("app") == []


# ---------------------------------------------------------------------------
# Maven modules
# ---------------------------------------------------------------------------

DEPLOYS = "<distributionManagement></distributionManagement>"
SKIPS = (
    "<build><plugins><plugin><artifactId>maven-deploy-plugin</artifactId>"
    "<configuration><skip>true</skip></configuration></plugin></plugins></build>"
)
CHARGE = "public String charge(String id) { return id; }"


def _pom(artifact: str, extra: str = "", parent: str = "", at: str = "../pom.xml") -> str:
    group = (
        f"<parent><groupId>com.acme</groupId><artifactId>{parent}</artifactId>"
        f"<relativePath>{at}</relativePath></parent>"
    )
    own = group if parent else "<groupId>com.acme</groupId>"
    return f"<project>{own}<artifactId>{artifact}</artifactId>{extra}</project>"


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")


def _java(module: str, name: str, body: str) -> dict[str, str]:
    """The file of class *name* (``com.acme.Api``) in *module*, its package line added."""
    package = name.rpartition(".")[0]
    path = f"{module}/src/main/java/{name.replace('.', '/')}.java".removeprefix("/")
    return {path: f"package {package};\n{body}\n"}


async def _jvm_index(repo: Path, alias: str, *, calls: bool = True):
    """The index of *repo*, with the edges and, with *calls*, the call rows a real graph build writes."""
    builder = GraphBuilder(repo)
    for info in FileTraverser(repo).traverse():
        builder.add_file(ASTParser().parse_file(info, (repo / info.path).read_bytes()))
    graph = builder.build()
    edges = [
        (source, target, list(data.get("imported_names", [])))
        for source, target, data in graph.edges(data=True)
        if data.get("edge_type") == "imports" and target.startswith("external:")
    ]
    heritage = [
        (source, target, data["edge_type"])
        for source, target, data in graph.edges(data=True)
        if data.get("edge_type") in ("extends", "implements")
    ]
    return await make_repo_index(
        repo,
        _parse(repo),
        alias=alias,
        external_edges=edges,
        graph_edges=heritage,
        call_sites=builder.external_call_sites or {} if calls else None,
    )


async def _jvm_surface(root: Path, *aliases: str, unstored: str = ""):
    """The code surface of the repos *aliases* of *root*, with no call rows stored for *unstored*."""
    indexes = {alias: await _jvm_index(root / alias, alias, calls=alias != unstored) for alias in aliases}
    try:
        await (workspace := WorkspaceIndex(indexes)).load_java_calls()
        return build_code_surface({a: root / a for a in indexes}, workspace, make_exclude_predicate())
    finally:
        for index in indexes.values():
            await index.close()


#: A class of the module `core`, and the names of it another package can use.
JAVA_NAMES = {
    "com.acme.Api": (
        "@lombok.extern.slf4j.Slf4j(access = lombok.AccessLevel.PUBLIC)\n"
        "public class Api { public static final int MAX = 1; public void run() {}"
        " void local() {} protected void hook() {} }\nclass Hidden { public void x() {} }",
        {"Api", "Api.run"},
    ),
    "com.acme.Order": (
        "public class Order { public static class Item { public static class Tag {"
        " public void read() {} } } static class Draft { public void x() {} } }",
        {"Order", "Order.Item", "Order.Item.Tag", "Order.Item.Tag.read"},
    ),
    "com.acme.Twice": (
        "public class Twice { public static class A { public static class B { public void x() {} } }"
        " public static class C { public static class B { public void y() {} } } }",
        {"Twice", "Twice.A", "Twice.A.B", "Twice.C", "Twice.C.B"},
    ),
    "com.acme.Anon": (
        "public class Anon { public static class Task {} static { new Task() { public void a() {} }; }"
        " public Anon() { new Task() { public void b() {} }; }"
        " public Task job() { return new Task() { public void c() {} }; }\n"
        " public enum Kind { A { public String label() { return null; } }; } }",
        {"Anon", "Anon.Anon", "Anon.Task", "Anon.job", "Anon.Kind"},
    ),
    "com.acme.Port": (
        "public interface Port { void send(); enum Mode { ON; public void flip() {} } }",
        {"Port", "Port.send", "Port.Mode", "Port.Mode.flip"},
    ),
    "com.acme.Over": (
        "public class Over { public void call() {} public void call(int times) {} }",
        {"Over", "Over.call"},
    ),
    "com.acme.Deal": (
        "public class Deal { @lombok.Builder public static class Part { private int count; } }",
        {"Deal", "Deal.Part", "Deal.Part.builder", "Deal.Part.PartBuilder"}
        | {f"Deal.Part.PartBuilder.{n}" for n in ("count", "build", "toString")},
    ),
    "com.acme.model.Api": (
        "public class Api { public void load() {} }",
        {"model.Api", "model.Api.load"},
    ),
}
#: An import of the repo `app`, and the names of `core` it consumes.
JAVA_IMPORTS = {
    "com.acme.Api": {"Api", "Api.run"},
    "static com.acme.Api.run": {"Api.run"},
    "static com.acme.Api.*": {"Api", "Api.run"},
    "static com.acme.Api.MAX": {"Api"},
    "com.acme.Order.Item": {"Order.Item", "Order.Item.Tag", "Order.Item.Tag.read"},
    "com.acme.model.Api": {"model.Api", "model.Api.load"},
    "com.acme.*": set(),
    "com.acme.shared.Half": set(),
    "com.acme.shared.Both": set(),
}


@pytest.fixture(scope="module")
def jvm_surface(tmp_path_factory: pytest.TempPathFactory):
    """`lib` publishes `core`, not `service`; each import of the repo `app` is a file of its own."""
    root = tmp_path_factory.mktemp("jvm")
    half, both = "public class Half { public void x() {} }", "public class Both {}"
    modules = "<modules><module>core</module><module>service</module></modules>"
    boot = "<build><plugins><plugin><artifactId>spring-boot-maven-plugin</artifactId></plugin></plugins></build>"
    _write(
        root / "lib",
        {
            "pom.xml": _pom("parent", f"<packaging>pom</packaging>{modules}{DEPLOYS}"),
            "core/pom.xml": _pom("core", parent="parent"),
            "service/pom.xml": _pom("service", boot, parent="parent"),
            **_java("core", "com.acme.shared.Half", half),
            **_java("service", "com.acme.shared.Half", half),
            **_java("core", "com.acme.shared.Both", both),
            **{f: t for n, (body, _) in JAVA_NAMES.items() for f, t in _java("core", n, body).items()},
            "core/src/main/java/Bare.java": "public class Bare {}\n",
            "core/src/main/java/com/acme/Util.kt": "package com.acme.core\n\nfun util() {}\n",
            "core/src/test/java/com/acme/Fake.java": "package com.acme;\npublic class Fake {}\n",
            **_java("core", "com.acme.SmokeTest", "public class SmokeTest {}"),
        },
    )
    _write(
        root / "twin",
        {
            "pom.xml": _pom("twin", DEPLOYS),
            **_java("", "com.acme.shared.Both", both),
            "package.json": '{"name": "com.acme.Over", "main": "index.ts"}',
            "index.ts": "export function go() {}\n",
        },
    )
    _write(
        root / "app",
        {
            "over.ts": "import { go } from 'com.acme.Over';\n",
            "src/main/kotlin/K.kt": "package com.shop\n\nimport com.acme.Api\n",
        },
    )
    for n, target in enumerate(JAVA_IMPORTS):
        _write(root / "app", _java("", f"com.shop.U{n}", f"import {target};\nclass U{n} {{}}"))

    return asyncio.run(_jvm_surface(root, "lib", "twin", "app"))


class TestJvmModules:
    """A module that deploys provides what Java lets another package use."""

    async def test_deleting_a_published_method_names_the_repo_that_imports_its_type(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        stores = []
        for step, method in (("a", CHARGE), ("b", "")):
            lib, app = tmp_path / step / "lib", tmp_path / step / "app"
            client = f"public class Client {{ {method} }}"
            _write(lib, {"pom.xml": _pom("client", DEPLOYS), **_java("", "com.acme.Client", client)})
            _write(app, _java("", "com.shop.Shop", "import com.acme.Client;\nclass Shop {}"))
            indexes = [await _jvm_index(lib, "lib"), await _jvm_index(app, "app")]
            stores.append(await _extract_both(tmp_path / step, *indexes, monkeypatch))

        changes = detect_breaking_changes(*stores).changes
        assert [(c.kind, c.contract_id) for c in changes] == [
            ("removed_endpoint", "code::com.acme:client::com.acme.Client.charge")
        ]
        assert [i.repo for i in changes[0].impacted_consumers] == ["app"]

    @pytest.mark.parametrize("name", JAVA_NAMES)
    def test_a_java_file_provides_the_names_another_package_can_use(self, jvm_surface, name: str):
        file = f"core/src/main/java/{name.replace('.', '/')}.java"
        provided = {c.symbol_name for c in jvm_surface.for_repo("lib") if c.file_path == file}
        assert provided == {f"com.acme.{n}" for n in JAVA_NAMES[name][1]}

    def test_only_the_main_java_files_of_a_package_provide_names(self, jvm_surface):
        files = {c.file_path.rpartition("/")[2] for c in jvm_surface.for_repo("lib")}
        assert files == {"Half.java", "Both.java", *(f"{n.rpartition('.')[2]}.java" for n in JAVA_NAMES)}

    @pytest.mark.parametrize("target", JAVA_IMPORTS)
    def test_an_import_consumes_what_its_java_name_reaches(self, jvm_surface, target: str):
        file = f"src/main/java/com/shop/U{list(JAVA_IMPORTS).index(target)}.java"
        consumed = {c.contract_id for c in jvm_surface.for_repo("app") if c.file_path == file}
        assert consumed == {f"code::com.acme:core::com.acme.{n}" for n in JAVA_IMPORTS[target]}

    @pytest.mark.parametrize(
        ("file", "consumed"),
        [
            ("src/main/kotlin/K.kt", {"com.acme:core::com.acme.Api", "com.acme:core::com.acme.Api.run"}),
            ("over.ts", {"com.acme.Over::go"}),
        ],
        ids=["kotlin", "npm-package-of-a-java-name"],
    )
    def test_an_import_in_another_language(self, jvm_surface, file: str, consumed: set[str]):
        found = {c.contract_id for c in jvm_surface.for_repo("app") if c.file_path == file}
        assert found == {f"code::{name}" for name in consumed}

    def test_each_name_of_a_class_two_modules_hold_is_counted_and_an_overload_is_not(self, jvm_surface):
        counted = {repo: s.get("code_ambiguous_export") for repo, s in jvm_surface.stats.items()}
        assert counted == {"lib": 3, "twin": 1, "app": None}

    @pytest.mark.parametrize(
        ("files", "published", "counted"),
        [
            ({"pom.xml": _pom("lib", DEPLOYS)}, {"com.acme:lib": "pom.xml"}, None),
            ({"pom.xml": "", "g/build.gradle": "apply plugin: 'maven-publish'\n"}, {}, "code_unpublished_manifest"),
            ({"a/b/c/d/pom.xml": _pom("deep", DEPLOYS)}, {"com.acme:deep": "a/b/c/d/pom.xml"}, None),
            (
                {"pom.xml": _pom("lib", DEPLOYS), "examples/demo/pom.xml": _pom("demo", DEPLOYS)},
                {"com.acme:lib": "pom.xml"},
                "code_unpublished_manifest",
            ),
            ({"pom.xml": _pom("lib")}, {}, "code_unpublished_manifest"),
            ({"pom.xml": _pom("${name}", DEPLOYS)}, {}, "code_unpublished_manifest"),
            (
                {
                    "a/pom.xml": _pom("a", DEPLOYS),
                    "a/src/main/java/module-info.java": "module a {}",
                    "b/pom.xml": _pom("b", DEPLOYS),
                    "b/src/test/java/module-info.java": "module b {}",
                },
                {"com.acme:b": "b/pom.xml"},
                "code_unsupported_ecosystem",
            ),
            (
                {
                    "pom.xml": _pom("a", DEPLOYS + SKIPS, "parent", "build/pom.xml"),
                    "build/pom.xml": _pom("parent", SKIPS),
                },
                {},
                "code_unpublished_manifest",
            ),
            (
                {
                    "a/pom.xml": _pom("a", DEPLOYS + SKIPS, "parent", "../b/parent.xml"),
                    "b/parent.xml": _pom("parent", SKIPS),
                    "b/pom.xml": _pom("b", DEPLOYS),
                },
                {"com.acme:b": "b/pom.xml"},
                "code_unpublished_manifest",
            ),
        ],
        ids=[
            "deploys", "gradle", "deep", "outside-the-root-build", "does-not", "open-name", "module-info",
            "skips-below-an-output-dir", "skips-beside-another-module",
        ],
    )
    def test_a_module_that_deploys_is_published_under_the_name_its_build_gives(
        self, tmp_path: Path, files: dict[str, str], published: dict[str, str], counted: str | None
    ):
        _write(tmp_path, files)
        packages, counts = find_published_packages("r", tmp_path)
        assert {p.name: p.manifest for p in packages} == published
        assert counts == ({counted: 1} if counted else {})

    def test_each_pom_is_parsed_once(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        _write(tmp_path, {"pom.xml": _pom("a", DEPLOYS), "b/pom.xml": _pom("b", SKIPS, "a")})
        parsed: list[Path] = []
        real = maven_model.parse_with_lines
        monkeypatch.setattr(maven_model, "parse_with_lines", lambda p: parsed.append(p) or real(p))
        find_published_packages("r", tmp_path)
        assert sorted(parsed) == [tmp_path.resolve() / "b/pom.xml", tmp_path.resolve() / "pom.xml"]

    def test_only_a_file_that_imports_a_java_module_has_unknown_calls(self, jvm_surface):
        assert jvm_surface.stats["app"]["code_calls_unknown"] == 1


#: The classes of the module `client` of the repo `billing`.
BILLING = {
    "com.acme.billing.Sender": (
        "public class Sender { public void ping() {} public void send(int n) {}"
        " public static class Inner { public void charge(String id) {} } }"
    ),
    "com.acme.billing.Client": (
        "public class Client extends Sender implements java.io.Serializable {\n public void charge(String id) {}"
        " public void send(String s) {} public String toString(int n) { return null; } public String name() { return null; }"
        " public static Client create() { return new Client(); }"
        " public static class Builder { public Client build() { return null; } } }"
    ),
    "com.acme.billing.Point": "public record Point(int x) {}",
    "com.acme.billing.Color": "public enum Color { RED; public void paint() {} public String name(int n) { return null; }"
    " public static Color[] values(int n) { return null; } }",
    "com.acme.billing.Remote": "public class Remote extends java.util.ArrayList<String> { public void go() {} }",
    "com.acme.billing.Twin": "public class Twin { public void x() {} }",
    "com.acme.billing.RemoteKid": "public class RemoteKid extends Remote { public void run() {} }",
    "com.acme.billing.Rec": "public class Rec {\n public record In(int a) implements Comparable<In> {\n public int compareTo(In o) { return 0; } } }",
    "com.acme.billing.Anon": "public class Anon { public void go() {}\n public Runnable r() {\n return new Runnable() {\n public void run() {} }; } }",
    "com.acme.billing.Bag": "import java.util.*;\npublic class Bag extends ArrayList<String> { public void hop() {} }",
    "com.acme.billing.Kid": "public class Kid extends Bag { public void jump() {} }",
    "com.acme.billing.Pingable": "public interface Pingable { void beep(int n); }",
    "com.acme.billing.Horn": "public class Horn implements Pingable { public void beep(int n) {} public void beep(String s) {} }",
    "com.acme.billing.Statics": "import static java.util.Collections.*;\npublic class Statics { public void order() {} }",
}
#: The body of a method of the repo `orders`, and the exports its calls consume.
JAVA_CALLS = {
    'Client c = Client.create(); c.charge("a"); c.name();': {"Client.create", "Client.charge", "Client.name"},
    "new Client();": {"Client"},
    "new Point(1);": {"Point.Point"},
    "Client.Builder b = null; b.build();": {"Client.Builder.build"},
    "Client c = null; c.ping();": set(),
    'Client c = null; c.send("s");': set(),
    "Client c = null; c.toString(1);": set(),
    "Color c = null; c.paint(); c.name(); Color.values();": {"Color.paint"},
    "Remote r = null; r.go();": set(),
    "Twin t = null; t.x();": set(),
    "Sender s = null; s.gone();": set(),
    "RemoteKid r = null; r.run();": set(),
    "Rec.In r = null; r.compareTo(r);": set(),
    "Anon a = null; a.go();": {"Anon.go"},
    "Bag b = null; b.hop();": set(),
    "Kid k = null; k.jump();": set(),
    'Horn h = null; h.beep("s");': set(),
    "Statics s = null; s.order();": {"Statics.order"},
}


@pytest.fixture(scope="module")
def jvm_calls(tmp_path_factory: pytest.TempPathFactory):
    """`billing` publishes `client`, not `server`; each body of `orders` is a file of its own."""
    root = tmp_path_factory.mktemp("calls")
    modules = "<modules><module>client</module><module>server</module></modules>"
    boot = "<build><plugins><plugin><artifactId>spring-boot-maven-plugin</artifactId></plugin></plugins></build>"
    _write(
        root / "billing",
        {
            "pom.xml": _pom("parent", f"<packaging>pom</packaging>{modules}{DEPLOYS}"),
            "client/pom.xml": _pom("client", parent="parent"),
            "server/pom.xml": _pom("server", boot, parent="parent"),
            **{f: t for n, body in BILLING.items() for f, t in _java("client", n, body).items()},
            **_java("server", "com.acme.billing.Twin", BILLING["com.acme.billing.Twin"]),
        },
    )
    _write(
        root / "orders",
        {
            **_java("", "com.shop.Twice", 'import com.acme.billing.Client;\nclass Twice {\n void a(Client c) { c.create(); Client.create(); }\n void b(Client c) { c.charge("1");\n c.charge("2"); } }'),
            "src/test/java/com/shop/ShopTest.java": 'package com.shop;\nimport com.acme.billing.Client;\nclass ShopTest {\n void t(Client c) { c.charge("a"); c.ping(); } }\n',
        },
    )
    for n, body in enumerate(JAVA_CALLS):
        _write(root / "orders", _java("", f"com.shop.C{n}", f"import com.acme.billing.*;\nclass C{n} {{\n void run() {{ {body} }} }}"))

    return asyncio.run(_jvm_surface(root, "billing", "orders"))


class TestJvmCalls:
    """A Java call into a published package consumes the export it runs, at its line, in its function."""

    @pytest.mark.parametrize("body", JAVA_CALLS)
    def test_a_call_consumes_the_export_it_runs(self, jvm_calls, body: str):
        file = f"src/main/java/com/shop/C{list(JAVA_CALLS).index(body)}.java"
        called = [c for c in jvm_calls.for_repo("orders") if c.file_path == file and c.line]
        assert {c.contract_id for c in called} == {
            f"code::com.acme:client::com.acme.billing.{n}" for n in JAVA_CALLS[body]
        }

    def test_each_calling_function_and_line_is_one_consumer(self, jvm_calls):
        file = "src/main/java/com/shop/Twice.java"
        called = [(c.line, c.symbol_id) for c in jvm_calls.for_repo("orders") if c.file_path == file and c.line]
        assert sorted(called) == [(4, f"{file}::Twice::a"), (5, f"{file}::Twice::b"), (6, f"{file}::Twice::b")]

    def test_a_call_that_runs_no_export_it_can_name_is_counted(self, jvm_calls):
        assert jvm_calls.stats["orders"]["code_unresolved_calls"] == 12

    def test_a_call_in_a_test_file_consumes_nothing(self, jvm_calls):
        assert not [c for c in jvm_calls.for_repo("orders") if c.file_path.startswith("src/test/") and c.line]

    @pytest.mark.parametrize(("stored", "unknown"), [(True, 1), (False, 2)], ids=["kotlin", "not-stored"])
    async def test_the_files_whose_calls_are_not_stored_are_counted(self, tmp_path: Path, stored: bool, unknown: int):
        lib, app = tmp_path / "lib", tmp_path / "app"
        _write(lib, {"pom.xml": _pom("client", DEPLOYS), **_java("", "com.acme.Client", f"public class Client {{ {CHARGE} }}")})
        _write(
            app,
            {
                **_java("", "com.shop.Shop", 'import com.acme.Client;\nclass Shop { void a(Client c) { c.charge("x"); } }'),
                "src/main/kotlin/K.kt": "package com.shop\n\nimport com.acme.Client\n",
            },
        )
        surface = await _jvm_surface(tmp_path, "lib", "app", unstored="" if stored else "app")
        assert surface.stats["app"]["code_calls_unknown"] == unknown
        assert len([c for c in surface.for_repo("app") if c.line]) == (1 if stored else 0)

    async def test_a_method_that_an_ancestor_at_any_distance_declares_is_not_settled(self, tmp_path: Path):
        levels = "".join(f" public static class L{n} extends L{n - 1} {{}}" for n in range(1, 4))
        chain = f"public class Chain {{ public static class L0 {{ public void mark(int n) {{}} }}{levels} public static class L4 extends L3 {{ public void mark(String s) {{}} }} }}"
        _write(tmp_path / "lib", {"pom.xml": _pom("client", DEPLOYS), **_java("", "com.acme.Chain", chain)})
        _write(tmp_path / "app", _java("", "com.shop.Shop", "import com.acme.Chain;\nclass Shop { void a(Chain.L4 d) { d.mark(1); } }"))
        surface = await _jvm_surface(tmp_path, "lib", "app")
        assert not [c for c in surface.for_repo("app") if c.line]
        assert surface.stats["app"]["code_unresolved_calls"] == 1

    @pytest.mark.parametrize("unreadable", [False, True], ids=["not-stored", "unreadable"])
    async def test_a_call_into_a_repo_whose_calls_are_unknown_is_not_settled(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unreadable: bool
    ):
        read = RepoIndex.load_java_calls
        async def load(index: RepoIndex) -> None:
            if unreadable and index.alias == "lib":
                raise OSError("unreadable")
            await read(index)
        monkeypatch.setattr(RepoIndex, "load_java_calls", load)
        _write(tmp_path / "lib", {"pom.xml": _pom("client", DEPLOYS), **_java("", "com.acme.Client", f"public class Client {{ {CHARGE} }}")})
        shop = 'import com.acme.Client;\nclass Shop { void a() { new Client().charge("x"); } }'
        _write(tmp_path / "app", _java("", "com.shop.Shop", shop))
        surface = await _jvm_surface(tmp_path, "lib", "app", unstored="" if unreadable else "lib")
        assert [c.contract_id for c in surface.for_repo("app") if c.line] == ["code::com.acme:client::com.acme.Client"]
        assert surface.stats["app"]["code_unresolved_calls"] == 1

    async def test_a_link_names_each_function_that_calls_a_published_method(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        lib, app = tmp_path / "lib", tmp_path / "app"
        shop = 'import com.acme.Client;\nclass Shop { void a(Client c) { c.charge("x"); }\n void b(Client c) { c.charge("y"); } }'
        _write(lib, {"pom.xml": _pom("client", DEPLOYS), **_java("", "com.acme.Client", f"public class Client {{ {CHARGE} }}")})
        _write(app, _java("", "com.shop.Shop", shop))
        store = await _extract_both(tmp_path, await _jvm_index(lib, "lib"), await _jvm_index(app, "app"), monkeypatch)

        charge = "code::com.acme:client::com.acme.Client.charge"
        file = "src/main/java/com/shop/Shop.java"
        assert sorted(
            (link.consumer_symbol_id or "") for link in store.contract_links if link.contract_id == charge
        ) == ["", f"{file}::Shop::a", f"{file}::Shop::b"]
