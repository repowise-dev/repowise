"""Public API of a published package is demoted, not reported as dead."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.analysis.dead_code.models import DeadCodeFindingData, DeadCodeKind
from repowise.core.analysis.dead_code.published_api import (
    BuildFacts,
    demote_published_api,
)
from repowise.core.analysis.dead_code.risk_factors import DOUBT_CONFIDENCE, LIST_FLOOR, Doubt
from repowise.core.analysis.published_packages import _python_package_dirs, jvm_published
from repowise.core.ingestion.resolvers.dotnet.index import build_index

PUBLISHED_API_CONFIDENCE = DOUBT_CONFIDENCE[Doubt.PUBLISHED_API]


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


def _held(root: Path, *paths: str) -> list[bool]:
    """Whether each file's unused export is held as published API."""
    findings = [_export(p, "Thing") for p in paths]
    _demote(root, *findings)
    return [f.confidence == PUBLISHED_API_CONFIDENCE for f in findings]


def _props(root: Path, rel: str, properties: str) -> None:
    _write(root, {rel: f"<Project><PropertyGroup>{properties}</PropertyGroup></Project>"})


def test_is_packable_inherited_from_the_shared_build_file_publishes_its_libraries(
    tmp_path: Path,
) -> None:
    _props(tmp_path, "src/Directory.Build.props", "<IsPackable>True</IsPackable>")
    _project(tmp_path, "src/Lib/Lib.csproj")
    _project(tmp_path, "src/App/App.csproj", "<OutputType>Exe</OutputType>")
    _project(tmp_path, "src/Off/Off.csproj", "<IsPackable>false</IsPackable>")
    _project(tmp_path, "tests/Other/Other.csproj")
    assert _held(
        tmp_path, "src/Lib/Api.cs", "src/App/Main.cs", "src/Off/Api.cs", "tests/Other/Api.cs"
    ) == [True, False, False, False]


def test_is_packable_false_in_the_shared_targets_file_opts_out(tmp_path: Path) -> None:
    """``Directory.Build.targets`` is read after the project, so its opt-out wins."""
    _workflow(tmp_path, "dotnet pack All.sln")
    _props(tmp_path, "apps/Directory.Build.targets", "<IsPackable>false</IsPackable>")
    _project(tmp_path, "apps/Shared/Shared.csproj")
    _project(tmp_path, "src/Lib/Lib.csproj")
    _solution(tmp_path, "All.sln", "apps\\Shared\\Shared.csproj", "src\\Lib\\Lib.csproj")
    assert _held(tmp_path, "apps/Shared/Api.cs", "src/Lib/Api.cs") == [False, True]


def test_a_workflow_expression_in_the_pack_options_is_not_the_target(tmp_path: Path) -> None:
    _workflow(
        tmp_path,
        "dotnet pack --no-build -c Release"
        " -p:PackageVersion=${{ needs.version.outputs.version }} -o ./artifacts",
    )
    _project(tmp_path, "src/Lib/Lib.csproj")
    _solution(tmp_path, "All.sln", "src\\Lib\\Lib.csproj")
    assert _held(tmp_path, "src/Lib/Api.cs") == [True]


def test_a_pack_target_held_in_a_script_variable_is_read(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "build.ps1": (
                '$solution_file = Join-Path $path "All.sln"\n'
                "target deploy {\n  Invoke-Dotnet pack $solution_file -c $configuration\n}\n"
            )
        },
    )
    _project(tmp_path, "src/Lib/Lib.csproj")
    _solution(tmp_path, "All.sln", "src\\Lib\\Lib.csproj")
    assert _held(tmp_path, "src/Lib/Api.cs") == [True]


def test_a_pack_target_from_an_unassigned_variable_packs_nothing(tmp_path: Path) -> None:
    _write(tmp_path, {"build.sh": "dotnet pack $PROJECT -c Release\n"})
    _project(tmp_path, "src/Lib/Lib.csproj")
    _solution(tmp_path, "All.sln", "src\\Lib\\Lib.csproj")
    assert _held(tmp_path, "src/Lib/Api.cs") == [False]


