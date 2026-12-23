"""Runtime and framework versions on build units, each with its file and line, over real-shaped build files."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import networkx as nx
import pytest

from repowise.core.build_units.collect import collect_build_units
from repowise.core.ingestion import tech_stack
from repowise.core.ingestion.declared_versions import DeclaredVersion
from repowise.core.ingestion.external_systems import extract_external_systems
from repowise.core.ingestion.resolvers.context import ResolverContext
from repowise.core.ingestion.tech_stack import _detect_tech_stack_uncached
from repowise.core.pipeline.incremental.graph import _add_synthetic_edges
from repowise.core.pipeline.phases.ingestion import _detect_tech_items


def _collect(root: Path, files: dict[str, str]):
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    paths = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    ctx = ResolverContext(path_set=paths, stem_map={}, graph=nx.DiGraph(), repo_path=root)
    return collect_build_units(ctx)


def _line(text: str, needle: str) -> int:
    return text[: text.index(needle)].count("\n") + 1


_BOOT_POM = """<?xml version="1.0" encoding="UTF-8"?>
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <parent>
    <groupId>org.springframework.boot</groupId>
    <artifactId>spring-boot-starter-parent</artifactId>
    <version>2.7.18</version>
    <relativePath/>
  </parent>
  <groupId>com.example</groupId>
  <artifactId>petclinic</artifactId>
  <version>2.7.3</version>
  <properties>
    <java.version>11</java.version>
  </properties>
  <dependencies>
    <dependency>
      <groupId>org.springframework.boot</groupId>
      <artifactId>spring-boot-starter-web</artifactId>
    </dependency>
  </dependencies>
</project>
"""


def test_maven_spring_boot_parent_and_java_version(tmp_path):
    index = _collect(
        tmp_path,
        {
            "pom.xml": _BOOT_POM,
            "src/main/java/org/example/App.java": "package org.example; class App {}",
        },
    )
    facts = index.unit("maven:com.example:petclinic").facts
    assert facts.runtimes == (
        DeclaredVersion("java", "11", "pom.xml", _line(_BOOT_POM, "<java.version>")),
    )
    assert facts.frameworks == (
        DeclaredVersion("spring-boot", "2.7.18", "pom.xml", _line(_BOOT_POM, "<version>2.7.18")),
    )


_REACTOR_POM = """<project>
  <groupId>com.acme</groupId>
  <artifactId>platform</artifactId>
  <version>1.0</version>
  <packaging>pom</packaging>
  <modules>
    <module>core</module>
    <module>web</module>
  </modules>
  <properties>
    <jdk.release>17</jdk.release>
    <spring-boot.version>3.2.4</spring-boot.version>
  </properties>
  <dependencyManagement>
    <dependencies>
      <dependency>
        <groupId>org.springframework.boot</groupId>
        <artifactId>spring-boot-dependencies</artifactId>
        <version>${spring-boot.version}</version>
        <type>pom</type>
        <scope>import</scope>
      </dependency>
    </dependencies>
  </dependencyManagement>
  <build>
    <pluginManagement>
      <plugins>
        <plugin>
          <groupId>org.apache.maven.plugins</groupId>
          <artifactId>maven-compiler-plugin</artifactId>
          <version>3.11.0</version>
          <configuration>
            <release>${jdk.release}</release>
          </configuration>
        </plugin>
      </plugins>
    </pluginManagement>
  </build>
</project>
"""

_MODULE_POM = """<project>
  <parent>
    <groupId>com.acme</groupId>
    <artifactId>platform</artifactId>
    <version>1.0</version>
  </parent>
  <artifactId>{name}</artifactId>
  {extra}
