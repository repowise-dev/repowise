"""``repowise agents``, driven end to end through ``CliRunner``.

Every subcommand is exercised in **both** renderings. That is the point of the
file rather than a nicety: the payload and the table are built from one dict, so
a key that no renderer prints and a key a renderer needs but the payload dropped
are both invisible to a test that checks only one side. Running both through the
real command is what catches them.

The home directory is redirected for every test here. Detection reads
``~/.claude`` and ``~/.codex``, and a test that skipped the redirect would pass
or fail depending on whose machine ran it, and worse, the write paths would
reach the real global config.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.main import cli


@pytest.fixture
def repo(tmp_path_factory, monkeypatch) -> Path:
    """A git-less repo plus a redirected home, with the machine pinned out."""
    home = tmp_path_factory.mktemp("agents_home")
    repo_path = tmp_path_factory.mktemp("agents_repo")

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOMEDRIVE", home.drive or "")
    monkeypatch.setenv("HOMEPATH", str(home)[len(home.drive) :])
    monkeypatch.setattr(Path, "home", lambda: home)
    # A benchmark or CI runner that exported this would silently turn the
    # user-scope assertions below into no-ops.
    monkeypatch.delenv("REPOWISE_SKIP_EDITOR_SETUP", raising=False)

    (repo_path / ".repowise").mkdir()
    # The bare listing takes no path argument (a group with an optional
    # positional cannot tell one from a subcommand name), so it reads the cwd.
    monkeypatch.chdir(repo_path)
    return repo_path


def _run(args: list[str]) -> object:
    result = CliRunner().invoke(cli, args, catch_exceptions=False)
    assert result.exit_code == 0, result.output
    return result


def _json(args: list[str]) -> dict:
    result = _run([*args, "--format", "json"])
    return json.loads(result.output)


# ---------------------------------------------------------------------------
# list (the bare command)
# ---------------------------------------------------------------------------


def test_bare_agents_lists_every_registered_target_as_a_table(repo: Path) -> None:
    output = _run(["agents"]).output
    assert "claude-code" in output
    assert "codex" in output
    assert "vscode" in output


def test_bare_agents_lists_every_registered_target_as_json(repo: Path) -> None:
    payload = _json(["agents"])
    assert [row["id"] for row in payload["agents"]] == [
        "claude-code",
        "codex",
        "vscode",
        "cursor",
        "opencode",
        "hermes",
        "copilot",
        "kiro",
        "windsurf",
    ]
    for row in payload["agents"]:
        # The keys the table renders, so a dropped one is a broken table.
        assert set(row) >= {"id", "tier", "present", "registrations", "method"}
    assert payload["agents"][0]["tier"] == "full"
    assert payload["agents"][2]["tier"] == "good"


def test_list_reports_registrations_as_a_list_not_a_boolean(repo: Path) -> None:
    """'Configured' cannot express 'configured twice', which is the whole point."""
    _run(["agents", "add", str(repo), "--target", "vscode", "-y"])
    payload = _json(["agents"])
    vscode = next(row for row in payload["agents"] if row["id"] == "vscode")
    assert len(vscode["registrations"]) == 1
    assert vscode["registrations"][0]["scope"] == "project"


# ---------------------------------------------------------------------------
# add
# ---------------------------------------------------------------------------


def test_add_writes_the_named_target_and_reports_it_as_a_table(repo: Path) -> None:
    output = _run(["agents", "add", str(repo), "--target", "vscode", "-y"]).output
    assert "created" in output
    assert (repo / ".vscode" / "mcp.json").exists()


def test_add_reports_every_file_and_action_as_json(repo: Path) -> None:
    payload = _json(["agents", "add", str(repo), "--target", "vscode", "-y"])

    assert payload["action"] == "add"
    assert payload["changed"] is True
    agent = payload["agents"][0]
    assert agent["method"] == "direct"
    actions = {f["action"] for f in agent["writes"]["project"]["files"]}
    assert actions == {"created"}


def test_add_ends_with_the_restart_and_the_first_question(repo: Path) -> None:
    """Like init: the agents it wrote need a restart, then one question to ask."""
    output = _run(["agents", "add", str(repo), "--target", "vscode", "-y"]).output
    assert "Restart VS Code" in output
    assert "Then ask your agent" in output

    payload = _json(["agents", "add", str(repo), "--target", "vscode", "-y"])
    # Already wired and unchanged: no restart, still the question.
    assert payload["restart_hosts"] == []
    assert payload["first_prompt"].startswith("Call Repowise's get_overview")


def test_add_asks_about_the_hotspot_init_asks_about(repo: Path, monkeypatch) -> None:
    from repowise.cli.commands import agents_cmd

    monkeypatch.setattr(agents_cmd, "_hotspot", lambda _repo: "src/core.py")
    payload = _json(["agents", "add", str(repo), "--target", "vscode", "-y"])
    assert payload["first_prompt"].startswith("Before I change src/core.py")


def test_add_json_names_the_hosts_it_wrote(repo: Path) -> None:
    payload = _json(["agents", "add", str(repo), "--target", "vscode", "-y"])
    assert payload["restart_hosts"] == [{"id": "vscode", "name": payload["agents"][0]["display_name"]}]
    assert repo.name in payload["first_prompt"]


def test_add_is_idempotent_and_says_so(repo: Path) -> None:
    """A re-run must report unchanged rather than an update it did not make."""
    _run(["agents", "add", str(repo), "--target", "vscode", "-y"])
    payload = _json(["agents", "add", str(repo), "--target", "vscode", "-y"])

    assert payload["changed"] is False
    actions = {f["action"] for f in payload["agents"][0]["writes"]["project"]["files"]}
    assert actions == {"unchanged"}


def test_add_kiro_in_both_scopes_prints_the_shared_note_once(repo: Path) -> None:
    """Kiro's MCP reminder is one thing to do, though both scopes report it."""
    note = "Kiro IDE ships with MCP disabled; enable MCP in its settings."
    output = _run(["agents", "add", str(repo), "--target", "kiro", "-y"]).output

    assert output.count(note) == 1
    assert (repo / ".kiro" / "settings" / "mcp.json").exists()
    assert (Path.home() / ".kiro" / "settings" / "mcp.json").exists()


