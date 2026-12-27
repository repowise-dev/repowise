from __future__ import annotations

import os
import shutil

import pytest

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


def test_a_program_only_in_the_working_folder_is_not_found(folders, monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(tmp_path)]))
    assert find_program("sometool") is None


def test_a_missing_program_is_none(folders) -> None:
    assert find_program("no-such-tool") is None


def test_the_answer_of_which_is_kept(monkeypatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: "/usr/bin/sometool")
    assert find_program("sometool") == "/usr/bin/sometool"
