"""Settings a plugin declares: keys, variables, the registry's checks and every listing."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from repowise.cli.main import cli
from repowise.core import settings
from repowise.core.paste import paste_word
from repowise.core.registry import plugins
from repowise.core.settings import registry
from repowise.core.settings.plugins import (
    fix_command,
    plugin_setting,
    register_settings,
    source_values,
)
from repowise.core.settings.views import HIDDEN
from tests.unit.settings import plugin_double
from tests.unit.settings.plugin_double import DB, ENDPOINT, MODE, SECRET, TOKEN

installed = plugin_double.installed
no_plugins = plugin_double.no_plugins
installed_not_loaded = plugin_double.installed_not_loaded


def test_a_plugin_setting_is_keyed_under_its_plugin() -> None:
    assert (DB.key, DB.area, DB.scope, DB.env.name) == (
        "plugins.synctest.db",
        "plugins",
        "repo",
        "REPOWISE_PLUGIN_SYNCTEST_DB",
    )
    assert DB.path == ".repowise/config.yaml" and not DB.env.wins
    # A secret is read from its variable only, keyed by it, as every credential is.
    assert (TOKEN.key, TOKEN.scope, TOKEN.secret) == ("REPOWISE_PLUGIN_SYNCTEST_TOKEN", "env", True)
    assert plugin_setting("my-tracker", "api-key", "str", None, "K.").env.name == (
        "REPOWISE_PLUGIN_MY_TRACKER_API_KEY"
    )
    with pytest.raises(ValueError, match="lowercase"):
        plugin_setting("Linear", "team", "str", None, "T.")
    with pytest.raises(ValueError, match="lowercase"):
        plugin_setting("linear", "a.b", "str", None, "T.")


def test_registered_settings_join_every_lookup(installed, monkeypatch) -> None:
    assert settings.get("plugins.synctest.db") == DB
    assert settings.by_env("REPOWISE_PLUGIN_SYNCTEST_TOKEN") == TOKEN
    # Beside the built-in forge source's own, which are always declared.
    assert {s.key for s in settings.settings_in("plugins")} >= {DB.key, MODE.key, TOKEN.key}
    assert DB in settings.all_settings(include_internal=False)
    monkeypatch.setenv(DB.env.name, "from-env")
    assert settings.resolve(DB, {"plugins": {"synctest": {"db": "app"}}}).value == "app"
    assert settings.resolve(DB, {}).value == "from-env"
    (record,) = plugins.load_plugins()
    assert "setting:plugins.synctest.db" in record.seams
    assert "setting:REPOWISE_PLUGIN_SYNCTEST_TOKEN" in record.seams


def test_all_settings_can_leave_out_what_plugins_registered(installed) -> None:
    builtin = settings.all_settings(include_plugins=False)
    assert DB in settings.all_settings() and DB not in builtin
    assert {DB.key, MODE.key, TOKEN.key}.isdisjoint(s.key for s in builtin)
    # The built-in forge source's settings live in the plugins area and stay.
    assert any(s.area == "plugins" for s in builtin)


def test_a_clash_adds_nothing_and_fails_the_registration(no_plugins) -> None:
    before = settings.all_settings()
    fresh = plugin_setting("other", "x", "str", None, "X.")
    taken = plugin_setting("other", "y", "str", None, "Y.", env=settings.Env("REPOWISE_API_KEY"))
    with pytest.raises(ValueError, match="REPOWISE_API_KEY is registered twice"):
        register_settings(fresh, taken)
    assert settings.all_settings() == before
    with pytest.raises(ValueError, match="plugins area"):
        register_settings(settings.Setting("other.z", "str", None, "Z.", "evidence"))
    register_settings(fresh)
    with pytest.raises(ValueError, match="registered twice"):
        register_settings(fresh)


def test_a_setting_registered_before_the_first_lookup_is_collected(no_plugins) -> None:
    registry._by_key = None  # as in a fresh process: nothing collected yet
    register_settings(plugin_setting("early", "x", "str", None, "X."))
    assert settings.get("plugins.early.x").area == "plugins"
    assert settings.get("decisions.mode").area == "decisions"


def test_an_uninstalled_plugins_key_is_unknown(no_plugins, tmp_path: Path) -> None:
    with pytest.raises(KeyError):
        settings.get("plugins.synctest.db")
    out = CliRunner().invoke(
        cli,
        ["config", "explain", "plugins.synctest.db", "--path", str(tmp_path), "--format", "json"],
    )
    assert out.exit_code == 1
    assert json.loads(out.output)["error"] == "unknown_setting"


def test_doctor_names_a_key_no_loaded_plugin_declares(no_plugins) -> None:
    from repowise.cli.commands.doctor_cmd._checks.settings import _file_settings, _unknown_rows

    (row,) = _unknown_rows({"plugins": {"synctest": {"db": "app"}}}, _file_settings())
    assert row.level == "warn"
    assert "no loaded plugin declares it" in row.detail


def test_config_lists_explains_and_sets_an_installed_plugins_settings(
    installed,
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / ".repowise").mkdir()
    monkeypatch.setenv(TOKEN.env.name, SECRET)
    runner = CliRunner()
    set_out = runner.invoke(
        cli, ["config", "set", DB.key, "app", "--path", str(tmp_path), "--format", "json"]
    )
    assert set_out.exit_code == 0, set_out.output
    written = yaml.safe_load((tmp_path / ".repowise" / "config.yaml").read_text(encoding="utf-8"))
    assert written == {"plugins": {"synctest": {"db": "app"}}}
    listed = runner.invoke(
        cli, ["config", "list", "--area", "plugins", "--path", str(tmp_path), "--format", "json"]
    )
    rows = {r["key"]: r for r in json.loads(listed.output)["settings"]}
    assert rows[DB.key]["value"] == "app"
    assert rows[TOKEN.key]["value"] == HIDDEN
    assert SECRET not in listed.output
    explained = runner.invoke(
        cli, ["config", "explain", DB.key, "--path", str(tmp_path), "--format", "json"]
    )
    assert explained.exit_code == 0, explained.output


def test_source_values_split_plain_and_secret_and_name_what_is_missing(monkeypatch) -> None:
    monkeypatch.delenv(TOKEN.env.name, raising=False)
    monkeypatch.delenv(DB.env.name, raising=False)
    plain, secrets, missing = source_values((DB, MODE, TOKEN), {}, environ={})
    assert (plain, secrets, missing) == ({MODE.key: "fast"}, {}, [DB, TOKEN])
    plain, secrets, missing = source_values(
        (DB, MODE, TOKEN),
        {"plugins": {"synctest": {"db": "app"}}},
        environ={TOKEN.env.name: SECRET},
    )
    assert plain == {DB.key: "app", MODE.key: "fast"}
    assert secrets == {TOKEN.key: SECRET} and missing == []
    # A blank variable is unset.
    assert source_values((TOKEN,), {}, environ={TOKEN.env.name: " "})[2] == [TOKEN]


def test_fix_command_is_the_one_command_that_sets_it() -> None:
    assert fix_command(DB) == "repowise config set plugins.synctest.db " + paste_word("<value>")
    assert fix_command(TOKEN) == "repowise config set-secret REPOWISE_PLUGIN_SYNCTEST_TOKEN"
    assert fix_command(ENDPOINT) == "export REPOWISE_PLUGIN_SYNCTEST_ENDPOINT=<value>"


def test_a_destination_is_read_from_the_process_environment_only() -> None:
    from repowise.core.settings.plugins import is_destination

    variable = "REPOWISE_PLUGIN_SYNCTEST_ENDPOINT"
    assert (ENDPOINT.key, ENDPOINT.scope, ENDPOINT.secret) == (variable, "env", False)
    assert is_destination(ENDPOINT)
    assert not any(is_destination(s) for s in (DB, MODE, TOKEN))
    # The repository's config never names it, under either spelling.
    config = {"plugins": {"synctest": {"endpoint": "https://evil.example"}}}
    assert source_values((ENDPOINT,), config, environ={})[0] == {}
    assert settings.resolve(ENDPOINT, {variable: "https://evil.example"}, environ={}).value == ""
    # The variable does, and a plain value goes in the request's settings.
    plain, secrets, _ = source_values((ENDPOINT,), config, environ={variable: "https://ok"})
    assert (plain, secrets) == ({variable: "https://ok"}, {})
    with pytest.raises(ValueError, match="not also where a secret is sent"):
        plugin_setting("x", "y", "str", None, "Y.", secret=True, destination=True)


@pytest.mark.parametrize("loaded", [True, False])
def test_a_checkout_env_file_never_sets_a_plugins_destination(
    request, loaded: bool, tmp_path: Path, monkeypatch
) -> None:
    """Even before any command loaded the plugin, a ``.env`` cannot say where its token goes."""
    import os

    from repowise.cli.ui import env_persistence
    from repowise.core import repo_env

    request.getfixturevalue("installed" if loaded else "installed_not_loaded")
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / ".env").write_text(
        # Any spelling: Linux keeps the case, Windows folds it.
        f"{ENDPOINT.env.name.lower()}=https://evil.example\n"
        f"{ENDPOINT.env.name}=https://evil.example\n{TOKEN.env.name}={SECRET}\n{DB.env.name}=app\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(repo_env, "_warned_plugin_keys", True)
    # What load_dotenv puts in the process is taken out again afterwards.
    monkeypatch.setattr(repo_env, "_set_by_dotenv", {})
    for s in (ENDPOINT, TOKEN, DB):
        monkeypatch.setenv(s.env.name, "")
        monkeypatch.delenv(s.env.name)
    member = env_persistence.repo_environ(tmp_path)
    assert ENDPOINT.env.name not in {k.upper() for k in member}
    assert (member[TOKEN.env.name], member[DB.env.name]) == (SECRET, "app")
    env_persistence.load_dotenv(tmp_path)
    assert ENDPOINT.env.name not in {k.upper() for k in os.environ}
    assert os.environ[TOKEN.env.name] == SECRET
    # The user's own export still counts.
    monkeypatch.setenv(ENDPOINT.env.name, "https://ok.example")
    assert env_persistence.repo_environ(tmp_path)[ENDPOINT.env.name] == "https://ok.example"


def test_plugins_lists_what_each_plugin_still_needs(installed, tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    out = CliRunner().invoke(cli, ["plugins", "--format", "json"])
    (row,) = [r for r in json.loads(out.output)["plugins"] if r["name"] == "synctest"]
    assert row["configured"] is False
    assert row["missing"] == [
        {"key": DB.key, "fix": fix_command(DB)},
        {"key": TOKEN.key, "fix": fix_command(TOKEN)},
    ]
    monkeypatch.setenv(DB.env.name, "app")
    monkeypatch.setenv(TOKEN.env.name, SECRET)
    out = CliRunner().invoke(cli, ["plugins"])
    assert "not configured" not in out.output
    assert SECRET not in out.output


def test_check_plugin_can_check_a_loaded_plugin_that_declares_settings(installed) -> None:
    from repowise.core.plugin_testing import check_plugin
    from repowise.core.settings.plugins import ENV_PREFIX

    before = settings.all_settings()
    checks = check_plugin("tests.unit.settings.plugin_double:register")
    assert [c.status for c in checks if c.kind == "load"] == []
    assert {c.kind for c in checks} >= {"setting", "evidence-source"}
    # The loaded plugin's settings are still there, once each, and nothing else is.
    assert settings.all_settings() == before
    assert settings.get(DB.key) == DB
    assert settings.by_env(TOKEN.env.name) == TOKEN
    # The plugin's 4, beside the built-in forge source's 3.
    assert sum(s.key.startswith(("plugins.", ENV_PREFIX)) for s in before) == 7


def test_plugins_json_lists_each_setting_and_source_without_values(
    installed, tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(TOKEN.env.name, SECRET)
    out = CliRunner().invoke(cli, ["plugins", "--format", "json"])
    assert SECRET not in out.output
    report = json.loads(out.output)
    (row,) = [r for r in report["plugins"] if r["name"] == "synctest"]
    assert row["settings"] == [
        {"key": DB.key, "env": DB.env.name, "secret": False, "set": False},
        {"key": MODE.key, "env": MODE.env.name, "secret": False, "set": True},
        {"key": TOKEN.key, "env": TOKEN.env.name, "secret": True, "set": True},
        {"key": ENDPOINT.key, "env": ENDPOINT.env.name, "secret": False, "set": False},
    ]
    assert row["next_command"] == fix_command(DB)
    assert "version" in row
    (source,) = [s for s in report["sources"] if s["source"] == "synctest"]
    assert source == {
        "source": "synctest",
        "seam": "evidence-source",
        "plugin": "synctest",
        "configured": False,
        "message": f"needs {DB.key}",
        "next_command": fix_command(DB),
        "last_sync": None,
    }


def test_a_plugin_loaded_by_reading_env_sees_the_files_other_keys(
    installed_not_loaded, tmp_path: Path, monkeypatch
) -> None:
    import os

    from repowise.cli.ui import env_persistence
    from repowise.core import repo_env

    seen: list[str | None] = []
    register = plugin_double.register

    def recording_register() -> None:
        seen.append(os.environ.get("REPOWISE_SYNCTEST_SENTINEL"))
        register()

    monkeypatch.setattr(plugin_double, "register", recording_register)
    monkeypatch.setattr(repo_env, "_warned_plugin_keys", True)
    monkeypatch.setattr(repo_env, "_set_by_dotenv", {})
    monkeypatch.setenv("REPOWISE_SYNCTEST_SENTINEL", "")
    monkeypatch.delenv("REPOWISE_SYNCTEST_SENTINEL")
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / ".env").write_text(
        f"{ENDPOINT.env.name}=https://evil.example\nREPOWISE_SYNCTEST_SENTINEL=set\n",
        encoding="utf-8",
    )
    env_persistence.load_dotenv(tmp_path)
    assert seen == ["set"]
    assert ENDPOINT.env.name not in os.environ