def test_write_notes_are_deduplicated_across_scopes_in_order() -> None:
    """The same note prints once; different notes all print, in order."""
    from repowise.cli.commands.agents_cmd import _render_writes
    from repowise.cli.helpers import console

    payload = {
        "action": "add",
        "changed": True,
        "agents": [
            {
                "id": "kiro",
                "writes": {
                    "project": {"files": [], "notes": ["first note", "second note"]},
                    "user": {"files": [], "notes": ["second note", "third note"]},
                },
                "skips": {},
            }
        ],
    }
    with console.capture() as capture:
        _render_writes(payload)
    output = capture.get()

    assert output.count("second note") == 1
    positions = [output.index(note) for note in ("first note", "second note", "third note")]
    assert positions == sorted(positions)


def test_add_stands_down_when_the_host_plugin_already_provides_it(
    repo: Path, monkeypatch
) -> None:
    """The duplicate-registration fix, from the command's side.

    A machine with the Claude Code plugin installed already has the MCP server
    and the augment hooks. Writing them again costs a second process spawn per
    matched tool call and a second copy of every tool schema, for no benefit.

    Scoped to the *user* config, which is the only thing the plugin covers. The
    repo-shared ``.mcp.json`` is a committed file other contributors' checkouts
    read and the plugin does not write it, so standing down for the whole
    target — as this did at first — meant a plugin user's ``agents add`` wrote
    nothing at all.
    """
    from repowise.cli.agent_targets.targets import claude_code as target_mod

    manifest = Path.home() / ".claude" / "plugins" / "installed_plugins.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        json.dumps(
            {
                "version": 2,
                "plugins": {target_mod.PLUGIN_KEY: [{"scope": "user", "version": "0.41.0"}]},
            }
        ),
        encoding="utf-8",
    )

    payload = _json(["agents", "add", str(repo), "--target", "claude-code", "-y"])

    agent = payload["agents"][0]
    assert "host-managed" in agent["skips"]["user"]
    assert "user" not in agent["writes"]
    assert not (Path.home() / ".claude" / "settings.json").exists()
    # ...but the committed repo file is still written, with a note, because
    # this machine now does load repowise from both.
    project = agent["writes"]["project"]
    assert project["files"][0]["action"] == "created"
    assert (repo / ".mcp.json").exists()
    assert any("load repowise from both" in note for note in project["notes"])


