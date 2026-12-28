from __future__ import annotations

import os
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
    """The lookup variables as a user has them: unset, and put back afterwards."""
    monkeypatch.setattr(programs, "_users", {})
    for name in ("PYTHONSAFEPATH", "NoDefaultCurrentDirectoryInExePath"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


def test_a_typed_command_gets_the_users_own_environment(lookups, monkeypatch) -> None:
    before = dict(os.environ)
    programs.look_outside_the_working_folder()
    assert os.environ["PYTHONSAFEPATH"] == "1"
    assert programs.user_environ() == before
    print_it = f'"{sys.executable}" -c "import os; print(os.environ.get(\'PYTHONSAFEPATH\'))"'
    assert run_command(print_it).output_tail.strip() == "None"


def test_a_setting_of_the_user_stays_theirs(lookups, monkeypatch) -> None:
    monkeypatch.setenv("PYTHONSAFEPATH", "yes")
    programs.look_outside_the_working_folder()
    assert programs.user_environ()["PYTHONSAFEPATH"] == "yes"


def test_an_empty_setting_of_the_user_is_handed_back(lookups, monkeypatch) -> None:
    environ = {"PYTHONSAFEPATH": ""}  # Windows drops an empty variable from os.environ itself
    monkeypatch.setattr(os, "environ", environ)
    programs.look_outside_the_working_folder()
    assert environ["PYTHONSAFEPATH"] == "1"
    assert programs.user_environ() == {"PYTHONSAFEPATH": ""}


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
    entry, lookups, tmp_path
) -> None:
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