def test_a_build_folder_pipeline_that_generates_packages_packs_its_solution(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        {
            "build/azure-pipelines.yml": (
                "variables:\n  solution: All.sln\nsteps:\n"
                "  - script: dotnet build $(solution) --configuration Release"
                " --property:GeneratePackageOnBuild=true\n"
                "  - script: dotnet build $(solution) --configuration Debug\n"
            )
        },
    )
    _project(tmp_path, "src/Lib/Lib.csproj")
    _solution(tmp_path, "All.sln", "src\\Lib\\Lib.csproj")
    assert _held(tmp_path, "src/Lib/Api.cs") == [True]


def test_a_plain_build_in_a_build_folder_packs_nothing(tmp_path: Path) -> None:
    _write(tmp_path, {"build/ci.yml": "steps:\n  - script: dotnet build All.sln -c Release\n"})
    _project(tmp_path, "src/Lib/Lib.csproj")
    _solution(tmp_path, "All.sln", "src\\Lib\\Lib.csproj")
    assert _held(tmp_path, "src/Lib/Api.cs") == [False]


def test_a_nuke_build_with_the_pack_component_packs_its_solution(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "build/Build.cs": "partial class Build : NukeBuild, ITest, IPack\n{\n}\n",
            ".nuke/parameters.json": '{"Solution": "src/All.sln"}',
        },
    )
    _project(tmp_path, "src/Lib/Lib.csproj")
    _project(tmp_path, "src/Server/Server.csproj", "<OutputType>Exe</OutputType>")
    _solution(tmp_path, "src/All.sln", "Lib\\Lib.csproj", "Server\\Server.csproj")
    assert _held(tmp_path, "src/Lib/Api.cs", "src/Server/Main.cs") == [True, False]


def test_a_nuke_pack_target_packs_only_the_projects_it_names(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "build/build.cs": (
                "class Build : NukeBuild\n{\n"
                "    Target Test => _ => _\n"
                '        .Executes(() => RunTestProject("src/Helpers/Helpers.csproj"));\n\n'
                "    Target Pack => _ => _\n        .Executes(() =>\n        {\n"
                '            var projects = new[] { "./src/Lib", "./src/Lib.Extras" };\n'
                "            foreach (var project in projects)\n"
                '                DotNetPack(s => s.SetProject(project).SetOutputDirectory("./artifacts"));\n'
                "        });\n}\n"
            )
        },
    )
    for name in ("Lib", "Lib.Extras", "Helpers"):
        _project(tmp_path, f"src/{name}/{name}.csproj")
    _solution(tmp_path, "All.sln", "src\\Lib\\Lib.csproj", "src\\Helpers\\Helpers.csproj")
    assert _held(tmp_path, "src/Lib/Api.cs", "src/Lib.Extras/Api.cs", "src/Helpers/Api.cs") == [
        True,
        True,
        False,
    ]


def test_a_cake_pack_task_packs_the_project_it_names(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "build.cake": (
                'Task("Test").Does(() => DotNetTest("./src/Other/Other.csproj"));\n'
                'Task("Pack").Does(() => DotNetPack("./src/Lib/Lib.csproj", settings));\n'
            )
        },
    )
    _project(tmp_path, "src/Lib/Lib.csproj")
    _project(tmp_path, "src/Other/Other.csproj")
    assert _held(tmp_path, "src/Lib/Api.cs", "src/Other/Api.cs") == [True, False]


def test_a_nuspec_ships_the_project_whose_assembly_it_packs(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "nuspecs/Acme.nuspec": (
                "<package><metadata><id>Acme</id></metadata><files>"
                '<file src="netstandard2.0\\Acme.Core.dll" target="lib\\netstandard2.0" />'
                "</files></package>"
            ),
            "nuspecs/Acme.Sql.nuspec": "<package><metadata><id>Acme.Sql</id></metadata></package>",
        },
    )
    for name in ("Acme.Core", "Acme.Sql", "Acme.Samples"):
        _project(tmp_path, f"src/{name}/{name}.csproj")
    assert _held(
        tmp_path, "src/Acme.Core/Api.cs", "src/Acme.Sql/Api.cs", "src/Acme.Samples/Api.cs"
    ) == [True, True, False]


