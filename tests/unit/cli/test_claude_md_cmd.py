"""Tests for the ``generate-claude-md`` command boundary."""

from __future__ import annotations

import json
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from repowise.cli.commands import claude_md_cmd
from repowise.cli.main import cli
from repowise.core.workspace.config import WORKSPACE_DATA_DIR, WorkspaceConfig
from repowise.core.workspace.cross_repo import (
    CROSS_REPO_EDGES_FILENAME,
    CrossRepoCoChange,
    CrossRepoOverlay,
)


@pytest.mark.parametrize(
    ("extra_args", "expected_verbose"),
    [([], False), (["--verbose"], True)],
)
def test_generate_claude_md_configures_logging_before_target_resolution(
    monkeypatch: pytest.MonkeyPatch,
    extra_args: list[str],
    expected_verbose: bool,
) -> None:
    events: list[tuple[str, bool | None]] = []

    def fake_configure_cli_logging(*, verbose: bool = False) -> None:
        events.append(("logging", verbose))

    def fake_resolve_command_target(**_kwargs: object) -> None:
        events.append(("target", None))
        raise click.ClickException("stop after target resolution")

    monkeypatch.setattr(claude_md_cmd, "configure_cli_logging", fake_configure_cli_logging)
    monkeypatch.setattr(claude_md_cmd, "resolve_command_target", fake_resolve_command_target)

    result = CliRunner().invoke(cli, ["generate-claude-md", *extra_args])

    assert result.exit_code == 1
    assert "stop after target resolution" in result.output
    assert events == [("logging", expected_verbose), ("target", None)]


def test_an_overlay_stored_by_strength_still_shows_the_pair_with_most_sessions(
    tmp_path: Path,
) -> None:
    WorkspaceConfig(repos=[]).save(tmp_path)

    def pair(name: str, frequency: int, strength: float) -> CrossRepoCoChange:
        return CrossRepoCoChange("api", f"{name}.py", "web", f"{name}.ts", strength, frequency, "2026-12-01")

    pairs = [pair(f"twice{i}", 2, 0.65) for i in range(10)] + [pair("often", 20, 0.4)]
    (tmp_path / WORKSPACE_DATA_DIR).mkdir(exist_ok=True)
    (tmp_path / WORKSPACE_DATA_DIR / CROSS_REPO_EDGES_FILENAME).write_text(
        json.dumps(CrossRepoOverlay(co_changes=pairs).to_dict()), encoding="utf-8"
    )
    text = claude_md_cmd._generate_workspace(tmp_path, None, to_stdout=True)
    assert text is not None
    assert text.index("often.py") < text.index("twice0.py")
    assert "twice9.py" not in text