</project>
"""

_WEB_EXTRA = """<build>
    <plugins>
      <plugin>
        <artifactId>maven-compiler-plugin</artifactId>
        <configuration>
          <release>21</release>
        </configuration>
      </plugin>
    </plugins>
  </build>"""


def test_maven_multi_module_compiler_release_and_bom_import(tmp_path):
    web = _MODULE_POM.format(name="web", extra=_WEB_EXTRA)
    index = _collect(
        tmp_path,
        {
            "pom.xml": _REACTOR_POM,
            "core/pom.xml": _MODULE_POM.format(name="core", extra=""),
            "core/src/main/java/a/Core.java": "package a; class Core {}",
            "web/pom.xml": web,
        },
    )
    boot = DeclaredVersion(
        "spring-boot", "3.2.4", "pom.xml", _line(_REACTOR_POM, "<spring-boot.version>")
    )
    jdk17 = DeclaredVersion("java", "17", "pom.xml", _line(_REACTOR_POM, "<jdk.release>"))
    for uid in ("maven:com.acme:platform", "maven:com.acme:core"):
        facts = index.unit(uid).facts
        assert (facts.runtimes, facts.frameworks) == ((jdk17,), (boot,))
    # A module's own compiler setting wins over the parent's pluginManagement.
    assert index.unit("maven:com.acme:web").facts.runtimes == (
        DeclaredVersion("java", "21", "web/pom.xml", _line(web, "<release>21")),
    )


def test_maven_property_only_an_external_parent_defines_is_kept_as_written(tmp_path):
    pom = _BOOT_POM.replace(
        "<properties>\n    <java.version>11</java.version>\n  </properties>",
        "<build><plugins><plugin><artifactId>maven-compiler-plugin</artifactId>"
        "<configuration><release>${java.version}</release></configuration></plugin></plugins></build>",
    )
    index = _collect(tmp_path, {"pom.xml": pom, "src/App.java": "class App {}"})
    assert index.unit("maven:com.example:petclinic").facts.runtimes == (
        DeclaredVersion(
            "java",
            "${java.version}",
            "pom.xml",
            _line(pom, "<release>"),
            via="external parent org.springframework.boot:spring-boot-starter-parent:2.7.18",
        ),
    )


_SETTINGS = 'rootProject.name = "shop"\ninclude("app")\n'
_CATALOG = """[versions]
kotlin = "1.9.23"
springBoot = "3.2.5"

[libraries]
spring-boot-starter-web = { module = "org.springframework.boot:spring-boot-starter-web" }

[plugins]
spring-boot = { id = "org.springframework.boot", version.ref = "springBoot" }
"""
_APP_KTS = """plugins {
    java
    alias(libs.plugins.spring.boot)
}

java {
    toolchain {
        languageVersion = JavaLanguageVersion.of(17)
    }
}

dependencies {
    implementation(libs.spring.boot.starter.web)
}
"""


def test_gradle_kts_toolchain_and_boot_plugin_from_the_catalog(tmp_path):
    index = _collect(
        tmp_path,
        {
            "settings.gradle.kts": _SETTINGS,
            "gradle/libs.versions.toml": _CATALOG,
            "app/build.gradle.kts": _APP_KTS,
            "app/src/main/java/shop/App.java": "package shop; class App {}",
        },
    )
    facts = index.unit("gradle::app").facts
    assert facts.runtimes == (
        DeclaredVersion("java", "17", "app/build.gradle.kts", _line(_APP_KTS, "languageVersion")),
    )
    assert facts.frameworks == (
        DeclaredVersion(
            "spring-boot", "3.2.5", "gradle/libs.versions.toml", _line(_CATALOG, "springBoot =")
        ),
    )


def test_gradle_groovy_compatibility_and_root_plugin_version(tmp_path):
    root = "plugins {\n    id 'org.springframework.boot' version '2.7.18' apply false\n}\n"
    app = "plugins {\n    id 'java'\n    id 'org.springframework.boot'\n}\nsourceCompatibility = JavaVersion.VERSION_1_8\n"
    index = _collect(
        tmp_path,
        {
            "settings.gradle": "include 'app'\n",
            "build.gradle": root,
            "app/build.gradle": app,
            "app/src/main/java/A.java": "class A {}",
        },
    )
    facts = index.unit("gradle::app").facts
    assert facts.runtimes == (DeclaredVersion("java", "1.8", "app/build.gradle", 5),)
    assert facts.frameworks == (DeclaredVersion("spring-boot", "2.7.18", "build.gradle", 2),)
    # ``apply false`` declares the version for the build without applying it to the root.
    assert index.unit("gradle::").facts.frameworks == ()


_LEGACY_CSPROJ = """<?xml version="1.0" encoding="utf-8"?>
<Project ToolsVersion="15.0" DefaultTargets="Build" xmlns="http://schemas.microsoft.com/developer/msbuild/2003">
  <Import Project="$(MSBuildExtensionsPath)\\$(MSBuildToolsVersion)\\Microsoft.Common.props" />
  <PropertyGroup>
    <Configuration Condition=" '$(Configuration)' == '' ">Debug</Configuration>
    <OutputType>Library</OutputType>
    <RootNamespace>Legacy.Web</RootNamespace>
    <AssemblyName>Legacy.Web</AssemblyName>
    <TargetFrameworkVersion>v4.7.2</TargetFrameworkVersion>
  </PropertyGroup>
  <ItemGroup>
    <Compile Include="Global.asax.cs" />
  </ItemGroup>
