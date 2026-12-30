"""The ecosystem table: package-name edges for npm, composer and Python."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repowise.core.workspace.config import ManualContractLink
from repowise.core.workspace.contracts import _build_manual_links
from repowise.core.workspace.cross_repo import CrossRepoOverlay
from repowise.core.workspace.manifests import detect_package_dependencies
from repowise.core.workspace.system_graph import build_system_graph


def _json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _deps(repos: dict[str, Path]) -> list[tuple[str, str, str, str, str]]:
    return [
        (d.source_repo, d.target_repo, d.source_manifest, d.kind, d.target_package)
        for d in detect_package_dependencies(repos)
    ]


class TestNpmNames:
    def test_dependency_on_a_sibling_workspace_member(self, tmp_path: Path) -> None:
        lib, web = tmp_path / "lib", tmp_path / "web"
        _json(lib / "package.json", {"name": "lib-root", "workspaces": ["packages/*"]})
        _json(lib / "packages" / "ui" / "package.json", {"name": "@acme/ui"})
        _json(web / "package.json", {"dependencies": {"@acme/ui": "^1.0.0", "react": "^18"}})

        deps = detect_package_dependencies({"lib": lib, "web": web})

        assert [(d.source_repo, d.target_repo, d.kind, d.target_package) for d in deps] == [
            ("web", "lib", "npm_package", "@acme/ui")
        ]
        assert deps[0].target_manifest == "packages/ui/package.json"
        assert deps[0].requested_version == "^1.0.0"

    def test_non_member_copies_publish_nothing(self, tmp_path: Path) -> None:
        # A vendored compiled copy and a fixture are not packages the repo ships.
        lib, web = tmp_path / "lib", tmp_path / "web"
        _json(lib / "package.json", {"name": "lib-root"})
        _json(lib / "src" / "compiled" / "semver" / "package.json", {"name": "semver"})
        _json(lib / "test" / "fixtures" / "app" / "package.json", {"name": "fixture-app"})
        _json(web / "package.json", {"dependencies": {"semver": "^7", "fixture-app": "1"}})
        assert _deps({"lib": lib, "web": web}) == []

    def test_a_name_two_repos_publish_links_neither(self, tmp_path: Path) -> None:
        a, b, web = tmp_path / "a", tmp_path / "b", tmp_path / "web"
        _json(a / "package.json", {"name": "shared"})
        _json(b / "package.json", {"name": "shared"})
        _json(web / "package.json", {"dependencies": {"shared": "^1"}})
        assert _deps({"a": a, "b": b, "web": web}) == []

    def test_pnpm_members_publish_their_names(self, tmp_path: Path) -> None:
        lib, web = tmp_path / "lib", tmp_path / "web"
        (lib / "pnpm-workspace.yaml").parent.mkdir(parents=True)
        (lib / "pnpm-workspace.yaml").write_text("packages:\n  - libs/*\n", encoding="utf-8")
        _json(lib / "package.json", {"name": "lib-root"})
        _json(lib / "libs" / "money" / "package.json", {"name": "@acme/money"})
        _json(web / "package.json", {"devDependencies": {"@acme/money": "^1"}})
        assert _deps({"lib": lib, "web": web}) == [
            ("web", "lib", "package.json", "npm_package", "@acme/money")
        ]

    def test_a_member_outside_the_repo_is_the_siblings_not_ours(self, tmp_path: Path) -> None:
        shared, app, web = tmp_path / "shared", tmp_path / "app", tmp_path / "web"
        _json(shared / "package.json", {"name": "shared", "dependencies": {"left-pad": "1"}})
        _json(app / "package.json", {"name": "app", "workspaces": ["../shared"]})
        _json(web / "package.json", {"dependencies": {"shared": "^1"}})
        deps = _deps({"shared": shared, "app": app, "web": web})
        assert ("web", "shared", "package.json", "npm_package", "shared") in deps
        assert all(source != "app" or kind == "npm_workspace" for source, _t, _m, kind, _p in deps)

    def test_workspace_protocol_is_never_a_sibling(self, tmp_path: Path) -> None:
        lib, web = tmp_path / "lib", tmp_path / "web"
        _json(lib / "package.json", {"name": "@acme/ui"})
        _json(web / "package.json", {"dependencies": {"@acme/ui": "workspace:*"}})
        assert _deps({"lib": lib, "web": web}) == []

    def test_file_path_from_a_workspace_member_resolves_from_its_own_dir(
        self, tmp_path: Path
    ) -> None:
        lib, web = tmp_path / "lib", tmp_path / "web"
        _json(lib / "package.json", {"name": "lib"})
        _json(web / "package.json", {"workspaces": ["apps/*"]})
        _json(
            web / "apps" / "site" / "package.json",
            {"name": "site", "dependencies": {"x": "file:../../../lib"}},
        )
        assert _deps({"lib": lib, "web": web}) == [
            ("web", "lib", "apps/site/package.json", "npm_local_path", "")
        ]


class TestComposer:
    def test_require_of_a_sibling_package_name(self, tmp_path: Path) -> None:
        core, api = tmp_path / "core", tmp_path / "api"
        _json(core / "composer.json", {"name": "acme/core"})
        _json(api / "composer.json", {"require": {"php": "^8.2", "acme/core": "^2.0"}})
        assert _deps({"core": core, "api": api}) == [
            ("api", "core", "composer.json", "composer_package", "acme/core")
        ]

    def test_path_repository_into_a_sibling(self, tmp_path: Path) -> None:
        core, api = tmp_path / "core", tmp_path / "api"
        _json(core / "packages" / "money" / "composer.json", {"name": "acme/money"})
        _json(
            api / "composer.json",
            {"repositories": [{"type": "path", "url": "../core/packages/money"}]},
        )
        assert _deps({"core": core, "api": api}) == [
            ("api", "core", "composer.json", "composer_path", "")
        ]

    def test_a_name_two_repos_publish_links_neither(self, tmp_path: Path) -> None:
        a, b, api = tmp_path / "a", tmp_path / "b", tmp_path / "api"
        _json(a / "composer.json", {"name": "acme/core"})
        _json(b / "composer.json", {"name": "acme/core"})
        _json(api / "composer.json", {"require-dev": {"acme/core": "*"}})
        assert _deps({"a": a, "b": b, "api": api}) == []

    def test_path_repository_inside_the_own_repo_is_not_an_edge(self, tmp_path: Path) -> None:
        core, api = tmp_path / "core", tmp_path / "api"
        _json(core / "composer.json", {"name": "acme/core"})
        _json(api / "packages" / "money" / "composer.json", {"name": "acme/money"})
        _json(api / "composer.json", {"repositories": [{"type": "path", "url": "packages/money"}]})
        assert _deps({"core": core, "api": api}) == []

    def test_nested_package_names_count_but_fixtures_do_not(self, tmp_path: Path) -> None:
        core, api = tmp_path / "core", tmp_path / "api"
        _json(core / "src" / "Money" / "composer.json", {"name": "acme/money"})
        _json(core / "tests" / "fixtures" / "composer.json", {"name": "acme/fixture"})
        _json(api / "composer.json", {"require": {"acme/money": "*", "acme/fixture": "*"}})
        assert _deps({"core": core, "api": api}) == [
            ("api", "core", "composer.json", "composer_package", "acme/money")
        ]


def _text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class TestCMakePaths:
    def test_sibling_is_one_manifest_edge_alongside_manual_links(self, tmp_path: Path) -> None:
        server, shared = tmp_path / "server", tmp_path / "shared"
        _text(shared / "CMakeLists.txt", "")
        _text(
            server / "CMakeLists.txt",
            "add_subdirectory(../shared shared-build)\n"
            'add_subdirectory("../shared" another-build)\n',
        )
        deps = detect_package_dependencies({"server": server, "shared": shared})
        overlay = CrossRepoOverlay(package_deps=deps)
        [edge] = build_system_graph([], [], overlay, {}).edges
        assert (edge.source, edge.target, edge.kind) == ("server", "shared", "package")
        assert (edge.weight, edge.match_type, edge.strategy) == (1, "exact", "manifest")
        assert edge.contract_refs == ["cmake_path:CMakeLists.txt"]

        links = _build_manual_links([
            ManualContractLink("server", "shared", "package", "package::shared")
        ])
        [combined] = build_system_graph([], links, overlay, {}).edges
        assert (combined.weight, combined.strategy) == (2, "manual")
        assert set(combined.contract_refs) == {"cmake_path:CMakeLists.txt", "package::shared"}

    def test_nested_sources_resolve_from_the_declaring_directory(self, tmp_path: Path) -> None:
        app, lib, old = tmp_path / "app", tmp_path / "shared lib", tmp_path / "shared"
        (lib / "src").mkdir(parents=True)
        old.mkdir()
        _text(
            app / "sub/CMakeLists.txt",
            'AdD_SubDirectory(\n  "../../shared lib/src" # source\n  ../../shared\n)\n',
        )
        assert _deps({"old": old, "consumer": app, "library": lib}) == [
            ("consumer", "library", "sub/CMakeLists.txt", "cmake_path", "")
        ]

    @pytest.mark.parametrize("command", [
        'add_subdirectory("${CMAKE_CURRENT_SOURCE_DIR}/../../shared" out)',
        'FetchContent_Declare(lib\n SOURCE_DIR "${CMAKE_CURRENT_SOURCE_DIR}/../../shared")',
    ])
    def test_explicit_current_source_directory(self, tmp_path: Path, command: str) -> None:
        app, shared = tmp_path / "app", tmp_path / "shared"
        shared.mkdir()
        _text(app / "sub/CMakeLists.txt", command)
        assert _deps({"app": app, "lib": shared}) == [
            ("app", "lib", "sub/CMakeLists.txt", "cmake_path", "")
        ]

    @pytest.mark.parametrize("text", [
        "add_subdirectory(local ../shared)",
        "add_subdirectory(../shared-old out)",
        "add_subdirectory(../shared/missing out)",
        "# add_subdirectory(../shared out)",
        "#[=[\nadd_subdirectory(../shared out)\n]=]",
        'message("add_subdirectory(../shared out)")',
        "message([[)\nadd_subdirectory(../shared out)\n]])",
        "add_subdirectory(${UNKNOWN}/../../shared out)",
        "add_subdirectory($<CONFIG>/../../shared out)",
        "if(OFF)\nadd_subdirectory(../shared out)\nendif()",
        "macro(unused)\nadd_subdirectory(../shared out)\nendmacro()",
        "return()\nadd_subdirectory(../shared out)",
        "add_subdirectory(../shared out",
        "add_subdirectory(../shared out extra)",
        "add_subdirectory(../shared out))",
        "garbage ! add_subdirectory(../shared out)",
        'add_subdirectory("../shared"broken)',
        "FetchContent_Declare(shared SOURCE_DIR ../shared)",  # relative to the binary dir
        "FetchContent_Declare(shared URL https://example.org/shared.tar.gz)",
        "FetchContent_Declare(lib GIT_REPOSITORY https://example.org/lib "
        "SOURCE_DIR ${CMAKE_CURRENT_SOURCE_DIR}/../shared)",
        "FetchContent_Declare(lib URL https://example.org/lib)\n"
        "FetchContent_Declare(LIB SOURCE_DIR ${CMAKE_CURRENT_SOURCE_DIR}/../shared)",
    ])
    def test_no_guessed_edges(self, tmp_path: Path, text: str) -> None:
        app, shared = tmp_path / "app", tmp_path / "shared"
        shared.mkdir()
        (tmp_path / "shared-old").mkdir()
        (app / "local").mkdir(parents=True)
        _text(app / "CMakeLists.txt", text)
        assert _deps({"app": app, "shared": shared}) == []

    def test_conditional_first_declaration_only_shadows_the_same_name(self, tmp_path: Path) -> None:
        app, shared, other = tmp_path / "app", tmp_path / "shared", tmp_path / "other"
        shared.mkdir()
        other.mkdir()
        _text(
            app / "CMakeLists.txt",
            "if(USE_REMOTE)\n"
            "  FetchContent_Declare(lib URL https://example.org/lib)\n"
            "endif()\n"
            "FetchContent_Declare(LIB SOURCE_DIR ${CMAKE_CURRENT_SOURCE_DIR}/../shared)\n"
            "FetchContent_Declare(other SOURCE_DIR ${CMAKE_CURRENT_SOURCE_DIR}/../other)\n",
        )
        assert _deps({"app": app, "shared": shared, "other": other}) == [
            ("app", "other", "CMakeLists.txt", "cmake_path", "")
        ]

    def test_missing_and_aliased_roots_are_not_targets(self, tmp_path: Path) -> None:
        app, shared = tmp_path / "app", tmp_path / "shared"
        _text(app / "CMakeLists.txt", "add_subdirectory(../shared out)")
        assert _deps({"app": app, "lib": shared}) == []
        shared.mkdir()
        assert _deps({"app": app, "lib": shared, "other": shared}) == []

    def test_selected_nested_repo_owns_its_manifest(self, tmp_path: Path) -> None:
        parent, app, lib = tmp_path / "parent", tmp_path / "parent/app", tmp_path / "lib"
        _text(app / "CMakeLists.txt", "add_subdirectory(../../lib out)")
        (parent / "CMakeLists.txt").write_bytes(b"\xffadd_subdirectory(../lib out)")
        lib.mkdir()
        assert _deps({"parent": parent, "app": app, "lib": lib}) == [
            ("app", "lib", "CMakeLists.txt", "cmake_path", "")
        ]

    def test_most_specific_targets_and_existing_path_edges(self, tmp_path: Path) -> None:
        app, libs = tmp_path / "app", tmp_path / "libs"
        shared = libs / "shared"
        shared.mkdir(parents=True)
        _text(app / "CMakeLists.txt", "add_subdirectory(../libs/shared out)")
        _json(app / "package.json", {"dependencies": {"lib": "file:../libs/shared"}})
        repos = {"libs": libs, "shared": shared, "app": app}
        assert _deps(repos) == [
            ("app", "shared", "CMakeLists.txt", "cmake_path", ""),
            ("app", "shared", "package.json", "npm_local_path", ""),
        ]
        assert _deps({**repos, "other": shared}) == [
            ("app", "shared", "package.json", "npm_local_path", "")
        ]

    def test_only_owned_manifests_and_real_targets(self, tmp_path: Path) -> None:
        app, shared, outside = tmp_path / "app", tmp_path / "shared", tmp_path / "outside"
        _text(outside / "CMakeLists.txt", "add_subdirectory(../shared out)")
        _text(app / "vendor/CMakeLists.txt", "add_subdirectory(../../shared out)")
        _text(app / "build/CMakeLists.txt", "add_subdirectory(../../shared out)")
        (app / "CMakeLists.txt").symlink_to(outside / "CMakeLists.txt")
        shared.mkdir()
        (shared / "escaped").symlink_to(outside, target_is_directory=True)
        _text(app / "src/CMakeLists.txt", "add_subdirectory(../../shared/escaped out)")
        assert _deps({"app": app, "shared": shared}) == []


class TestPythonNames:
    def test_pinned_dependency_on_a_sibling_distribution(self, tmp_path: Path) -> None:
        lib, api = tmp_path / "lib", tmp_path / "api"
        _text(lib / "pyproject.toml", '[project]\nname = "Acme.Core"\n')
        _text(
            api / "pyproject.toml",
            '[project]\nname = "api"\ndependencies = ["acme-core==1.2.0", "httpx>=0.27"]\n',
        )
        deps = detect_package_dependencies({"lib": lib, "api": api})
        assert [(d.source_repo, d.target_repo, d.kind, d.target_package) for d in deps] == [
            ("api", "lib", "pip_package", "acme-core")
        ]
        assert deps[0].target_manifest == "pyproject.toml"
        assert deps[0].requested_version == "==1.2.0"

    def test_uv_members_publish_and_every_dependency_table_is_read(self, tmp_path: Path) -> None:
        lib, api = tmp_path / "lib", tmp_path / "api"
        _text(
            lib / "pyproject.toml",
            '[project]\nname = "lib-root"\n[tool.uv.workspace]\nmembers = ["packages/*"]\n',
        )
        _text(lib / "packages" / "money" / "pyproject.toml", '[project]\nname = "acme_money"\n')
        _text(lib / "packages" / "tax" / "pyproject.toml", '[tool.poetry]\nname = "acme-tax"\n')
        _text(
            api / "pyproject.toml",
            '[project]\nname = "api"\n'
            '[project.optional-dependencies]\nbilling = ["Acme-Money[fast]>=2"]\n'
            '[tool.poetry.group.dev.dependencies]\nlib-root = "*"\n',
        )
        _text(api / "requirements-prod.txt", "acme.tax==3 ; python_version >= '3.11'\n")
        assert _deps({"lib": lib, "api": api}) == [
            ("api", "lib", "pyproject.toml", "pip_package", "acme-money"),
            ("api", "lib", "pyproject.toml", "pip_package", "lib-root"),
            ("api", "lib", "requirements-prod.txt", "pip_package", "acme-tax"),
        ]

    def test_non_member_projects_publish_nothing(self, tmp_path: Path) -> None:
        lib, api = tmp_path / "lib", tmp_path / "api"
        _text(lib / "pyproject.toml", '[project]\nname = "lib"\n')
        _text(lib / "tests" / "fixtures" / "pyproject.toml", '[project]\nname = "fixture-app"\n')
        _text(api / "requirements.txt", "fixture-app\n")
        assert _deps({"lib": lib, "api": api}) == []

    def test_a_name_two_repos_publish_links_neither(self, tmp_path: Path) -> None:
        a, b, api = tmp_path / "a", tmp_path / "b", tmp_path / "api"
        _text(a / "pyproject.toml", '[project]\nname = "shared"\n')
        _text(b / "pyproject.toml", '[project]\nname = "Shared"\n')
        _text(api / "requirements.txt", "shared\n")
        assert _deps({"a": a, "b": b, "api": api}) == []

    def test_a_requirements_only_repo_publishes_nothing(self, tmp_path: Path) -> None:
        svc, api = tmp_path / "svc", tmp_path / "api"
        _text(svc / "requirements.txt", "flask\n")
        _text(api / "requirements.txt", "svc\nflask\n")
        assert _deps({"svc": svc, "api": api}) == []

    def test_a_url_line_names_no_distribution(self, tmp_path: Path) -> None:
        git, api = tmp_path / "git", tmp_path / "api"
        _text(git / "pyproject.toml", '[project]\nname = "git"\n')
        _text(api / "requirements.txt", "git+https://example.com/lib.git#egg=lib\n")
        assert _deps({"git": git, "api": api}) == []

    def test_a_poetry_group_path_dependency_resolves_by_path(self, tmp_path: Path) -> None:
        lib, api = tmp_path / "lib", tmp_path / "api"
        _text(lib / "pyproject.toml", '[project]\nname = "lib"\n')
        _text(
            api / "pyproject.toml",
            '[tool.poetry]\nname = "api"\n'
            '[tool.poetry.group.dev.dependencies]\nlib = { path = "../lib", develop = true }\n',
        )
        assert _deps({"lib": lib, "api": api}) == [("api", "lib", "pyproject.toml", "pip_path", "")]

    def test_a_path_source_resolves_by_path_alone(self, tmp_path: Path) -> None:
        lib, api = tmp_path / "lib", tmp_path / "api"
        _text(lib / "pyproject.toml", '[project]\nname = "lib"\n')
        _text(
            api / "pyproject.toml",
            '[project]\nname = "api"\ndependencies = ["lib"]\n'
            '[tool.uv.sources]\nlib = { path = "../lib", editable = true }\n',
        )
        assert _deps({"lib": lib, "api": api}) == [("api", "lib", "pyproject.toml", "pip_path", "")]

    def test_an_editable_requirements_install_resolves_by_path(self, tmp_path: Path) -> None:
        lib, api = tmp_path / "lib", tmp_path / "api"
        _text(lib / "pyproject.toml", '[project]\nname = "lib"\n')
        _text(api / "requirements-dev.txt", "-e ../lib\n")
        assert _deps({"lib": lib, "api": api}) == [
            ("api", "lib", "requirements-dev.txt", "pip_path", "")
        ]

    def test_every_requirements_path_spelling_installs_the_sibling(self, tmp_path: Path) -> None:
        lib, api = tmp_path / "lib", tmp_path / "api"
        _text(lib / "pyproject.toml", '[project]\nname = "lib"\n')
        _text(api / "requirements.txt", "--editable=../lib\n\n# the extras too\n../lib[dev]\n")
        assert _deps({"lib": lib, "api": api}) == [("api", "lib", "requirements.txt", "pip_path", "")]

    @pytest.mark.parametrize(
        "line",
        [
            '../lib ; python_version >= "3.9"',
            '-e ../lib[dev]; sys_platform == "win32"',
            "../lib --config-settings=editable_mode=compat",
        ],
    )
    def test_what_follows_a_requirements_path_is_not_part_of_it(
        self, tmp_path: Path, line: str
    ) -> None:
        lib, api = tmp_path / "lib", tmp_path / "api"
        _text(lib / "pyproject.toml", '[project]\nname = "lib"\n')
        _text(api / "requirements.txt", line + "\n")
        assert _deps({"lib": lib, "api": api}) == [("api", "lib", "requirements.txt", "pip_path", "")]

    def test_a_utf16_requirements_file_installs_its_paths(self, tmp_path: Path) -> None:
        lib, api = tmp_path / "lib", tmp_path / "api"
        _text(lib / "pyproject.toml", '[project]\nname = "lib"\n')
        api.mkdir()
        (api / "requirements.txt").write_bytes("-e ../lib\n".encode("utf-16"))
        assert _deps({"lib": lib, "api": api}) == [("api", "lib", "requirements.txt", "pip_path", "")]

    def test_requirements_options_and_urls_install_no_path(self, tmp_path: Path) -> None:
        lib, api = tmp_path / "lib", tmp_path / "api"
        _text(lib / "pyproject.toml", '[project]\nname = "lib"\n')
        _text(
            api / "requirements.txt",
            "-r ../common.txt\n"
            "-c ../constraints.txt\n"
            "--index-url https://example.com/simple\n"
            "git+https://example.com/lib.git#egg=lib\n"
            "-e git+https://example.com/lib.git\n",
        )
        assert _deps({"lib": lib, "api": api}) == []

    def test_a_requirements_path_inside_the_same_repo_installs_nothing(
        self, tmp_path: Path
    ) -> None:
        lib, api = tmp_path / "lib", tmp_path / "api"
        _text(lib / "pyproject.toml", '[project]\nname = "lib"\n')
        _text(api / "pyproject.toml", '[project]\nname = "api"\n')
        _text(api / "tools" / "pyproject.toml", '[project]\nname = "tools"\n')
        _text(api / "requirements.txt", "-e ./tools\n")
        assert _deps({"lib": lib, "api": api}) == []

    def test_a_malformed_manifest_yields_nothing_from_it(self, tmp_path: Path) -> None:
        lib, api = tmp_path / "lib", tmp_path / "api"
        _text(lib / "pyproject.toml", '[project]\nname = "lib"\n')
        _text(api / "pyproject.toml", "[project\nname = ")
        _text(api / "requirements.txt", "lib\n")
        assert _deps({"lib": lib, "api": api}) == [
            ("api", "lib", "requirements.txt", "pip_package", "lib")
        ]
