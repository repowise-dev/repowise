"""A dependency that a PYTHONPATH folder hides is named as that, not as a broken install."""

from __future__ import annotations

import json
import os
import shutil
import sys
import sysconfig
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli import _hidden_dependency
from repowise.cli._hidden_dependency import hidden_dependency
from repowise.cli.main import cli


@pytest.fixture
def folders(tmp_path: Path, monkeypatch) -> tuple[Path, Path]:
    """The install's own packages and another Python's, both holding ``compiled``."""
    own, other = tmp_path / "own", tmp_path / "other"
    for folder in (own, other):
        (folder / "compiled").mkdir(parents=True)
        (folder / "compiled" / "__init__.py").write_text("", encoding="utf-8")
    (own / "compiled" / "_speed.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(sysconfig, "get_path", lambda _kind: str(own))
    monkeypatch.syspath_prepend(str(other))
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(tmp_path / "gone"), str(other)]))
    return own, other


def _failure() -> ImportError:
    return ModuleNotFoundError("No module named 'compiled._speed'", name="compiled._speed")


def test_the_folder_and_the_way_out_are_named(folders) -> None:
    what, step = hidden_dependency(_failure())

    assert str(folders[1]) in what
    assert "'compiled'" in what
    assert "Clear PYTHONPATH" in step


def test_a_library_that_rewords_the_failure_is_read_through_its_cause(folders) -> None:
    reworded = ImportError("install it with: pip install wrapper[compiled]")
    reworded.__cause__ = _failure()

    what, _step = hidden_dependency(reworded)

    assert "compiled._speed" in what
    assert "pip install" not in what


def test_a_library_file_that_does_not_load_is_placed_by_its_path(folders) -> None:
    path = folders[1] / "compiled" / "_speed.cp313-win_amd64.pyd"
    failed = ImportError("DLL load failed while importing _speed", name="_speed", path=str(path))

    what, _step = hidden_dependency(failed)

    assert "'compiled'" in what


@pytest.mark.parametrize(
    "case",
    [
        "no_variable",
        "variable_not_used",
        "own_folder",
        "no_own_copy",
        "module_in_neither",
        "only_a_directory",
        "runs_repowise",
    ],
)
def test_nothing_is_claimed_when_the_variable_may_not_be_the_cause(
    folders, monkeypatch, case
) -> None:
    own, other = folders
    if case == "no_variable":
        monkeypatch.delenv("PYTHONPATH")
    elif case == "variable_not_used":
        monkeypatch.setattr(sys, "path", [p for p in sys.path if p != str(other)])
    elif case == "own_folder":
        monkeypatch.syspath_prepend(str(own))
        monkeypatch.setenv("PYTHONPATH", str(own))
    elif case == "module_in_neither":
        (own / "compiled" / "_speed.py").unlink()
    elif case == "runs_repowise":
        monkeypatch.setattr(_hidden_dependency, "__file__", str(other / "repowise" / "x.py"))
    elif case == "no_own_copy":
        shutil.rmtree(own / "compiled")
    else:
        (other / "compiled" / "__init__.py").unlink()

    assert hidden_dependency(_failure()) is None


@pytest.mark.parametrize("command", ["mcp", "status"])
def test_a_command_ends_with_the_cause_and_no_traceback(
    folders, monkeypatch, tmp_path: Path, command: str
) -> None:
    from repowise.cli.commands import mcp_cmd, status_cmd

    def broken(*_args, **_kwargs):
        raise _failure()

    monkeypatch.setattr(mcp_cmd, "_start", broken)
    monkeypatch.setattr(status_cmd.status_command, "callback", broken)

    result = CliRunner().invoke(cli, [command, str(tmp_path)])

    flat = "".join(result.output.split())
    assert result.exit_code == 1
    assert "".join(str(folders[1]).split()) in flat
    assert "ClearPYTHONPATH" in flat
    assert "Reinstall" not in flat
    assert "Traceback" not in flat


def test_a_json_run_gets_the_cause_as_its_document(folders, monkeypatch, tmp_path: Path) -> None:
    from repowise.cli.commands import status_cmd

    def broken(*_args, **_kwargs):
        raise _failure()

    monkeypatch.setattr(status_cmd.status_command, "callback", broken)

    result = CliRunner().invoke(cli, ["status", str(tmp_path), "--format", "json"])

    payload = json.loads(result.output)
    assert result.exit_code == 1
    assert "'compiled'" in payload["error"]
    assert "Clear PYTHONPATH" in payload["remedy"]