</Project>
"""
_PACKAGES_CONFIG = """<?xml version="1.0" encoding="utf-8"?>
<packages>
  <package id="EntityFramework" version="6.4.4" targetFramework="net472" />
  <package id="Microsoft.AspNet.Mvc" version="5.2.9" targetFramework="net472" />
  <package id="StyleCop.Analyzers" version="1.1.118" targetFramework="net472" developmentDependency="true" />
</packages>
"""
_SDK_CSPROJ = """<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <TargetFrameworks>net48;net8.0</TargetFrameworks>
  </PropertyGroup>
  <ItemGroup>
    <PackageReference Include="Newtonsoft.Json" Version="13.0.3" />
  </ItemGroup>
</Project>
"""
_GLOBAL_JSON = (
    '{\n  "sdk": {\n    "version": "8.0.204",\n    "rollForward": "latestFeature"\n  }\n}\n'
)


def test_dotnet_legacy_and_multi_targeted_projects_with_global_json(tmp_path):
    index = _collect(
        tmp_path,
        {
            "global.json": _GLOBAL_JSON,
            "src/Legacy.Web/Legacy.Web.csproj": _LEGACY_CSPROJ,
            "src/Legacy.Web/Global.asax.cs": "namespace Legacy.Web { class Global {} }",
            "src/Legacy.Web/packages.config": _PACKAGES_CONFIG,
            "src/Shared/Shared.csproj": _SDK_CSPROJ,
            "src/Shared/Util.cs": "namespace Shared; class Util {}",
        },
    )
    sdk = DeclaredVersion("dotnet-sdk", "8.0.204", "global.json", 3)
    legacy = index.unit("dotnet:src/Legacy.Web/Legacy.Web.csproj").facts
    assert legacy.project_style == "legacy"
    assert legacy.sdk == sdk
    assert legacy.runtimes == (
        DeclaredVersion(
            "dotnet-framework",
            "v4.7.2",
            "src/Legacy.Web/Legacy.Web.csproj",
            _line(_LEGACY_CSPROJ, "<TargetFrameworkVersion>"),
        ),
    )
    shared = index.unit("dotnet:src/Shared/Shared.csproj").facts
    assert shared.project_style == "sdk"
    assert shared.runtimes == (
        DeclaredVersion("dotnet-framework", "net48", "src/Shared/Shared.csproj", 3),
        DeclaredVersion("dotnet", "net8.0", "src/Shared/Shared.csproj", 3),
    )

    records = {(r.name, r.declared_in): r for r in extract_external_systems(tmp_path)}
    ef = records[("EntityFramework", "src/Legacy.Web/packages.config")]
    assert (ef.ecosystem, ef.version, ef.is_dev_dep) == ("nuget", "6.4.4", False)
    assert records[("StyleCop.Analyzers", "src/Legacy.Web/packages.config")].is_dev_dep
    assert records[("Newtonsoft.Json", "src/Shared/Shared.csproj")].version == "13.0.3"


def test_dotnet_target_framework_from_directory_build_props(tmp_path):
    props = "<Project>\n  <PropertyGroup>\n    <DefaultTfm>net6.0</DefaultTfm>\n    <TargetFramework>$(DefaultTfm)</TargetFramework>\n  </PropertyGroup>\n</Project>\n"
    index = _collect(
        tmp_path,
        {
            "Directory.Build.props": props,
            "src/Api/Api.csproj": '<Project Sdk="Microsoft.NET.Sdk.Web"></Project>',
            "src/Api/Program.cs": "class Program {}",
            "src/Lib/Lib.csproj": '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>netstandard2.0</TargetFramework></PropertyGroup></Project>',
            "src/Lib/Lib.cs": "class Lib {}",
        },
    )
    assert index.unit("dotnet:src/Api/Api.csproj").facts.runtimes == (
        DeclaredVersion("dotnet", "net6.0", "Directory.Build.props", 4),
    )
    # A sole netstandard target is recorded under ``dotnet``, as declared.
    assert index.unit("dotnet:src/Lib/Lib.csproj").facts.runtimes == (
        DeclaredVersion("dotnet", "netstandard2.0", "src/Lib/Lib.csproj", 1),
    )


def test_python_requires_python_and_node_engines(tmp_path):
    pyproject = '[project]\nname = "billing"\nversion = "1.0"\nrequires-python = ">=3.8"\n'
    poetry = '[tool.poetry]\nname = "legacy-tool"\n\n[tool.poetry.dependencies]\npython = "^3.7"\nrequests = "*"\n'
    member = json.dumps({"name": "@shop/web", "engines": {"node": ">=18"}}, indent=2)
    index = _collect(
        tmp_path,
        {
            "services/billing/pyproject.toml": pyproject,
            "services/billing/billing/__init__.py": "",
            "tools/legacy/pyproject.toml": poetry,
            "tools/legacy/tool.py": "",
            "package.json": json.dumps({"name": "shop", "private": True, "workspaces": ["apps/*"]}),
            "apps/web/package.json": member,
            "apps/web/index.js": "",
            "scripts/package.json": json.dumps({"name": "scripts", "engines": {"node": "18.x"}}),
        },
    )
    assert index.unit("python:billing").facts.runtimes == (
        DeclaredVersion("python", ">=3.8", "services/billing/pyproject.toml", 4),
    )
    assert index.unit("python:legacy-tool").facts.runtimes == (
        DeclaredVersion("python", "^3.7", "tools/legacy/pyproject.toml", 5),
    )
    assert index.unit("npm:@shop/web").facts.runtimes == (
        DeclaredVersion("node", ">=18", "apps/web/package.json", 4),
    )


def test_manifest_fallback_unit_carries_its_manifest_runtime(tmp_path):
    index = _collect(
        tmp_path,
        {
            "package.json": json.dumps({"name": "solo", "engines": {"node": "18.x"}}),
            "index.js": "",
        },
    )
    assert index.unit("manifest:.").facts.runtimes == (
        DeclaredVersion("node", "18.x", "package.json", 1),
    )


def test_tech_stack_reads_the_java_level_and_legacy_target_framework(tmp_path):
    (tmp_path / "pom.xml").write_text(_BOOT_POM, encoding="utf-8")
    project = tmp_path / "src" / "Legacy.Web"
    project.mkdir(parents=True)
    (project / "Legacy.Web.csproj").write_text(_LEGACY_CSPROJ, encoding="utf-8")
    items = {item.name: item.version for item in _detect_tech_stack_uncached(tmp_path)}
    assert items["Java"] == "11"
    assert items["C#"] == items[".NET"] == "v4.7.2"


_PARENT_POM = """<project>
  <groupId>com.acme</groupId><artifactId>parent</artifactId><version>1</version>
  <packaging>pom</packaging>
  <properties><maven.compiler.release>17</maven.compiler.release></properties>