def test_a_conditioned_is_packable_in_the_shared_build_file_is_no_opt_in(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "src/Directory.Build.props": (
                "<Project><PropertyGroup><IsPackable Condition=\"'$(Configuration)' == 'Publish'\">"
                "true</IsPackable></PropertyGroup></Project>"
            )
        },
    )
    _project(tmp_path, "src/Lib/Lib.csproj")
    assert _held(tmp_path, "src/Lib/Api.cs") == [False]


def test_a_variable_holds_the_value_assigned_above_the_command(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "build.sh": (
                'PROJECT=src/Cli/Cli.csproj\ndotnet pack "$PROJECT"\n'
                'PROJECT=src/Lib/Lib.csproj\ndotnet build "$PROJECT"\n'
            )
        },
    )
    _project(tmp_path, "src/Cli/Cli.csproj")
    _project(tmp_path, "src/Lib/Lib.csproj")
    assert _held(tmp_path, "src/Cli/Api.cs", "src/Lib/Api.cs") == [True, False]


def test_pack_words_outside_a_build_pack_nothing(tmp_path: Path) -> None:
    """An ``IPack`` that is no Nuke build's base, a commented build property."""
    _write(
        tmp_path,
        {
            "build/IPack.cs": "public interface IPack { }\n",
            "build/ci.yml": "steps:\n  - script: dotnet build All.sln # -p:GeneratePackageOnBuild=true\n",
        },
    )
    _project(tmp_path, "src/Lib/Lib.csproj")
    _solution(tmp_path, "All.sln", "src\\Lib\\Lib.csproj")
    assert _held(tmp_path, "src/Lib/Api.cs") == [False]


def test_a_tool_nuspec_ships_no_library(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "Tool.nuspec": (
                "<package><metadata><id>Acme.Tool</id></metadata><files>"
                '<file src="bin/Internal.dll" target="tools/net8.0/any" /></files></package>'
            ),
            "Cli.nuspec": (
                "<package><metadata><id>Internal</id><packageTypes>"
                '<packageType name="DotnetTool" /></packageTypes></metadata></package>'
            ),
        },
    )
    _project(tmp_path, "src/Internal/Internal.csproj")
    assert _held(tmp_path, "src/Internal/Api.cs") == [False]


def test_a_packed_tool_or_template_ships_no_library(tmp_path: Path) -> None:
    """A repository that packs only its CLI tool and its templates keeps its app code reported."""
    _workflow(tmp_path, "dotnet pack All.sln")
    _project(tmp_path, "src/Cli/Cli.csproj", "<PackAsTool>true</PackAsTool>")
    _project(tmp_path, "templates/Templates.csproj", "<PackageType>Template</PackageType>")
    _props(tmp_path, "packs/Directory.Build.props", "<PackageType>Template</PackageType>")
    _project(tmp_path, "packs/Web/Web.csproj")
    _solution(
        tmp_path,
        "All.sln",
        "src\\Cli\\Cli.csproj",
        "templates\\Templates.csproj",
        "packs\\Web\\Web.csproj",
    )
    assert _held(
        tmp_path, "src/Cli/Options.cs", "templates/Content/Thing.cs", "packs/Web/Thing.cs"
    ) == [False, False, False]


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
            "central/pom.xml": "<project><artifactId>central</artifactId>"
            "<build><plugins><plugin><artifactId>central-publishing-maven-plugin</artifactId>"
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
        "central/src/main/java/A.java",
    ) == [True, False, False, True]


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


