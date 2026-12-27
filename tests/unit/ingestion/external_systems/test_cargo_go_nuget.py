"""Tests for cargo, go, and nuget manifest parsers."""

from __future__ import annotations

from pathlib import Path

from repowise.core.ingestion.external_systems import (
    affects_packages,
    cargo,
    extract_external_systems,
    go,
    is_manifest_path,
    nuget,
)


def _write(tmp_path: Path, rel: str, content: str) -> Path:
    p = tmp_path / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return p


def test_cargo_parses_sections_and_skips_path_deps(tmp_path):
    p = _write(
        tmp_path,
        "Cargo.toml",
        """
[dependencies]
serde = "1.0"
tokio = {version = "1.0", features = ["full"]}
local = {path = "../local"}

[dev-dependencies]
pretty_assertions = "1.0"
""",
    )
    records = cargo.parse(p, tmp_path)
    names = {r.name for r in records}
    assert names == {"serde", "tokio", "pretty_assertions"}
    by_name = {r.name: r for r in records}
    assert by_name["tokio"].version == "1.0"
    assert by_name["pretty_assertions"].is_dev_dep is True


def test_go_parses_block_and_drops_local_replacements(tmp_path):
    p = _write(
        tmp_path,
        "go.mod",
        """
module github.com/example/app

go 1.22

require (
    github.com/gin-gonic/gin v1.10.0
    github.com/google/uuid v1.6.0 // indirect
)

require github.com/sirupsen/logrus v1.9.3

replace github.com/internal/lib => ../lib
""",
    )
    records = go.parse(p, tmp_path)
    by_name = {r.name: r for r in records}
    assert "github.com/gin-gonic/gin" in by_name
    assert "github.com/sirupsen/logrus" in by_name
    assert by_name["github.com/google/uuid"].is_dev_dep is True  # // indirect → dev
    assert by_name["github.com/gin-gonic/gin"].version == "v1.10.0"


def test_go_drops_local_path_replacements(tmp_path):
    p = _write(
        tmp_path,
        "go.mod",
        """
module example
require github.com/internal/lib v0.1.0
replace github.com/internal/lib => ./internal/lib
""",
    )
    records = go.parse(p, tmp_path)
    assert records == []


def test_nuget_parses_package_references(tmp_path):
    p = _write(
        tmp_path,
        "App.csproj",
        """<?xml version="1.0"?>
<Project Sdk="Microsoft.NET.Sdk">
  <ItemGroup>
    <PackageReference Include="Newtonsoft.Json" Version="13.0.3" />
    <PackageReference Include="Serilog">
      <Version>3.1.1</Version>
    </PackageReference>
    <ProjectReference Include="..\\Other\\Other.csproj" />
  </ItemGroup>
</Project>
""",
    )
    records = nuget.parse(p, tmp_path)
    by_name = {r.name: r for r in records}
    assert set(by_name) == {"Newtonsoft.Json", "Serilog"}
    assert by_name["Newtonsoft.Json"].version == "13.0.3"
    assert by_name["Serilog"].version == "3.1.1"


def test_malformed_inputs_return_empty(tmp_path):
    bad_cargo = _write(tmp_path, "Cargo.toml", "this isn't toml [[")
    assert cargo.parse(bad_cargo, tmp_path) == []
    bad_xml = _write(tmp_path, "Bad.csproj", "<Project><not closed")
    assert nuget.parse(bad_xml, tmp_path) == []


def test_cargo_rename_records_the_crate_and_build_deps_are_dev(tmp_path):
    p = _write(
        tmp_path,
        "Cargo.toml",
        """
[dependencies]
pg = { package = "tokio-postgres", version = "0.7" }
serde = "1.0"

[build-dependencies]
postgres = "0.19"
serde = "1.0"
""",
    )
    by_name = {r.name: r for r in cargo.parse(p, tmp_path)}

    assert by_name["pg"].package == "tokio-postgres"
    assert by_name["pg"].io_kind == "db"
    assert by_name["pg"].version == "0.7"
    assert by_name["serde"].package is None
    # A build-only crate runs in build.rs; one also in [dependencies] stays runtime.
    assert by_name["postgres"].is_dev_dep is True
    assert by_name["serde"].is_dev_dep is False