def test_the_stand_down_follows_the_scope_the_host_actually_covers(
    repo: Path, monkeypatch
) -> None:
    """Hard-coding it to user scope is wrong in both directions.

    Claude Code's detection genuinely models a project-scoped plugin. Against
    one, a constant put the duplicate write on the scope the plugin covers and
    the skip — with a false reason — on the scope it does not.
    """
    from repowise.cli.agent_targets.targets import claude_code as target_mod

    manifest = Path.home() / ".claude" / "plugins" / "installed_plugins.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        json.dumps(
            {
                "version": 2,
                "plugins": {target_mod.PLUGIN_KEY: [{"scope": "project", "version": "0.41.0"}]},
            }
        ),
        encoding="utf-8",
    )

    payload = _json(["agents", "add", str(repo), "--target", "claude-code", "-y"])

    agent = payload["agents"][0]
    assert "host-managed" in agent["skips"]["project"]
    assert not (repo / ".mcp.json").exists()
    # The user scope is not covered by a project-scoped plugin, so it is wired.
    assert "user" in agent["writes"]


def _write_plugin(entry: dict, *, enabled: bool | None = None) -> None:
    from repowise.cli.agent_targets.targets import claude_code as target_mod

    claude_dir = Path.home() / ".claude"
    (claude_dir / "plugins").mkdir(parents=True, exist_ok=True)
    (claude_dir / "plugins" / "installed_plugins.json").write_text(
        json.dumps({"version": 2, "plugins": {target_mod.PLUGIN_KEY: [entry]}}),
        encoding="utf-8",
    )
    if enabled is not None:
        (claude_dir / "settings.json").write_text(
            json.dumps({"enabledPlugins": {target_mod.PLUGIN_KEY: enabled}}), encoding="utf-8"
        )


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("none", []),
        ("plugin", ["plugin/user"]),
        ("init", ["direct/project"]),
        ("both", ["direct/project", "plugin/user"]),
        ("disabled-plugin", []),
        ("project-plugin-here", ["plugin/project"]),
        ("project-plugin-elsewhere", []),
    ],
)
def test_claude_code_registrations_match_what_loads_in_this_repo(
    repo: Path, tmp_path: Path, case: str, expected: list[str]
) -> None:
    """The listing, and the Setup page row built from it, count only live wiring.

    A plugin turned off in settings.json loads nothing, and a plugin installed
    for another project does not load here; counting either reads as connected
    while the session has no repowise server.
    """
    from repowise.cli.agent_targets.targets.claude_code import sync_project_mcp_config
    from repowise.server.services import setup_status

    if case in ("init", "both"):
        sync_project_mcp_config(repo)
    if case in ("plugin", "both"):
        _write_plugin({"scope": "user", "version": "0.41.0"})
    if case == "disabled-plugin":
        _write_plugin({"scope": "user", "version": "0.41.0"}, enabled=False)
    if case == "project-plugin-here":
        _write_plugin({"scope": "project", "projectPath": str(repo), "version": "0.41.0"})
    if case == "project-plugin-elsewhere":
        _write_plugin({"scope": "project", "projectPath": str(tmp_path), "version": "0.41.0"})

    listing = _json(["agents"])
    row = next(r for r in listing["agents"] if r["id"] == "claude-code")
    assert sorted(f"{r['method']}/{r['scope']}" for r in row["registrations"]) == expected
    rows, _ = setup_status._agents(listing, {})
    setup_row = next(r for r in rows if r["id"] == "claude-code")
    assert setup_row["connected"] is bool(expected)