def test_narrow_publishing_evidence_holds_no_app_or_fixture(tmp_path: Path) -> None:
    """A worker service, a project opting out of a shared GeneratePackageOnBuild, a
    fixture nuspec, a path built in the pack target, an IPack outside a Nuke build."""
    _write(
        tmp_path,
        {
            "Directory.Build.props": (
                "<Project><PropertyGroup><GeneratePackageOnBuild>true</GeneratePackageOnBuild>"
                "</PropertyGroup></Project>"
            ),
            "tests/fixtures/Fixture.nuspec": "<package><metadata><id>Fixture</id></metadata></package>",
            "build/build.cs": (
                "class Build : NukeBuild\n{\n    Target Pack => _ => _\n        .Executes(() =>\n        {\n"
                '            DotNetBuild(s => s.SetProjectFile("src/Built/Built.csproj"));\n'
                '            DotNetPack(s => s.SetProject("src/Lib/Lib.csproj"));\n'
                "        });\n}\n"
            ),
            "src/Handler.cs": "class Handler : IPack { }\n",
        },
    )
    _project(tmp_path, "src/Lib/Lib.csproj")
    _project(
        tmp_path, "src/Off/Off.csproj", "<GeneratePackageOnBuild>false</GeneratePackageOnBuild>"
    )
    (tmp_path / "src/Worker").mkdir(parents=True)
    (tmp_path / "src/Worker/Worker.csproj").write_text(
        '<Project Sdk="Microsoft.NET.Sdk.Worker"></Project>'
    )
    for name in ("Fixture", "Built"):
        _project(tmp_path, f"src/{name}/{name}.csproj", "<IsPackable>false</IsPackable>")
    _solution(tmp_path, "All.sln", "src\\Lib\\Lib.csproj", "src\\Built\\Built.csproj")
    held = _held(
        tmp_path,
        "src/Lib/Api.cs",
        "src/Off/Api.cs",
        "src/Worker/Api.cs",
        "src/Fixture/Api.cs",
        "src/Built/Api.cs",
    )
    assert held == [True, False, False, False, False]


def test_a_command_above_its_variables_takes_the_last_value_even_a_computed_one(
    tmp_path: Path,
) -> None:
    """A function defined above the assignments: the file's last value decides."""
    (tmp_path / "build.sh").write_text(
        'pack() {\n  dotnet pack "$SLN"\n}\nSLN=All.sln\nSLN=$(pick_solution)\npack\n'
    )
    _project(tmp_path, "src/Lib/Lib.csproj")
    _solution(tmp_path, "All.sln", "src\\Lib\\Lib.csproj")
    _solution(tmp_path, "Other.sln", "src\\Lib\\Lib.csproj")
    assert _held(tmp_path, "src/Lib/Api.cs") == [False]


def test_a_reassigned_variable_forgets_its_older_literal(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "build.sh": (
                "PROJECT=src/Internal/Internal.csproj\nPROJECT=$(choose_release_project)\n"
                'dotnet pack "$PROJECT"\n'
            ),
            "Single.nuspec": (
                "<package><metadata><id>Other</id></metadata><files>"
                "<file src='bin/Single.dll' target='lib/net8.0' /></files></package>"
            ),
        },
    )
    _project(tmp_path, "src/Internal/Internal.csproj")
    _project(tmp_path, "src/Single/Single.csproj")
    assert _held(tmp_path, "src/Internal/Api.cs", "src/Single/Api.cs") == [False, True]


def _releasing_build(root: Path, release: dict[str, str]) -> None:
    """A Gradle build whose modules apply only a convention plugin from outside the repository."""
    _write(
        root,
        {
            "settings.gradle": "include 'core', 'app', 'integration-tests/web'\n",
            "build.gradle": "plugins { id 'org.acme.parent' }\n",
            "core/build.gradle": "plugins { id 'org.acme.library' }\n",
            "core/src/main/java/org/acme/Core.java": "public class Core {}\n",
            "app/build.gradle": "plugins { id 'org.acme.library'\n id 'application' }\n",
            "integration-tests/web/build.gradle": "plugins { id 'org.acme.library' }\n",
            "fixture/settings.gradle": "",
            "fixture/lib/build.gradle": "plugins { id 'java-library' }\n",
            **release,
        },
    )


_RELEASED = (
    "core/src/main/java/org/acme/Core.java",
    "app/src/main/java/App.java",
    "integration-tests/web/src/main/java/W.java",
    "fixture/lib/src/main/java/F.java",
    "config/License.java",
)


def test_a_build_that_ci_releases_publishes_its_library_projects(tmp_path: Path) -> None:
    """The release is set up by a plugin from another repository, so CI running a
    publishing task stands in for each module's own build. Apps, tests, another
    build and the aggregating root are not library projects."""
    _releasing_build(
        tmp_path,
        {".github/workflows/release.yml": "    steps:\n      - run: ./gradlew publishToSonatype closeAndRelease\n"},
    )
    assert _demoted(tmp_path, "java", *_RELEASED) == [True, False, False, False, False]