def test_cargo_reads_platform_specific_target_tables(tmp_path):
    p = _write(
        tmp_path,
        "Cargo.toml",
        """
[dependencies]
serde = "1.0"

[dev-dependencies]
libc = "0.2"

[target.'cfg(windows)'.dependencies]
windows-sys = "0.59"
local = { path = "../local" }

[target.'cfg(unix)'.dev-dependencies]
nix = "0.29"
serde = "1.0"

[target.x86_64-unknown-linux-gnu.dependencies]
libc = "0.2"
pq = { package = "postgres", version = "0.19" }

[target.'cfg(target_os = "macos")'.build-dependencies]
cc = "1.0"
""",
    )
    records = cargo.parse(p, tmp_path)
    by_name = {r.name: r for r in records}

    assert len(records) == len(by_name) == 6
    assert set(by_name) == {"serde", "libc", "windows-sys", "nix", "pq", "cc"}
    assert by_name["windows-sys"].version == "0.59"
    assert by_name["windows-sys"].is_dev_dep is False
    assert by_name["nix"].is_dev_dep is True
    assert by_name["cc"].is_dev_dep is True
    assert by_name["pq"].package == "postgres"
    # Runtime wins: serde is runtime at the top level and dev under a target,
    # libc is dev at the top level and runtime under a target triple.
    assert by_name["serde"].is_dev_dep is False
    assert by_name["libc"].is_dev_dep is False


_REFS = """<Project Sdk="Microsoft.NET.Sdk"><ItemGroup>
  <PackageReference Include="newtonsoft.json" />
  <PackageReference Include="Serilog" VersionOverride="2.9.0" />
  <PackageReference Include="Polly" />
  <PackageReference Include="Dapper" />
  <PackageReference Include="Moq" />
  <PackageReference Include="NLog">
    <VersionOverride Condition="'$(TargetFramework)' == 'net48'">4.0.0</VersionOverride>
  </PackageReference>
</ItemGroup></Project>"""


def _central(flag: str = "true") -> str:
    return f"""<Project><PropertyGroup>
  <ManagePackageVersionsCentrally>{flag}</ManagePackageVersionsCentrally>
  <PollyVersion>8.2.0</PollyVersion>
  <MoqVersion>4.18.4</MoqVersion>
  <MoqVersion Condition="'$(TargetFramework)' == 'net48'">4.10.0</MoqVersion>
</PropertyGroup><ItemGroup>
  <PackageVersion Include="Newtonsoft.Json" Version="12.0.1" />
  <PackageVersion Include="Serilog" Version="3.0.0" />
  <PackageVersion Include="Polly" Version="$(PollyVersion)" />
  <PackageVersion Include="Moq" Version="$(MoqVersion)" />
  <PackageVersion Include="NLog" Version="5.0.0" />
  <PackageVersion Include="Dapper" Version="2.0.0" Condition="'$(TargetFramework)' == 'net48'" />
  <PackageVersion Include="Dapper" Version="2.1.0" Condition="'$(TargetFramework)' != 'net48'" />
</ItemGroup></Project>"""


def _nuget_versions(root):
    return {r.name: r.version for r in extract_external_systems(root)}


def test_nuget_keeps_a_package_named_after_the_npm_root(tmp_path):
    _write(tmp_path, "package.json", '{"name": "dapper"}')
    _write(
        tmp_path,
        "src/App/App.csproj",
        """<Project><ItemGroup>
  <PackageReference Include="Dapper" Version="2.1.35" />
  <PackageReference Include="Serilog" Version="4.0.0" />
</ItemGroup></Project>""",
    )
    assert _nuget_versions(tmp_path) == {"Dapper": "2.1.35", "Serilog": "4.0.0"}


def test_nuget_reads_central_package_versions(tmp_path):
    _write(tmp_path, "src/App/App.csproj", _REFS)
    _write(tmp_path, "Directory.Packages.props", _central())
    assert _nuget_versions(tmp_path) == {
        "newtonsoft.json": "12.0.1",  # ids compare without case
        "Serilog": "2.9.0",  # VersionOverride wins
        "Polly": "8.2.0",
        "Dapper": None,  # one version per target framework
        "Moq": None,  # the property changes under a condition
        "NLog": None,  # overridden for one target framework only
    }


def test_nuget_central_versions_need_the_switch_and_the_nearest_file(tmp_path):
    _write(tmp_path, "src/App/App.csproj", _REFS)
    _write(tmp_path, "Directory.Packages.props", _central("false"))
    assert _nuget_versions(tmp_path)["newtonsoft.json"] is None

    # MSBuild reads only the nearest file: what it lacks is unknown.
    _write(tmp_path, "Directory.Packages.props", _central())
    _write(
        tmp_path,
        "src/Directory.Packages.props",
        '<Project><ItemGroup><PackageVersion Include="Polly" Version="7.0.0" /></ItemGroup></Project>',
    )
    switch = "<ManagePackageVersionsCentrally>true</ManagePackageVersionsCentrally>"
    _write(
        tmp_path,
        "Directory.Build.props",
        f"<Project><PropertyGroup>{switch}</PropertyGroup></Project>",
    )
    versions = _nuget_versions(tmp_path)
    assert (versions["Polly"], versions["newtonsoft.json"]) == ("7.0.0", None)


