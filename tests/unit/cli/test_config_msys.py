"""Git Bash can rewrite a path before config set sees it."""

from types import SimpleNamespace

import pytest
import yaml
from click.testing import CliRunner

from repowise.cli.commands import config_cmd
from repowise.core.settings.plugins import plugin_setting, register_settings
from tests.unit.settings import plugin_double

no_plugins = plugin_double.no_plugins
REWRITTEN = "C:/Program Files/Git/app"


@pytest.mark.parametrize(
    "platform, msystem, name, value, warns",
    [
        ("win32", "MINGW64", "runtime_root", REWRITTEN, True),
        ("win32", "MINGW64", "runtime_root", "/app", False),
        ("linux", None, "runtime_root", "/app", False),
        ("linux", "MINGW64", "runtime_root", REWRITTEN, False),
        ("win32", None, "runtime_root", REWRITTEN, False),
        ("win32", "MINGW64", "org", REWRITTEN, False),
        ("win32", "MINGW64", "runtime_root", "C:/Program Files/GitHub/app", False),
    ],
)
def test_config_set_warns_only_for_rewritten_paths(
    tmp_path, monkeypatch, no_plugins, platform, msystem, name, value, warns
):
    monkeypatch.setattr(config_cmd, "sys", SimpleNamespace(platform=platform))
    monkeypatch.delenv("EXEPATH", raising=False)
    monkeypatch.setenv("ProgramFiles", "C:/Program Files")
    if msystem:
        monkeypatch.setenv("MSYSTEM", msystem)
    else:
        monkeypatch.delenv("MSYSTEM", raising=False)

    setting = plugin_setting("example", name, "str", "", "Example setting.")
    register_settings(setting)
    config = tmp_path / ".repowise"
    config.mkdir()
    result = CliRunner().invoke(
        config_cmd.config_group, ["set", setting.key, value, "--path", str(tmp_path)]
    )
    assert result.exit_code == 0, result.output
    assert ("MSYS_NO_PATHCONV=1" in result.stderr) is warns
    saved = yaml.safe_load((config / "config.yaml").read_text(encoding="utf-8"))
    assert saved["plugins"]["example"][name] == value
