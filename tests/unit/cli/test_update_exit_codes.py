"""`repowise update` exit codes: 0 ready, 2 finished with gaps, 130 interrupted."""

from __future__ import annotations

from unittest.mock import patch

from click.testing import CliRunner

from repowise.cli.commands.update_cmd.command import UpdateOutcome
from repowise.cli.exit_codes import EXIT_DEGRADED, EXIT_INTERRUPTED
from repowise.cli.main import cli


def test_update_help_names_exit_codes():
    result = CliRunner().invoke(cli, ["update", "--help"])
    assert result.exit_code == 0
    assert "Exit codes: 0 ready, 2 finished with gaps" in " ".join(result.output.split())


def test_update_clean_run_exits_0(tmp_path):
    with patch(
        "repowise.cli.commands.update_cmd.command.run_update",
        return_value=UpdateOutcome.NOOP,
    ):
        result = CliRunner().invoke(cli, ["update", str(tmp_path)])
    assert result.exit_code == 0, result.output


def test_update_degraded_step_exits_2(tmp_path):
    def _fake_run_update(*args, degraded_out=None, **kwargs):
        if degraded_out is not None:
            degraded_out.append("Knowledge-graph export: [Errno 13] Permission denied")
        return UpdateOutcome.REGENERATED

    with patch("repowise.cli.commands.update_cmd.command.run_update", side_effect=_fake_run_update):
        result = CliRunner().invoke(cli, ["update", str(tmp_path)])

    assert result.exit_code == EXIT_DEGRADED, result.output
    assert (
        "Finished with gaps: Knowledge-graph export: [Errno 13] Permission denied." in result.output
    )


def test_update_recoverable_persistence_step_exits_0(tmp_path):
    def _fake_run_update(*args, degraded_out=None, **kwargs):
        if degraded_out is not None:
            degraded_out.append("Graph nodes persist: graph nodes exploded")
            degraded_out.append("Git persist: disk full")
            degraded_out.append("Symbol persist: disk full")
        return UpdateOutcome.REGENERATED

    with patch("repowise.cli.commands.update_cmd.command.run_update", side_effect=_fake_run_update):
        result = CliRunner().invoke(cli, ["update", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert "Finished with gaps" not in result.output


def test_update_keyboard_interrupt_exits_130(tmp_path):
    def _interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    with patch("repowise.cli.commands.update_cmd.command.run_update", side_effect=_interrupt):
        result = CliRunner().invoke(cli, ["update", str(tmp_path)])

    assert result.exit_code == EXIT_INTERRUPTED, result.output
    assert "Interrupted." in result.output
    assert "repowise update" in result.output


def test_update_workspace_partial_member_failure_exits_2(tmp_path):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from repowise.cli.commands.update_cmd.workspace import (
        _workspace_index_only_update,
        _WorkspaceScan,
    )
    from repowise.cli.helpers import CommandTarget

    ws_config = SimpleNamespace(
        repos=[
            SimpleNamespace(alias="ok", path="ok"),
            SimpleNamespace(alias="broken", path="broken"),
        ]
    )
    results = [
        SimpleNamespace(
            alias="ok",
            updated=True,
            error=None,
            skipped_reason=None,
            file_count=3,
            symbol_count=10,
        ),
        SimpleNamespace(
            alias="broken",
            updated=False,
            error="git fetch failed",
            skipped_reason=None,
            file_count=0,
            symbol_count=0,
        ),
    ]

    async def _fake_update_workspace(*args, **kwargs):
        return results

    degraded: list[str] = []
    with (
        patch("repowise.core.workspace.update_workspace", side_effect=_fake_update_workspace),
        patch("repowise.cli.commands.workspace_cmd.inherit_workspace_distill_verdict"),
        patch("repowise.cli.commands.update_cmd.workspace._refresh_workspace_editor_project_files"),
        patch("repowise.cli.commands.update_cmd.workspace._print_breaking_changes"),
        patch("repowise.cli.commands.update_cmd.reporting.show_workspace_completion"),
    ):
        outcome = _workspace_index_only_update(
            tmp_path,
            ws_config,
            None,
            start=0.0,
            started_at=datetime.now(UTC),
            agents_md=None,
            include_working_tree=False,
            degraded=degraded,
        )

    assert outcome == UpdateOutcome.DEGRADED
    assert degraded == ["broken: git fetch failed"]

    target = CommandTarget(
        mode="workspace",
        ws_root=tmp_path,
        ws_config=ws_config,
        repo_filter=None,
    )
    with (
        patch(
            "repowise.cli.commands.update_cmd.command._resolve_target",
            return_value=target,
        ),
        patch("repowise.core.workspace.update.sync_workspace_state_from_disk"),
        patch(
            "repowise.cli.commands.update_cmd.workspace._scan_workspace",
            return_value=_WorkspaceScan(stale_count=2),
        ),
        patch("repowise.core.workspace.update_workspace", side_effect=_fake_update_workspace),
        patch("repowise.cli.commands.workspace_cmd.inherit_workspace_distill_verdict"),
        patch("repowise.cli.commands.update_cmd.workspace._refresh_workspace_editor_project_files"),
        patch("repowise.cli.commands.update_cmd.workspace._print_breaking_changes"),
        patch("repowise.cli.commands.update_cmd.reporting.show_workspace_completion"),
    ):
        result = CliRunner().invoke(cli, ["update", str(tmp_path)])

    assert result.exit_code == EXIT_DEGRADED, result.output
    assert "Finished with gaps: broken: git fetch failed." in result.output