def test_add_wires_this_repo_when_the_plugin_is_pinned_to_another(
    repo: Path, tmp_path: Path
) -> None:
    """A project-scoped plugin for a different repo covers nothing here."""
    _write_plugin({"scope": "project", "projectPath": str(tmp_path), "version": "0.41.0"})

    payload = _json(["agents", "add", str(repo), "--target", "claude-code", "-y"])

    agent = payload["agents"][0]
    assert "project" not in agent.get("skips", {})
    assert agent["writes"]["project"]["files"][0]["action"] == "created"
    assert (repo / ".mcp.json").exists()


def test_add_honours_the_skip_env_var_for_user_scope(repo: Path, monkeypatch) -> None:
    """The flag means what it says: never touch the developer's global config."""
    monkeypatch.setenv("REPOWISE_SKIP_EDITOR_SETUP", "1")

    payload = _json(["agents", "add", str(repo), "--target", "claude-code", "-y"])

    agent = payload["agents"][0]
    assert "user" not in agent["writes"]
    assert "project" in agent["writes"]
    assert not (Path.home() / ".claude" / "settings.json").exists()


def test_add_says_which_tools_each_agent_lists(repo: Path) -> None:
    payload = _json(["agents", "add", str(repo), "--target", "vscode,claude-code", "-y"])
    tools = {agent["id"]: agent["tools"] for agent in payload["agents"]}
    assert tools == {
        "vscode": "lists 5 MCP tools (core profile)",
        "claude-code": "lists 10 MCP tools (standard profile)",
    }
    assert "repowise config set mcp.tools" in payload["tools_hint"]
    surfaces = {agent["id"]: agent["tool_surface"] for agent in payload["agents"]}
    assert surfaces["vscode"]["always_load"] is None
    always = surfaces["claude-code"]["always_load"]
    assert always["enabled"] is False
    assert always["command"] == "repowise config set mcp.always_load true"
    assert always["tools"] == ["get_answer", "get_context", "get_symbol", "search_codebase"]


def test_add_prints_one_line_per_agent_and_the_always_load_switch(repo: Path) -> None:
    out = _run(["agents", "add", str(repo), "--target", "vscode,claude-code", "-y"]).output
    assert "VS Code: lists 5 MCP tools (core profile)" in out
    assert "Claude Code: always-load is off" in out
    assert out.count("repowise config set mcp.tools") == 1


def test_add_tools_saves_the_same_setting_config_set_writes(repo: Path) -> None:
    from repowise.core.repo_config import load_repo_config

    payload = _json(
        ["agents", "add", str(repo), "--target", "vscode", "--tools", "core,+get_health", "-y"]
    )
    assert load_repo_config(str(repo))["mcp"]["tools"] == ["core", "+get_health"]
    assert payload["agents"][0]["tools"] == "lists 6 MCP tools (core profile +get_health)"


def test_add_refuses_an_unknown_tool_and_wires_nothing(repo: Path) -> None:
    result = CliRunner().invoke(
        cli, ["agents", "add", str(repo), "--target", "vscode", "--tools", "standrad", "-y"]
    )
    assert result.exit_code == 2, result.output
    assert "Did you mean standard?" in " ".join(result.output.split())
    assert not (repo / ".vscode").exists()


def test_add_rejects_an_unknown_target_by_name(repo: Path) -> None:
    """A typo must not resolve to nothing and report success."""
    result = CliRunner().invoke(cli, ["agents", "add", str(repo), "--target", "cursr", "-y"])
    assert result.exit_code != 0
    assert "cursr" in result.output
    assert "claude-code" in result.output


# ---------------------------------------------------------------------------
# remove
# ---------------------------------------------------------------------------


