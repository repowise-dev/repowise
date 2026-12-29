"""A mis-invoked command names the invocation that works."""

from __future__ import annotations

import pytest
from click.testing import CliRunner

from repowise.cli.main import cli


def _error(*args: str) -> str:
    result = CliRunner().invoke(cli, list(args))
    assert result.exit_code == 2, result.output
    return result.output.strip().splitlines()[-1]


def test_json_flag_points_at_format_json() -> None:
    line = _error("status", "--json")
    assert line.endswith("No such option: --json. Use --format json.")


def test_json_flag_on_a_command_without_json_output_keeps_clicks_message() -> None:
    line = _error("expand", "--json", "a1b2c3d4e5f6")
    assert "--format" not in line


def test_an_option_named_after_a_positional_shows_the_usage() -> None:
    line = _error("agents", "print-config", "--target", "claude-code")
    assert "TARGET_ID is an argument, not an option" in line
    assert line.endswith("agents print-config [OPTIONS] TARGET_ID [PATH]")
    assert "PATH is an argument" in _error("status", "--path", ".")


def test_unknown_subcommand_lists_the_group_commands() -> None:
    line = _error("agents", "list")
    assert line.endswith("No such command 'list'. Commands: add, print-config, refresh, remove.")


def test_misspelt_subcommand_gets_did_you_mean() -> None:
    assert _error("config", "explian").endswith("Did you mean explain?")


def test_misspelt_root_command_matches_lazy_commands() -> None:
    assert _error("statsu").endswith("Did you mean status?")


@pytest.mark.parametrize("name", ["get_answer", "get-answer"])
def test_an_mcp_tool_name_names_the_command_that_does_the_same(name: str) -> None:
    line = _error(name, "where is routing")
    assert line.endswith("It is an MCP tool, which your agent calls. In the shell use: repowise ask")


def test_an_mcp_tool_without_a_command_says_so() -> None:
    assert _error("get_overview").endswith("No command does the same.")


def test_every_command_named_for_a_tool_exists() -> None:
    from repowise.cli.commands._tool_adapters import TOOL_TO_COMMAND

    for command in TOOL_TO_COMMAND.values():
        name, *options = [word for word in command.split()[1:] if word[0] != "<"]
        result = CliRunner().invoke(cli, [name, *[o for o in options if o[0] != "-"], "--help"])
        assert result.exit_code == 0, command
        assert all(option in result.output for option in options), command


def test_several_values_after_one_repeatable_option(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    for name in ("a.py", "b.py", "c.py"):
        (tmp_path / name).write_text("x = 1\n")
    line = _error("health", "--score", "a.py", "b.py", "c.py")
    assert line.endswith("--score takes one value; repeat it for each: --score A --score B.")


def test_a_command_that_fails_to_load_leaves_the_usage_error_intact() -> None:
    import click

    from repowise.cli._usage_hints import add_usage_hint

    class Broken(click.Group):
        def get_command(self, ctx, name):
            raise ImportError("broken plugin")

    group = Broken(name="g", commands={"status": click.Command("status")})
    ctx = click.Context(group)
    exc = click.UsageError("No such command 'statsu'.", ctx)
    add_usage_hint(exc)
    assert exc.message == "No such command 'statsu'."
