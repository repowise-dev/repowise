"""A package a script, a pipeline or a project file works in is used, though nothing imports it."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer, DeadCodeKind
from repowise.core.analysis.dead_code.entered_folders import entered_folders
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.resolvers.dotnet.index import build_index

_WEB = {
    f"{name}/{file}": text
    for name in ("web", "lost")
    for file, text in {
        "package.json": f'{{"name": "{name}"}}',
        "src/index.ts": f"export const {name}Value = 1;\n",
    }.items()
}


def _zombies(root: Path, files: dict[str, str]) -> set[str]:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    parser, builder, parsed, sources = ASTParser(), GraphBuilder(root), {}, {}
    for info in FileTraverser(root).traverse():
        sources[info.path] = Path(info.abs_path).read_bytes()
        parsed[info.path] = parser.parse_file(info, sources[info.path])
        builder.add_file(parsed[info.path])
    analyzer = DeadCodeAnalyzer(
        builder.build(),
        parsed_files=parsed,
        repo_root=root,
        source_map=sources,
        dotnet_index=build_index(root),
    )
    report = analyzer.analyze({"min_confidence": 0.0})
    return {f.file_path for f in report.findings if f.kind is DeadCodeKind.ZOMBIE_PACKAGE}


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("build-app.sh", "#!/bin/sh\nset -e\ncd web && npm ci\n"),
        ("tools/build.ps1", 'Push-Location "..\\web"\n'),
        ("build.sh", 'echo Building && cd "$ROOT"/web && npm ci\n'),
        ("build.sh", "cd 'web' # the front end\n"),
        ("Dockerfile", 'FROM node\nCOPY "web" /app/\n'),
        ("Dockerfile", 'FROM node\nCOPY --chown=node ["web", "/app/"]\n'),
        ("build.sh", "cd -- web && npm ci\n"),
        ("build.sh", "pnpm --filter ./web build\n"),
        ("ci.sh", 'npm --prefix "$ROOT/web" run build\n'),
        ("Makefile", "web:\n\t$(MAKE) -C web all\n"),
        ("package.json", '{"scripts": {"build": "cd web && npm run build"}}'),
        (
            ".github/workflows/ci.yml",
            "jobs: {b: {steps: [{run: npm test, working-directory: web}]}}\n",
        ),
        ("azure-pipelines.yml", "  - script: npm test\n    workingDirectory: $(Build.SourcesDirectory)/web\n"),
        ("docker-compose.yml", "services:\n  web:\n    build:\n      context: ./web\n"),
        ("docker/Dockerfile", "FROM node\nCOPY --chown=node web/package.json web/src ./\n"),
        (
            "Plugin/Plugin.csproj",
            '<Project Sdk="Microsoft.NET.Sdk"><Target Name="Web">'
            '<Exec WorkingDirectory="$(MSBuildProjectDirectory)\\..\\web" Command="npm ci"/></Target></Project>',
        ),
    ],
)
def test_a_package_a_build_works_in_is_used(tmp_path: Path, path: str, text: str) -> None:
    assert _zombies(tmp_path, {**_WEB, path: text}) & {"web", "lost"} == {"lost"}


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("build.sh", "# cd web\necho 'now cd web'\ncd website\nabcd web\n"),
        ("build.sh", "true # cd web\ncd 'web client'\n"),
        ("web/build.sh", "cd ../web\n"),
        ("settings.yml", "context: web\nbuild: web\n"),
        ("pack.cmd", "copy web out\r\n"),
        ("settings.yml", "description: Run cd web to get started\n"),
        ("build.sh", "dotnet build -c web\ndotnet test --filter web\n"),
        ("package.json", '{"description": "Run cd web to get started"}'),
        ("tools/package.json", '{"scripts": {"build": "cd web && npm ci"}}'),
        ("Dockerfile", "FROM node AS web\nCOPY --from=web web ./\nCOPY src web\n"),
        ("package.json", '{"workspaces": ["web", "lost"]}'),
        ("README.md", "Run `cd web` first.\n"),
        ("Plugin/Plugin.csproj", '<Project Sdk="Microsoft.NET.Sdk"><!-- WorkingDirectory="..\\web" --></Project>'),
    ],
)
def test_a_package_that_is_only_named_stays_listed(tmp_path: Path, path: str, text: str) -> None:
    assert {"web", "lost"} <= _zombies(tmp_path, {**_WEB, path: text})


def test_a_dotnet_program_without_a_main_is_run(tmp_path: Path) -> None:
    """Top-level statements declare no ``Main``; the project says it builds a program."""

    def project(name: str, sdk: str, output: str = "") -> dict[str, str]:
        return {
            f"{name}/{name}.csproj": f'<Project Sdk="{sdk}"><PropertyGroup>{output}</PropertyGroup></Project>',
            f"{name}/Start.cs": f"var x = new {name}.Thing();\nSystem.Console.WriteLine(x);\n",
            f"{name}/Thing.cs": f"namespace {name};\npublic class Thing {{ }}\n",
        }

    found = _zombies(
        tmp_path,
        {
            **project("Site", "Microsoft.NET.Sdk.Web"),
            **project("Tool", "Microsoft.NET.Sdk", "<OutputType>Exe</OutputType>"),
            **project("Shelf", "Microsoft.NET.Sdk"),
        },
    )
    assert found == {"Shelf"}


@pytest.mark.parametrize(
    "text",
    [
        "[" * 120_000,
        "[]",
        '{"scripts": ["cd web"]}',
        '{"scripts": "cd web"}',
        '{"scripts": {"build": 5}}',
        '{"scripts": ',
    ],
    ids=["deep", "list", "scripts-list", "scripts-text", "number", "cut"],
)
def test_a_manifest_that_holds_no_scripts_enters_nothing(text: str) -> None:
    assert entered_folders([("tools/package.json", text), ("a.sh", "cd web\n")], {"web"}) == {"web"}


@pytest.mark.parametrize(
    ("command", "folders"),
    [
        ("npm run echo -- --workspace web", {"web"}),
        ("pnpm --filter ./api --filter ./web build", {"api", "web"}),
        ("pnpm --filter ./api exec dotnet test --filter web", {"api"}),
        ("pnpm --filter api build && dotnet test --filter web", {"api"}),
        ("pnpm exec dotnet test --filter web", set()),
        ("npm exec -- tool --workspace web", set()),
        ("npm exec --workspace web -- tsc", {"web"}),
        ("npm exec --workspace=web", {"web"}),
        ("npm exec --workspace=web; npm ci", {"web"}),
        ("npm exec --yes -- dotnet test --filter web", set()),
        ('echo "build && cd web && npm ci"', set()),
        ("echo 'npm --workspace web test'", set()),
        ('sh -c "echo start && cd web"', {"web"}),
        ('echo "start" && cd web', {"web"}),
        ("echo npm --workspace web", set()),
        ("echo done; npm --workspace web test", {"web"}),
        ("npm ci; tool --workspace web", set()),
    ],
)
def test_a_command_names_a_folder_only_where_it_works_in_it(command: str, folders: set[str]) -> None:
    assert entered_folders([("a.sh", command)], {"api", "web"}) == folders


def test_spaces_before_a_copy_from_another_stage_are_read_once() -> None:
    line = "COPY" + " " * 500_000 + "--from=builder /web /app"
    assert entered_folders([("Dockerfile", line)], {"web"}) == set()


@pytest.mark.timeout(60)
@pytest.mark.parametrize("unit", ["a", " ", "a ", "cd x ", "npm ", "npm --filter x y", " --filter x", "echo cd x ", 'echo "a ', "npm exec -a ", "exec -", "${{ ", "<!--", '"'])
def test_one_very_long_line_is_read_in_linear_time(unit: str) -> None:
    line = unit * (1_000_000 // len(unit))
    texts = [("a.csproj", line), ("ci.yml", line), ("Dockerfile", f"COPY {line}"), ("a.sh", "cd web")]
    assert entered_folders(texts, {"web"}) == {"web"}
