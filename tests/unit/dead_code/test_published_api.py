"""Public API of a published package is demoted, not reported as dead."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.analysis.dead_code.models import DeadCodeFindingData, DeadCodeKind
from repowise.core.analysis.dead_code.published_api import (
    PUBLISHED_API_CONFIDENCE,
    BuildFacts,
    demote_published_api,
)
from repowise.core.analysis.published_packages import _python_package_dirs
from repowise.core.ingestion.resolvers.dotnet.index import build_index


def _project(root: Path, rel: str, properties: str = "") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup>{properties}</PropertyGroup></Project>'
    )


def _export(path: str, name: str) -> DeadCodeFindingData:
    return DeadCodeFindingData(
        kind=DeadCodeKind.UNUSED_EXPORT,
        file_path=path,
        symbol_name=name,
        symbol_kind="class",
        confidence=0.6,
        reason=f"Public symbol '{name}' has no importers",
        safe_to_delete=False,
        evidence=[],
        lines=None,
        last_commit_at=None,
        commit_count_90d=0,
        primary_owner=None,
        age_days=None,
    )


def _demote(root: Path, *findings: DeadCodeFindingData) -> list[DeadCodeFindingData]:
    languages = {f.file_path: "csharp" for f in findings}
    return demote_published_api(list(findings), languages, _facts(root))


def _facts(root: Path) -> BuildFacts:
    return BuildFacts(repo_root=root, dotnet_index=build_index(root))


def test_the_declared_package_dirs_are_used_when_they_exist(tmp_path: Path) -> None:
    """The dirs the build declares are the answer while they are in the tree."""
    _write(
        tmp_path,
        {
            "pyproject.toml": (
                '[build-system]\nrequires = ["setuptools"]\n'
                '[project]\nname = "my-lib"\n'
                '[tool.setuptools]\npackages = ["my_lib"]\n'
            ),
            "my_lib/api.py": "",
        },
    )
    data = {"tool": {"setuptools": {"packages": ["my_lib"]}}}

    assert _python_package_dirs(_facts(tmp_path), "", data, "my-lib") == ["my_lib"]


def test_the_declared_package_dirs_that_are_gone_fall_back_to_the_name(tmp_path: Path) -> None:
    """Stale declared dirs leave the name guess as the fallback."""
    _write(tmp_path, {"src/my_lib/api.py": ""})
    data = {"tool": {"setuptools": {"packages": ["my_lib_gone"]}}}

    assert _python_package_dirs(_facts(tmp_path), "", data, "my-lib") == ["src/my_lib"]


def test_a_packable_project_publishes_its_public_types(tmp_path: Path) -> None:
    _project(tmp_path, "src/Lib/Lib.csproj", "<PackageId>Acme.Lib</PackageId>")
    (finding,) = _demote(tmp_path, _export("src/Lib/Retry.cs", "RetrySyntax"))
    assert finding.confidence == PUBLISHED_API_CONFIDENCE
    assert "published package 'Acme.Lib'" in finding.evidence[-1]


def test_an_api_baseline_marks_a_shipped_library(tmp_path: Path) -> None:
    """``PublicAPI.Shipped.txt`` in a folder of its own, as Polly keeps it."""
    _project(tmp_path, "src/Polly/Polly.csproj")
    (tmp_path / "src/Polly/.PublicAPI").mkdir()
    (tmp_path / "src/Polly/.PublicAPI/PublicAPI.Shipped.txt").write_text("Polly.Policy\n")
    (finding,) = _demote(tmp_path, _export("src/Polly/Caching/AbsoluteTtl.cs", "AbsoluteTtl"))
    assert finding.confidence == PUBLISHED_API_CONFIDENCE


def test_an_app_project_is_left_alone(tmp_path: Path) -> None:
    """An SDK project is packable by default; silence is not a publish opt-in."""
    _project(tmp_path, "src/Web/Web.csproj")
    _project(tmp_path, "src/Tool/Tool.csproj", "<IsPackable>false</IsPackable>")
    web = _export("src/Web/ViewModels/LoginViewModel.cs", "LoginViewModel")
    tool = _export("src/Tool/Thing.cs", "Thing")
    _demote(tmp_path, web, tool)
    assert web.confidence == 0.6 and tool.confidence == 0.6
    assert web.evidence == [] and tool.evidence == []


def _workflow(root: Path, command: str) -> None:
    path = root / ".github/workflows/release.yml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"jobs:\n  pack:\n    steps:\n      - run: {command}\n")


def _solution(root: Path, rel: str, *projects: str) -> None:
    lines = [
        f'Project("{{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}}") = "{p}", "{p}", "{{{i}}}"\nEndProject'
        for i, p in enumerate(projects)
    ]
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text("\n".join(lines) + "\n")


def test_packing_the_root_solution_publishes_its_libraries(tmp_path: Path) -> None:
    _workflow(tmp_path, 'dotnet pack -c Release --no-build -o "$RUNNER_TEMP/out"')
    projects = {
        "src/Lib/Lib.csproj": "",
        "src/App/App.csproj": "<OutputType>Exe</OutputType>",
        "src/Off/Off.csproj": "<IsPackable>false</IsPackable>",
        "test/Lib.Tests/Lib.Tests.csproj": "<IsTestProject>true</IsTestProject>",
    }
    for rel, props in projects.items():
        _project(tmp_path, rel, props)
    _solution(tmp_path, "All.sln", *(p.replace("/", "\\") for p in projects))
    lib = _export("src/Lib/Retry.cs", "Retry")
    app = _export("src/App/Main.cs", "Main")
    off = _export("src/Off/Thing.cs", "Thing")
    test = _export("test/Lib.Tests/RetryTests.cs", "RetryTests")
    _demote(tmp_path, lib, app, off, test)
    assert lib.confidence == PUBLISHED_API_CONFIDENCE
    assert app.confidence == off.confidence == test.confidence == 0.6


def test_packing_one_project_publishes_only_that_one(tmp_path: Path) -> None:
    _workflow(tmp_path, "dotnet pack src/Cli/Cli.csproj -c Release -o ./nupkgs")
    _project(tmp_path, "src/Cli/Cli.csproj")
    _project(tmp_path, "src/Lib/Lib.csproj")
    cli = _export("src/Cli/Options.cs", "Options")
    lib = _export("src/Lib/Retry.cs", "Retry")
    _demote(tmp_path, cli, lib)
    assert cli.confidence == PUBLISHED_API_CONFIDENCE and lib.confidence == 0.6


def test_packing_one_solution_leaves_the_other_alone(tmp_path: Path) -> None:
    _workflow(tmp_path, "dotnet pack Sdk/Sdk.sln -c Release")
    _project(tmp_path, "Sdk/Core/Core.csproj")
    _project(tmp_path, "Desktop/Core/Core.csproj")
    _solution(tmp_path, "Sdk/Sdk.sln", "Core\\Core.csproj")
    sdk = _export("Sdk/Core/Api.cs", "Api")
    desktop = _export("Desktop/Core/View.cs", "View")
    _demote(tmp_path, sdk, desktop)
    assert sdk.confidence == PUBLISHED_API_CONFIDENCE and desktop.confidence == 0.6


def test_a_shared_build_file_can_opt_projects_out(tmp_path: Path) -> None:
    _workflow(tmp_path, "dotnet pack All.sln")
    (tmp_path / "apps").mkdir()
    (tmp_path / "apps/Directory.Build.props").write_text(
        "<Project><PropertyGroup><OutputType>Exe</OutputType></PropertyGroup></Project>"
    )
    _project(tmp_path, "apps/Tool/Tool.csproj")
    _project(tmp_path, "src/Lib/Lib.csproj")
    _solution(tmp_path, "All.sln", "apps\\Tool\\Tool.csproj", "src\\Lib\\Lib.csproj")
    tool = _export("apps/Tool/Main.cs", "Main")
    lib = _export("src/Lib/Retry.cs", "Retry")
    _demote(tmp_path, tool, lib)
    assert tool.confidence == 0.6 and lib.confidence == PUBLISHED_API_CONFIDENCE


def test_a_pack_command_that_is_only_printed_or_commented_packs_nothing(tmp_path: Path) -> None:
    (tmp_path / "build.sh").write_text(
        "# dotnet pack src/Lib/Lib.csproj\necho dotnet pack src/Lib/Lib.csproj\n"
    )
    _project(tmp_path, "src/Lib/Lib.csproj")
    _solution(tmp_path, "All.sln", "src\\Lib\\Lib.csproj")
    lib = _export("src/Lib/Retry.cs", "Retry")
    _demote(tmp_path, lib)
    assert lib.confidence == 0.6


def test_a_workflow_step_titled_dotnet_pack_packs_nothing(tmp_path: Path) -> None:
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "ci.yml").write_text(
        "steps:\n  - name: dotnet pack src/Lib/Lib.csproj\n    run: dotnet build\n"
    )
    _project(tmp_path, "src/Lib/Lib.csproj")
    _solution(tmp_path, "All.sln", "src\\Lib\\Lib.csproj")
    lib = _export("src/Lib/Retry.cs", "Retry")
    _demote(tmp_path, lib)
    assert lib.confidence == 0.6


def test_a_pack_command_with_a_windows_path_packs_that_project(tmp_path: Path) -> None:
    (tmp_path / "build.ps1").write_text("dotnet pack src\\Lib\\Lib.csproj -c Release\n")
    _project(tmp_path, "src/Lib/Lib.csproj")
    _project(tmp_path, "src/Other/Other.csproj")
    lib = _export("src/Lib/Retry.cs", "Retry")
    other = _export("src/Other/Api.cs", "Api")
    _demote(tmp_path, lib, other)
    assert lib.confidence == PUBLISHED_API_CONFIDENCE
    assert other.confidence == 0.6


def test_a_pack_after_a_printed_word_or_of_a_folder_packs_its_project(tmp_path: Path) -> None:
    (tmp_path / "build.sh").write_text("echo building && dotnet pack src/Lib -c Release\n")
    _project(tmp_path, "src/Lib/Lib.csproj")
    _project(tmp_path, "src/Other/Other.csproj")
    lib = _export("src/Lib/Retry.cs", "Retry")
    other = _export("src/Other/Api.cs", "Api")
    _demote(tmp_path, lib, other)
    assert lib.confidence == PUBLISHED_API_CONFIDENCE
    assert other.confidence == 0.6


def test_a_language_without_a_rule_is_left_alone(tmp_path: Path) -> None:
    _project(tmp_path, "src/Lib/Lib.csproj", "<PackageId>Acme.Lib</PackageId>")
    finding = _export("src/Lib/tool.py", "helper")
    demote_published_api([finding], {finding.file_path: "python"}, _facts(tmp_path))
    assert finding.confidence == 0.6


def test_a_project_nested_in_a_packaged_one_is_judged_on_its_own(tmp_path: Path) -> None:
    """A samples project inside the library folder ships nothing."""
    _project(tmp_path, "Lib/Lib.csproj", "<PackageId>My.Lib</PackageId>")
    _project(tmp_path, "Lib/Samples/Sample.csproj")
    sample = _export("Lib/Samples/Demo.cs", "Demo")
    library = _export("Lib/Api.cs", "Api")
    _demote(tmp_path, sample, library)
    assert sample.confidence == 0.6 and sample.evidence == []
    assert library.confidence == PUBLISHED_API_CONFIDENCE


# --- Other ecosystems: one rule table, read from each build's own manifest ---


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _demoted(root: Path, language: str, *paths: str) -> list[bool]:
    findings = [_export(p, "Thing") for p in paths]
    demote_published_api(findings, dict.fromkeys(paths, language), BuildFacts(repo_root=root))
    return [f.confidence == PUBLISHED_API_CONFIDENCE for f in findings]


def test_a_go_library_publishes_its_importable_packages(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "go.mod": "module example.com/lib\n",
            "lib.go": "package lib\n",
            "parser/parse.go": "package parser\n",
            "internal/util/util.go": "package util\n",
            "cmd/tool/main.go": "package main\n",
        },
    )
    assert _demoted(
        tmp_path, "go", "lib.go", "parser/parse.go", "internal/util/util.go", "cmd/tool/main.go"
    ) == [True, True, False, False]


def test_a_go_program_module_is_left_alone(tmp_path: Path) -> None:
    """A module whose root is ``package main`` is an app, whatever else it holds."""
    _write(
        tmp_path,
        {
            "go.mod": "module example.com/app\n",
            "main.go": "package main\n",
            "pkg/x/x.go": "package x\n",
        },
    )
    assert _demoted(tmp_path, "go", "pkg/x/x.go") == [False]


def test_a_rust_library_crate_publishes_but_a_binary_crate_does_not(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "Cargo.toml": '[workspace]\nmembers = ["crates/*"]\n',
            "crates/lib/Cargo.toml": (
                '[package]\nname = "lib"\n[[bin]]\nname = "x"\npath = "src/cli/x.rs"\n'
            ),
            "crates/lib/src/lib.rs": "",
            "crates/lib/src/bin/tool.rs": "",
            "crates/app/Cargo.toml": '[package]\nname = "app"\n',
            "crates/app/src/main.rs": "",
            "crates/internal/Cargo.toml": '[package]\nname = "internal"\npublish = false\n',
            "crates/internal/src/lib.rs": "",
        },
    )
    assert _demoted(
        tmp_path,
        "rust",
        "crates/lib/src/walk.rs",
        "crates/lib/src/bin/tool.rs",
        "crates/lib/src/cli/x.rs",
        "crates/app/src/cli.rs",
        "crates/internal/src/x.rs",
    ) == [True, False, False, False, False]


def test_a_maven_module_publishes_only_with_deploy_evidence(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "lib/pom.xml": "<project><artifactId>lib</artifactId>"
            "<distributionManagement></distributionManagement></project>",
            "app/pom.xml": "<project><artifactId>app</artifactId>"
            "<build><plugins><plugin><artifactId>spring-boot-maven-plugin</artifactId>"
            "</plugin></plugins></build></project>",
            "plain/pom.xml": "<project><artifactId>plain</artifactId></project>",
        },
    )
    assert _demoted(
        tmp_path,
        "java",
        "lib/src/main/java/A.java",
        "app/src/main/java/B.java",
        "plain/src/main/java/C.java",
    ) == [True, False, False]


def _build(body: str, name: str = "maven-deploy-plugin") -> str:
    return f"<build><plugins><plugin><artifactId>{name}</artifactId>{body}</plugin></plugins></build>"


def _managed(build: str) -> str:
    return build.replace("<build>", "<build><pluginManagement>").replace("</build>", "</pluginManagement></build>")


def _profile(body: str) -> str:
    return f"<profiles><profile>{body}</profile></profiles>"


def _property(value: str, name: str = "maven.deploy.skip") -> str:
    return f"<properties><{name}>{value}</{name}></properties>"


_SKIP = "<configuration><skip>true</skip></configuration>"
_DEPLOY = "<configuration><skip>false</skip></configuration>"


@pytest.mark.parametrize(
    ("root", "middle", "module", "published"),
    [
        (_managed(_build(_SKIP)), "", "", False),
        (_property("TRUE"), "", "", False),
        ("", "", _property("true") + _profile(_property("false")), False),
        (_build(_SKIP), "", _build(_DEPLOY), True),
        # pluginManagement is added after inheritance, so a parent's plugins win over it.
        (_build(_SKIP), "", _managed(_build(_DEPLOY)), False),
        (_build(_SKIP.replace("true", "${internal}")), "", _property("true", "internal"), False),
        (_build(_SKIP, "maven-install-plugin"), "", _build(""), True),
        # A module that skips its releases still deploys its snapshots.
        (_build(_SKIP.replace("true", "releases")), "", "", True),
        (_build(_SKIP), _build("<inherited>false</inherited>"), "", True),
        (_build("<inherited/>" + _SKIP), "", "", True),
        (_build("<inherited>TRUE</inherited>" + _SKIP), "", "", False),
        (_build(_SKIP), _build(""), "", False),
        # A skip that depends on something not read leaves the module published.
        (_build(_SKIP), _build("", "nexus-staging-maven-plugin"), "", True),
        (_build(_SKIP), "", _build(f"<executions><execution>{_DEPLOY}</execution></executions>"), True),
        (_build(_SKIP), "", _build('<configuration combine.self="override"/>'), True),
        (_build(_SKIP), "", _build('<configuration><skip combine.self="override"/></configuration>'), True),
        (_build(_SKIP), _profile(_build(_DEPLOY)), "", True),
        (_build(_SKIP), _profile(_build("", "central-publishing-maven-plugin")), "", True),
        (_property("true"), _profile(_property("false")), "", True),
        (_property("true"), "", _property(""), True),
    ],
    ids=[
        "managed", "property", "own-property", "own-false", "plugins-first", "named-property", "other-plugin",
        "releases", "inherited-false", "inherited-empty", "inherited-true", "restated", "nexus-staging", "execution",
        "combine", "combine-skip", "profile-plugin", "profile-upload", "profile-property", "empty-property",
    ],
)
def test_a_maven_module_that_skips_deploy_is_left_alone(
    tmp_path: Path, root: str, middle: str, module: str, published: bool
) -> None:
    def pom(name: str, parent: str, body: str) -> str:
        return f"<project>{parent}<artifactId>{name}</artifactId>{body}</project>"

    _write(
        tmp_path,
        {
            "pom.xml": pom("root", "", f"<distributionManagement></distributionManagement>{root}"),
            "mid/pom.xml": pom("mid", "<parent><artifactId>root</artifactId></parent>", middle),
            "mid/lib/pom.xml": pom("lib", "<parent><artifactId>mid</artifactId></parent>", module),
            # No parent, so it inherits nothing from the poms above it.
            "mid/lib/own/pom.xml": pom("own", "", ""),
        },
    )
    paths = ("mid/lib/src/main/java/A.java", "mid/lib/own/src/main/java/B.java")
    assert _demoted(tmp_path, "java", *paths) == [published, True]


def test_a_gradle_module_publishes_through_its_root_build(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "build.gradle": "subprojects { apply plugin: 'maven-publish' }\n",
            "core/build.gradle.kts": "plugins { `java-library` }\n",
            "sample/build.gradle.kts": "plugins { application }\n",
        },
    )
    assert _demoted(
        tmp_path, "kotlin", "core/src/main/kotlin/A.kt", "sample/src/main/kotlin/B.kt"
    ) == [True, False]


def test_a_gradle_module_publishes_through_a_precompiled_convention_plugin(tmp_path: Path) -> None:
    """A build-logic script plugin that applies maven-publish, two steps down."""
    plugins = "build-logic/publishing/src/main/kotlin"
    _write(
        tmp_path,
        {
            "settings.gradle.kts": 'pluginManagement { includeBuild("build-logic") }\n',
            f"{plugins}/build-logic.published-library.gradle.kts": (
                'plugins {\n    id("build-logic.jvm-library")\n    id("build-logic.publish")\n}\n'
            ),
            f"{plugins}/build-logic.publish.gradle.kts": 'plugins {\n    id("maven-publish")\n}\n',
            "build-logic/jvm/src/main/kotlin/build-logic.jvm-library.gradle.kts": (
                'plugins {\n    id("java-library")\n}\n'
            ),
            "core/build.gradle.kts": 'plugins {\n    id("build-logic.published-library")\n}\n',
            "examples/build.gradle.kts": 'plugins {\n    id("build-logic.jvm-library")\n}\n',
        },
    )
    assert _demoted(
        tmp_path, "java", "core/src/main/java/A.java", "examples/src/main/java/B.java"
    ) == [True, False]


def test_a_gradle_module_publishes_through_a_binary_convention_plugin(tmp_path: Path) -> None:
    """A buildSrc plugin class publishes when it applies MavenPublishPlugin, not
    when it only reacts to it."""
    classes = "buildSrc/src/main/java/org/acme/build"
    _write(
        tmp_path,
        {
            "buildSrc/build.gradle": (
                "gradlePlugin {\n  plugins {\n"
                '    deployedPlugin {\n      id = "org.acme.deployed"\n'
                '      implementationClass = "org.acme.build.DeployedPlugin"\n    }\n'
                '    conventionsPlugin {\n      implementationClass = "org.acme.build.ConventionsPlugin"\n'
                '      id = "org.acme.conventions"\n    }\n'
                "  }\n}\n"
            ),
            f"{classes}/DeployedPlugin.java": (
                "public class DeployedPlugin implements Plugin<Project> {\n"
                "  public void apply(Project project) {\n"
                "    project.getPlugins().apply(MavenPublishPlugin.class);\n  }\n}\n"
            ),
            f"{classes}/ConventionsPlugin.java": (
                "public class ConventionsPlugin implements Plugin<Project> {\n"
                "  public void apply(Project project) {\n"
                "    // project.getPlugins().apply(MavenPublishPlugin.class);\n"
                "    project.getPlugins().withType(MavenPublishPlugin.class, (p) -> {});\n  }\n}\n"
            ),
            "core/build.gradle": 'plugins {\n  id "java-library"\n  id "org.acme.deployed"\n}\n',
            "docs/build.gradle": 'plugins {\n  id "java"\n  id "org.acme.conventions"\n}\n',
        },
    )
    assert _demoted(
        tmp_path, "java", "core/src/main/java/A.java", "docs/src/main/java/B.java"
    ) == [True, False]


def test_a_root_convention_plugin_publishes_the_root_module_only(tmp_path: Path) -> None:
    """A plugin a root build applies reaches no subproject, unlike a ``subprojects`` block."""
    _write(
        tmp_path,
        {
            "build-logic/src/main/kotlin/acme.publish.gradle.kts": 'plugins {\n    id("maven-publish")\n}\n',
            "build.gradle.kts": 'plugins {\n    id("acme.publish")\n}\n',
            "bench/build.gradle.kts": 'plugins {\n    id("java")\n}\n',
        },
    )
    assert _demoted(tmp_path, "java", "src/main/java/A.java", "bench/src/main/java/B.java") == [True, False]


def test_only_first_party_build_logic_defines_conventions(tmp_path: Path) -> None:
    """A test fixture's plugin of the same id never counts; ``apply false`` applies nothing;
    a script publishing through ``pluginManager.apply`` and a default-package plugin class count."""
    fixture = "plugin/src/test/resources/projects/demo/buildSrc/src/main/kotlin"
    _write(
        tmp_path,
        {
            f"{fixture}/acme.app.gradle.kts": 'plugins {\n    id("maven-publish")\n}\n',
            "fixtures/buildSrc/src/main/kotlin/acme.app.gradle.kts": 'plugins {\n    id("maven-publish")\n}\n',
            "buildSrc/src/main/kotlin/acme.app.gradle.kts": 'plugins {\n    id("java")\n}\n',
            "buildSrc/src/main/kotlin/acme.lib.gradle.kts": 'pluginManager.apply("maven-publish")\n',
            "buildSrc/build.gradle.kts": (
                'gradlePlugin { plugins { create("bare") {\n'
                '  id = "acme.bare"\n  implementationClass = "BarePlugin"\n} } }\n'
            ),
            "buildSrc/src/main/java/BarePlugin.java": (
                "class BarePlugin { void apply(Project p) { p.getPluginManager().apply(\"maven-publish\"); } }\n"
            ),
            "build.gradle.kts": 'plugins { id("java"); id("acme.lib") version "1" apply false }\n',
            "app/build.gradle.kts": 'plugins {\n    id("acme.app")\n}\n',
            "lib/build.gradle.kts": 'plugins {\n    id("acme.lib")\n}\n',
            "bare/build.gradle.kts": 'plugins {\n    id("acme.bare")\n}\n',
        },
    )
    assert _demoted(
        tmp_path,
        "java",
        "src/main/java/R.java",
        "app/src/main/java/A.java",
        "lib/src/main/java/L.java",
        "bare/src/main/java/B.java",
    ) == [False, False, True, True]


def test_a_docs_sample_inside_a_published_module_is_no_api(tmp_path: Path) -> None:
    """The artifact ships it, but code_origin calls it docs_example, so it stays reported."""
    _write(
        tmp_path,
        {"pom.xml": "<project><artifactId>lib</artifactId><distributionManagement></distributionManagement></project>"},
    )
    assert _demoted(tmp_path, "java", "src/main/java/A.java", "docs/Demo.java") == [True, False]


def test_a_python_distribution_publishes_its_public_modules(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "pyproject.toml": '[build-system]\nrequires = ["hatchling"]\n[project]\nname = "my-lib"\n',
            "src/my_lib/__init__.py": "",
            "src/my_lib/api.py": "",
            "src/my_lib/_impl.py": "",
            "src/my_lib/_impl.pyi": "",
            "src/my_lib/_vendor/x.py": "",
            "tests/test_api.py": "",
        },
    )
    assert _demoted(
        tmp_path,
        "python",
        "src/my_lib/api.py",
        "src/my_lib/_impl.py",
        "src/my_lib/_impl.pyi",
        "src/my_lib/_vendor/x.py",
        "tests/test_api.py",
    ) == [True, False, False, False, False]


def test_a_python_app_is_left_alone(tmp_path: Path) -> None:
    """No build backend is how an app pyproject reads (``uv init`` without ``--lib``)."""
    _write(tmp_path, {"pyproject.toml": '[project]\nname = "app"\n', "app/__init__.py": ""})
    assert _demoted(tmp_path, "python", "app/views.py") == [False]


_FLIT_PYPROJECT = (
    '[build-system]\nrequires = ["flit_core>=3.4"]\nbuild-backend = "flit_core.buildapi"\n'
    '[project]\nname = "acme-providers-ftp"\n'
    '[tool.flit.module]\nname = "acme.providers.ftp"\n'
)

_UV_BUILD_PYPROJECT = (
    '[build-system]\nrequires = ["uv_build"]\nbuild-backend = "uv_build"\n'
    '[project]\nname = "acme-providers-ftp"\n'
    '[tool.uv.build-backend]\nmodule-name = "acme.providers.ftp"\n'
)


def test_a_flit_namespace_module_publishes_its_package(tmp_path: Path) -> None:
    """flit ships the module it names; the distribution name spells no such dir."""
    _write(
        tmp_path,
        {
            "providers/ftp/pyproject.toml": _FLIT_PYPROJECT,
            "providers/ftp/src/acme/providers/ftp/sensors/ftp.py": "",
        },
    )
    assert _demoted(tmp_path, "python", "providers/ftp/src/acme/providers/ftp/sensors/ftp.py") == [
        True
    ]


def test_a_flit_module_beside_the_manifest_publishes(tmp_path: Path) -> None:
    """flit also allows the module next to the pyproject, with no ``src/``."""
    _write(
        tmp_path,
        {"pyproject.toml": _FLIT_PYPROJECT, "acme/providers/ftp/sensors/ftp.py": ""},
    )
    assert _demoted(tmp_path, "python", "acme/providers/ftp/sensors/ftp.py") == [True]


def test_a_uv_build_module_name_publishes_its_package(tmp_path: Path) -> None:
    """uv_build's ``module-name`` defaults to a ``src/`` layout."""
    _write(
        tmp_path,
        {
            "pyproject.toml": _UV_BUILD_PYPROJECT,
            "src/acme/providers/ftp/sensors/ftp.py": "",
        },
    )
    assert _demoted(tmp_path, "python", "src/acme/providers/ftp/sensors/ftp.py") == [True]