</project>
"""
_INHERITING_POM = """<project>
  <parent>
    <groupId>com.acme</groupId><artifactId>parent</artifactId><version>1</version>
    <relativePath>build/parent/pom.xml</relativePath>
  </parent>
  <artifactId>app</artifactId>
</project>
"""
_EXTERNAL_LEVEL_POM = _BOOT_POM.replace(
    "<java.version>11</java.version>",
    "<maven.compiler.release>${corp.java}</maven.compiler.release>",
)
_APP = {"src/main/java/App.java": "class App {}"}


@pytest.mark.parametrize(
    ("files", "level", "reads_pom"),
    [
        pytest.param({"pom.xml": _BOOT_POM, **_APP}, "11", False, id="own-property"),
        pytest.param(
            {"pom.xml": _INHERITING_POM, "build/parent/pom.xml": _PARENT_POM, **_APP},
            "17",
            False,
            id="property-inherited-from-a-parent",
        ),
        pytest.param(
            {"pom.xml": _EXTERNAL_LEVEL_POM, **_APP}, None, False, id="external-parent-property"
        ),
        pytest.param({"pom.xml": _BOOT_POM}, "11", True, id="no-jvm-source-no-unit"),
        pytest.param(
            {"pom.xml": _BOOT_POM.replace(">petclinic<", ">${corp.name}<"), **_APP},
            "11",
            True,
            id="unresolved-coordinate-no-unit",
        ),
        pytest.param({"pom.xml": "<project>", **_APP}, None, True, id="malformed"),
    ],
)
def test_the_java_level_is_the_same_from_the_units_and_from_the_pom(
    tmp_path, monkeypatch, files, level, reads_pom
):
    """The root POM's unit answers without a second read; a root with no unit is read."""
    index = _collect(tmp_path, files)
    assert {i.name: i.version for i in _detect_tech_stack_uncached(tmp_path)}["Java"] == level

    loads: list[Path] = []
    real = tech_stack.load_maven_reactor
    monkeypatch.setattr(
        tech_stack, "load_maven_reactor", lambda root, poms: loads.append(root) or real(root, poms)
    )
    items = {i.name: i.version for i in _detect_tech_stack_uncached(tmp_path, index)}
    assert items["Java"] == level
    assert bool(loads) is reads_pom


