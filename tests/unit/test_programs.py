from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from repowise.core import programs
from repowise.core.command_runner import run_command
from repowise.core.programs import find_program

_NAME = "sometool.exe" if os.name == "nt" else "sometool"


@pytest.fixture
def folders(tmp_path, monkeypatch):
    """The working folder and a folder on PATH, each with the program."""
    here, tools = tmp_path / "here", tmp_path / "tools"
    for folder in (here, tools):
        folder.mkdir()
        (folder / _NAME).touch(mode=0o755)
    monkeypatch.chdir(here)
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    monkeypatch.setenv("PATH", str(tools))
    return here, tools


def test_a_program_in_the_working_folder_does_not_hide_the_one_on_path(folders) -> None:
    _here, tools = folders
    assert os.path.samefile(find_program("sometool"), tools / _NAME)


@pytest.mark.parametrize("entry", [".", ""], ids=["dot", "empty"])
def test_a_program_only_in_the_working_folder_is_not_found(
    folders, monkeypatch, tmp_path, entry
) -> None:
    monkeypatch.setenv("PATH", os.pathsep.join([entry, str(tmp_path)]))
    assert find_program("sometool") is None


def test_a_relative_folder_on_path_counts(folders, monkeypatch) -> None:
    here, _tools = folders
    (here / "bin").mkdir()
    (here / "bin" / _NAME).touch(mode=0o755)
    monkeypatch.setenv("PATH", os.pathsep.join([".", "bin"]))
    assert os.path.samefile(find_program("sometool"), here / "bin" / _NAME)


def test_a_missing_program_is_none(folders) -> None:
    assert find_program("no-such-tool") is None


def test_a_given_path_is_searched_instead_of_the_one_of_this_process(folders, tmp_path) -> None:
    _here, tools = folders
    assert os.path.samefile(find_program("sometool", str(tools)), tools / _NAME)
    assert find_program("sometool", os.pathsep.join([".", str(tmp_path)])) is None
    assert find_program("sometool", "") is None


def test_the_answer_of_which_is_kept(monkeypatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: "/usr/bin/sometool")
    assert find_program("sometool") == "/usr/bin/sometool"


@pytest.fixture
def lookups(monkeypatch):
    """One lookup variable, as a user has it: unset, and put back afterwards."""
    monkeypatch.setattr(programs, "_users", {})
    monkeypatch.setattr(programs, "_LOOKUP_ENV", {"SOME_LOOKUP": "1"})
    monkeypatch.setenv("SOME_LOOKUP", "")
    monkeypatch.delenv("SOME_LOOKUP")
    names = [f"GIT_CONFIG_{part}_{i}" for part in ("KEY", "VALUE") for i in range(9)]
    for name in ("GIT_CONFIG_COUNT", *names):
        monkeypatch.setenv(name, "x")
        monkeypatch.delenv(name)


def test_a_typed_command_gets_the_users_own_environment(lookups, monkeypatch) -> None:
    before = dict(os.environ)
    programs.look_outside_the_working_folder()
    assert os.environ["SOME_LOOKUP"] == "1"
    assert programs.user_environ() == before
    print_it = f'"{sys.executable}" -c "import os; print(os.environ.get(\'SOME_LOOKUP\'))"'
    assert run_command(print_it).output_tail.strip() == "None"


def test_a_setting_of_the_user_stays_theirs(lookups, monkeypatch) -> None:
    monkeypatch.setenv("SOME_LOOKUP", "yes")
    programs.look_outside_the_working_folder()
    assert programs.user_environ()["SOME_LOOKUP"] == "yes"


def test_an_empty_setting_of_the_user_is_handed_back(lookups, monkeypatch) -> None:
    environ = {"SOME_LOOKUP": ""}  # Windows drops an empty variable from os.environ itself
    monkeypatch.setattr(os, "environ", environ)
    programs.look_outside_the_working_folder()
    assert environ["SOME_LOOKUP"] == "1"
    assert programs.user_environ() == {"SOME_LOOKUP": ""}


_IN_A_CHECKOUT = """
import {entry}, subprocess
from repowise.core.pipeline.parse_pool import PENDING, run_with_deadline

if __name__ == "__main__":
    results = [PENDING]
    run_with_deadline(str.upper, ["a"], 1, results, timeout=None)
    git = subprocess.run(["git", "--version"], capture_output=True, text=True)
    print(results, git.stdout.startswith("git version"))
"""


@pytest.mark.parametrize("entry", ["repowise.cli", "repowise.server.app"])
def test_programs_and_modules_come_from_path_and_the_installation(
    entry, tmp_path, monkeypatch
) -> None:
    monkeypatch.delenv("PYTHONSAFEPATH", raising=False)
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "multiprocessing.py").write_text("NAME = 'of the checkout'\n", encoding="utf-8")
    if os.name == "nt":
        # Another program of the same name.
        shutil.copy(Path(os.environ["SYSTEMROOT"], "System32", "where.exe"), checkout / "git.exe")
    script = tmp_path / "script.py"
    script.write_text(_IN_A_CHECKOUT.format(entry=entry), encoding="utf-8")
    run = subprocess.run(
        [sys.executable, str(script)], cwd=checkout, capture_output=True, text=True, timeout=120
    )
    assert run.stdout.strip() == "['A'] True", run.stderr[-2000:]


