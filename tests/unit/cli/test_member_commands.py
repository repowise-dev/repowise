"""Commands printed for a workspace member other than the default name it.

Run from the workspace root, ``repowise evidence setup`` acts on the default
repo; for the ``web`` member it must read ``repowise evidence setup --path web``.
One core rule (``next_call.for_member``) shapes every such command, and the
MCP replies and ``repowise next --repo`` use it.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import click
import pytest
from click.testing import CliRunner

from repowise.core.analysis import next_call
from repowise.core.analysis.next_call import for_member, view_for_member
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (
            "repowise evidence setup --format json",
            "repowise evidence setup --format json --path web",
        ),
        (
            "repowise sources sync --source sentry",
            "repowise sources sync --source sentry --path web",
        ),
        (
            "repowise config set-secret SENTRY_TOKEN",
            "repowise config set-secret SENTRY_TOKEN --path web",
        ),
        ("repowise config set k -- -1", "repowise config set k --path web -- -1"),
        ("repowise update", "repowise update web"),
        ("repowise hook install", "repowise hook install web"),
        ("repowise generate --dry-run", "repowise generate --dry-run web"),
        ("repowise decision discover", "repowise decision discover web"),
        # Installs where repowise runs, not into one repository.
        ("repowise plugins add sentry", "repowise plugins add sentry"),
        # Already names its repository.
        ("repowise coverage add x --path api", "repowise coverage add x --path api"),
        ('get_health(include=["errors"])', 'get_health(include=["errors"])'),
    ],
)
def test_a_member_command_names_the_member(command: str, expected: str) -> None:
    assert for_member(command, "web") == expected
    assert for_member(command, None) == command


def test_a_path_with_a_space_is_quoted() -> None:
    assert for_member("repowise update", "my web") == "repowise update 'my web'"


def test_every_listed_command_takes_the_repository_that_way() -> None:
    """The table says --path or PATH for each command; the CLI must agree."""
    from repowise.cli.main import cli

    ctx = click.Context(cli)

    def leaves(group: click.Group, words: tuple[str, ...]):
        for name in group.list_commands(ctx):
            cmd = group.get_command(ctx, name)
            if isinstance(cmd, click.Group):
                yield from leaves(cmd, (*words, name))
            elif cmd is not None:
                yield (*words, name), cmd

    def matches(words: tuple[str, ...], key: str) -> bool:
        return " ".join(words[: len(key.split())]) == key

    commands = list(leaves(cli, ()))
    for kind, keys in (("option", next_call._PATH_OPTION), ("argument", next_call._PATH_ARGUMENT)):
        for key in keys:
            found = [(w, c) for w, c in commands if matches(w, key)]
            assert found, key
            for words, cmd in found:
                if kind == "option":
                    ok = any("--path" in p.opts for p in cmd.params if isinstance(p, click.Option))
                else:
                    ok = any(isinstance(p, click.Argument) and p.name == "path" for p in cmd.params)
                # A subcommand that takes no repository at all is fine; one that
                # takes it another way is not.
                takes = any(p.name in ("path", "repo", "repo_path") for p in cmd.params)
                assert ok or not takes, " ".join(words)


def test_a_view_names_the_member_in_every_row_command() -> None:
    view = {
        "horizons": {
            "week": {"actions": [{"command": "repowise update"}, {"command": None}]},
        }
    }
    out = view_for_member(view, "web")
    assert [a["command"] for a in out["horizons"]["week"]["actions"]] == [
        "repowise update web",
        None,
    ]
    assert view_for_member(view, None) is view


def _registry(root: Path) -> Any:
    ws = WorkspaceConfig(
        repos=[
            RepoEntry(path="api", alias="api", is_primary=True),
            RepoEntry(path="web", alias="web"),
        ],
        default_repo="api",
    )
    return SimpleNamespace(ws_config=ws, workspace_root=root, get_default_alias=lambda: "api")


def test_mcp_names_a_member_only_when_it_is_not_the_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.server.mcp_server import _state
    from repowise.server.mcp_server._meta import member_command

    command = "repowise evidence setup --format json"
    monkeypatch.setattr(_state, "_registry", None)
    assert member_command(command, tmp_path / "web") == command  # single repo
    monkeypatch.setattr(_state, "_registry", _registry(tmp_path))
    assert member_command(command, tmp_path / "web") == f"{command} --path web"
    assert member_command(command, tmp_path / "api") == command  # the default repo
    assert member_command(command, tmp_path / "elsewhere") == command
    assert member_command(command, None) == command


def test_next_for_a_member_names_it_in_its_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.cli.commands import next_cmd
    from repowise.cli.commands.next_cmd import next_command

    WorkspaceConfig(
        repos=[
            RepoEntry(path="api", alias="api", is_primary=True),
            RepoEntry(path="web", alias="web"),
        ],
        default_repo="api",
    ).save(tmp_path)
    row = {
        "id": "act_1", "rule": "sync_hook_missing", "tier": "improve_signal", "rung": 1,
        "horizons": ["week"], "title": "Keep the index in sync", "impact": "", "why": [],
        "done_when": "", "command": "repowise hook install",
    }  # fmt: skip
    horizon = {"actions": [row], "total": 1, "hidden": 0, "by_tier": {"improve_signal": 1}}
    view = {
        "status": "available", "horizons": {"week": horizon, "quarter": horizon},
        "summary": {"week": "1 setup step.", "quarter": "1 setup step."},
        "setup": {"agent_calls": 1},
    }  # fmt: skip
    monkeypatch.setattr(next_cmd, "load_view", lambda root: view)
    monkeypatch.setattr(next_cmd, "_connected_agents", lambda root: ())
    monkeypatch.setattr("repowise.core.index_scope.load_index_scope", lambda root: None)
    monkeypatch.chdir(tmp_path)

    def served(alias: str) -> dict[str, Any]:
        args = ["--repo", alias, "--format", "json"]
        out = CliRunner().invoke(next_command, args, catch_exceptions=False).output
        # The output opens with the one-line workspace notice.
        return json.loads(out[out.index("{") :])["horizons"]["week"]["actions"][0]

    assert served("web")["command"] == "repowise hook install web"
    assert served("api")["command"] == "repowise hook install"
