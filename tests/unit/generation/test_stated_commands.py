"""The commands Getting Started may print are the ones the repository states."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.generation.onboarding.docs import doc_sections, is_dev_doc, is_user_doc
from repowise.core.generation.onboarding.stated_commands import stated_commands


def _write(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        file = root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
    return root


def _commands(root: Path, files: dict[str, str]) -> list[str]:
    return [c.command for c in stated_commands(_write(root, files))]


def test_a_makefile_gives_its_task_targets_with_their_lines(tmp_path: Path) -> None:
    makefile = (
        ".PHONY: test\n"
        "build-arm:\n\tgo build\n"
        "build-amd64:\n\tgo build\n"
        "build:\n\tgo build\n"
        "test: build\n\tgo test ./...\n"
        "obscure:\n\ttrue\n"
        "$(OUT)/test:\n\ttrue\n"
    )
    found = stated_commands(_write(tmp_path, {"Makefile": makefile}))
    # The plainest two of a family, and nothing a contributor would not run.
    assert [c.command for c in found] == ["make build", "make build-arm", "make test"]
    assert found[-1].cite == "Makefile:8"


def test_a_just_recipe_that_needs_an_argument_is_not_a_command(tmp_path: Path) -> None:
    justfile = "test *options:\n  pytest\nlint path:\n  ruff\nserve port='8000':\n  run\nx := 'test'\n"
    assert _commands(tmp_path, {"justfile": justfile}) == ["just serve", "just test"]


def test_tox_and_pyproject_give_their_named_tasks(tmp_path: Path) -> None:
    files = {
        "tox.ini": "[tox]\nenvlist = py\n[testenv]\ncommands = pytest\n[testenv:lint]\n"
        "commands = ruff\n[testenv:py311]\ndeps = x\n",
        "pyproject.toml": '[tool.poe.tasks]\ntest = "pytest"\n_test_hidden = "x"\n'
        '[tool.hatch.envs.default.scripts]\nlint = "ruff"\n',
    }
    assert _commands(tmp_path, files) == ["tox", "tox -e lint", "poe test", "hatch run lint"]


def test_a_pyproject_saved_with_a_bom_states_the_same_tasks(tmp_path: Path) -> None:
    text = '[tool.poe.tasks]\ntest = "pytest"\n'
    assert _commands(tmp_path / "plain", {"pyproject.toml": text}) == ["poe test"]
    bom = tmp_path / "bom"
    bom.mkdir()
    (bom / "pyproject.toml").write_text(text, encoding="utf-8-sig")
    assert [c.command for c in stated_commands(bom)] == ["poe test"]


def test_a_task_is_cited_at_its_own_declaration(tmp_path: Path) -> None:
    files = {
        "tox.ini": "# configure [testenv]\n[testenv]\n",
        "pyproject.toml": 'deps = ["pytest", "lint"]\n[tool.poe.tasks]\ntest = "pytest"\n'
        '"test; echo" = "x"\n[tool.poe.tasks."lint"]\ncmd = "ruff"\n[tool.x]\ntest = 1\n',
    }
    found = stated_commands(_write(tmp_path, files))
    assert [(c.command, c.cite) for c in found] == [
        ("tox", "tox.ini:2"),
        ("poe test", "pyproject.toml:3"),
        ("poe lint", "pyproject.toml:5"),
    ]


def test_a_makefile_variable_that_holds_rules_declares_none(tmp_path: Path) -> None:
    makefile = "define HELP\ncheck: all\nendef\ntest:\n\tgo test\n"
    found = stated_commands(_write(tmp_path, {"Makefile": makefile}))
    assert [(c.command, c.line) for c in found] == [("make test", 4)]


def _workflow(steps: str, *, on: str = "[pull_request]", job: str = "") -> str:
    return f"on: {on}\njobs:\n  a:\n    runs-on: x\n{job}    steps:\n{steps}"


def test_ci_gives_the_lines_a_contributor_can_type(tmp_path: Path) -> None:
    steps = (
        "      - run: |\n"
        "          npm install && npm run build\n"
        "          pip install -r requirements.txt\n"
        "          pip install coveralls\n"
        "          # cargo test\n"
        "          echo go test\n"
        "          for d in a b; do\n"
        "            go test ./$d\n"
        "            go build ./...\n"
        "          done\n"
        "          pytest --junit=$OUT\n"
        "          cargo test --all \\\n"
        "            --locked\n"
        "          npm test && npm publish --tag ci\n"
        "          pytest & twine upload dist/*\n"
        "          npm install & npm test\n"
        "          pytest tests/upload/ 2>&1\n"
        "          black --version\n"
        "          pytest tests/ &&\n"
        "          npm test\n"
        "          go test ./...\n"
        "      - run: npm test\n"
        "        working-directory: web\n"
        "      - run: |\n"
        "          cd web\n"
        "          npm run build\n"
        "      - run: ./gradlew build ${{ matrix.args }}\n"
        "      - run: ./gradlew check\n"
        '      - run: "pytest tests/\\x75nit"\n'
    )
    found = stated_commands(_write(tmp_path, {".github/workflows/ci.yml": _workflow(steps)}))
    assert [c.command for c in found] == [
        "npm install && npm run build",
        "pip install -r requirements.txt",
        "pytest tests/upload/ 2>&1",
        "go test ./...",
        "./gradlew check",
    ]
    lines = (tmp_path / ".github/workflows/ci.yml").read_text(encoding="utf-8").splitlines()
    assert all(c.command in lines[c.line - 1] for c in found)


@pytest.mark.parametrize(
    "text",
    [
        _workflow("      - run: npm test\n", on="[release]"),
        _workflow("      - run: npm test\n", job="    defaults:\n      run:\n        working-directory: w\n"),
        "on: [pull_request\n  nope",
        "- just\n- a list\n",
        "on: pull_request\njobs:\n  a: none\n  b:\n    steps: none\n",
    ],
)
def test_ci_that_does_not_check_a_change_from_the_root_gives_nothing(
    tmp_path: Path, text: str
) -> None:
    assert _commands(tmp_path, {".github/workflows/a.yml": text}) == []


@pytest.mark.parametrize(
    "steps",
    [
        "      - run: mkdir build && cd build\n      - run: >\n          pytest tests\n          -x\n",
        "      - run: |\n          mkdir build && cd build\n          make check\n",
        "      - run: make test\n        if: github.event_name == 'push'\n",
        "      - run: |\n          cat > Makefile <<EOF\n          make test\n          EOF\n",
    ],
)
def test_ci_lines_that_do_not_run_as_written_from_the_root_are_left_out(
    tmp_path: Path, steps: str
) -> None:
    assert _commands(tmp_path, {".github/workflows/a.yml": _workflow(steps)}) == []


def test_a_step_that_runs_on_a_push_and_on_a_change_is_read(tmp_path: Path) -> None:
    either = "github.event_name == 'push' || github.event_name == 'pull_request'"
    steps = f"      - run: make test\n        if: {either}\n"
    assert _commands(tmp_path, {".github/workflows/a.yml": _workflow(steps)}) == ["make test"]


def test_a_ci_command_is_cited_at_the_step_that_runs_it_from_the_root(tmp_path: Path) -> None:
    steps = "      - run: npm test\n        working-directory: web\n      - run: npm test\n"
    found = stated_commands(_write(tmp_path, {".github/workflows/a.yml": _workflow(steps)}))
    assert [(c.command, c.line) for c in found] == [("npm test", 8)]


@pytest.mark.parametrize(
    "text",
    [
        "on: 1\njobs: 2\n",
        "on: pull_request\njobs:\n  a:\n    steps: 3\n",
        "on: pull_request\njobs: {a: {steps: [1, {run: [x]}, {run: 2024-02-30}]}}\n",
        "on: pull_request_target\njobs: {a: {steps: [{run: npm test}]}}\n",
        'on: pull_request\njobs: {a: {steps: [{run: "pytest \\U00110000"}]}}\n',
        "script: 5\ntest: {script: {a: b}}\n",
        "\x00",
    ],
)
def test_a_malformed_ci_file_states_nothing(tmp_path: Path, text: str) -> None:
    assert _commands(tmp_path, {".github/workflows/a.yml": text, ".gitlab-ci.yml": text}) == []


@pytest.mark.parametrize("value", ["", "9" * 5000, "[" * 3000 + "]" * 3000])
def test_a_pyproject_that_cannot_be_read_states_nothing(tmp_path: Path, value: str) -> None:
    text = f"[tool.poe.tasks]\ntest = 'pytest'\n[tool.x]\na = {value}\n"
    assert _commands(tmp_path, {"pyproject.toml": text}) == []


def test_a_malformed_pyproject_with_a_bom_states_nothing(tmp_path: Path) -> None:
    bom = tmp_path / "bom"
    bom.mkdir()
    (bom / "pyproject.toml").write_text("[tool.poe.tasks\ntest = 'pytest'\n", encoding="utf-8-sig")
    assert stated_commands(bom) == []


def test_a_gitlab_job_that_does_not_check_a_change_is_left_out(tmp_path: Path) -> None:
    text = (
        "deploy: {only: [main], script: [make build]}\n"
        "ship: {environment: prod, script: [make check]}\n"
        "web: {before_script: [cd web], script: [npm test]}\n"
        "main: {except: [merge_requests], script: [make lint]}\n"
        "push: {rules: [{if: $X == 'merge_request_event', when: never}], script: [make docs-build]}\n"
        "test:\n  rules:\n    - if: $CI_PIPELINE_SOURCE == 'merge_request_event'\n"
        "  script: [make test]\n"
    )
    assert _commands(tmp_path, {".gitlab-ci.yml": text}) == ["make test"]


def test_gitlab_ci_scripts_are_read(tmp_path: Path) -> None:
    text = ".web:\n  script: npm test\nstages: [test]\ntest:\n  script:\n    - bundle install\n    - bundle exec rake test\n"
    assert _commands(tmp_path, {".gitlab-ci.yml": text}) == [
        "bundle install",
        "bundle exec rake test",
    ]


def test_no_files_and_no_checkout_state_nothing(tmp_path: Path) -> None:
    assert stated_commands(tmp_path) == []
    assert stated_commands(None) == []


@pytest.mark.parametrize(
    "path",
    ["docs/users-guide/intro.rst", "docs/user_guide/a.md", "docs/setup.md", "docs/tutorials/a.md"],
)
def test_user_documentation_goes_by_many_names(path: str) -> None:
    assert is_user_doc(path)
    assert not is_dev_doc(path)


def test_documentation_about_the_repository_itself_is_not_for_its_users() -> None:
    assert is_dev_doc("docs/dev/setup.md")
    assert not is_user_doc("docs/reference/api.md")


def test_a_translation_beside_its_english_page_is_not_read_twice() -> None:
    body = b"# Install\n\nRun it.\n"
    paths = [
        "docs/guide/install.md",
        "docs/guide/install.de.md",
        "docs/guide/install-zh-CN.md",
        "docs/guide/install-fr.md",
        "docs/guide/install-go.md",
        "docs/en/start.md",
        "docs/zh/start.md",
        # A two-letter folder is a language only beside an English one.
        "docs/guide/go/install.md",
        "docs/guide/notes.fr.md",
        # Written in one language only.
        "docs/fr/installation.md",
        # Two letters that name no language.
        "docs/ci/start.md",
        "docs/guide/install.ts.md",
    ]
    read = {s.path for s in doc_sections(dict.fromkeys(paths, body))}
    assert set(paths) - read == {
        "docs/guide/install.de.md",
        "docs/guide/install-zh-CN.md",
        "docs/guide/install-fr.md",
        "docs/zh/start.md",
    }