def test_a_uv_build_module_root_is_honoured(tmp_path: Path) -> None:
    """``module-root`` moves the same module off the default ``src/``."""
    _write(
        tmp_path,
        {
            "pyproject.toml": (
                '[build-system]\nrequires = ["uv_build"]\nbuild-backend = "uv_build"\n'
                '[project]\nname = "acme-providers-ftp"\n'
                '[tool.uv.build-backend]\nmodule-name = "acme.providers.ftp"\n'
                'module-root = "lib"\n'
            ),
            "lib/acme/providers/ftp/sensors/ftp.py": "",
        },
    )
    assert _demoted(tmp_path, "python", "lib/acme/providers/ftp/sensors/ftp.py") == [True]


def test_declared_dirs_that_do_not_exist_fall_back_to_the_name(tmp_path: Path) -> None:
    """A stale ``packages`` list must not leave the project unpublished."""
    _write(
        tmp_path,
        {
            "pyproject.toml": (
                '[build-system]\nrequires = ["setuptools"]\n'
                '[project]\nname = "my-lib"\n'
                '[tool.setuptools]\npackages = ["my_lib_gone"]\n'
            ),
            "src/my_lib/api.py": "",
        },
    )
    assert _demoted(tmp_path, "python", "src/my_lib/api.py") == [True]