def test_nuget_keeps_an_undecidable_version_unknown(tmp_path):
    _write(
        tmp_path,
        "App.csproj",
        """<Project><ItemGroup>
  <PackageReference Include="A" Version="$(Nowhere)" />
  <PackageReference Include="B" Version="1.0.0" Condition="'$(TargetFramework)' == 'net48'" />
  <PackageReference Include="B" Version="2.0.0" Condition="'$(TargetFramework)' != 'net48'" />
  <PackageReference Include="C">
    <Version Condition="'$(TargetFramework)' == 'net8.0'">9.0.0</Version>
    <Version Condition="'$(TargetFramework)' != 'net8.0'">1.0.0</Version>
  </PackageReference>
  <PackageReference Include="D" Version="$(Pin)" />
</ItemGroup>
<PropertyGroup><Pin>1.0.0</Pin></PropertyGroup>
<Choose>
  <When Condition="'$(TargetFramework)' == 'net48'" />
  <Otherwise><PropertyGroup><Pin>9.0.0</Pin></PropertyGroup></Otherwise>
</Choose></Project>""",
    )
    assert _nuget_versions(tmp_path) == {"A": None, "B": None, "C": None, "D": None}


def test_one_unreadable_nuget_file_keeps_the_others(tmp_path):
    _write(tmp_path, "old/packages.config", '<?xml version="1.0" encoding="bad"?><packages/>')
    _write(tmp_path, "App.csproj", '<Project><PackageReference Include="A" Version="1.0.0"/></Project>')
    assert _nuget_versions(tmp_path) == {"A": "1.0.0"}


def test_a_central_versions_edit_refreshes_the_packages():
    assert is_manifest_path("Directory.Packages.props")


def test_directory_build_props_is_a_version_input_not_a_manifest():
    for name in ("Directory.Build.props", "src/Directory.Build.props"):
        assert affects_packages(name)
        assert not is_manifest_path(name)
    assert not affects_packages("Directory.Build.targets")
    assert affects_packages("Directory.Packages.props")


def test_cargo_workspace_inheritance_resolves_versions(tmp_path):
    _write(
        tmp_path,
        "Cargo.toml",
        """
[workspace]
members = ["app"]

[workspace.dependencies]
serde = "1.0.200"
tokio = { version = "1.38", features = ["full"] }
local-helper = { path = "crates/local-helper" }
""",
    )
    member = _write(
        tmp_path,
        "app/Cargo.toml",
        """
[package]
name = "app"
version = "0.1.0"

[dependencies]
serde = { workspace = true }
tokio.workspace = true
local-helper = { workspace = true }
anyhow = "1.0"
own = { version = "9.9", workspace = true }
""",
    )
    records = cargo.parse(member, tmp_path)
    by_name = {r.name: r for r in records}
    # A string and a table entry in [workspace.dependencies], inherited in
    # both the inline-table and the dotted-key form, resolve to the root's
    # version.
    assert by_name["serde"].version == "1.0.200"
    assert by_name["tokio"].version == "1.38"
    # An inherited path dependency is treated as if the member declared it.
    assert "local-helper" not in by_name
    # A member that declares its own version keeps it, and a plain spec is
    # untouched.
    assert by_name["own"].version == "9.9"
    assert by_name["anyhow"].version == "1.0"


def test_cargo_workspace_inheritance_in_dev_build_and_target_tables(tmp_path):
    _write(
        tmp_path,
        "Cargo.toml",
        """
[workspace]

[workspace.dependencies]
pretty_assertions = "1.2"
cc = { version = "1.1" }
""",
    )
    member = _write(
        tmp_path,
        "app/Cargo.toml",
        """
[dev-dependencies]
pretty_assertions = { workspace = true }

[build-dependencies]
cc = { workspace = true }

[target.'cfg(windows)'.dependencies]
winapi = { workspace = true }
""",
    )
    records = cargo.parse(member, tmp_path)
    by_name = {r.name: r for r in records}
    assert by_name["pretty_assertions"].version == "1.2"
    assert by_name["pretty_assertions"].is_dev_dep is True
    assert by_name["cc"].version == "1.1"
    # No root entry for winapi: the record stays, with no version.
    assert by_name["winapi"].version is None


def test_cargo_member_without_a_workspace_root_keeps_no_version(tmp_path):
    member = _write(
        tmp_path,
        "app/Cargo.toml",
        """
[dependencies]
serde = { workspace = true }
""",
    )
    records = cargo.parse(member, tmp_path)
    assert [r.name for r in records] == ["serde"]
    assert records[0].version is None