@pytest.mark.parametrize(
    "files",
    [
        {
            ".circleci/config.yml": "jobs: {build: {steps: [{run: ./publish.sh}]}}\n",
            "publish.sh": "./gradlew -P deployUrl=$URL uploadArchives\n",
        },
        {
            ".github/actions/release/action.yml": "    - run: $GITHUB_ACTION_PATH/go.sh\n",
            ".github/actions/release/go.sh": "bash scripts/upload.sh\n",
            "scripts/upload.sh": "./gradlew publish\n",
        },
        {".travis.yml": "deploy:\n  provider: script\n  script: ./gradlew publish\n"},
        {"Jenkinsfile": "stage('Release') { steps { sh './gradlew build && ./gradlew publish' } }\n"},
    ],
    ids=["circleci-script", "composite-action-script-chain", "travis", "jenkins"],
)
def test_a_release_command_is_read_wherever_ci_keeps_it(tmp_path: Path, files: dict[str, str]) -> None:
    _releasing_build(tmp_path, files)
    assert _demoted(tmp_path, "java", *_RELEASED[:2]) == [True, False]


_ENV_COMMAND = 'echo "MVN=./mvnw --settings s.xml clean deploy -Dgpg.skip" >> "${GITHUB_ENV}"\n'
_ENV_RUN = "run: ${MVN} -B\n"


@pytest.mark.parametrize(
    ("line", "released"),
    [
        ("./mvnw -B -DskipTests deploy", True),
        ("sh 'mvn clean && mvn release:prepare release:perform'", True),
        ("sh 'echo starting && mvn deploy'", True),
        ('run: "mvn -B deploy"', True),
        (_ENV_COMMAND + _ENV_RUN, True),
        (_ENV_COMMAND, False),
        (_ENV_COMMAND.replace("GITHUB_ENV", "NOTES") + _ENV_RUN, False),
        ("sh 'mvn verify && echo mvn deploy'", False),
        ("stage('Run mvn deploy') { sh 'mvn verify' }", False),
        ("mvn verify", False),
        ("sh 'mvn package && cdk deploy'", False),
        ("mvn package heroku:deploy", False),
        ("mvn deploy -Dmaven.deploy.skip=true", False),
        ("mvn -f tools/pom.xml deploy", False),
        ("mvn deploy -pl tools", False),
        ("mvn deploy -rf :tools", False),
        ("mvn deploy --resume-from=:tools", False),
        ("mvn deploy -D maven.deploy.skip=true", False),
        ('mvn -P "release, deploy" deploy', True),
        ('echo start && bash -c "mvn deploy"', True),
        ('bash -c "mvn verify" && echo sh "mvn deploy"', False),
        ('mvn deploy "-Dmaven.deploy.skip=true"', False),
        ("mvn -P deploy verify", False),
        ('mvn verify -Dmsg="do not deploy yet"', False),
    ],
)
def test_a_maven_build_that_ci_deploys_publishes_its_libraries(
    tmp_path: Path, line: str, released: bool
) -> None:
    """Its poms only name a parent from elsewhere, which holds the repository to deploy to."""
    parent = "<parent><artifactId>acme-build</artifactId></parent>"
    _write(
        tmp_path,
        {
            "pom.xml": f"<project>{parent}<artifactId>root</artifactId><packaging>pom</packaging>"
            "<modules><module>lib</module><module>off</module></modules></project>",
            "lib/pom.xml": "<project><artifactId>lib</artifactId></project>",
            "tools/helper/pom.xml": "<project><artifactId>helper</artifactId></project>",
            "off/pom.xml": f"<project><artifactId>off</artifactId>{_property('true')}</project>",
            "Jenkinsfile": line + "\n",
        },
    )
    sources = [f"{module}/src/main/java/A.java" for module in ("lib", "off", "tools/helper")]
    assert _demoted(tmp_path, "java", *sources) == [released, False, False]


@pytest.mark.parametrize(
    "line",
    ["env CHECK='gradle test' ./gradlew publish", "./gradlew build && ./gradlew publish"],
)
def test_a_quoted_word_beside_a_publish_task_hides_nothing(tmp_path: Path, line: str) -> None:
    _releasing_build(tmp_path, {".github/workflows/ci.yml": f"      - run: {line}\n"})
    assert _demoted(tmp_path, "java", _RELEASED[0]) == [True]