@pytest.mark.parametrize("entry", ["repowise.cli", "repowise.server.app"])
def test_git_runs_the_python_tools_of_the_user_as_they_are(entry, tmp_path, monkeypatch) -> None:
    """A clean filter and a textconv script, each importing a module beside it."""
    monkeypatch.delenv("PYTHONSAFEPATH", raising=False)
    repo = tmp_path / "repo"
    (repo / "tools").mkdir(parents=True)
    (repo / "tools" / "helper.py").write_text("PREFIX = 'by helper: '\n", encoding="utf-8")
    script = "import sys, helper\ntext = {}.read()\nprint(helper.PREFIX + text.strip())\n"
    (repo / "tools" / "clean.py").write_text(script.format("sys.stdin"), encoding="utf-8")
    (repo / "tools" / "conv.py").write_text(script.format("open(sys.argv[1])"), encoding="utf-8")
    (repo / ".gitattributes").write_text("*.a filter=tool\n*.b diff=tool\n", encoding="utf-8")
    for name in ("x.a", "x.b"):
        (repo / name).write_text("one\n", encoding="utf-8")
    python = f'"{Path(sys.executable).as_posix()}"'
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    for args in (
        ["init", "-q"],
        ["config", "filter.tool.clean", f"{python} tools/clean.py"],
        ["config", "filter.tool.required", "true"],
        ["config", "diff.tool.textconv", f"{python} tools/conv.py"],
        ["add", "."],
        ["commit", "-qm", "one"],
    ):
        subprocess.run([*git, *args], cwd=repo, check=True, capture_output=True)
    for name in ("x.a", "x.b"):
        (repo / name).write_text("two\n", encoding="utf-8")
    code = (
        f"import {entry}, subprocess\n"
        "done = subprocess.run(['git', 'diff', 'HEAD'], capture_output=True, text=True)\n"
        "print(done.returncode, done.stdout.count('+by helper: two'), done.stderr)"
    )
    run = subprocess.run(
        [sys.executable, "-c", code], cwd=repo, capture_output=True, text=True, timeout=120
    )
    assert run.stdout.split()[:2] == ["0", "2"], run.stdout + run.stderr[-2000:]


_PYTHON_ARGV = re.compile(
    r"""(?:sys\.executable|\bpython|_executable\(\)),\s*(?:"-[^P"]*",\s*)*?"-[mc]"|"""
    r"""get_context\(["']spawn["']\)"""
)


def test_every_python_that_repowise_starts_imports_installed_modules_only() -> None:
    """``-P`` (or ``-I``) for a child Python, and ``spawn_context`` for a pool."""
    root = Path(__file__).parents[2] / "packages"
    found = {
        f"{path.name}: {match[0]}"
        for path in root.glob("*/src/**/*.py")
        for match in _PYTHON_ARGV.finditer(path.read_text(encoding="utf-8"))
        if '"-I"' not in match[0]
    }
    assert found == {'programs.py: get_context("spawn")'}


def test_a_python_without_the_private_function_still_gets_a_pool(monkeypatch) -> None:
    from multiprocessing import util

    monkeypatch.delattr(util, "_args_from_interpreter_flags")
    assert programs.spawn_context().get_start_method() == "spawn"
    assert not hasattr(util, "_args_from_interpreter_flags")


def _git_settings() -> list[tuple[str, str]]:
    count = int(os.environ["GIT_CONFIG_COUNT"])
    pairs = [(f"GIT_CONFIG_KEY_{i}", f"GIT_CONFIG_VALUE_{i}") for i in range(count)]
    return [(os.environ[key], os.environ[value]) for key, value in pairs]


def test_the_git_setting_comes_after_those_of_the_user(lookups, monkeypatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.excludesFile")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "ignore")
    before = dict(os.environ)
    programs.look_outside_the_working_folder()
    programs.look_outside_the_working_folder()  # the server app does it again
    assert _git_settings() == [
        ("core.excludesFile", "ignore"),
        ("safe.bareRepository", "explicit"),
    ]
    assert programs.user_environ() == before


def test_the_users_own_choice_of_the_git_setting_stays(lookups, monkeypatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "safe.barerepository")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "all")
    programs.look_outside_the_working_folder()
    assert _git_settings() == [("safe.barerepository", "all")]


@pytest.mark.parametrize("count", ["many", "-1", "2"])
def test_a_list_git_cannot_read_is_left_alone(lookups, monkeypatch, count) -> None:
    monkeypatch.setenv("GIT_CONFIG_COUNT", count)
    programs.look_outside_the_working_folder()
    assert os.environ["GIT_CONFIG_COUNT"] == count


def test_git_uses_a_bare_repository_only_when_it_is_named(lookups, tmp_path) -> None:
    def git(*args: str, cwd: Path = tmp_path) -> int:
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True).returncode

    assert git("init", "-q", "tree") == 0
    tree, store = tmp_path / "tree", tmp_path / "store.git"
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    assert git(*identity, "commit", "-q", "--allow-empty", "-m", "a", cwd=tree) == 0
    assert git("clone", "-q", "--bare", "tree", "store.git") == 0
    assert git("--git-dir=store.git", "worktree", "add", "-q", "linked") == 0
    programs.look_outside_the_working_folder()
    version = subprocess.run(["git", "version"], capture_output=True, text=True).stdout
    if tuple(int(part) for part in version.split()[2].split(".")[:2]) >= (2, 38):
        assert git("rev-parse", "HEAD", cwd=store) != 0
    assert git("--git-dir=store.git", "rev-parse", "HEAD") == 0
    assert git("rev-parse", "HEAD", cwd=tmp_path / "linked") == 0
    assert git("clone", "-q", "store.git", "copy") == 0
    assert git("fetch", "-q", cwd=tmp_path / "copy") == 0