def test_a_private_flit_project_stays_unpublished(tmp_path: Path) -> None:
    """``Private :: Do Not Upload`` outranks a declared flit module."""
    _write(
        tmp_path,
        {
            "pyproject.toml": (
                '[build-system]\nrequires = ["flit_core>=3.4"]\n'
                'build-backend = "flit_core.buildapi"\n'
                '[project]\nname = "acme-providers-ftp"\n'
                'classifiers = ["Private :: Do Not Upload"]\n'
                '[tool.flit.module]\nname = "acme.providers.ftp"\n'
            ),
            "src/acme/providers/ftp/sensors/ftp.py": "",
        },
    )
    assert _demoted(tmp_path, "python", "src/acme/providers/ftp/sensors/ftp.py") == [False]


def test_an_npm_package_publishes_unless_private(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "package.json": '{"name": "root", "private": true}',
            "packages/lib/package.json": '{"name": "lib", "exports": "./src/index.ts"}',
            "packages/lib/src/esm/package.json": '{"type": "module"}',
            "packages/site/package.json": '{"name": "site", "private": true, "main": "x.js"}',
            "packages/cli/package.json": '{"name": "cli", "bin": "cli.js"}',
            "packages/server/package.json": '{"name": "server", "main": "dist/main.js"}',
            "packages/old/package.json": '{"name": "old", "main": "index.js", "files": ["lib"]}',
        },
    )
    assert _demoted(
        tmp_path,
        "typescript",
        "packages/lib/src/esm/util.ts",
        "packages/site/src/a.ts",
        "packages/cli/src/b.ts",
        "src/c.ts",
        "packages/server/src/app.ts",
        "packages/old/lib/d.js",
    ) == [True, False, False, False, False, True]