def test_a_script_no_pipeline_runs_releases_nothing(tmp_path: Path) -> None:
    _releasing_build(
        tmp_path,
        {
            ".circleci/config.yml": (
                "      - run: echo ./publish.sh\n      # - run: ./publish.sh\n"
                "      - run: shellcheck publish.sh\n      - run: chmod +x ./publish.sh\n"
            ),
            ".github/workflows/ci.yml": "on: {push: {paths-ignore: [publish.sh]}}\npaths:\n  - publish.sh\n",
            "publish.sh": "./gradlew publish\n",
        },
    )
    assert _demoted(tmp_path, "java", _RELEASED[0]) == [False]


def test_an_action_runs_the_script_of_its_own_folder_only(tmp_path: Path) -> None:
    _releasing_build(
        tmp_path,
        {
            ".github/actions/check/action.yml": "    - run: ${{ github.action_path }}/go.sh\n",
            ".github/actions/check/go.sh": "./gradlew check\n",
            "go.sh": "./gradlew publish\n",
        },
    )
    assert _demoted(tmp_path, "java", _RELEASED[0]) == [False]


def test_installing_locally_or_printing_a_publish_task_releases_nothing(tmp_path: Path) -> None:
    _releasing_build(
        tmp_path,
        {
            ".github/workflows/ci.yml": (
                "    steps:\n      - name: ./gradlew publish\n"
                "        run: ./gradlew build publishToMavenLocal\n      - run: echo ./gradlew publish\n"
                "      - run: ./gradlew build -x publish publishMavenPublicationToMavenLocal\n"
                "      - run: ./gradlew :client:publish\n"
                "      - run: ./gradlew publish -x publish\n"
                "      - run: ./gradlew --dry-run publish\n"
                "      - run: ./gradlew -p tools publish\n"
                "      - run: ./gradlew build # publish\n"
                "      - uses: gradle/actions/setup-gradle@v4 # publish\n"
            )
        },
    )
    assert _demoted(tmp_path, "java", *_RELEASED) == [False] * len(_RELEASED)


def test_a_release_plugin_in_the_build_logic_releases_the_build(tmp_path: Path) -> None:
    """By version catalog alias, by coordinate, or the signing plugin; a commented-out one does not count."""
    for build_logic, released in (
        ("dependencies { implementation libs.io.github.gradle.nexus.publish.plugin }\n", True),
        ('dependencies { implementation("com.vanniktech:gradle-maven-publish-plugin:0.30.0") }\n', True),
        ("plugins { id 'signing' }\n", True),
        ("// implementation libs.io.github.gradle.nexus.publish.plugin\n", False),
        ("repositories { maven { url 'https://nexus-staging.example.com/repo' } }\n", False),
    ):
        root = tmp_path / str(len(list(tmp_path.iterdir())))
        _releasing_build(root, {"buildSrc/build.gradle": build_logic})
        assert _demoted(root, "java", _RELEASED[0]) == [released]


def test_an_app_that_signs_its_own_jar_releases_no_sibling(tmp_path: Path) -> None:
    """A module's own script, or a build the root settings never composes in, is
    not the build's release setup; an included build's is."""
    _releasing_build(
        tmp_path,
        {
            "app/build.gradle": "plugins { id 'application'\n id 'signing' }\n",
            "tools/settings.gradle.kts": "",
            "tools/build.gradle.kts": "plugins {\n    signing\n}\n",
        },
    )
    assert _demoted(tmp_path, "java", _RELEASED[0]) == [False]
    _write(tmp_path, {"settings.gradle": "includeBuild('tools')\ninclude 'core', 'app'\n"})
    assert _demoted(tmp_path, "java", _RELEASED[0]) == [True]


def _app_reasons(root: Path, *paths: str) -> list[str | None]:
    """The reason each finding is for review because its application is published, or None."""
    findings = [_export(p, "Thing") for p in paths]
    for finding in findings:
        finding.confidence, finding.safe_to_delete = 1.0, True
    demote_published_api(findings, dict.fromkeys(paths, "java"), BuildFacts(repo_root=root))
    for finding in findings:
        held = (DOUBT_CONFIDENCE[Doubt.PUBLISHED_APP], False)
        assert (finding.confidence, finding.safe_to_delete) == (held if finding.evidence else (1.0, True))
        assert finding.confidence >= LIST_FLOOR
    return [f.evidence[0] if f.evidence else None for f in findings]


