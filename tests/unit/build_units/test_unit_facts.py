"""Runtime and framework versions on build units, each with its file and line, over real-shaped build files."""

from __future__ import annotations

import json
from pathlib import Path

import networkx as nx

from repowise.core.build_units.collect import collect_build_units
from repowise.core.ingestion.declared_versions import DeclaredVersion
from repowise.core.ingestion.external_systems import extract_external_systems
from repowise.core.ingestion.resolvers.context import ResolverContext
from repowise.core.ingestion.tech_stack import _detect_tech_stack_uncached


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
