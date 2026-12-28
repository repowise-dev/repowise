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