def test_a_gradle_application_that_publishes_its_jar_is_listed_for_review(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "build.gradle": "",
            "own/build.gradle": "plugins { id 'application'\n id 'maven-publish' }\n",
            "boot/build.gradle.kts": 'plugins { id("org.springframework.boot")\n id("acme.published") }\n',
            "buildSrc/src/main/groovy/acme.published.gradle": "plugins { id 'maven-publish' }\n",
            "plain/build.gradle": "plugins { id 'application' }\n",
            "site/build.gradle": "plugins { id 'war'\n id 'maven-publish' }\n",
        },
    )
    own, boot, plain, site = _app_reasons(
        tmp_path, *(f"{m}/src/main/java/A.java" for m in ("own", "boot", "plain", "site"))
    )
    assert own == (
        "The build publishes this module ('own'): check that no other project uses it"
    )
    assert boot is not None and "'boot'" in boot
    assert plain is None and site is None


def test_a_maven_application_that_deploys_its_jar_is_listed_for_review(tmp_path: Path) -> None:
    boot = f"<artifactId>app</artifactId>{_build('', 'spring-boot-maven-plugin')}"
    _write(
        tmp_path,
        {
            "pom.xml": "<project><artifactId>root</artifactId><packaging>pom</packaging>"
            "<distributionManagement></distributionManagement></project>",
            "app/pom.xml": f"<project>{boot}</project>",
            "off/pom.xml": f"<project>{boot}{_property('true')}</project>",
            "web/pom.xml": f"<project>{boot}<packaging>war</packaging></project>",
            "local/pom.xml": f"<project>{boot}{_profile(_property('true'))}</project>",
        },
    )
    app, off, web, local = _app_reasons(
        tmp_path, *(f"{m}/src/main/java/A.java" for m in ("app", "off", "web", "local"))
    )
    assert app is not None and "'app'" in app
    assert off is None and web is None
    # Skipped only in a profile, so the plain build deploys it.
    assert local is not None


def test_a_releasing_build_never_holds_its_apps(tmp_path: Path) -> None:
    """Spring Boot by catalog alias, Ktor, or a script naming the class it runs."""
    _releasing_build(
        tmp_path,
        {
            ".github/workflows/release.yml": "      - run: ./gradlew publish\n",
            "boot/build.gradle.kts": "plugins { alias(libs.plugins.spring.boot) }\n",
            "ktor/build.gradle.kts": 'plugins { id("io.ktor.plugin") }\n',
            "cli/build.gradle.kts": 'plugins { id("org.acme.library") }\nkotlin { mainClass.set("acme.Main") }\n',
        },
    )
    assert _demoted(
        tmp_path, "kotlin", _RELEASED[0], "boot/src/main/kotlin/A.kt", "ktor/src/main/kotlin/A.kt", "cli/src/main/kotlin/A.kt"
    ) == [True, False, False, False]


def test_a_repository_plugin_publish_task_releases_the_build(tmp_path: Path) -> None:
    _releasing_build(tmp_path, {".github/workflows/publish.yml": "      run: ./gradlew artifactoryPublish -Pkey=x\n"})
    assert _demoted(tmp_path, "java", _RELEASED[0]) == [True]


def test_a_single_project_build_that_releases_publishes_its_root(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "settings.gradle.kts": 'rootProject.name = "lib"\n',
            "build.gradle.kts": 'plugins { id("org.acme.library") }\n',
            "src/main/java/A.java": "public class A {}\n",
            ".github/workflows/release.yml": "      - run: ./gradlew publishToMavenCentral\n",
        },
    )
    assert _demoted(tmp_path, "java", "src/main/java/A.java") == [True]


def test_a_project_script_named_for_the_project_is_its_build_file(tmp_path: Path) -> None:
    """Settings may point a project at ``<name>.gradle`` with ``buildFileName``. A folder
    with two scripts, or with no sources, holds no project of its own."""
    _write(
        tmp_path,
        {
            "settings.gradle": "rootProject.name = 'acme'\n",
            "web/acme-web.gradle": "plugins { id 'maven-publish' }\n",
            "web/src/main/java/A.java": "public class A {}\n",
            "two/one.gradle": "plugins { id 'maven-publish' }\n",
            "two/other.gradle": "plugins { id 'java' }\n",
            "two/src/main/java/B.java": "public class B {}\n",
            "gradle/publish.gradle": "apply plugin: 'maven-publish'\n",
        },
    )
    facts = BuildFacts(repo_root=tmp_path)
    assert _demoted(tmp_path, "java", "web/src/main/java/A.java", "two/src/main/java/B.java") == [True, False]
    assert jvm_published(facts)["web"] == "acme-web"
    assert "gradle" not in jvm_published(facts)