def test_an_installed_cmake_library_publishes_its_functions(tmp_path: Path) -> None:
    """aeron's C client: a library ``install(TARGETS)`` ships is used outside the repository."""
    _write(
        tmp_path,
        {
            "CMakeLists.txt": "add_subdirectory(client)\n",
            "client/CMakeLists.txt": (
                "add_library(aeron SHARED ${SOURCE})\n"
                "add_library(aeron::aeron ALIAS aeron)\n"
                "if (AERON_INSTALL_TARGETS)\n"
                "    install(\n        TARGETS aeron\n        EXPORT aeron-targets\n"
                "        RUNTIME DESTINATION lib)\n"
                '    install(DIRECTORY ./ DESTINATION include/aeron FILES_MATCHING PATTERN "*.h")\n'
                "endif ()\n"
            ),
            "client/util/CMakeLists.txt": "target_sources(aeron PRIVATE strutil.c)\n",
            "client/test/CMakeLists.txt": "add_executable(client_test client_test.c)\n",
            "support/CMakeLists.txt": "add_library(test_support STATIC loss.c)\n",
            "driver/CMakeLists.txt": (
                "# install(TARGETS aeron_driver)\nadd_library(aeron_driver SHARED driver.c)\n"
            ),
            "tools/CMakeLists.txt": "add_library(ext SHARED IMPORTED)\ninstall(TARGETS ext)\n",
            "hidden/CMakeLists.txt": "set(CMAKE_C_VISIBILITY_PRESET hidden)\nadd_subdirectory(core)\n",
            "hidden/core/CMakeLists.txt": "add_library(core SHARED core.c)\ninstall(TARGETS core)\n",
        },
    )
    assert _demoted(
        tmp_path,
        "c",
        "client/aeron_context.c",
        "client/util/strutil.c",
        "client/test/client_test.c",
        "support/loss.c",
        "driver/driver.c",
        "tools/ext.c",
        "hidden/core/core.c",
    ) == [True, True, False, False, False, False, False]


