"""CLI test configuration.

Home isolation (``_isolated_home``) lives in ``tests/unit/conftest.py`` and
covers every unit test. CLI tests also pin ``Path.home`` to that directory, so
a command that writes user-level config cannot reach the real one even through
a variable the shared fixture does not move.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.unit._cli_runner import split_runner


@pytest.fixture(autouse=True)
def _pinned_home(_isolated_home, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: _isolated_home)


@pytest.fixture(autouse=True)
def _unicode_terminal(monkeypatch):
    """Pin the Unicode glyphs, whatever stdout the test runner itself has.

    Glyphs follow the encoding stdout had when ``repowise.cli`` was imported, so
    a ``-s`` run on a cp1252 pipe would otherwise switch every test to ASCII.
    Tests of the ASCII forms set the encoding themselves.
    """
    from repowise.cli import _stdio

    monkeypatch.setattr(_stdio, "_original_stdout_encoding", "utf-8")


@pytest.fixture
def repowise_on_path(tmp_path, monkeypatch) -> Path:
    """A PATH whose one folder holds ``repowise``, with no environment activated."""
    script = tmp_path / "on-path" / ("repowise.exe" if os.name == "nt" else "repowise")
    script.parent.mkdir()
    script.touch(mode=0o755)
    monkeypatch.setenv("PATH", str(script.parent))
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    monkeypatch.delenv("CONDA_PREFIX", raising=False)
    return script


@pytest.fixture
def instrumented(monkeypatch):
    """Run a command group under the root's telemetry wrapper.

    Returns ``run(group, args) -> (result, fields)``: the ``CliRunner`` result
    and the keyword arguments of the one ``command_run`` event recorded.
    """

    from repowise.cli._instrumented_group import InstrumentedGroup
    from repowise.cli.platform import telemetry

    recorded: list[dict] = []
    monkeypatch.setattr(telemetry, "maybe_show_notice", lambda: None)
    monkeypatch.setattr(telemetry, "record_command_run", lambda **kw: recorded.append(kw))

    def run(group, args):
        # Outcome fields are per process; a test that called a command's helper
        # outside the group (init's, say) leaves some behind in this worker.
        telemetry.drain_command_outcome()
        root = InstrumentedGroup("repowise")
        root.add_command(group)
        result = split_runner().invoke(root, [group.name, *args])
        assert len(recorded) == 1, result.output
        return result, recorded.pop()

    return run