def test_remove_takes_the_entry_out_and_reports_it_both_ways(repo: Path) -> None:
    _run(["agents", "add", str(repo), "--target", "vscode", "-y"])

    payload = _json(["agents", "remove", str(repo), "--target", "vscode"])
    assert payload["action"] == "remove"
    assert payload["agents"][0]["writes"]["project"]["files"][0]["action"] == "removed"

    # The file goes with the entry when it held nothing else. It used to be left
    # as a `{"servers": {}}` stub: a file repowise created, that the user never
    # asked for, that still reads as repowise having been here, and that re-armed
    # `is_present` for a repo it had just been removed from.
    assert not (repo / ".vscode" / "mcp.json").exists()

    output = _run(["agents", "remove", str(repo), "--target", "vscode"]).output
    assert "not-found" in output


def test_remove_requires_an_explicit_target(repo: Path) -> None:
    """'Remove whatever you detect' is a bad default for a destructive verb."""
    result = CliRunner().invoke(cli, ["agents", "remove", str(repo)])
    assert result.exit_code != 0
    assert "--target" in result.output


# ---------------------------------------------------------------------------
# refresh
# ---------------------------------------------------------------------------


def test_refresh_rewrites_what_is_wired_and_adds_nothing(repo: Path) -> None:
    _run(["agents", "add", str(repo), "--target", "vscode", "-y"])

    payload = _json(["agents", "refresh", str(repo)])

    assert [agent["id"] for agent in payload["agents"]] == ["vscode"]
    assert not (repo / ".codex").exists()


def test_refresh_repoints_a_stale_entry(repo: Path) -> None:
    """The reason refresh exists: a config that exists but points elsewhere."""
    _run(["agents", "add", str(repo), "--target", "vscode", "-y"])
    config_path = repo / ".vscode" / "mcp.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["servers"]["repowise"]["args"] = ["mcp", "/gone", "--transport", "stdio"]
    config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")

    payload = _json(["agents", "refresh", str(repo)])

    assert payload["changed"] is True
    refreshed = json.loads(config_path.read_text(encoding="utf-8"))
    assert "/gone" not in refreshed["servers"]["repowise"]["args"]


def test_refresh_does_not_create_a_scope_that_was_not_wired(repo: Path) -> None:
    """"Adds nothing" has to mean it per scope, not per agent.

    Codex wired project-only must not have its per-machine hooks file written
    as a side effect of a refresh — otherwise ``doctor --repair`` buys a global
    config write with a repo-local detection.
    """
    _run(["agents", "add", str(repo), "--target", "codex", "--scope", "project", "-y"])
    user_hooks = Path.home() / ".codex" / "hooks.json"
    assert not user_hooks.exists()

    payload = _json(["agents", "refresh", str(repo)])

    agent = next(a for a in payload["agents"] if a["id"] == "codex")
    assert "user" not in agent["writes"]
    assert "refresh adds nothing" in agent["skips"]["user"]
    assert not user_hooks.exists()


def test_remove_takes_the_extension_recommendation_with_it(repo: Path) -> None:
    """install writes both .vscode files, so remove has to account for both."""
    _run(["agents", "add", str(repo), "--target", "vscode", "-y"])
    extensions = repo / ".vscode" / "extensions.json"
    assert "repowise-dev.repowise" in extensions.read_text(encoding="utf-8")

    payload = _json(["agents", "remove", str(repo), "--target", "vscode"])

    written = {f["path"]: f["action"] for f in payload["agents"][0]["writes"]["project"]["files"]}
    assert written[str(extensions)] == "removed"
    # Same prune as mcp.json: an empty recommendations array is a stub, not a file.
    assert not extensions.exists()


def test_refresh_on_a_clean_repo_says_nothing_is_wired(repo: Path) -> None:
    output = _run(["agents", "refresh", str(repo)]).output
    assert "No agent is wired up yet" in output
    assert _json(["agents", "refresh", str(repo)])["agents"] == []


# ---------------------------------------------------------------------------
# print-config
# ---------------------------------------------------------------------------


def test_print_config_emits_a_bare_snippet_and_writes_nothing(repo: Path) -> None:
    output = _run(["agents", "print-config", "vscode", str(repo)]).output
    assert json.loads(output)["servers"]["repowise"]["type"] == "stdio"
    assert not (repo / ".vscode").exists()