def test_no_root_pom_gives_no_java_even_with_maven_modules_below(tmp_path):
    index = _collect(tmp_path, {"svc/pom.xml": _BOOT_POM, "svc/src/App.java": "class App {}"})
    for units in (None, index):
        assert "Java" not in {i.name for i in _detect_tech_stack_uncached(tmp_path, units)}


def test_a_memoized_stack_older_than_the_collected_units_is_dropped(tmp_path):
    """The POM moves after collection and before the scan; the next run still shows the new level."""
    before = _collect(tmp_path, {"pom.xml": _BOOT_POM, **_APP})
    after = _collect(tmp_path, {"pom.xml": _BOOT_POM.replace(">11<", ">17<")})

    def level(units):
        return {i.name: i.version for i in tech_stack.detect_tech_stack(tmp_path, units)}["Java"]

    assert level(before) == "11"
    assert level(after) == level(None) == "17"


def test_init_and_update_hand_the_collected_units_to_the_tech_stack(tmp_path, monkeypatch):
    """Neither path re-reads a root POM the build units already read."""
    builder = SimpleNamespace(
        build_units=_collect(tmp_path, {"pom.xml": _BOOT_POM, **_APP}),
        add_framework_edges=lambda names: 0,
        add_dynamic_edges=lambda edges: None,
        dotnet_index=None,
    )
    monkeypatch.setattr(tech_stack, "load_maven_reactor", None)
    _add_synthetic_edges(tmp_path, builder, [], {}, print, None)
    assert builder.synthetic_edges_complete

    tech_stack._STACK_CACHE.clear()
    items = _detect_tech_items(tmp_path, None, consequence="", build_units=builder.build_units)
    assert {i.name: i.version for i in items}["Java"] == "11"