def test_a_bare_pack_before_a_second_command_packs_the_root_solution(tmp_path: Path) -> None:
    (tmp_path / "build.sh").write_text("dotnet pack -c Release && dotnet nuget push out/*.nupkg\n")
    _project(tmp_path, "src/Lib/Lib.csproj")
    _solution(tmp_path, "All.sln", "src\\Lib\\Lib.csproj")
    lib = _export("src/Lib/Retry.cs", "Retry")
    _demote(tmp_path, lib)
    assert lib.confidence == PUBLISHED_API_CONFIDENCE


def test_every_pack_on_a_line_and_its_framework_option_are_read(tmp_path: Path) -> None:
    (tmp_path / "build.sh").write_text(
        "dotnet pack -f net8.0 src/A/A.csproj && dotnet pack --property Version=1.0 src/B/B.csproj\n"
    )
    _project(tmp_path, "src/A/A.csproj")
    _project(tmp_path, "src/B/B.csproj")
    _project(tmp_path, "src/C/C.csproj")
    a = _export("src/A/Api.cs", "Api")
    b = _export("src/B/Api.cs", "Api")
    c = _export("src/C/Api.cs", "Api")
    _demote(tmp_path, a, b, c)
    assert a.confidence == PUBLISHED_API_CONFIDENCE
    assert b.confidence == PUBLISHED_API_CONFIDENCE
    assert c.confidence == 0.6