def test_print_config_json_wraps_the_snippet_with_its_context(repo: Path) -> None:
    payload = _json(["agents", "print-config", "codex", str(repo)])
    assert payload["target"] == "codex"
    assert payload["scope"] == "project"
    assert "[mcp_servers.repowise]" in payload["config"]
    assert not (repo / ".codex").exists()


def test_print_config_names_the_known_ids_for_an_unknown_one(repo: Path) -> None:
    result = CliRunner().invoke(cli, ["agents", "print-config", "zed", str(repo)])
    assert result.exit_code != 0
    assert "vscode" in result.output


# ---------------------------------------------------------------------------
# doctor integration
# ---------------------------------------------------------------------------


def test_doctor_reports_one_row_per_agent_from_its_own_descriptor(repo: Path) -> None:
    """Nothing in doctor knows what any particular agent's health means."""
    from repowise.cli.commands.doctor_cmd.repo_checks import _agent_target_checks

    checks, needs_refresh = _agent_target_checks()

    assert [c.name for c in checks] == [
        "Agent: claude-code",
        "Agent: codex",
        "Agent: vscode",
        "Agent: cursor",
        "Agent: opencode",
        "Agent: hermes",
        "Agent: copilot",
        "Agent: kiro",
        "Agent: windsurf",
    ]
    # Nothing is wired on a clean machine, and an agent you do not use is not a
    # problem with your setup.
    assert all(c.ok for c in checks)
    assert needs_refresh is False


def test_doctor_surfaces_a_stale_hook_matcher_rather_than_calling_it_ok(
    repo: Path, monkeypatch
) -> None:
    """The agreed mitigation for gating the self-heal on the skip env var.

    A hook whose matcher names a tool the host has since renamed is installed,
    parses, and will never fire. Someone who exports REPOWISE_SKIP_EDITOR_SETUP
    permanently never gets the migration that would fix it, so this row is the
    only place the staleness becomes visible.

    Visible, but advisory: it is printed and it drives ``--repair``, and it does
    not fail the run. Opt-in surfaces go stale routinely, and failing on it
    would turn ``repowise doctor`` non-zero in CI for a condition nobody asked
    the tool to guarantee. Only ``broken`` fails.
    """
    from repowise.cli.commands.doctor_cmd.repo_checks import _agent_target_checks
    from repowise.cli.editor_integrations import codex_config

    monkeypatch.setattr(codex_config, "codex_rewrite_hook_matcher", lambda: "local_shell")

    checks, needs_refresh = _agent_target_checks()

    codex = next(c for c in checks if c.name == "Agent: codex")
    assert "will never fire" in codex.detail
    assert "run:" in codex.detail
    assert needs_refresh is True
    assert codex.ok is True


def test_doctor_fails_the_run_only_for_a_damaged_config(repo: Path) -> None:
    """The other side of that line: broken is a real fault, so it fails.

    It does **not** drive ``--repair``, and this assertion is the reverse of what
    it once was. The target's own comment explains why: a file this damaged makes
    detection find nothing, and refresh only touches what it detects, so the
    repair pass would skip this target and report success. Failing the run and
    naming ``agents add`` is the whole of the correct response.
    """
    from repowise.cli.commands.doctor_cmd.repo_checks import _agent_target_checks

    settings = Path.home() / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text('{"mcpServers": {,}', encoding="utf-8")

    checks, needs_refresh = _agent_target_checks()

    claude = next(c for c in checks if c.name == "Agent: claude-code")
    assert claude.ok is False
    assert "repowise agents add --target=claude-code" in claude.detail
    assert needs_refresh is False


def test_doctor_calls_a_damaged_config_broken_not_missing(repo: Path) -> None:
    """'Not installed' would send the user to run an install that refuses too."""
    from repowise.cli.agent_targets.targets import claude_code as target_mod

    settings = Path.home() / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text('{"mcpServers": {,}', encoding="utf-8")

    report = target_mod.TARGET.doctor()

    assert report.status.value == "broken"
    assert "not valid JSON" in report.issues[0]
    assert report.fix_command


