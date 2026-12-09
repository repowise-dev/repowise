"""``repowise config set-secret``: a plugin or provider secret saved in ``.repowise/.env``."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.commands import config_cmd
from repowise.cli.main import cli
from repowise.core.repo_config import load_repo_env, save_repo_env_key
from repowise.core.settings.views import path_flag
from repowise.core.settings.writers import EnvOnlyError, set_value

TOKEN = "REPOWISE_PLUGIN_FORGE_TOKEN"
SECRET = "ghp-s3cr3t-sentinel-7d2a"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    (root / ".repowise").mkdir(parents=True)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    for name in (TOKEN, "ANTHROPIC_API_KEY", "REPOWISE_PLUGIN_FORGE_API_URL"):
        monkeypatch.delenv(name, raising=False)
    return root


def _run(repo: Path, *args: str, stdin: str | None = None) -> tuple[int, str]:
    result = CliRunner().invoke(
        cli, ["config", "set-secret", *args, "--path", str(repo)], input=stdin
    )
    return result.exit_code, result.output


def _json(repo: Path, *args: str, stdin: str | None = None) -> dict:
    code, out = _run(repo, *args, "--format", "json", stdin=stdin)
    return {"_exit": code, **json.loads(out)}


def _env(repo: Path) -> str:
    return (repo / ".repowise" / ".env").read_text(encoding="utf-8")


def test_piped_value_is_saved_git_ignored_and_never_printed(repo):
    code, out = _run(repo, TOKEN, stdin=SECRET + "\n")
    assert code == 0, out
    assert f"Saved {TOKEN} to .repowise/.env." in out
    assert SECRET not in out
    assert load_repo_env(repo) == {TOKEN: SECRET}
    assert ".env" in (repo / ".repowise" / ".gitignore").read_text(encoding="utf-8")


def test_a_terminal_gets_a_hidden_prompt(repo, monkeypatch):
    monkeypatch.setattr(config_cmd, "_interactive", lambda: True)
    code, out = _run(repo, TOKEN.lower(), stdin=SECRET + "\n")
    assert code == 0, out
    assert SECRET not in out
    # The name is folded to upper case, as Windows stores variables.
    assert load_repo_env(repo) == {TOKEN: SECRET}


def test_a_provider_key_is_accepted_and_an_existing_value_replaced(repo):
    (repo / ".repowise" / ".env").write_text(
        "OTHER=keep\nexport ANTHROPIC_API_KEY = sk-old\n", encoding="utf-8"
    )
    code, out = _run(repo, "ANTHROPIC_API_KEY", stdin="sk-new")
    assert code == 0, out
    assert "replacing the previous value" in out
    assert "sk-new" not in out and "sk-old" not in out
    assert load_repo_env(repo) == {"OTHER": "keep", "ANTHROPIC_API_KEY": "sk-new"}
    assert _env(repo).count("ANTHROPIC_API_KEY") == 1


def test_json_reports_saved_without_the_value(repo, monkeypatch):
    monkeypatch.setenv(TOKEN, "from-the-shell")
    out = _json(repo, TOKEN, "--stdin", stdin=SECRET)
    assert out == {
        "_exit": 0,
        "status": "saved",
        "variable": TOKEN,
        "file": str(repo / ".repowise" / ".env"),
        "replaced": False,
        "environment_wins": True,
        # The repository it was saved in, as the needs_human command names it.
        "verify_command": f"repowise sources sync --source forge{path_flag(str(repo))}",
    }


def test_the_environment_value_is_named_as_the_one_that_wins(repo, monkeypatch):
    monkeypatch.setenv(TOKEN, "from-the-shell")
    code, out = _run(repo, TOKEN, stdin=SECRET)
    assert code == 0 and "wins over the file" in out


def test_no_value_asks_for_a_person(repo):
    out = _json(repo, TOKEN, stdin="")
    assert out["_exit"] == 3
    assert out["status"] == "needs_human"
    # The person runs it from anywhere, so it names this repository.
    assert out["command"] == f"repowise config set-secret {TOKEN}{path_flag(str(repo))}"
    assert out["why"]
    assert not (repo / ".repowise" / ".env").exists()
    code, text = _run(repo, TOKEN, stdin="﻿\n")
    assert code == 3 and f"repowise config set-secret {TOKEN}" in text


@pytest.mark.parametrize(
    ("variable", "code", "says"),
    [
        ("REPOWISE_PLUGIN_FORGE_API_URL", "env_only", "export REPOWISE_PLUGIN_FORGE_API_URL"),
        ("REPOWISE_GITHUB_WEBHOOK_SECRET", "not_a_repo_secret", TOKEN),
        ("PATH", "not_a_repo_secret", "ANTHROPIC_API_KEY"),
    ],
)
def test_anything_but_a_repo_secret_is_refused(repo, variable, code, says):
    out = _json(repo, variable, stdin=SECRET)
    assert out["_exit"] == 1 and out["error"] == code
    assert says in out["message"] + out.get("remedy", "")
    assert SECRET not in json.dumps(out)
    assert not (repo / ".repowise" / ".env").exists()


def test_a_pasted_assignment_is_refused_without_quoting_it(repo):
    out = _json(repo, f"{TOKEN}={SECRET}", stdin="")
    assert out["_exit"] == 1 and out["error"] == "not_a_variable_name"
    assert SECRET not in json.dumps(out)


def test_a_tracked_env_file_is_refused(repo):
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    env = repo / ".repowise" / ".env"
    env.write_text("OTHER=1\n", encoding="utf-8")
    for args in (["init", "-q"], ["add", "-f", ".repowise/.env"]):
        subprocess.run([git, *args], cwd=repo, check=True, capture_output=True)
    out = _json(repo, TOKEN, stdin=SECRET)
    assert out["_exit"] == 1 and out["error"] == "env_tracked"
    assert env.read_text(encoding="utf-8") == "OTHER=1\n"


def test_a_value_the_file_would_cut_short_is_refused(repo):
    out = _json(repo, TOKEN, "--stdin", stdin="abc #def")
    assert out["_exit"] == 1 and out["error"] == "unreadable_value"
    assert "abc" not in out["message"]
    assert not (repo / ".repowise" / ".env").exists()


def test_config_set_of_a_plugin_secret_names_set_secret(repo):
    with pytest.raises(EnvOnlyError, match=f"repowise config set-secret {TOKEN}"):
        set_value(repo, TOKEN, "x")
    with pytest.raises(EnvOnlyError, match="export REPOWISE_PORT=<value>"):
        set_value(repo, "REPOWISE_PORT", "9000")


def test_explain_of_a_plugin_secret_names_set_secret(repo):
    result = CliRunner().invoke(
        cli, ["config", "explain", TOKEN, "--path", str(repo), "--format", "json"]
    )
    assert json.loads(result.output)["set_with"].startswith(f"repowise config set-secret {TOKEN}")


def test_the_writer_updates_a_spaced_or_repeated_key_in_place(tmp_path):
    (tmp_path / ".repowise").mkdir()
    env = tmp_path / ".repowise" / ".env"
    env.write_text("# keys\nKEY = old\nOTHER=1\nexport KEY=older\n", encoding="utf-8")
    assert save_repo_env_key(tmp_path, "KEY", "new") is True
    assert env.read_text(encoding="utf-8") == "# keys\nKEY=new\nOTHER=1\n"
    assert save_repo_env_key(tmp_path, "NEW", "v") is False


@pytest.mark.skipif(os.name != "nt", reason="Windows folds variable names to upper case")
def test_the_writer_matches_a_differently_cased_key_on_windows(tmp_path):
    (tmp_path / ".repowise").mkdir()
    env = tmp_path / ".repowise" / ".env"
    env.write_text("key=old\n", encoding="utf-8")
    assert save_repo_env_key(tmp_path, "KEY", "new") is True
    assert env.read_text(encoding="utf-8") == "KEY=new\n"


def test_json_never_reads_stdin_or_prompts_without_the_stdin_flag(repo, monkeypatch):
    # An agent's stdin is a pipe left open, or NUL that Windows calls a tty:
    # reading or prompting there waits forever, so JSON hands over at once.
    def hang() -> str:
        raise AssertionError("stdin was read")

    monkeypatch.setattr(config_cmd, "_read_stdin", hang)
    monkeypatch.setattr(config_cmd, "_interactive", lambda: True)
    monkeypatch.setattr(config_cmd.click, "prompt", lambda *a, **k: hang())
    out = _json(repo, TOKEN, stdin=SECRET)
    assert out["_exit"] == 3 and out["status"] == "needs_human"
    assert out["command"] == f"repowise config set-secret {TOKEN}{path_flag(str(repo))}"
    assert not (repo / ".repowise" / ".env").exists()


def test_the_stdin_flag_reads_stdin_even_in_a_terminal(repo, monkeypatch):
    monkeypatch.setattr(config_cmd, "_interactive", lambda: True)
    monkeypatch.setattr(config_cmd.click, "prompt", lambda *a, **k: pytest.fail("prompted"))
    code, out = _run(repo, TOKEN, "--stdin", stdin=SECRET)
    assert code == 0, out
    assert load_repo_env(repo) == {TOKEN: SECRET}


def test_text_mode_off_a_console_reads_piped_stdin(repo, monkeypatch):
    monkeypatch.setattr(config_cmd, "_interactive", lambda: False)
    code, out = _run(repo, TOKEN, stdin=SECRET)
    assert code == 0, out
    assert load_repo_env(repo) == {TOKEN: SECRET}


@pytest.mark.parametrize(
    ("variable", "verify"),
    [(TOKEN, "repowise sources sync --source forge"), ("ANTHROPIC_API_KEY", "repowise doctor")],
)
def test_saved_names_the_command_that_verifies_it(repo, variable, verify):
    code, out = _run(repo, variable, stdin=SECRET)
    assert code == 0, out
    assert f"Verify: {verify}" in out


def test_a_setting_key_is_pointed_at_config_set(repo):
    out = _json(repo, "mcp.tools", stdin="")
    assert out["_exit"] == 1 and out["error"] == "not_a_variable_name"
    assert out["next_command"] == "repowise config set mcp.tools"
    assert "repowise config set mcp.tools" in out["remedy"]


def test_an_unknown_dotted_name_names_config_set_without_quoting_it(repo):
    out = _json(repo, f"plugins.x.y={SECRET}", stdin="")
    assert out["_exit"] == 1 and out["error"] == "not_a_variable_name"
    assert "repowise config set <key>" in out["message"]
    assert SECRET not in json.dumps(out)