def test_dynamic_hint_failure_warning_reads_as_one_sentence(tmp_path, monkeypatch):
    builder = SimpleNamespace(
        build_units=_collect(tmp_path, {"pom.xml": _BOOT_POM, **_APP}),
        add_framework_edges=lambda names: 0,
        add_dynamic_edges=lambda edges: None,
        dotnet_index=None,
    )
    monkeypatch.setattr(tech_stack, "load_maven_reactor", None)
    from repowise.core.ingestion import dynamic_hints

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(dynamic_hints.HintRegistry, "extract_all", boom)
    logs: list[str] = []
    _add_synthetic_edges(tmp_path, builder, [], {}, logs.append, None)
    assert any("Dynamic edges will be missing" in line for line in logs)
    assert not builder.synthetic_edges_complete


def test_gradle_java_level_spellings(tmp_path):
    from repowise.core.ingestion.external_systems.gradle import DeclaredJvmVersions

    cases = {
        "java.sourceCompatibility = JavaVersion.VERSION_17\n": "17",
        "kotlin {\n    jvmToolchain(21)\n}\n": "21",
        "sourceCompatibility '11'\n": "11",
        "java {\n    sourceCompatibility JavaVersion.VERSION_1_8\n}\n": "1.8",
        "kotlin { compilerOptions { jvmTarget.set(JvmTarget.JVM_17) } }\n": "17",
    }
    for script, expected in cases.items():
        (tmp_path / "build.gradle").write_text(script, encoding="utf-8")
        java, _ = DeclaredJvmVersions(tmp_path).read(tmp_path)
        assert java is not None and java.version == expected, script


def test_gradle_catalog_alias_apply_false_is_the_roots_version_only(tmp_path):
    index = _collect(
        tmp_path,
        {
            "settings.gradle.kts": _SETTINGS,
            "gradle/libs.versions.toml": '[plugins]\nspring-boot = "org.springframework.boot:3.1.0"\n',
            "build.gradle.kts": "plugins {\n    alias(libs.plugins.spring.boot) apply false\n}\n",
            "app/build.gradle.kts": 'plugins {\n    id("org.springframework.boot")\n}\n',
            "app/src/main/java/A.java": "class A {}",
        },
    )
    assert index.unit("gradle::").facts.frameworks == ()
    assert index.unit("gradle::app").facts.frameworks == (
        DeclaredVersion("spring-boot", "3.1.0", "gradle/libs.versions.toml", 2),
    )


def test_dotnet_last_unconditioned_target_framework_wins(tmp_path):
    csproj = (
        '<Project Sdk="Microsoft.NET.Sdk">\n'
        "  <PropertyGroup><TargetFramework>net6.0</TargetFramework></PropertyGroup>\n"
        "  <PropertyGroup Condition=\"'$(Configuration)' == 'Debug'\"><TargetFramework>net7.0</TargetFramework></PropertyGroup>\n"
        "  <PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup>\n"
        "</Project>\n"
    )
    index = _collect(tmp_path, {"App/App.csproj": csproj, "App/Program.cs": "class P {}"})
    assert index.unit("dotnet:App/App.csproj").facts.runtimes == (
        DeclaredVersion("dotnet", "net8.0", "App/App.csproj", 4),
    )


def test_unreadable_facts_json_reads_as_no_facts():
    from repowise.core.build_units import UnitFacts
    from repowise.core.persistence.crud.build_units import facts_from_json

    assert facts_from_json("{not json") == UnitFacts()
    newer = (
        '{"runtimes": [{"id": "java", "version": "17", "file": "pom.xml", "line": 3, "extra": 1}]}'
    )
    assert facts_from_json(newer).runtimes == (DeclaredVersion("java", "17", "pom.xml", 3),)


def test_xml_in_a_multibyte_or_unknown_encoding_parses_or_fails_cleanly(tmp_path):
    from xml.etree import ElementTree as ET

    import pytest

    from repowise.core.ingestion.xml_lines import parse_with_lines

    path = tmp_path / "pom.xml"
    path.write_bytes(
        '<?xml version="1.0" encoding="shift_jis"?>\n<project><name>名前</name></project>'.encode(
            "shift_jis"
        )
    )
    root, lines = parse_with_lines(path)
    assert root.find("name").text == "名前" and lines[root] == 2
    path.write_bytes(b'<?xml version="1.0" encoding="no-such-codec"?><project/>')
    with pytest.raises(ET.ParseError):
        parse_with_lines(path)