def test_a_type_its_library_marks_internal_stays_reported(tmp_path: Path) -> None:
    """It ships in the jar, but the library tells its users not to touch it. Jenkins'
    NoExternalUse marks the extensions Jenkins loads itself, so it is no such mark."""
    sources = "src/main/java/org/acme"
    _write(
        tmp_path,
        {
            "pom.xml": "<project><artifactId>lib</artifactId><distributionManagement></distributionManagement></project>",
            f"{sources}/Hidden.java": "package org.acme;\nimport a.Internal;\n/** {@link X} */\n@Internal\npublic final class Hidden {}\n",
            f"{sources}/Guarded.java": "package org.acme;\n@API(status = INTERNAL, since = \"1.0\")\npublic class Guarded {}\n",
            f"{sources}/Marked.java": "package org.acme;\n@ApiStatus.Internal @Deprecated\npublic interface Marked {}\n",
            f"{sources}/Jenkins.java": "package org.acme;\n@Restricted(NoExternalUse.class)\npublic class Jenkins {}\n",
            f"{sources}/Shipped.java": "package org.acme;\n// @Internal\n@Experimental\npublic class Shipped {}\n",
            f"{sources}/Holder.java": "package org.acme;\n@Internal\nclass Helper {}\npublic class Holder {}\n",
            f"{sources}/Kept.java": "package org.acme\nimport a.Internal\n@Internal fun helper() = 1\nclass Kept\n",
            f"{sources}/Plugin.java": (
                'package org.acme;\n@API(status = INTERNAL, consumers = {"org.acme.spi"})\npublic class Plugin {}\n'
            ),
            f"{sources}/Fun.java": "package org.acme\n@Internal\nfun interface Fun\n",
            f"{sources}/Quoted.java": (
                'package org.acme;\n@SuppressWarnings("@Internal") @API(status = STABLE, since = "INTERNAL")\n'
                "public class Quoted {}\n"
            ),
        },
    )
    findings = [
        _export(f"{sources}/{name}.java", name)
        for name in ("Hidden", "Guarded", "Marked", "Jenkins", "Shipped", "Holder", "Kept", "Plugin", "Fun", "Quoted")
    ]
    findings.append(_export(f"{sources}/Hidden.java", None))
    findings[-1].kind = DeadCodeKind.UNREACHABLE_FILE
    demote_published_api(findings, {f.file_path: "java" for f in findings}, BuildFacts(repo_root=tmp_path))
    assert [f.confidence == PUBLISHED_API_CONFIDENCE for f in findings] == [
        False, False, False, True, True, True, True, False, False, True, False,
    ]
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


def test_a_cake_dotnet_core_pack_call_packs_the_project_it_names(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "build.cake": (
                'Task("Pack").Does(() => {\n'
                '    DotNetCoreBuild("./src/Other/Other.csproj");\n'
                '    DotNetCorePack("./src/Lib/Lib.csproj", settings);\n});\n'
            )
        },
    )
    _project(tmp_path, "src/Lib/Lib.csproj")
    _project(tmp_path, "src/Other/Other.csproj")
    assert _held(tmp_path, "src/Lib/Api.cs", "src/Other/Api.cs") == [True, False]


def test_a_project_that_puts_a_file_into_its_package_ships(tmp_path: Path) -> None:
    project = tmp_path / "src/Lib/Lib.csproj"
    _project(tmp_path, "src/Lib/Lib.csproj")
    assert _held(tmp_path, "src/Lib/Api.cs") == [False]
    item = '<ItemGroup><None Include="icon.png" Pack="true" PackagePath="\\" /></ItemGroup></Project>'
    project.write_text(project.read_text(encoding="utf-8").replace("</Project>", item), encoding="utf-8")
    assert _held(tmp_path, "src/Lib/Api.cs") == [True]
