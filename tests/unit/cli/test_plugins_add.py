"""``repowise plugins``' Available section and ``repowise plugins add <id>``.

Nothing is installed: the installer, the entry points and the sources are doubles.
"""

from __future__ import annotations

import functools
import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from repowise.cli.commands import plugins_cmd
from repowise.core import extras, source_sync
from repowise.core.plugins.catalog import Signal
from repowise.core.registry import plugins
from tests.unit.plugins.test_catalog import _ORG, _planned

PY = "/envs/repowise/bin/python"


class _Dist:
    def __init__(self, version: str = "0.2.0", summary: str | None = None) -> None:
        self.version = version
        self.metadata = {"Name": "repowise-sentry", "Summary": summary}


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A folder with no store, no plugin installed, and the doubles each test sets."""
    monkeypatch.chdir(tmp_path)
    state: dict[str, Any] = {"sources": [], "dists": {}, "ran": [], "signals": {}}
    monkeypatch.setattr(source_sync, "plan_sources", lambda *a, **k: state["sources"])
    monkeypatch.setattr(plugins, "plugin_distributions", lambda: dict(state["dists"]))
    monkeypatch.setattr(plugins, "load_plugins", lambda: [])
    monkeypatch.setattr(plugins_cmd, "_signals_here", lambda root: (state["signals"], False))

    def run(plan, _run) -> None:  # the installer: records the command, "installs" sentry
        state["ran"].append(plan.command)
        state["dists"]["sentry"] = _Dist()

    monkeypatch.setattr(extras, "_run", run)
    return state


def _method(monkeypatch: pytest.MonkeyPatch, method: str, **kwargs: Any) -> None:
    """Plan the install as repowise installed by *method* would, with uv and pipx on PATH."""
    kwargs.setdefault("which", lambda name: f"/bin/{name}" if name in ("uv", "pipx") else None)
    kwargs.setdefault("has_pip", True)
    kwargs.setdefault("writable", True)
    kwargs.setdefault("externally_managed", False)
    kwargs.setdefault("installed", ())
    planned = functools.partial(extras.plan_plugin, method=method, python=PY, **kwargs)
    monkeypatch.setattr(extras, "plan_plugin", planned)


def _add(*args: str, input: str | None = None) -> tuple[int, Any]:
    out = CliRunner().invoke(plugins_cmd.plugins_command, ["add", *args], input=input)
    if "--format" in args:
        return out.exit_code, json.loads(out.output)
    return out.exit_code, out.output


# --- the Available section ----------------------------------------------------


def test_available_lists_suggested_plugins_first_with_their_reason(repo) -> None:
    repo["signals"] = {
        "postgres": Signal("postgres", "postgres_driver", "asyncpg in pyproject.toml"),
    }
    out = CliRunner().invoke(plugins_cmd.plugins_command, ["--format", "json"])
    available = json.loads(out.output)["available"]

    assert [a["id"] for a in available] == [
        "postgres",
        "sentry",
        "opentelemetry",
        "linear",
        "forge",
        "documents",
    ]
    first = available[0]
    assert set(first) == {
        "id", "title", "package", "unlocks", "state", "signal", "missing",
        "next_command", "verify", "docs", "mark",
    }  # fmt: skip
    assert first["signal"] == {
        "detector": "postgres_driver",
        "evidence": "asyncpg in pyproject.toml",
    }
    assert (first["state"], first["next_command"]) == (
        "not_installed",
        "repowise plugins add postgres",
    )
    assert available[1]["signal"] is None

    table = CliRunner().invoke(plugins_cmd.plugins_command, []).output
    assert "Available (suggested for this repository first):" in table
    assert "Postgres (suggested: asyncpg in pyproject.toml): not installed." in table
    assert table.index("Postgres") < table.index("Sentry")
    # The empty state names the catalog before the authoring path.
    assert "repowise plugins add <id>" in table


def test_an_installed_plugin_shows_what_its_package_says_it_gives(repo, monkeypatch) -> None:
    record = plugins.PluginRecord("sentry", "entry point", "repowise_sentry:register")
    monkeypatch.setattr(plugins, "load_plugins", lambda: [record])
    repo["dists"]["sentry"] = _Dist("0.1.0", "Production errors from Sentry, placed on functions.")

    (row,) = json.loads(
        CliRunner().invoke(plugins_cmd.plugins_command, ["--format", "json"]).output
    )["plugins"]
    assert (row["version"], row["description"]) == (
        "0.1.0",
        "Production errors from Sentry, placed on functions.",
    )
    table = CliRunner().invoke(plugins_cmd.plugins_command, []).output
    assert "Production errors from Sentry, placed on functions." in table


# --- plugins add --------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "command"),
    [
        (extras.UV_TOOL, f"uv pip install --python {PY} repowise-sentry"),
        (extras.PIPX, f"{PY} -P -m pip install repowise-sentry"),
        (extras.VENV, f"{PY} -P -m pip install repowise-sentry"),
        (extras.CONDA, f"{PY} -P -m pip install repowise-sentry"),
    ],
)
def test_add_with_yes_installs_the_way_repowise_was_installed(
    repo, monkeypatch, method: str, command: str
) -> None:
    _method(monkeypatch, method)
    code, out = _add("sentry", "--yes", "--format", "json")
    assert code == 0, out
    assert repo["ran"] == [command]
    assert (out["status"], out["version"], out["method"], out["command"]) == (
        "installed",
        "0.2.0",
        method,
        command,
    )
    assert out["restart_mcp"] is True


def test_add_lists_the_settings_left_the_verify_command_and_the_restart(repo, monkeypatch) -> None:
    _method(monkeypatch, extras.VENV)
    # Once installed, its source is registered and waits on a setting.
    repo["sources"].append(_planned("sentry", missing=(_ORG,)))
    code, out = _add("sentry", "--yes", "--format", "json")
    assert code == 0
    assert out["state"] == "needs_settings"
    assert [m["key"] for m in out["missing"]] == ["plugins.sentry.org"]
    assert out["verify"] == "repowise sources sync --source sentry"

    repo["dists"].clear()
    code, text = _add("sentry", "--yes")
    assert code == 0, text
    assert "repowise-sentry 0.2.0 installed." in text
    assert "Set plugins.sentry.org: repowise config set plugins.sentry.org" in text
    assert "Then verify: repowise sources sync --source sentry" in text
    assert "Restart your agent's MCP server so it loads the plugin." in text


def test_json_without_yes_returns_the_plan_and_installs_nothing(repo, monkeypatch) -> None:
    _method(monkeypatch, extras.VENV)
    code, out = _add("sentry", "--format", "json")
    assert code == 0 and repo["ran"] == []
    assert out == {
        "status": "plan",
        "plugin": "sentry",
        "package": "repowise-sentry",
        "method": "venv",
        "command": f"{PY} -P -m pip install repowise-sentry",
        "next_command": "repowise plugins add sentry --yes",
    }


def test_a_terminal_is_asked_first(repo, monkeypatch) -> None:
    _method(monkeypatch, extras.VENV)
    monkeypatch.setattr(plugins_cmd, "_interactive", lambda: True)
    code, text = _add("sentry", input="n\n")
    assert code == 0 and repo["ran"] == []
    assert "Not installed. Later: repowise plugins add sentry --yes" in text

    code, text = _add("sentry", input="y\n")
    assert code == 0 and repo["ran"] == [f"{PY} -P -m pip install repowise-sentry"]


def test_where_it_cannot_install_it_hands_the_command_to_a_person(repo, monkeypatch) -> None:
    _method(monkeypatch, extras.SYSTEM, externally_managed=True)
    code, out = _add("sentry", "--yes", "--format", "json")
    assert code == 3 and repo["ran"] == []
    assert out["status"] == "needs_human"
    assert out["command"] == f"{PY} -P -m pip install repowise-sentry"
    assert "managed by the system" in out["why"]


def test_a_failed_install_is_refused_with_its_reason(repo, monkeypatch) -> None:
    _method(monkeypatch, extras.VENV)

    def broken(plan, _run) -> None:
        raise extras.ExtraInstallError(f"{plan.command} exited with 1")

    monkeypatch.setattr(extras, "_run", broken)
    code, out = _add("sentry", "--yes", "--format", "json")
    assert code == 1
    assert out["error"] == "install_failed" and "exited with 1" in out["message"]


def test_an_unknown_id_is_refused_with_the_catalog(repo) -> None:
    code, out = _add("jira", "--format", "json")
    assert code == 1
    assert out["error"] == "unknown_plugin"
    assert out["known"] == ["sentry", "opentelemetry", "postgres", "linear", "forge", "documents"]


def test_a_built_in_source_installs_nothing_and_says_its_steps(repo) -> None:
    code, out = _add("opentelemetry", "--format", "json")
    assert code == 0 and repo["ran"] == []
    assert (out["status"], out["next_command"], out["restart_mcp"]) == (
        "built_in",
        "repowise evidence add traces.json",
        False,
    )
    code, text = _add("forge")
    assert code == 0
    assert "built into repowise, nothing to install" in text
    assert "Then verify: repowise sources sync --source forge" in text


def test_an_installed_plugin_says_so_and_shows_the_steps_left(repo, monkeypatch) -> None:
    _method(monkeypatch, extras.VENV)
    repo["dists"]["sentry"] = _Dist("0.1.0")
    repo["sources"].append(_planned("sentry"))
    code, out = _add("repowise-sentry", "--yes", "--format", "json")
    assert code == 0 and repo["ran"] == []
    assert (out["status"], out["version"], out["state"]) == (
        "already_installed",
        "0.1.0",
        "not_synced",
    )
    assert out["next_command"] == "repowise sources sync --source sentry"


def test_a_text_run_with_no_terminal_prints_the_plan(repo, monkeypatch) -> None:
    _method(monkeypatch, extras.VENV)
    monkeypatch.setattr(plugins_cmd, "_interactive", lambda: False)
    code, text = _add("sentry")
    assert code == 0 and repo["ran"] == []
    assert f"Installs repowise-sentry with: {PY} -P -m pip install repowise-sentry" in text
    assert "Next: repowise plugins add sentry --yes" in text


def test_plugins_loaded_before_the_install_never_say_to_add_it_again(repo, monkeypatch) -> None:
    _method(monkeypatch, extras.VENV)
    # The process loaded its plugins before the install, so its row still reads not installed.
    code, out = _add("sentry", "--yes", "--format", "json")
    assert code == 0 and out["status"] == "installed"
    assert out["state"] is None and out["missing"] == []
    assert out["next_command"] == "repowise sources sync --source sentry"


def test_a_store_that_cannot_be_read_still_lists_the_catalog(repo, monkeypatch) -> None:
    def broken(root):
        raise RuntimeError("no loop")

    monkeypatch.setattr(plugins_cmd, "_signals_here", broken)
    out = CliRunner().invoke(plugins_cmd.plugins_command, ["--format", "json"])
    assert out.exit_code == 0
    assert [a["signal"] for a in json.loads(out.output)["available"]] == [None] * 6


def test_a_uv_tool_install_with_no_receipt_line_still_says_how_to_keep_it(
    repo, monkeypatch
) -> None:
    _method(monkeypatch, extras.UV_TOOL, prefix=Path.cwd())
    code, text = _add("sentry", "--yes")
    assert code == 0, text
    assert "add --with repowise-sentry to the uv tool install line" in text


def test_each_install_records_once_how_it_ended(repo, monkeypatch) -> None:
    """plugin_added: installed, declined or failed, once per plugin, catalog id only."""
    from repowise.cli.platform import telemetry

    seen: list = []
    monkeypatch.setattr(telemetry, "record", seen.append)
    _method(monkeypatch, extras.VENV)
    monkeypatch.setattr(plugins_cmd, "_interactive", lambda: True)

    def ended() -> list[tuple[str, str]]:
        events = [e.properties() for e in seen if e.name == "plugin_added"]
        seen.clear()
        return [(p["plugin"], p["status"]) for p in events]

    _add("sentry", input="n\n")
    assert ended() == [("sentry", "declined")]
    _add("sentry", "--format", "json")  # only the plan: nothing ended
    assert ended() == []
    _add("sentry", "--yes")
    assert ended() == [("sentry", "installed")]

    repo["dists"].clear()
    monkeypatch.setattr(
        extras, "_run", lambda plan, _run: (_ for _ in ()).throw(extras.ExtraInstallError("x"))
    )
    _add("sentry", "--yes", "--format", "json")
    assert ended() == [("sentry", "failed")]


def test_a_source_checkout_hands_over_its_own_copy_deps_first(repo, monkeypatch) -> None:
    local = Path("plugins") / "repowise-sentry"
    monkeypatch.setattr(extras, "_checkout_plugin", lambda package: local)
    monkeypatch.setattr(extras, "_checkout_requirements", lambda local: (("httpx<1",), False))
    _method(monkeypatch, extras.EDITABLE)
    code, out = _add("sentry", "--yes", "--format", "json")
    assert code == 3 and repo["ran"] == []
    assert out["first_command"] == f'{PY} -P -m pip install "httpx<1"'
    assert out["command"] == f"{PY} -P -m pip install --no-deps -e {local}"
    code, text = _add("sentry", "--yes")
    assert code == 3
    assert text.index('install "httpx<1"') < text.index("--no-deps -e")
