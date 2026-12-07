"""Coverage stacks: the command, prerequisites and report each unit of a repository needs.

Each directory under ``fixtures/coverage_stacks`` is a small repository: real
manifests plus ``tree.txt`` for paths whose content does not matter.
``expected.json`` holds, per case, the root stack the GitHub setup flow has
always produced for it.
"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path, PurePosixPath

import pytest

from repowise.core.build_units import BuildUnit, BuildUnitIndex
from repowise.core.test_runners import stacks
from repowise.core.test_runners.packages import quote_arg
from repowise.core.test_runners.stacks import detect_repo_stacks, detect_stacks, files_to_read

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "coverage_stacks"
EXPECTED = json.loads((FIXTURES / "expected.json").read_text(encoding="utf-8"))


def _listing(root: Path) -> list[str]:
    paths = [
        (Path(d) / name).relative_to(root).as_posix()
        for d, _, names in os.walk(root)
        for name in names
        if name != "tree.txt"
    ]
    tree = root / "tree.txt"
    if tree.is_file():
        paths += tree.read_text(encoding="utf-8").split()
    return sorted(paths)


def _load(case: str) -> tuple[list[str], dict[str, str]]:
    root = FIXTURES / case
    paths = _listing(root)
    files = {
        p: (root / p).read_text(encoding="utf-8")
        for p in files_to_read(paths)
        if (root / p).is_file()
    }
    return paths, files


def _write(root: Path, files: dict[str, str]) -> None:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")


@pytest.mark.parametrize("case", sorted(EXPECTED))
def test_the_root_stack_matches_every_stack_fixture(case):
    stack = detect_stacks(*_load(case))[0]
    want = EXPECTED[case]
    assert stack.root == ""
    assert (stack.language, stack.runner, stack.package_manager, stack.reports) == (
        want["language"],
        want["runner"],
        want["package_manager"],
        want["reports"],
    )
    assert (stack.test or None) == want["test"]


@pytest.mark.parametrize(
    "case, line, expected, reports",
    [
        ("python_pip", "pytest -q", "pytest -q --cov=app --cov-report=xml --cov-context=test", "coverage.xml"),
        ("python_pip", "pytest --cov=app", "pytest --cov=app --cov-report=xml --cov-context=test", "coverage.xml"),
        ("python_pip", "pytest --cov=app --cov-report=xml:out/cov.xml", None, "out/cov.xml"),
        ("python_pip", "pytest tests \\", "pytest --cov=app --cov-report=xml --cov-context=test tests \\", "coverage.xml"),
        ("python_uv_workspace", "uv run pytest -x && echo ok",
         "uv run --with pytest-cov pytest -x --cov=packages --cov-report=xml --cov-context=test && echo ok", "coverage.xml"),
        ("node_jest_npm", "npm test -- --ci", "npm test -- --ci --coverage --coverageReporters=lcov",
         "coverage/lcov.info"),
        ("node_jest_npm", "npx jest --ci", "npx jest --coverage --coverageReporters=lcov --ci", "coverage/lcov.info"),
        # pnpm reads ``pnpm test --flag`` as its own option and passes a ``--`` on to the script.
        ("node_vitest_pnpm", "pnpm test",
         "pnpm run test --coverage.enabled --coverage.reporter=lcov --coverage.reportOnFailure --coverage.reportsDirectory=coverage", "coverage/lcov.info"),
        ("node_vitest_pnpm", "pnpm test -- --ci",
         "pnpm run test --coverage.enabled --coverage.reporter=lcov --coverage.reportOnFailure --coverage.reportsDirectory=coverage -- --ci",
         "coverage/lcov.info"),
        ("node_mocha_yarn", "yarn test", "npx --yes c8 --reporter=lcov yarn test", "coverage/lcov.info"),
        ("go", "go test -race ./...", "go test -coverprofile=coverage.out -race ./...", "coverage.out"),
        ("go", "go test -coverprofile=c.out ./...", None, "c.out"),
        ("maven", "./mvnw -B verify", f"./mvnw {stacks.JACOCO}:prepare-agent -B verify {stacks.JACOCO}:report",
         "target/site/jacoco/jacoco.xml"),
        ("gradle_jacoco", "./gradlew build --scan",
         "./gradlew build jacocoTestReport --scan", "build/reports/jacoco/test/jacocoTestReport.xml"),
        ("rust", "cargo test --workspace", "cargo llvm-cov --lcov --output-path lcov.info --workspace", "lcov.info"),
        ("dotnet", "dotnet test -c Release",
         'dotnet test --collect:"XPlat Code Coverage" --results-directory coverage -c Release',
         "coverage/*/coverage.cobertura.xml"),
        ("php", "vendor/bin/phpunit", "vendor/bin/phpunit --coverage-clover clover.xml", "clover.xml"),
        ("ruby_cobertura", "bundle exec rake test", None, "coverage/coverage.xml"),
    ],
)
def test_coverage_is_added_to_a_test_command(case, line, expected, reports):
    edit = detect_stacks(*_load(case))[0].edit(line)
    assert (edit.text, edit.reports) == (expected or line, reports)


@pytest.mark.parametrize(
    "case, line",
    [
        ("node_jest_npm", "npm test --workspaces"),  # a monorepo run
        ("maven", "mvn -B verify \\"),  # the report goal would land on the next line
        ("gradle_plain", "./gradlew test"),  # no JaCoCo plugin to call
        ("gradle_jacoco", "./gradlew build -x test"),
    ],
)
def test_commands_it_will_not_guess_at(case, line):
    assert detect_stacks(*_load(case))[0].edit(line) is None


def test_tools_that_need_an_install_say_so():
    poetry = detect_stacks(*_load("python_poetry"))[0]
    assert poetry.edit("poetry run pytest").prepare == ("- run: poetry run pip install pytest-cov",)
    vitest = detect_stacks(*_load("node_vitest_pnpm"))[0]
    assert vitest.prepare == ('- run: pnpm add -D "@vitest/coverage-v8@^2.1.0"',)
    assert vitest.requires == ("pnpm install --frozen-lockfile", 'pnpm add -D "@vitest/coverage-v8@^2.1.0"')
    rust = detect_stacks(*_load("rust"))[0]
    assert rust.edit("cargo test").prepare == ("- uses: taiki-e/install-action@cargo-llvm-cov",)
    assert rust.requires == ("cargo install cargo-llvm-cov",)


@pytest.mark.parametrize(
    ("case", "install"),
    [
        ("python_pip", "python -m pip install -r requirements-dev.txt -r requirements.txt pytest pytest-cov"),
        ("python_hatch", "hatch run python -m pip install pytest pytest-cov"),
    ],
)
def test_a_workstation_installs_what_the_ci_setup_installs(case, install):
    """pip and hatch install pytest-cov in their CI setup lines, which a workstation never runs."""
    python = detect_stacks(*_load(case))[0]
    assert python.requires[-1] == install
    assert python.to_dict()["prerequisites"][-1] == install


_PROJECT = '[project]\nname = "pkg"\nversion = "0"\n'


@pytest.mark.parametrize(
    ("files", "install"),
    [
        # A flat package with a dev requirements file: the project and the file, not the docs one.
        ({"pyproject.toml": _PROJECT, "requirements-dev.txt": "pytest-httpbin\n", "requirements-docs.txt": "sphinx\n"},
         "-e . -r requirements-dev.txt pytest pytest-cov"),
        ({"setup.py": "", "requirements-py3-dev.txt": "x\n", "requirements-unit-tests.txt": "y\n"},
         "-e . -r requirements-py3-dev.txt -r requirements-unit-tests.txt pytest pytest-cov"),
        # "requirements" after the dev or test word; a docs file stays out either way.
        ({"setup.py": "", "dev-requirements.txt": "x\n", "test-requirements.txt": "y\n", "docs-requirements.txt": "z\n"},
         "-e . -r dev-requirements.txt -r test-requirements.txt pytest pytest-cov"),
        # setup.cfg extras: the test extra over dev.
        ({"setup.py": "from setuptools import setup\nsetup()\n",
          "setup.cfg": "[metadata]\nname = pkg\n\n[options.extras_require]\ndev =\n    flake8\ntest =\n    pytest\n"},
         '-e ".[test]" pytest pytest-cov'),
        # pyproject extras; a dependency group is not an extra pip can name.
        ({"pyproject.toml": _PROJECT + '[project.optional-dependencies]\ndev = ["pytest"]\n'
                                       '[dependency-groups]\ntest = ["pytest"]\n'},
         '-e ".[dev]" pytest pytest-cov'),
        # A pyproject that only configures tools, over a flat tree, is not planned as an install.
        ({"pyproject.toml": "[tool.ruff]\nline-length = 100\n", "requirements.txt": "flask\n"},
         "-r requirements.txt pytest pytest-cov"),
        # It still builds a src layout, or setup.cfg's metadata, through setuptools.
        ({"pyproject.toml": "[tool.ruff]\nline-length = 100\n", "src/lib/__init__.py": ""},
         "-e . pytest pytest-cov"),
        ({"pyproject.toml": "[tool.ruff]\n",
          "setup.cfg": "[metadata]\nname = pkg\n[options.extras_require]\ntest =\n    pytest\n"},
         '-e ".[test]" pytest pytest-cov'),
        # pip refuses a setup.cfg with neither setup.py nor pyproject.toml.
        ({"setup.cfg": "[metadata]\nname = pkg\n", "src/lib/__init__.py": "", "requirements-dev.txt": "x\n"},
         "-r requirements-dev.txt pytest pytest-cov"),
        # Test requirements in a requirements/ directory.
        ({"setup.py": "", "requirements/test.txt": "pytest\n", "requirements/docs.txt": "sphinx\n"},
         "-e . -r requirements/test.txt pytest pytest-cov"),
    ],
)
def test_a_pip_unit_installs_the_project_and_its_test_dependencies(files, install):
    paths = sorted([*files, "pkg/__init__.py", "tests/test_pkg.py"])
    (stack,) = detect_stacks(paths, {p: files[p] for p in files_to_read(paths) if p in files})
    assert stack.to_dict()["prerequisites"] == [f"python -m pip install {install}"]
    assert f"- run: pip install {install}   # adjust to your install" in stack.setup


def test_a_uv_test_group_is_synced_and_integration_tests_are_left_out():
    paths = sorted([
        "pyproject.toml", "uv.lock", "langchain_core/__init__.py",
        "tests/unit_tests/test_a.py", "tests/integration_tests/test_b.py",
    ])
    pyproject = _PROJECT + '[dependency-groups]\nlint = ["ruff"]\ntest = ["pytest"]\n'
    (stack,) = detect_stacks(paths, {"pyproject.toml": pyproject})
    assert stack.test == (
        "uv run --with pytest-cov --group test pytest tests/unit_tests "
        "--cov=langchain_core --cov-report=xml --cov-context=test"
    )
    assert stack.to_dict()["prerequisites"] == []


def test_a_uv_dev_group_needs_no_flag():
    # ``uv run`` syncs the dev group by default.
    paths = ["pyproject.toml", "uv.lock", "pkg/__init__.py", "tests/test_a.py"]
    (stack,) = detect_stacks(paths, {"pyproject.toml": _PROJECT + '[dependency-groups]\ndev = ["pytest-cov"]\n'})
    assert stack.test == "uv run pytest --cov=pkg --cov-report=xml --cov-context=test"


def test_python_records_test_contexts_and_sends_the_coverage_db_on_pushes():
    stack = detect_stacks(*_load("python_pip"))[0]
    assert "--cov-context=test" in stack.test and stack.push_reports == ".coverage"


@pytest.mark.parametrize("case", ["go", "node_jest_npm", "rust", "maven", "unknown"])
def test_other_stacks_send_only_their_aggregate_report(case):
    assert not detect_stacks(*_load(case))[0].push_reports


@pytest.mark.parametrize(
    ("line", "push"),
    [
        ("pytest --cov=app --cov-report=xml", ""),
        ("pytest --cov=app --cov-report=xml --cov-context=test", ".coverage"),
        ("pytest --cov=app --cov-context=test", ".coverage"),
    ],
)
def test_a_pytest_command_sends_the_coverage_db_only_when_it_records_contexts(line, push):
    edit = detect_stacks(*_load("python_pip"))[0].edit(line)
    assert edit.push_reports == push and edit.text.count("--cov-context=test") == (1 if push else 0)


def test_unknown_says_why_and_guesses_no_command():
    (stack,) = detect_stacks(*_load("unknown"))
    out = stack.to_dict()
    assert out["stack"] == "unknown" and out["command"] is None and out["reason"]


def test_a_unit_whose_runner_is_unclear_has_no_command_and_a_reason():
    out = detect_stacks(*_load("node_monorepo"))[0].to_dict()
    assert out["command"] is None and "monorepo" in out["reason"]


def test_workspace_members_are_run_by_the_workspace_root():
    # Cargo, Maven and Gradle members are built and tested from the root.
    for case in ("rust", "maven_jacoco_modules", "gradle_plain"):
        assert [s.root for s in detect_stacks(*_load(case))] == [""], case


def test_npm_workspace_members_get_their_own_stacks():
    # The root delegates to turbo, so members with tests are units; packages/b has none.
    root, member = detect_stacks(*_load("node_monorepo"))
    assert (root.root, member.root) == ("", "packages/a")
    # The member has no lockfile of its own: the workspace root's picks npm and its install.
    assert (member.package_manager, member.requires) == ("npm", ("npm ci", "npm install --no-save jest-junit@16"))


@pytest.mark.parametrize("lockfile", ["bun.lock", "bun.lockb"])
def test_bun_workspace_members_inherit_the_root_lockfile(lockfile):
    files = {
        "package.json": _package({"test": "turbo run test"}, private=True, workspaces=["packages/*"]),
        "packages/a/package.json": _package(
            {"test": "vitest"}, devDependencies={"vitest": "^3"}
        ),
    }
    found = detect_stacks([*files, lockfile], files)
    member = next(stack for stack in found if stack.root == "packages/a")
    assert member.package_manager == "bun"
    assert member.requires[0] == "bun install --frozen-lockfile"


MONOREPO = {
    "README.md": "# mono\n",
    "services/api/pyproject.toml": '[project]\nname = "api"\n',
    "services/api/uv.lock": "",
    "services/api/api/__init__.py": "",
    "services/api/tests/test_api.py": "def test_x():\n    pass\n",
    "services/worker/go.mod": "module example.com/worker\n\ngo 1.22\n",
    "services/worker/main.go": "package main\n",
    "services/worker/main_test.go": "package main\n",
    "tests/fixtures/sample/package.json": "{}",
    "docs/site/package.json": "{}",
}


def _assert_members(found: list[stacks.Stack]) -> None:
    by_root = {s.root: s.to_dict() for s in found}
    assert set(by_root) == {"services/api", "services/worker"}
    api, worker = by_root["services/api"], by_root["services/worker"]
    assert (api["stack"], api["package_manager"]) == ("python", "uv")
    assert api["command"] == "uv run --with pytest-cov pytest --cov=api --cov-report=xml --cov-context=test"
    assert api["reports"] == ["services/api/coverage.xml"]
    assert worker["stack"] == "go" and worker["command"] == "go test -coverprofile=coverage.out ./..."
    assert worker["reports"] == ["services/worker/coverage.out"]


def test_monorepo_members_are_found_from_the_listing():
    paths = sorted(MONOREPO)
    files = {p: MONOREPO[p] for p in files_to_read(paths)}
    _assert_members(detect_stacks(paths, files))


def test_monorepo_members_come_from_the_build_unit_index(tmp_path):
    _write(tmp_path, MONOREPO)
    units = BuildUnitIndex.from_units(
        [
            BuildUnit("python:api", "python", "api", "services/api", "services/api/pyproject.toml", "pyproject"),
            BuildUnit("go:example.com/worker", "go", "example.com/worker", "services/worker",
                      "services/worker/go.mod", "go-mod"),
        ],
        sorted(MONOREPO),
    )
    _assert_members(detect_repo_stacks(tmp_path, units))


def test_the_index_decides_which_manifests_are_units(tmp_path):
    # A package.json the index ruled out (outside the npm workspace) starts no stack.
    files = {**MONOREPO, "tools/script/package.json": '{"scripts": {"test": "jest"}}'}
    _write(tmp_path, files)
    units = BuildUnitIndex.from_units(
        [BuildUnit("go:w", "go", "w", "services/worker", "services/worker/go.mod", "go-mod")], sorted(files)
    )
    assert [s.root for s in detect_repo_stacks(tmp_path, units)] == ["services/worker"]
    assert "tools/script" in {s.root for s in detect_repo_stacks(tmp_path)}


def test_an_empty_index_counts_as_none(tmp_path):
    _write(tmp_path, MONOREPO)
    _assert_members(detect_repo_stacks(tmp_path, BuildUnitIndex()))


def test_to_dict_is_json_ready():
    for found in (detect_stacks(*_load("python_uv_workspace")), detect_stacks(*_load("gradle_plain"))):
        for stack in found:
            assert json.loads(json.dumps(stack.to_dict())) == stack.to_dict()
    # Its CI command needs the init script its CI step writes; a workstation runs the shipped copy.
    gradle = detect_stacks(*_load("gradle_plain"))[0]
    assert gradle.shell == "github-actions" and "$RUNNER_TEMP" in gradle.test
    shown = gradle.to_dict()
    script = quote_arg(stacks.JACOCO_INIT_SCRIPT.as_posix())
    assert shown["command"] == f"./gradlew test jacocoTestReport --init-script {script}"
    assert shown["shell"] is None and shown["reason"] is None


def _index(*units: tuple[str, str, str]) -> BuildUnitIndex:
    return BuildUnitIndex.from_units(
        [BuildUnit(f"{eco}:{root}", eco, root, root, manifest, eco) for eco, root, manifest in units], []
    )


def test_a_virtual_cargo_workspace_runs_its_members_with_an_index(tmp_path):
    files = {
        "Cargo.toml": '[workspace]\nmembers = ["a"]\n',
        "a/Cargo.toml": '[package]\nname = "a"\n',
        "a/src/lib.rs": "",
    }
    _write(tmp_path, files)
    (stack,) = detect_repo_stacks(tmp_path, _index(("cargo", "a", "a/Cargo.toml")))
    assert (stack.root, stack.test) == ("", "cargo llvm-cov --workspace --lcov --output-path lcov.info")


def test_a_gradle_settings_root_runs_its_projects_with_an_index(tmp_path):
    files = {
        "settings.gradle.kts": 'include("app")\n',
        "app/build.gradle.kts": "plugins { java\n jacoco }\n",
        "app/src/main/java/A.java": "",
    }
    _write(tmp_path, files)
    found = detect_repo_stacks(tmp_path, _index(("gradle", "app", "app/build.gradle.kts")))
    assert [(s.root, s.runner) for s in found] == [("", "gradle")]


def test_a_root_package_json_without_a_runner_beside_another_stack_is_tooling():
    paths = ["pyproject.toml", "package.json", "app/__init__.py"]
    files = {"pyproject.toml": "[project]\nname = 'x'\n", "package.json": "{}"}
    assert [s.language for s in detect_stacks(paths, files)] == ["python"]


def test_a_nested_solution_does_not_hide_the_root_solution():
    paths = ["A.sln", "src/B.sln", "A/A.csproj", "tests/A.Tests/A.Tests.csproj"]
    (stack,) = detect_stacks(paths, {})
    assert stack.test.startswith("dotnet test A.sln ")


def test_dotnet_without_a_solution_or_test_project_says_so():
    (stack,) = detect_stacks(["App/App.csproj", "App/Program.cs"], {})
    assert not stack.test and "no solution or test project" in stack.to_dict()["reason"]


@pytest.mark.parametrize(
    ("script", "test", "reports"),
    [
        # c8 and nyc write text and html by default: their report step writes lcov.
        ("c8 mocha", "npm test && npx --yes c8 report --reporter=lcov", "coverage/lcov.info"),
        ("nyc ava", "npm test && npx --yes nyc report --reporter=lcov", "coverage/lcov.info"),
        # An explicit lcov reporter already writes it.
        ("c8 --reporter=lcov mocha", "npm test", "coverage/lcov.info coverage/clover.xml"),
        ("nyc -r lcov ava", "npm test", "coverage/lcov.info coverage/clover.xml"),
        ("c8 --reporter=text-lcov mocha", "npm test && npx --yes c8 report --reporter=lcov", "coverage/lcov.info"),
    ],
)
def test_c8_and_nyc_scripts_write_an_lcov_report(script, test, reports):
    files = {"package.json": json.dumps({"scripts": {"test": script}})}
    (stack,) = detect_stacks(["package.json", "package-lock.json"], files)
    assert (stack.test, stack.reports) == (test, reports)


def test_testpaths_come_from_the_config_pytest_picks():
    # pytest.ini governs even with no options, so pyproject's testpaths are never read.
    paths = ["pytest.ini", "pyproject.toml", "tests/unit/test_a.py", "tests/integration/test_b.py"]
    pyproject = '[project]\nname = "x"\n[tool.pytest.ini_options]\ntestpaths = ["other"]\n'
    (stack,) = detect_stacks(paths, {"pytest.ini": "", "pyproject.toml": pyproject})
    assert stack.test.startswith("pytest tests/unit ")
    (stack,) = detect_stacks(paths[1:], {"pyproject.toml": pyproject})
    assert stack.test.startswith("pytest --cov")


def test_the_dotnet_sdk_covers_the_app_projects_too():
    files = {
        "src/App/App.csproj": "<Project><PropertyGroup><TargetFramework>net9.0</TargetFramework></PropertyGroup></Project>",
        "tests/App.Tests/App.Tests.csproj": (
            "<Project><PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup>"
            '<ItemGroup><PackageReference Include="coverlet.collector" /></ItemGroup></Project>'
        ),
    }
    paths = ["App.sln", *files]
    assert set(files) <= set(files_to_read(paths))
    (stack,) = detect_stacks(paths, files)
    assert "      8.0.x" in stack.setup and "      9.0.x" in stack.setup
    assert not any("coverlet" in note for note in stack.notes)


# ---------------------------------------------------------------------------
# JavaScript workspaces, installs and runners, in the layouts real repositories use
# ---------------------------------------------------------------------------

_VITEST = "--coverage.enabled --coverage.reporter=lcov --coverage.reportOnFailure --coverage.reportsDirectory=coverage"


def _package(scripts: dict | None = None, **fields) -> str:
    return json.dumps({"name": "x", **({"scripts": scripts} if scripts is not None else {}), **fields})


PNPM_WORKSPACE = {
    "package.json": _package({"test": "vitest"}, private=True,
                             devDependencies={"vitest": "^3", "@vitest/coverage-v8": "^3"}),
    "pnpm-workspace.yaml": "packages:\n  - 'packages/*'\n",
    "pnpm-lock.yaml": "",
    "vitest.config.ts": "",
    "packages/reactivity/package.json": _package(),
    "packages/reactivity/src/index.ts": "",
    "packages/shared/package.json": _package({"build": "tsc"}),
    "packages/shared/src/index.ts": "",
}


def test_a_pnpm_workspace_root_runs_its_packages_tests(tmp_path):
    _write(tmp_path, PNPM_WORKSPACE)
    members = _index(("npm", "packages/reactivity", "packages/reactivity/package.json"),
                     ("npm", "packages/shared", "packages/shared/package.json"))
    # The index lists only the members; the root's vitest still runs them all.
    for found in (detect_repo_stacks(tmp_path, members), detect_repo_stacks(tmp_path)):
        (stack,) = found
        assert (stack.root, stack.package_manager, stack.runner) == ("", "pnpm", "vitest")
        assert stack.test == f"pnpm run test {_VITEST}"
        assert stack.requires == ("pnpm install --frozen-lockfile",)


def test_a_workspaces_root_with_its_own_runner_runs_the_members_too():
    files = {
        "package.json": _package({"test": "vitest run"}, workspaces=["packages/*"]),
        "packages/zod/package.json": _package({"test": "vitest run"}),
        "packages/docs/package.json": _package({"dev": "next dev"}),
    }
    paths = [*files, "pnpm-lock.yaml"]
    (stack,) = detect_stacks(paths, files)
    assert (stack.root, stack.package_manager, stack.test) == ("", "pnpm", f"pnpm run test {_VITEST}")


@pytest.mark.parametrize("script", ["yarn workspaces run test", "node scripts/test.js"])
def test_a_workspaces_root_without_a_known_runner_leaves_the_members_theirs(script):
    files = {
        "package.json": _package({"test": script}, workspaces=["packages/*"]),
        "packages/a/package.json": _package({"test": "vitest"}, devDependencies={"@vitest/coverage-v8": "1"}),
    }
    found = detect_stacks([*files, "yarn.lock"], files)
    member = next(s for s in found if s.root == "packages/a")
    assert (member.package_manager, member.test) == ("yarn", f"yarn test {_VITEST}")


def test_a_package_with_no_lockfile_installs_before_its_tests():
    files = {"package.json": _package({"test": "mocha --check-leaks test/"}, devDependencies={"mocha": "1"})}
    (stack,) = detect_stacks(["package.json", "test/app.js"], files)
    assert stack.to_dict()["prerequisites"] == ["npm install"]
    assert stack.test == "npx --yes c8 --reporter=lcov npm test"


@pytest.mark.parametrize(
    ("script", "runner", "command"),
    [
        # Arguments land on the last command of a chain, where the runner is.
        ("tsc -p tsconfig.spec.json && vp test --run", "vitest", f"pnpm run test {_VITEST}"),
        ("tsc -p tsconfig.json && bun test", "bun", "pnpm run test --coverage --coverage-reporter=lcov"),
        ("cross-env CI=1 jest", "jest", "pnpm run test --coverage --coverageReporters=lcov"),
        # A runner before the last command would run without the flags.
        ("vitest run && node scripts/check.js", None, ""),
        ("jest && vitest run", None, ""),
    ],
)
def test_a_runner_at_the_end_of_a_chain_is_recognised(script, runner, command):
    files = {"package.json": _package({"test": script}, devDependencies={"@vitest/coverage-v8": "1"})}
    (stack,) = detect_stacks(["package.json", "pnpm-lock.yaml"], files)
    assert (stack.runner, stack.test) == (runner, command)


@pytest.mark.parametrize(
    ("script", "runner"),
    [
        # An exec wrapper runs the command after its own flags, whatever the tool.
        ("nub exec --node vitest run", "vitest"),
        ("pnpm exec vitest run", "vitest"),
        ("npm exec -- jest --ci", "jest"),
        ("npx --yes vitest", "vitest"),
        ("bunx vitest run", "vitest"),
        ("cross-env CI=1 yarn exec jest", "jest"),
        # A flag that takes a value leaves the value where the runner would be.
        ("npx -p vitest node run.js", None),
        ("npx --package=vitest vitest run", None),
        # Only ``-p`` and ``--package`` themselves: a longer flag starting the same way is a plain flag.
        ("npx --package-lock=false vitest run", "vitest"),
        ("npx -p-x vitest run", "vitest"),
        ("npm exec --prefix pkg vitest", None),
        # The wrapped command keeps its own reading: c8 still gets its lcov report step.
        ("npx c8 mocha", "report:c8"),
        ("bundle exec rspec", None),
    ],
)
def test_an_exec_wrapper_runs_the_runner_it_names(script, runner):
    files = {"package.json": _package({"test": script}, devDependencies={"@vitest/coverage-v8": "1"})}
    (stack,) = detect_stacks(["package.json", "pnpm-lock.yaml"], files)
    assert stack.runner == runner
    if runner == "vitest":
        assert stack.test == f"pnpm run test {_VITEST}"


def test_vitest_writes_its_report_where_the_ingest_line_looks():
    # The config's own directory would put lcov.info under coverage/raw/default.
    files = {
        "package.json": _package({"test": "vitest run"}, devDependencies={"@vitest/coverage-v8": "1"}),
        "vitest.config.ts": "export default { test: { coverage: { reportsDirectory: './coverage/raw/default' } } }",
    }
    (stack,) = detect_stacks([*files, "pnpm-lock.yaml"], files)
    assert stack.test.endswith(" --coverage.reportsDirectory=coverage")
    assert stack.reports == "coverage/lcov.info"


def test_a_test_script_chaining_other_scripts_falls_back_to_the_one_running_the_runner():
    scripts = {
        "test": "npm-run-all build lint test:unit",
        "test:unit": "run-p test:vitest:min test:ts",
        "test:vitest": "cross-env COVERAGE=true vitest run",
        "test:vitest:min": "cross-env MINIFY=true vitest run",
        "test:vitest:watch": "vitest",
        "test:ts": "tsc -p test/ts/",
    }
    files = {"package.json": _package(scripts, devDependencies={"@vitest/coverage-v8": "1"})}
    (stack,) = detect_stacks(["package.json", "pnpm-lock.yaml"], files)
    assert stack.test == f"pnpm run test:vitest {_VITEST}"
    # Two runners among the candidates is a guess too far.
    scripts["test:e2e"] = "jest -c e2e"
    files = {"package.json": _package(scripts)}
    (stack,) = detect_stacks(["package.json", "pnpm-lock.yaml"], files)
    assert stack.test == "" and stack.to_dict()["reason"]


@pytest.mark.parametrize("scripts", [{"build": "vite build"}, {"test": 'echo "Error: no test specified" && exit 1'}])
def test_a_package_with_no_tests_is_no_unit(scripts):
    files = {"go.mod": "module example.com/app\n", "static/admin/package.json": _package(scripts)}
    paths = [*files, "main.go", "main_test.go", "static/admin/yarn.lock"]
    assert [(s.root, s.language) for s in detect_stacks(paths, files)] == [("", "go")]


def test_npm_passes_flags_after_a_separator_and_yarn_as_they_are():
    files = {"package.json": _package({"test": "vitest run"}, devDependencies={"@vitest/coverage-v8": "1"})}
    (npm,) = detect_stacks(["package.json", "package-lock.json"], files)
    (yarn,) = detect_stacks(["package.json", "yarn.lock"], files)
    assert npm.test == f"npm test -- {_VITEST}" and npm.requires == ("npm ci",)
    assert yarn.test == f"yarn test {_VITEST}" and yarn.requires == ("yarn install --frozen-lockfile",)


def test_a_pnpm_workspace_root_adds_the_coverage_provider_to_the_root():
    files = {"package.json": _package({"test": "vitest"}, devDependencies={"vitest": "3.0.0"})}
    (stack,) = detect_stacks(["package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml"],
                             {**files, "pnpm-workspace.yaml": "packages: []\n"})
    assert stack.requires == ("pnpm install --frozen-lockfile", 'pnpm add -D -w "@vitest/coverage-v8@3.0.0"')


_BERRY_LOCK = (
    "# This file is generated by running \"yarn install\" inside your project.\n"
    "# Manual changes might be lost - proceed with caution!\n\n"
    "__metadata:\n  version: 8\n  cacheKey: 10c0\n"
)
_CLASSIC_LOCK = "# THIS IS AN AUTOGENERATED FILE. DO NOT EDIT THIS FILE DIRECTLY.\n# yarn lockfile v1\n"


@pytest.mark.parametrize(
    ("extra", "package_manager", "install", "add"),
    [
        # Yarn classic refuses to add to a workspace root without -W.
        ({}, None, "yarn install --frozen-lockfile", "yarn add -D -W"),
        # Yarn Berry has no -W; its config file or packageManager field says it is Berry.
        ({".yarnrc.yml": "nodeLinker: node-modules\n"}, None, "yarn install --immutable", "yarn add -D"),
        ({}, "yarn@4.5.0", "yarn install --immutable", "yarn add -D"),
        ({}, "yarn@1.22.22", "yarn install --frozen-lockfile", "yarn add -D -W"),
        # With neither, the lockfile tells: a Berry one opens with __metadata.
        ({"yarn.lock": _BERRY_LOCK}, None, "yarn install --immutable", "yarn add -D"),
        ({"yarn.lock": _CLASSIC_LOCK}, None, "yarn install --frozen-lockfile", "yarn add -D -W"),
    ],
)
def test_a_yarn_workspace_root_adds_with_the_flag_its_yarn_needs(tmp_path, extra, package_manager, install, add):
    fields = {"workspaces": ["packages/*"], **({"packageManager": package_manager} if package_manager else {})}
    files = {"package.json": _package({"test": "jest"}, devDependencies={"jest": "29", "vitest": "1"}, **fields),
             **extra}
    (stack,) = detect_stacks(["yarn.lock", *files], files)
    assert stack.requires == (install, f"{add} jest-junit@16")


def test_a_berry_lockfile_above_a_member_is_read_from_the_checkout(tmp_path):
    # The member's install comes from the workspace root's lockfile, and only its head is read.
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "package.json").write_text(
        _package({"test": "vitest run"}, devDependencies={"vitest": "1"}), encoding="utf-8"
    )
    (tmp_path / "yarn.lock").write_text(_BERRY_LOCK + '\n"left-pad@npm:1.3.0":\n' * 5000, encoding="utf-8")
    assert "yarn.lock" in files_to_read(["yarn.lock", "web/package.json"])
    (stack,) = detect_repo_stacks(tmp_path)
    assert stack.requires[0] == "yarn install --immutable"


def test_a_yarn_member_adds_without_the_root_flag():
    files = {"web/package.json": _package({"test": "vitest run"}, devDependencies={"vitest": "1"})}
    (stack,) = detect_stacks(["yarn.lock", "web/package.json"], files)
    assert stack.requires[-1] == 'yarn add -D "@vitest/coverage-v8@1"'


# ---------------------------------------------------------------------------
# Fixtures, stubs and samples are not units
# ---------------------------------------------------------------------------


def test_a_manifest_in_a_testdata_directory_is_no_unit():
    files = {
        "go.mod": "module example.com/scanner\n",
        "cmd/scanner/update/testdata/pom.xml": "<project/>",
        "cmd/scanner/scan/image/testdata/java-fixture/app/pom.xml": "<project/>",
        "internal/analysis/testdata/rust/rust-project/Cargo.toml": '[package]\nname = "p"\n',
    }
    paths = [*files, "main.go", "main_test.go"]
    assert [(s.root, s.language) for s in detect_stacks(paths, files)] == [("", "go")]


def test_a_go_mod_with_no_module_line_or_no_go_files_is_no_unit():
    files = {
        "go.mod": "module example.com/site\n",
        "internal/warpc/genavif/go.mod": "module example.com/site/internal/warpc/genavif\n\ngo 1.21\n",
        "internal/warpc/genwebp/go.mod": "",
        "internal/warpc/gen/go.mod": "module example.com/site/internal/warpc/gen\n",
    }
    paths = [*files, "main.go", "internal/warpc/genavif/avif.c", "internal/warpc/genwebp/webp.c",
             "internal/warpc/gen/gen.go"]
    assert [s.root for s in detect_stacks(paths, files)] == ["", "internal/warpc/gen"]


def test_dotnet_runs_the_root_solution_not_a_samples_one_and_names_the_sdk_pin():
    files = {"global.json": json.dumps({"sdk": {"version": "11.0.100"}})}
    paths = ["Polly.slnx", "samples/Samples.slnx", "global.json", "src/Polly/Polly.csproj",
             "test/Polly.Specs/Polly.Specs.csproj"]
    (stack,) = detect_stacks(paths, files)
    assert stack.test.startswith("dotnet test Polly.slnx ")
    assert "11.0.100" in stack.notes[0]


def test_dotnet_prefers_the_solution_at_its_root_over_nested_ones():
    paths = ["Clean.Architecture.slnx", "MinimalClean/MinimalClean.Architecture.slnx",
             "sample/NimblePros.SampleToDo.slnx", "src/Web/Web.csproj"]
    (stack,) = detect_stacks(paths, {})
    assert stack.test.startswith("dotnet test Clean.Architecture.slnx ")


def test_dotnet_without_a_pin_names_no_sdk():
    # Target frameworks of the projects read are only a lower bound, so no SDK is named from them.
    files = {"src/App/App.csproj": "<TargetFramework>net11.0</TargetFramework>"}
    (stack,) = detect_stacks(["App.slnx", *files], files)
    assert not any("SDK" in note for note in stack.notes)


def test_a_go_module_is_judged_by_its_module_line_only_when_it_was_read():
    assert [s.language for s in detect_stacks(["go.mod", "main.go"], {})] == ["go"]


def test_a_module_in_a_test_directory_is_no_unit():
    # Its tests cover test code; the production units run their own.
    files = {"go.mod": "module example.com/app\n", "integration-tests/go.mod": "module example.com/it\n"}
    paths = [*files, "main.go", "integration-tests/it_test.go"]
    assert [s.root for s in detect_stacks(paths, files)] == [""]


@pytest.mark.parametrize("pin", ['{"sdk": "11.0.100"}', "[1]", "// comment\n{}", '{"sdk": {"version": 11}}'])
def test_an_odd_global_json_names_no_sdk(pin):
    files = {"global.json": pin, "App/App.csproj": "<TargetFramework>net8.0</TargetFramework>"}
    (stack,) = detect_stacks(["App.sln", *files], files)
    assert not any("SDK" in note for note in stack.notes)


def test_a_global_json_saved_with_a_bom_still_names_its_pin():
    files = {"global.json": "\ufeff" + json.dumps({"sdk": {"version": "10.0.100"}})}
    (stack,) = detect_stacks(["App.sln", "global.json"], files)
    assert "10.0.100" in stack.notes[0]


def test_a_go_module_whose_go_code_is_all_in_nested_modules_is_no_unit():
    files = {"go.mod": "module example.com/tools\n", "a/go.mod": "module example.com/a\n"}
    paths = [*files, "a/a.go", "a/a_test.go"]
    assert [s.root for s in detect_stacks(paths, files)] == ["a"]


def test_the_shipped_jacoco_init_script_is_the_one_the_workflow_writes():
    assert stacks.JACOCO_INIT_SCRIPT.is_file()
    body = stacks.JACOCO_INIT_SCRIPT.read_text(encoding="utf-8").splitlines()
    (stack,) = detect_stacks(*_load("gradle_plain"))
    assert [line[4:] for line in stack.prepare[3:-1]] == body
    assert "apply plugin: 'jacoco'" in body[2] and "xml.required = true" in body[3]


@pytest.mark.parametrize(
    ("scripts", "command"),
    [
        # Two suites with one runner: neither alone is the whole run.
        ({"test": "run-s test:unit test:integration", "test:unit": "vitest run",
          "test:integration": "vitest run -c integration.config.ts"}, ""),
        ({"test": "npm-run-all test:*", "test:a": "jest", "test:b": "jest -c b"}, ""),
        # The one suite test names is the run, beside others it does not name.
        ({"test": "npm run lint && npm run test:unit", "test:unit": "vitest run",
          "test:smoke": "vitest run -c smoke.config.ts"}, f"pnpm run test:unit {_VITEST}"),
        # A Playwright suite writes no source coverage; the unit suite is what these flags can measure.
        ({"test": "run-s test:unit test:e2e", "test:unit": "vitest run", "test:e2e": "playwright test"},
         f"pnpm run test:unit {_VITEST}"),
    ],
)
def test_a_fallback_script_is_picked_only_when_it_is_the_whole_run(scripts, command):
    files = {"package.json": _package(scripts, devDependencies={"@vitest/coverage-v8": "1"})}
    (stack,) = detect_stacks(["package.json", "pnpm-lock.yaml"], files)
    assert stack.test == command



def test_a_shipped_test_utils_package_is_a_unit():
    # The manifest makes test-utils/ a package root, which code_origin keeps production.
    files = {"package.json": _package({"test": "vitest run"}),
             "test-utils/package.json": _package({"test": "vitest run"}),
             "x/testdata/app/package.json": _package({"test": "vitest run"})}
    paths = [*files, "test-utils/src/index.js", "pnpm-lock.yaml"]
    assert [s.root for s in detect_stacks(paths, files)] == ["", "test-utils"]


def test_a_dotnet_unit_below_the_root_reads_the_nearest_sdk_pin_above_it():
    # dotnet walks up from the working directory to the first global.json.
    files = {
        "global.json": json.dumps({"sdk": {"version": "10.0.100"}}),
        "src/Svc/Svc.sln": "",
        "src/Svc/App/App.csproj": "<TargetFramework>net8.0</TargetFramework>",
    }
    paths = list(files)
    assert "global.json" in files_to_read(paths)
    (stack,) = detect_stacks(paths, {p: files[p] for p in files_to_read(paths)})
    assert stack.root == "src/Svc" and "10.0.100" in stack.notes[0]
    # A nearer pin wins.
    files["src/Svc/global.json"] = json.dumps({"sdk": {"version": "9.0.100"}})
    paths = list(files)
    (stack,) = detect_stacks(paths, {p: files[p] for p in files_to_read(paths)})
    assert "9.0.100" in stack.notes[0]


@pytest.mark.parametrize(
    ("installed", "argument"),
    [
        ("/opt/py lib/repowise/jacoco.gradle", '"/opt/py lib/repowise/jacoco.gradle"'),
        ("C:/Users/a b/repowise/jacoco.gradle", '"C:/Users/a b/repowise/jacoco.gradle"'),
        # A shell would expand `$u`, so the path is single-quoted like any other.
        ("/home/$u/jacoco.gradle", "'/home/$u/jacoco.gradle'"),
    ],
)
def test_the_init_script_path_is_quoted_like_every_setup_path(monkeypatch, installed, argument):
    monkeypatch.setattr(stacks, "JACOCO_INIT_SCRIPT", PurePosixPath(installed))
    # The fake path has no file to read: keep the cached CI step from reading it on a cold cache.
    monkeypatch.setattr(stacks, "_gradle_init", lambda: ())
    (stack,) = detect_stacks(*_load("gradle_plain"))
    assert stack.to_dict()["command"] == f"./gradlew test jacocoTestReport --init-script {argument}"


_MONOREPO = {
    "backend/requirements.txt": "fastapi\n",
    "backend/requirements-dev.txt": "pytest\npytest-cov\n",
    "backend/pytest.ini": "[pytest]\nmarkers =\n    e2e: end to end\n",
    "backend/app.py": "",
    "backend/tests/test_app.py": "",
    # A deploy's dependencies, no tests: not a unit to run.
    "backend/deploy/requirements.txt": "modal\n",
    "backend/deploy/app.py": "",
    # A script folder whose requirements name pytest has a suite.
    "scripts/avatar/requirements.txt": "pytest>=8\n",
    "scripts/avatar/run.py": "",
    "scripts/avatar/test_run.py": "",
}


def _monorepo_stacks(units: BuildUnitIndex | None = None) -> dict[str, str]:
    paths = sorted(_MONOREPO)
    files = {p: _MONOREPO[p] for p in files_to_read(paths, units)}
    return {s.root: s.test for s in detect_stacks(paths, files, units) if s.language == "python"}


def test_a_pip_application_in_a_subdirectory_runs_its_tests():
    stacks_by_root = _monorepo_stacks()
    assert set(stacks_by_root) == {"backend", "scripts/avatar"}
    (backend,) = [s for s in detect_stacks(sorted(_MONOREPO), _MONOREPO) if s.root == "backend"]
    assert backend.requires[-1] == "python -m pip install -r requirements-dev.txt -r requirements.txt pytest pytest-cov"
    assert backend.test.startswith("pytest --cov=")


def _backend(**changed: str):
    files = {**_MONOREPO, **{f"backend/{k.replace('__', '/').replace('_dot_', '.')}": v for k, v in changed.items()}}
    (backend,) = [s for s in detect_stacks(sorted(files), files) if s.root == "backend"]
    return backend


def test_a_tests_directory_is_named_when_other_test_files_would_be_collected():
    # A script folder's test_*.py beside backend/tests/ would join a bare pytest run.
    backend = _backend(scripts__test_seed_dot_py="")
    assert backend.test.startswith("pytest tests --cov=") and backend.test_paths == ("tests",)


@pytest.mark.parametrize(
    "other",
    [
        "services__tests__test_billing_dot_py",  # a package's own suite keeps running
        "vendor__lib__test_lib_dot_py",  # a vendored file is not ours
        "test_smoke_dot_py",  # a root test file keeps running
    ],
)
def test_a_bare_run_stays_when_the_other_test_files_are_suites_or_not_ours(other):
    backend = _backend(**{other: ""})
    assert backend.test_paths == ()


def test_xdist_named_only_outside_the_install_adds_no_flag():
    backend = _backend(**{"tox_dot_ini": "[testenv]\ndeps = pytest-xdist\n"})
    assert "-n auto" not in backend.test


@pytest.mark.parametrize(
    ("pyproject", "flag"),
    [
        ('[project]\nname = "a"\n[project.optional-dependencies]\ntest = ["pytest-xdist"]\n', True),
        ('[project]\nname = "a"\n[project.optional-dependencies]\ntest = ["pytest"]\nperf = ["pytest-xdist"]\n', False),
        ('[dependency-groups]\ndev = ["pytest-xdist"]\n', True),
        ('[dependency-groups]\nlint = ["pytest-xdist"]\n', False),
        ('[tool.poetry.group.dev.dependencies]\npytest-xdist = "*"\n', True),
    ],
)
def test_xdist_counts_only_where_the_install_brings_it(pyproject, flag):
    backend = _backend(**{"requirements-dev_dot_txt": "pytest\n", "pyproject_dot_toml": pyproject})
    assert ("-n auto" in backend.test) is flag


def test_pytests_own_testpaths_keep_deciding():
    backend = _backend(scripts__test_seed_dot_py="", pytest_dot_ini="[pytest]\ntestpaths = tests\n")
    assert backend.test.startswith("pytest --cov=") and backend.test_paths == ()


def test_conflicting_pins_install_one_requirements_file_at_a_time():
    backend = _backend(**{"requirements_dot_txt": "fastapi\npytest==9.1.1\n",
                          "requirements-dev_dot_txt": "pytest==8.3.4\npytest-cov\n"})
    assert backend.requires == (
        "python -m pip install -r requirements.txt",
        "python -m pip install -r requirements-dev.txt pytest pytest-cov",
    )
    assert [line for line in backend.setup if "pip install" in line] == [
        "- run: pip install -r requirements.txt   # adjust to your install",
        "- run: pip install -r requirements-dev.txt pytest pytest-cov   # adjust to your install",
    ]
    assert any("pin pytest to different versions" in note for note in backend.notes)


@pytest.mark.parametrize(("dev", "flag"), [("pytest-xdist==3.6\n", True), ("pytest_xdist\n", True), ("pytest\n", False)])
def test_a_declared_xdist_spreads_the_coverage_run(dev, flag):
    backend = _backend(**{"requirements-dev_dot_txt": dev})
    assert (" -n auto " in backend.test) is flag
    # The suite profile runs in one process: its paths never carry the flag.
    assert backend.test_paths == ()


def test_a_configured_worker_count_is_left_alone():
    backend = _backend(**{"requirements-dev_dot_txt": "pytest-xdist\n", "pytest_dot_ini": "[pytest]\naddopts = -n 4\n"})
    assert "-n auto" not in backend.test


def test_the_build_unit_index_names_the_same_pip_applications():
    roots = ("backend", "backend/deploy", "scripts/avatar")
    index = BuildUnitIndex.from_units(
        [
            BuildUnit(f"manifest:{r}", "manifest", r.rsplit("/", 1)[-1], r, f"{r}/requirements.txt", "manifest-root")
            for r in roots
        ],
        sorted(_MONOREPO),
    )
    assert set(_monorepo_stacks(index)) == {"backend", "scripts/avatar"}


_NESTED = {
    "pyproject.toml": '[project]\nname = "app"\n',
    "app/__init__.py": "",
    "tests/test_app.py": "",
    # A unit of its own whose conftest imports what only its own install brings.
    "enterprise/pyproject.toml": '[project]\nname = "enterprise"\n',
    "enterprise/__init__.py": "",
    "enterprise/server/__init__.py": "",
    "enterprise/tests/unit/conftest.py": "import server\n",
    "enterprise/tests/unit/test_server.py": "",
}


def _python_by_root(tree: dict[str, str]) -> dict[str, object]:
    paths = sorted(tree)
    files = {p: tree[p] for p in files_to_read(paths) if p in tree}
    return {s.root: s for s in detect_stacks(paths, files) if s.language == "python"}


def test_the_root_unit_ignores_a_nested_unit_and_covers_only_its_own_packages():
    found = _python_by_root(_NESTED)
    assert set(found) == {"", "enterprise"}
    root = found[""]
    assert root.test == "pytest --ignore=enterprise --cov=app --cov-report=xml --cov-context=test"
    assert (root.test_paths, root.test_ignores) == ((), ("enterprise",))
    # The nested unit keeps its own run and its own packages.
    assert found["enterprise"].test.startswith("pytest --cov=server ")
    assert found["enterprise"].test_ignores == ()


def test_a_named_tests_directory_needs_no_ignore():
    # A script's test file makes the root name tests/, which the nested unit is not under.
    found = _python_by_root({**_NESTED, "scripts/test_seed.py": ""})
    assert found[""].test.startswith("pytest tests --cov=app ") and found[""].test_ignores == ()


def test_a_root_whose_only_tests_are_a_nested_units_prints_no_run():
    # A root pytest.ini marks a suite, but every test sits in the nested unit.
    tree = {**{p: t for p, t in _NESTED.items() if p != "tests/test_app.py"}, "pytest.ini": "[pytest]\n"}
    assert set(_python_by_root(tree)) == {"enterprise"}


def test_a_workspace_member_the_root_runs_is_not_ignored():
    tree = {**_NESTED, "pyproject.toml": '[project]\nname = "app"\n[tool.uv.workspace]\nmembers = ["enterprise"]\n',
            "uv.lock": ""}
    found = _python_by_root(tree)
    assert set(found) == {""} and found[""].test_ignores == ()
    assert "--cov=enterprise" in found[""].test


def test_a_root_requirements_file_keeps_its_pytest_guess():
    """The repository root's requirements file is the project's; only units below it need a suite."""
    paths = ["requirements.txt", "main.py", "test_main.py"]
    (stack,) = detect_stacks(paths, {"requirements.txt": "flask\n"})
    assert (stack.root, stack.language, stack.runner) == ("", "python", "pytest")


@pytest.mark.parametrize(
    "files",
    [
        {"api/requirements.txt": "pytest_mock\n"},  # packaging spells _ and - alike
        {"api/requirements.txt": "flask\n", "api/pytest.ini": "[pytest\naddopts = -q\n"},  # does not parse
        {"api/Requirements (1).TXT": "pytest\n"},  # any name the registry glob takes
    ],
)
def test_a_subdirectory_suite_is_seen_from_any_pytest_signal(files):
    paths = sorted([*files, "api/app.py"])
    stacks_found = detect_stacks(paths, {p: files[p] for p in files_to_read(paths) if p in files})
    assert [(s.root, s.language) for s in stacks_found] == [("api", "python")]


def test_a_root_note_named_like_requirements_does_not_make_a_python_unit():
    paths = ["package.json", "package-lock.json", "Requirements for launch.txt", "src/index.test.js"]
    files = {"package.json": json.dumps({"scripts": {"test": "jest"}, "devDependencies": {"jest": "29"}})}
    assert [s.language for s in detect_stacks(paths, files)] == ["node"]


def test_jest_writes_junit_through_jest_junit_with_repo_relative_files():
    files = {"web/package.json": _package({"test": "jest --ci"}, devDependencies={"jest": "29"})}
    (stack,) = detect_stacks(["web/package.json", "web/package-lock.json", "web/a.test.ts"], files)
    assert (stack.junit_report, stack.junit_flag) == ("junit.xml", "--reporters=default --reporters=jest-junit")
    # The classname names the test file; the prefix makes it repo-relative from the unit.
    assert stack.junit_vars() == "JEST_JUNIT_CLASSNAME={filepath} JEST_JUNIT_FILE_PATH_PREFIX=web/"
    # The reporter is installed for the run, and said why.
    assert stack.requires == ("npm ci", "npm install --no-save jest-junit@16")
    assert stack.prepare == ("- run: npm install --no-save jest-junit@16",)
    assert "jest-junit" in stack.notes[-1]


def test_jest_junit_in_the_package_needs_no_install_and_the_root_no_prefix():
    files = {"package.json": _package({"test": "jest"}, devDependencies={"jest": "29", "jest-junit": "16"})}
    (stack,) = detect_stacks(["package.json", "yarn.lock", "a.test.ts"], files)
    assert stack.junit_vars() == "JEST_JUNIT_CLASSNAME={filepath}"
    assert (stack.requires, stack.prepare, stack.notes) == (("yarn install --frozen-lockfile",), (), ())


def test_rspec_without_the_formatter_gem_writes_no_junit():
    (stack,) = detect_stacks(*_load("ruby"))
    # RSpec aborts on a formatter it cannot load, so the command gets no flag.
    assert (stack.junit_report, stack.junit_flag) == ("", "")
    assert stack.with_junit(stack.test) is None
    # The formatter gem is missing from the fixture's Gemfile, so setup says so.
    assert "rspec_junit_formatter" in stack.notes[-1]
    assert stack.test == "bundle exec rspec"


def test_rspec_with_the_formatter_gem_needs_no_note():
    gemfile = (
        'source "https://rubygems.org"\n'
        'gem "rspec"\n'
        'gem "rspec_junit_formatter"\n'
        'gem "simplecov-cobertura"\n'
    )
    (stack,) = detect_stacks(["Gemfile", "spec/a_spec.rb"], {"Gemfile": gemfile})
    assert (stack.junit_report, stack.junit_flag) == (
        "junit.xml",
        "--format progress --format RspecJunitFormatter --out junit.xml",
    )
    # One run writes coverage (through SimpleCov, in-process) and the timings report.
    assert stack.with_junit(stack.test) == (
        "bundle exec rspec --format progress --format RspecJunitFormatter --out junit.xml"
    )
    assert stack.notes == ()


def test_minitest_and_rake_test_write_no_junit():
    (stack,) = detect_stacks(*_load("ruby_cobertura"))
    assert stack.runner == "rake test"
    assert (stack.junit_report, stack.junit_flag) == ("", "")
    assert stack.with_junit(stack.test) is None


def test_phpunit_writes_junit():
    (stack,) = detect_stacks(*_load("php"))
    assert (stack.junit_report, stack.junit_flag) == ("junit.xml", "--log-junit junit.xml")
    assert stack.with_junit(stack.test) == (
        "vendor/bin/phpunit --coverage-clover clover.xml --log-junit junit.xml"
    )


def test_pest_writes_junit_the_same_way():
    composer = {"require": {"php": "^8.2"}, "require-dev": {"pestphp/pest": "^3"}}
    (stack,) = detect_stacks(
        ["composer.json", "composer.lock", "tests/ATest.php"],
        {"composer.json": json.dumps(composer)},
    )
    assert stack.runner == "pest"
    assert (stack.junit_report, stack.junit_flag) == ("junit.xml", "--log-junit junit.xml")
    assert stack.with_junit(stack.test) == (
        "vendor/bin/pest --coverage-clover clover.xml --log-junit junit.xml"
    )


def test_other_runners_need_no_junit_environment():
    files = {"package.json": _package({"test": "vitest run"}, devDependencies={"vitest": "1", "@vitest/coverage-v8": "1"})}
    (stack,) = detect_stacks(["package.json", "package-lock.json"], files)
    assert stack.junit_vars() == "" and stack.junit_flag.startswith("--reporter=default")


@pytest.mark.parametrize(
    ("lock", "script", "command"),
    [
        ("package-lock.json", "jest", "npx jest --coverage --coverageReporters=lcov"),
        ("package-lock.json", "jest --ci --runInBand", "npx jest --coverage --coverageReporters=lcov --ci --runInBand"),
        ("yarn.lock", "jest", "yarn jest --coverage --coverageReporters=lcov"),
        ("pnpm-lock.yaml", "vitest run", f"pnpm exec vitest run {_VITEST}"),
        # Not the runner alone: the script stays, hooks and all.
        ("package-lock.json", "cross-env CI=1 jest", "npm test -- --coverage --coverageReporters=lcov"),
        ("package-lock.json", "jest 'src/**'", "npm test -- --coverage --coverageReporters=lcov"),
        # A shell comment would swallow the flags appended after it, so the runner runs directly.
        ("package-lock.json", "jest # unit tests", "npx jest --coverage --coverageReporters=lcov"),
        # Not the runner alone and commented: no command, since every flag would land in the comment.
        ("package-lock.json", "cross-env CI=1 jest # unit tests", None),
        # A bare -- would turn the flags appended after it into test patterns.
        ("package-lock.json", "jest --", "npm test -- --coverage --coverageReporters=lcov"),
    ],
)
def test_a_test_script_with_hooks_runs_the_runner_directly(lock, script, command):
    scripts = {"pretest": "node scripts/check-tokens.js", "test": script}
    deps = {"jest": "29", "jest-junit": "16", "vitest": "1", "@vitest/coverage-v8": "1"}
    (stack,) = detect_stacks(["package.json", lock], {"package.json": _package(scripts, devDependencies=deps)})
    assert stack.test == (command or "")
    direct = command is not None and not command.startswith("npm test")
    assert any("would also run the `pretest` script" in n for n in stack.notes) is direct


@pytest.mark.parametrize(
    ("script", "command"),
    [
        ("jest # unit tests", "npx jest --coverage --coverageReporters=lcov"),
        ("vitest run  # CI", f"npx vitest run {_VITEST}"),
        # The comment is not read as the script's own flags.
        ("jest # add --coverage later", "npx jest --coverage --coverageReporters=lcov"),
        ("cross-env CI=1 jest # unit tests", ""),
        # A # inside quotes is no comment: the script stays.
        ('jest -t "a #b"', "npm test -- --coverage --coverageReporters=lcov"),
    ],
)
def test_a_commented_test_script_runs_the_runner_without_the_comment(script, command):
    deps = {"jest": "29", "jest-junit": "16", "vitest": "1", "@vitest/coverage-v8": "1"}
    (stack,) = detect_stacks(["package.json", "package-lock.json"],
                             {"package.json": _package({"test": script}, devDependencies=deps)})
    assert stack.test == command
    # No hooks were skipped, so no hooks note.
    assert not any("would also run" in n for n in stack.notes)


@pytest.mark.parametrize(
    ("lock", "script", "command"),
    [
        ("package-lock.json", "jest --coverage", "npm test --"),
        ("pnpm-lock.yaml", "jest --coverage", "pnpm run test"),
        ("yarn.lock", "jest --coverage --ci", "yarn test"),
    ],
)
def test_a_jest_script_that_measures_coverage_still_writes_test_timings(lock, script, command):
    files = {"package.json": _package({"test": script}, devDependencies={"jest": "29"})}
    (stack,) = detect_stacks(["package.json", lock], files)
    # The command takes the JUnit flag appended to it: npm needs its separator, pnpm its run form.
    assert (stack.runner, stack.test) == ("jest", command)
    assert (stack.junit_report, stack.junit_flag) == ("junit.xml", "--reporters=default --reporters=jest-junit")
    assert stack.requires[-1].endswith("jest-junit@16")


def test_a_script_that_measures_behind_c8_keeps_no_junit_flag():
    files = {"package.json": _package({"test": "c8 --reporter=lcov mocha"}, devDependencies={"mocha": "10"})}
    (stack,) = detect_stacks(["package.json", "package-lock.json"], files)
    assert (stack.runner, stack.junit_flag) == ("covered", "")


def test_a_test_script_without_hooks_stays_the_script():
    files = {"package.json": _package({"test": "jest"}, devDependencies={"jest": "29", "jest-junit": "16"})}
    (stack,) = detect_stacks(["package.json", "package-lock.json"], files)
    assert stack.test == "npm test -- --coverage --coverageReporters=lcov" and stack.notes == ()


def test_the_hooks_note_names_both_hooks_and_runs_the_first():
    scripts = {"pretest": "tsc", "test": "jest", "posttest": "node report.js"}
    files = {"package.json": _package(scripts, devDependencies={"jest": "29", "jest-junit": "16"})}
    (stack,) = detect_stacks(["package.json", "package-lock.json"], files)
    assert stack.notes == (
        "This runs the test runner directly: `npm test` would also run the `pretest` and `posttest` "
        "scripts. Run `npm run pretest` first when the tests need it.",
    )


def test_a_manifest_in_a_data_folder_is_no_unit(tmp_path):
    """A data folder is known from its contents, so only a checkout can tell."""
    files = {"go.mod": "module example.com/app\n", "main.go": "", "main_test.go": ""}
    for i in range(4):
        item = f"backend/data/problems/p{i}"
        files |= {f"{item}/case{n}.json": "{}" for n in range(12)}
        files |= {f"{item}/{name}": "" for name in ("python.py", "Solution.java", "go.go")}
    files["backend/data/problems/p0/package.json"] = _package({"test": "vitest run"})
    _write(tmp_path, files)
    paths = list(files)
    assert "backend/data/problems/p0" in {s.root for s in detect_stacks(paths, files)}
    assert [(s.root, s.language) for s in detect_repo_stacks(tmp_path)] == [("", "go")]


def _walked(root: Path) -> list[str]:
    """The listing as the walk built it before: a pathlib ``relative_to`` per file."""
    from repowise.core.fs_walk import INDEX_BLOCKED_DIRS, walk_repo

    return sorted(
        (Path(d) / name).relative_to(root).as_posix()
        for d, _, names in walk_repo(root, prune_dirs=INDEX_BLOCKED_DIRS)
        for name in names
    )


def test_the_checkout_listing_matches_the_walk_without_ignored_folders(tmp_path, monkeypatch):
    files = {
        ".gitignore": "downloads/\n*.log\n",
        "pyproject.toml": "[project]\nname = 'app'\n",
        "app/a/b/c/deep.py": "",
        "app/debug.log": "",
        "web/package.json": _package({"test": "vitest run"}),
        "web/.gitignore": "cache/\n",
        "web/cache/package.json": _package({"test": "jest"}),
        "web/src/index.js": "",
        "downloads/tool/package.json": _package({"test": "jest"}),
        "downloads/tool/lib/x.js": "",
        "node_modules/dep/package.json": _package(),
        "vendor/lib/go.mod": "module v\n",
    }
    _write(tmp_path, files)
    # Windows without the privilege makes no link; the walk lists a link and never enters it.
    with contextlib.suppress(OSError):
        (tmp_path / "linked").symlink_to(tmp_path / "app", target_is_directory=True)
    ignored = ("downloads/", "web/cache/")
    expected = [p for p in _walked(tmp_path) if not p.startswith(ignored)]
    assert "app/debug.log" in expected  # an ignored file in a walked folder is still listed
    # Separators and the root's spelling do not change the listing.
    monkeypatch.chdir(tmp_path.parent)
    for root in (tmp_path, Path(tmp_path.name), Path(str(tmp_path) + os.sep)):
        assert sorted(stacks._listing(root)) == expected
    assert all("\\" not in p for p in expected)


def test_a_manifest_in_an_ignored_folder_starts_no_stack(tmp_path):
    """Ignored folders hold downloads and build trees the index never reads."""
    _write(tmp_path, {
        ".gitignore": "downloads/\n",
        "package.json": _package({"test": "vitest run"}, devDependencies={"vitest": "^3"}),
        "downloads/tool/package.json": _package({"test": "jest"}),
        "downloads/tool/test/a.test.js": "",
    })
    assert [s.root for s in detect_repo_stacks(tmp_path)] == [""]


def test_an_ignored_folder_git_tracks_a_file_in_lists_only_that_file(tmp_path):
    """Git keeps a tracked file in an ignored folder; the downloads beside it stay out."""
    import subprocess

    _write(tmp_path, {
        ".gitignore": "downloads/\n",
        "package.json": _package({"test": "vitest run"}, devDependencies={"vitest": "^3"}),
        "downloads/.gitkeep": "",
    })
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "-f", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "init"], check=True)
    _write(tmp_path, {"downloads/tool/package.json": _package({"test": "jest"}),
                      "downloads/notes.txt": ""})
    assert sorted(p for p in stacks._listing(tmp_path) if p.startswith("downloads")) == ["downloads/.gitkeep"]
    assert [s.root for s in detect_repo_stacks(tmp_path)] == [""]


def test_delphi_project_gets_a_stack_that_reads_codecoverage_reports():
    paths = ["App.dproj", "App.dpr", "uMain.pas", "Tests/Tests.dproj", "Tests/Tests.dpr", "Tests/uMainTests.pas"]
    (stack,) = detect_stacks(paths, {})
    assert stack.language == "delphi"
    assert stack.runner == "DelphiCodeCoverage"
    assert stack.report_paths() == ("**/CodeCoverage_Summary.xml",)
    assert stack.test == ""  # the build command is the project's own
    assert "CodeCoverage.exe" in stack.notes[0]
    assert "-xml -xmllines" in stack.notes[0]
    assert "Tests/Tests.dpr" in stack.notes[0]


def test_delphi_without_a_test_project_says_so():
    (stack,) = detect_stacks(["App.dproj", "App.dpr", "uMain.pas"], {})
    assert stack.language == "delphi"
    assert stack.to_dict()["command"] is None
    assert "no test project" in stack.to_dict()["reason"]


def test_a_repository_without_delphi_projects_gets_no_delphi_stack():
    stacks_found = detect_stacks(["go.mod", "main.go"], {"go.mod": "module x\n"})
    assert all(s.language != "delphi" for s in stacks_found)


@pytest.mark.parametrize(
    ("manifest", "source", "language", "runner"),
    [
        ("configure.ac", "src/main.c", "c", "autotools"),
        ("CMakeLists.txt", "src/main.cpp", "cpp", "cmake"),
        ("meson.build", "src/main.c", "c", "meson"),
    ],
)
def test_c_and_cpp_build_roots_get_a_stack_with_no_guessed_test_command(
    manifest: str, source: str, language: str, runner: str
):
    (stack,) = detect_stacks([manifest, source], {})
    assert stack.language == language
    assert stack.runner == runner
    assert stack.package_manager is None
    assert stack.test == ""
    out = stack.to_dict()
    assert out["command"] is None and runner in out["reason"]


def test_nested_c_and_cpp_subdirs_and_indexed_cmake_targets_stay_one_root():
    paths = [
        "CMakeLists.txt",
        "src/CMakeLists.txt",
        "src/main.cpp",
        "tests/CMakeLists.txt",
        "third_party/zlib/CMakeLists.txt",
        "package.json",
    ]
    indexed = _index(("cmake", "src", "src/CMakeLists.txt"))
    for units in (None, indexed):
        (stack,) = detect_stacks(paths, {"package.json": "{}"}, units=units)
        assert (stack.root, stack.language, stack.runner) == ("", "cpp", "cmake")
        assert stack.test == ""

    # A nested kept C root ignores nested sub-projects and vendored .cpp files, and
    # build manifests sitting only in skipped dirs stay unknown.
    (nested,) = detect_stacks(
        ["native/CMakeLists.txt", "native/main.c", "native/sub/meson.build", "third_party/dep/x.cpp"],
        {},
    )
    assert (nested.root, nested.language, nested.runner) == ("native", "c", "cmake")
    assert [s.language for s in detect_stacks(["tests/CMakeLists.txt", "third_party/zlib/CMakeLists.txt"], {})] == [
        "unknown"
    ]


# ---------------------------------------------------------------------------
# Test timings ride on the test command
# ---------------------------------------------------------------------------

_MOCHA = "--reporter xunit --reporter-option output=junit.xml,showRelativePaths=true"


@pytest.mark.parametrize(
    ("lock", "timed"),
    [
        # npm hands the flag to the script only after ``--``; pnpm reads ``pnpm test --x`` as its own.
        ("package-lock.json", f"npx --yes c8 --reporter=lcov npm test -- {_MOCHA}"),
        ("pnpm-lock.yaml", f"npx --yes c8 --reporter=lcov pnpm run test {_MOCHA}"),
        ("yarn.lock", f"npx --yes c8 --reporter=lcov yarn test {_MOCHA}"),
    ],
)
def test_mocha_writes_junit_through_its_own_xunit_reporter(lock, timed):
    files = {"package.json": _package({"test": "mocha --check-leaks test/"}, devDependencies={"mocha": "11"})}
    (stack,) = detect_stacks(["package.json", lock], files)
    assert stack.runner == "c8" and stack.junit_report == "junit.xml"
    assert stack.with_junit(stack.test) == timed
    # The runner's own line, for profiling the suite.
    assert stack.suite == "mocha --check-leaks test/"


def test_a_chained_command_takes_no_junit_flag():
    stack = stacks.Stack("node", "jest", junit_report="junit.xml", junit_flag="--reporters=jest-junit")
    assert stack.with_junit("npx c8 jest && npx c8 report") is None
    assert stacks.Stack("java", junit_report="target/surefire-reports").with_junit("mvn verify") == "mvn verify"
    assert stacks.Stack("go").with_junit("go test ./...") is None


def test_go_writes_test2json_events_beside_its_coverage(tmp_path):
    _write(tmp_path, {"go.mod": "module example.com/x\n\ngo 1.22\n", "x_test.go": "package x\n"})
    (stack,) = detect_repo_stacks(tmp_path)
    assert stack.with_junit(stack.test) == "go test -coverprofile=coverage.out ./... -json > go-test.json"
    assert stack.junit_report == "go-test.json"


@pytest.mark.parametrize(
    ("files", "report"),
    [
        ({"pom.xml": "<project><modules><module>a</module></modules></project>"},
         "**/target/surefire-reports/*.xml"),
        ({"build.gradle": "plugins { id 'java' }\n", "settings.gradle": "include 'a'\n"},
         "**/build/test-results/test/*.xml"),
    ],
)
def test_a_multi_module_jvm_build_reads_every_modules_reports(files, report):
    (stack,) = detect_stacks(sorted(files), files)
    assert stack.junit_report == report


def test_pytest_with_per_test_contexts_runs_on_the_c_tracer(tmp_path):
    _write(tmp_path, {"pyproject.toml": '[project]\nname = "app"\n', "app/__init__.py": "",
                      "tests/test_app.py": "def test_x():\n    pass\n"})
    (stack,) = detect_repo_stacks(tmp_path)
    assert "--cov-context=test" in stack.test
    assert stack.environ() == {"COVERAGE_CORE": "ctrace"}


def test_an_unknown_pinned_package_manager_is_refused_in_one_line():
    files = {"package.json": _package(
        {"test": "nub exec --node vitest run"}, packageManager="nub@0.8.3", devDependencies={"vitest": "^4.1.5"},
    )}
    (stack,) = detect_stacks(["package.json", "pnpm-lock.yaml"], files)
    # No install is guessed; the runner runs through npx, which fails fast when it is missing.
    assert (stack.package_manager, stack.requires) == ("nub", ())
    assert stack.test.startswith("npx --no vitest run --coverage.enabled")
    (note,) = stack.notes
    assert note == ("`package.json` pins `nub` as its package manager, which Repowise does not know, so it "
                    'prints no install: install the dependencies and `@vitest/coverage-v8@^4.1.5` with nub first.')
    assert stack.suite == "vitest run" and stack.junit_report == "junit.xml"
    assert "nub" in stack.setup[-1] and not any("cache:" in line for line in stack.setup)


def test_an_unknown_package_manager_with_a_script_it_cannot_run_has_no_command():
    files = {"package.json": _package({"test": "nub run build && nub exec --node vitest run"},
                                      packageManager="nub@0.8.3")}
    (stack,) = detect_stacks(["package.json"], files)
    assert stack.test == "" and stack.to_dict()["reason"].startswith("`package.json` pins `nub`")


def test_a_pinned_mocha_unit_runs_mocha_from_node_modules_under_c8():
    files = {"package.json": _package({"test": "mocha test/"}, packageManager="nub@0.8.3")}
    (stack,) = detect_stacks(["package.json"], files)
    # c8 is fetched as for every Mocha unit; mocha itself is never fetched.
    assert stack.test == "npx --yes c8 --reporter=lcov mocha test/"


def test_rust_without_nextest_config_keeps_coverage_command_and_adds_note():
    files = {"Cargo.toml": '[package]\nname = "my_app"\n', "src/main.rs": "fn main() {}\n"}
    (stack,) = detect_stacks(list(files), files)
    assert stack.test == "cargo llvm-cov --lcov --output-path lcov.info"
    assert stack.junit_report == ""
    assert any("cargo-nextest" in n for n in stack.notes)


def test_rust_with_nextest_config_runs_llvm_cov_nextest_and_sets_junit_report():
    files = {
        "Cargo.toml": '[package]\nname = "my_app"\n',
        "src/main.rs": "fn main() {}\n",
        ".config/nextest.toml": '[profile.ci.junit]\npath = "junit.xml"\n',
    }
    (stack,) = detect_stacks(sorted(files), files)
    assert stack.test == "cargo llvm-cov nextest --profile ci --lcov --output-path lcov.info"
    assert stack.junit_report == "target/nextest/ci/junit.xml"
    assert stack.prepare == (
        "- uses: taiki-e/install-action@cargo-llvm-cov",
        "- uses: taiki-e/install-action@cargo-nextest",
    )
    assert stack.requires == ("cargo install cargo-llvm-cov", "cargo install cargo-nextest")
    assert stack.notes == ()


def test_rust_with_nextest_target_prefixed_path():
    files = {
        "Cargo.toml": '[package]\nname = "my_app"\n',
        "src/main.rs": "fn main() {}\n",
        ".config/nextest.toml": '[profile.ci.junit]\npath = "target/junit.xml"\n',
    }
    (stack,) = detect_stacks(sorted(files), files)
    assert stack.junit_report == "target/nextest/ci/target/junit.xml"


def test_rust_with_nextest_workspace_and_custom_profile():
    files = {
        "Cargo.toml": '[workspace]\nmembers = ["app"]\n',
        "app/Cargo.toml": '[package]\nname = "app"\n',
        "app/src/main.rs": "fn main() {}\n",
        ".config/nextest.toml": '[profile.default.junit]\npath = "reports/nextest.xml"\n',
    }
    (stack,) = detect_stacks(sorted(files), files)
    assert stack.test == "cargo llvm-cov nextest --profile default --workspace --lcov --output-path lcov.info"
    assert stack.junit_report == "target/nextest/default/reports/nextest.xml"
    assert stack.notes == ()


def test_rust_detects_nextest_config_from_ancestor_directory(tmp_path: Path):
    _write(
        tmp_path,
        {
            ".config/nextest.toml": '[profile.ci.junit]\npath = "junit.xml"\n',
            "crates/core/Cargo.toml": '[package]\nname = "core"\n',
            "crates/core/src/lib.rs": "pub fn f() {}\n",
        },
    )
    stacks = detect_repo_stacks(tmp_path)
    (stack,) = [s for s in stacks if s.language == "rust"]
    assert stack.test == "cargo llvm-cov nextest --profile ci --lcov --output-path lcov.info"
    assert stack.junit_report == "target/nextest/ci/junit.xml"


def test_a_setup_module_inside_a_package_is_no_python_unit():
    """CTFd's ``CTFd/constants/setup.py`` is a module of the package, not a project to pip install."""
    paths = ["pyproject.toml", "CTFd/__init__.py", "CTFd/constants/__init__.py", "CTFd/constants/setup.py",
             "tests/test_app.py"]
    files = {"pyproject.toml": '[project]\nname = "ctfd"\n',
             "CTFd/constants/setup.py": "from CTFd.constants import RawEnum\n"}
    found = _python_by_root(dict.fromkeys(paths, "") | files)
    assert set(found) == {""} and found[""].test_ignores == ()
    # A nested flat-layout project whose setup.py builds with setuptools keeps its unit.
    files["CTFd/constants/setup.py"] = "from setuptools import setup\nsetup(name='c')\n"
    assert set(_python_by_root(dict.fromkeys(paths, "") | files)) == {"", "CTFd/constants"}