def test_dotnet_singular_target_framework_wins_and_tech_stack_reads_a_conditioned_one(tmp_path):
    both = (
        '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup>\n'
        "<TargetFrameworks>net6.0;net7.0</TargetFrameworks>\n<TargetFramework>net8.0</TargetFramework>\n"
        "</PropertyGroup></Project>"
    )
    index = _collect(tmp_path / "a", {"App/App.csproj": both, "App/P.cs": "class P {}"})
    assert [r.version for r in index.unit("dotnet:App/App.csproj").facts.runtimes] == ["net8.0"]

    conditioned = (
        '<Project Sdk="Microsoft.NET.Sdk">'
        "<PropertyGroup Condition=\"'$(Configuration)' == 'Debug'\"><TargetFramework>net8.0</TargetFramework></PropertyGroup>"
        "</Project>"
    )
    repo = tmp_path / "b"
    _collect(repo, {"App/App.csproj": conditioned, "App/P.cs": "class P {}"})
    items = {item.name: item.version for item in _detect_tech_stack_uncached(repo)}
    assert items["C#"] == "net8.0"


def test_maven_java_version_alone_and_import_without_pom_type_are_no_facts(tmp_path):
    pom = (
        "<project><groupId>g</groupId><artifactId>a</artifactId><version>1</version>"
        "<properties><java.version>21</java.version></properties>"
        "<dependencyManagement><dependencies><dependency><groupId>org.springframework.boot</groupId>"
        "<artifactId>spring-boot-dependencies</artifactId><version>3.4.0</version><scope>import</scope>"
        "</dependency></dependencies></dependencyManagement></project>"
    )
    facts = _collect(tmp_path, {"pom.xml": pom, "A.java": "class A {}"}).unit("maven:g:a").facts
    assert (facts.runtimes, facts.frameworks) == ((), ())


def test_gradle_subprojects_block_and_root_bom_do_not_leak(tmp_path):
    root = (
        "subprojects {\n    sourceCompatibility = JavaVersion.VERSION_17\n}\n"
        "dependencies {\n    implementation platform('org.springframework.boot:spring-boot-dependencies:2.7.18')\n}\n"
    )
    settings = "pluginManagement {\n  plugins {\n    id 'org.springframework.boot' version '3.2.5'\n  }\n}\ninclude 'app'\n"
    index = _collect(
        tmp_path,
        {
            "settings.gradle": settings,
            "build.gradle": root,
            "app/build.gradle": "plugins { id 'org.springframework.boot' }\n"
            "dependencies { implementation 'org.springframework:spring-core:[6.0,7.0)' }\n",
            "app/src/main/java/A.java": "class A {}",
        },
    )
    assert index.unit("gradle::").facts.runtimes == ()
    app = index.unit("gradle::app").facts
    assert app.frameworks == (
        DeclaredVersion("spring-boot", "3.2.5", "settings.gradle", 3),
        DeclaredVersion("spring-framework", "[6.0,7.0)", "app/build.gradle", 2),
    )


def test_global_json_with_comments_and_capitalised_packages_config(tmp_path):
    from repowise.core.ingestion.resolvers.dotnet.msbuild import global_json_sdk

    assert (
        global_json_sdk('// pinned for CI\n{ /* sdk */ "sdk": {"version": "8.0.204"} }')
        == "8.0.204"
    )
    project = tmp_path / "Web"
    project.mkdir()
    (project / "Packages.config").write_text(_PACKAGES_CONFIG, encoding="utf-8")
    names = {r.name for r in extract_external_systems(tmp_path)}
    assert "EntityFramework" in names


def test_toml_key_line_reads_array_of_tables_headers():
    from repowise.core.ingestion.declared_versions import toml_key_line

    text = '[project]\nname = "a"\n\n[[tool.uv.index]]\nrequires-python = "no"\n\n[project.urls]\n'
    assert toml_key_line(text, "project", "requires-python") == 0
    assert toml_key_line(text, "tool.uv.index", "requires-python") == 5