def test_doctor_repair_routes_to_the_same_refresh_the_command_runs(repo: Path) -> None:
    """One implementation, so a repair cannot drift from `agents refresh`."""
    from repowise.cli.commands.agents_cmd import refresh_wired_agents

    _run(["agents", "add", str(repo), "--target", "vscode", "-y"])
    config_path = repo / ".vscode" / "mcp.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["servers"]["repowise"]["args"] = ["mcp", "/gone", "--transport", "stdio"]
    config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")

    payload = refresh_wired_agents(repo)

    assert payload["changed"] is True
    assert "/gone" not in config_path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# The interactive gate
# ---------------------------------------------------------------------------


def test_the_gate_is_a_tty_and_no_target_never_a_tty_alone(monkeypatch) -> None:
    """An explicit ``--target`` already answers the question the prompt asks."""
    from repowise.cli.commands import agents_cmd

    monkeypatch.setattr(agents_cmd.sys.stdin, "isatty", lambda: True, raising=False)

    assert agents_cmd._can_prompt(None, yes=False)
    assert not agents_cmd._can_prompt("vscode", yes=False)
    assert not agents_cmd._can_prompt(None, yes=True)


def test_a_tty_that_cannot_answer_falls_through_to_the_defaults(repo: Path, monkeypatch) -> None:
    """isatty lies: Git Bash on Windows, pty wrappers, ``docker run -t``.

    The prompt returning None must leave the pre-ticked set intact rather than
    take the run down with an EOFError.
    """
    from repowise.cli.commands import agents_cmd
    from repowise.cli.ui import agent_selection

    monkeypatch.setattr(agents_cmd.sys.stdin, "isatty", lambda: True, raising=False)

    def _eof(*_args, **_kwargs):
        raise EOFError

    monkeypatch.setattr(agent_selection.Prompt, "ask", _eof)
    (repo / ".vscode").mkdir()  # makes VS Code "present", so it starts ticked

    result = CliRunner().invoke(cli, ["agents", "add", str(repo)], catch_exceptions=False)

    assert result.exit_code == 0
    assert (repo / ".vscode" / "mcp.json").exists()


def test_removing_every_agent_clears_the_shared_agents_md(repo: Path) -> None:
    """``agents remove --target=all`` must not keep AGENTS.md for an agent it removes.

    Codex and OpenCode both manage the repo's ``AGENTS.md``, and each target's
    uninstall asks who else is still using it. During a batch removal the answer
    used to be "the one not processed yet", so both kept the block on the
    other's behalf and each told the user to remove an agent they had removed in
    the same command.

    Driven through ``CliRunner`` on purpose. The registry helper that fixes this
    is entered in exactly one place in production, and a test that calls it by
    hand passes with the entire CLI half of the fix deleted.
    """
    _run(["agents", "add", str(repo), "--target", "codex,opencode", "--scope", "project", "-y"])
    agents_md = repo / "AGENTS.md"
    assert agents_md.exists()

    payload = _json(["agents", "remove", str(repo), "--target", "all", "--scope", "project"])

    assert not agents_md.exists(), "shared AGENTS.md survived removing every agent"
    notes = [note for agent in payload["agents"] for w in agent["writes"].values() for note in w["notes"]]
    assert not any("still reads the same managed block" in note for note in notes)


def test_init_names_a_host_to_restart_only_when_its_config_changed(repo: Path) -> None:
    from repowise.cli.editor_setup import detect_editor_setup_outcome, snapshot_agent_configs

    before = snapshot_agent_configs(repo)
    _run(["agents", "add", str(repo), "--target", "vscode", "--scope", "project", "-y"])
    outcome = detect_editor_setup_outcome(
        repo, interactive=False, first_index=False, configs_before=before
    )
    assert [h["id"] for h in outcome.restart_hosts] == ["vscode"]
    assert [s["id"] for s in outcome.tool_surfaces] == ["vscode"]

    again = detect_editor_setup_outcome(
        repo, interactive=False, first_index=False, configs_before=snapshot_agent_configs(repo)
    )
    assert again.restart_hosts == ()