def test_a_separator_inside_quotes_does_not_cut_the_pack_command(tmp_path: Path) -> None:
    (tmp_path / "build.sh").write_text('dotnet pack -p:DefineConstants="A;B" src/Lib/Lib.csproj\n')
    _project(tmp_path, "src/Lib/Lib.csproj")
    lib = _export("src/Lib/Retry.cs", "Retry")
    _demote(tmp_path, lib)
    assert lib.confidence == PUBLISHED_API_CONFIDENCE


def test_a_packed_solution_holds_no_web_or_worker_app(tmp_path: Path) -> None:
    _workflow(tmp_path, "dotnet pack --configuration Release")
    _project(tmp_path, "src/Lib/Lib.csproj")
    apps = {"Classic": "MSBuild.SDK.SystemWeb/4.0.97", "Worker": "Microsoft.NET.Sdk.Worker"}
    for name, sdk in apps.items():
        (tmp_path / "sandbox" / name).mkdir(parents=True)
        (tmp_path / "sandbox" / name / f"{name}.csproj").write_text(
            f'<Project Sdk="{sdk}"></Project>'
        )
    _solution(
        tmp_path,
        "All.sln",
        "src\\Lib\\Lib.csproj",
        "sandbox\\Classic\\Classic.csproj",
        "sandbox\\Worker\\Worker.csproj",
    )
    lib, classic, worker = (
        _export("src/Lib/Api.cs", "Api"),
        _export("sandbox/Classic/Models.cs", "FactorViewModel"),
        _export("sandbox/Worker/Job.cs", "Job"),
    )
    _demote(tmp_path, lib, classic, worker)
    assert lib.confidence == PUBLISHED_API_CONFIDENCE
    assert classic.confidence == 0.6 and worker.confidence == 0.6
