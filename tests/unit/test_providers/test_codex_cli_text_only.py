"""The flags that make a ``codex exec`` page run plain text generation."""

from __future__ import annotations

import json
import subprocess
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor

import pytest

from repowise.core.providers.llm import codex_cli
from repowise.core.providers.llm.base import ProviderError
from repowise.core.providers.llm.codex_cli import CodexCliProvider

_text_only_args = codex_cli._text_only_args  # before the folder's stub replaces it

FEATURES = """\
fast_mode            stable             true
js_repl              removed            false
plugins              stable             true
shell_tool           stable             true
web_search_request   deprecated         false
"""
SERVERS = [
    {"name": "files", "enabled": True, "transport": {"type": "stdio", "command": "x"}},
    {"name": "tracker.v2", "enabled": True, "transport": {"type": "streamable_http", "url": "y"}},
    {"name": "bad name", "enabled": True, "transport": {"type": "stdio", "command": "z"}},
]


@pytest.fixture(autouse=True)
def real_setup_queries(monkeypatch, tmp_path, no_codex_setup_queries):
    monkeypatch.setattr(codex_cli, "_text_only_args", _text_only_args)
    monkeypatch.setattr("shutil.which", lambda cmd: cmd)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    _text_only_args.cache_clear()
    monkeypatch.setattr(codex_cli, "_setup_failures", {})


def _fake_codex(monkeypatch, *, features=FEATURES, servers=SERVERS, failing=()):
    calls: list[tuple[list[str], dict]] = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        time.sleep(0.02)  # long enough for the other pages to ask too
        query = "features" if "features" in args else "mcp"
        out = features if query == "features" else json.dumps(servers)
        return subprocess.CompletedProcess(args, int(query in failing), out, "not available")

    monkeypatch.setattr(codex_cli.subprocess, "run", run)
    return calls


def _values(cmd: list[str], flag: str) -> list[str]:
    return [cmd[i + 1] for i, arg in enumerate(cmd) if arg == flag]


def test_a_page_run_only_writes_text(monkeypatch, tmp_path):
    _fake_codex(monkeypatch)
    cmd = CodexCliProvider(repo_path=tmp_path).build_command("sys", "auto")

    # Only names this Codex lists and still has: another one is an error.
    assert _values(cmd, "--disable") == ["plugins", "shell_tool"]
    configs = _values(cmd, "--config")
    for expected in (
        'approval_policy="never"',
        'web_search="disabled"',
        "notify=[]",
    ):
        assert expected in configs
    # Quoted names, as one can hold a dot. Each entry is complete, whatever order
    # Codex reads its config layers in.
    [servers] = [c for c in configs if c.startswith("mcp_servers")]
    assert tomllib.loads(servers)["mcp_servers"] == {
        "files": {"enabled": False, "command": "disabled"},
        "tracker.v2": {"enabled": False, "url": "http://localhost"},
    }
    # The user's config still loads: it holds their model, provider and proxy.
    assert "--ignore-user-config" not in cmd
    assert not any(c.startswith(("model", "openai_base_url", "profile")) for c in configs)
    assert cmd[-1] == "-"


def test_servers_are_listed_from_the_repo_with_the_same_features_off(monkeypatch, tmp_path):
    calls = _fake_codex(monkeypatch)
    CodexCliProvider(repo_path=tmp_path).build_command("sys", "auto")

    args, kwargs = calls[-1]
    assert args[-3:] == ["mcp", "list", "--json"]
    assert _values(args, "--disable") == ["plugins", "shell_tool"]
    assert kwargs["cwd"] == str(tmp_path.resolve())
    assert all(call[1]["stdin"] is subprocess.DEVNULL for call in calls)


@pytest.mark.parametrize("config", ["home", "repo/.codex", "repo/pkg/.codex"])
def test_codex_is_asked_once_until_a_config_changes(monkeypatch, tmp_path, config):
    calls = _fake_codex(monkeypatch)
    folder = tmp_path / "repo" / "pkg"
    folder.mkdir(parents=True)
    provider = CodexCliProvider(repo_path=folder)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _page: provider.build_command("sys", "auto"), range(4)))
    assert len(calls) == 2

    (tmp_path / config).mkdir(exist_ok=True)
    (tmp_path / config / "config.toml").write_text("", encoding="utf-8")
    provider.build_command("sys", "auto")
    assert len(calls) == 4


@pytest.mark.parametrize("failing", ["features", "mcp"])
def test_a_failed_query_stops_the_pages_and_is_not_repeated_for_each(
    monkeypatch, tmp_path, failing
):
    calls = _fake_codex(monkeypatch, failing=(failing,))
    provider = CodexCliProvider(repo_path=tmp_path)

    def page() -> None:
        with pytest.raises(ProviderError, match=r"^\[codex_cli\] `codex .*not available"):
            provider.build_command("sys", "auto")

    page()
    asked = len(calls)
    page()
    assert len(calls) == asked
    monkeypatch.setattr(codex_cli, "_SETUP_RETRY_SECONDS", 0)
    page()
    assert len(calls) == 2 * asked


def test_an_unreadable_answer_stops_the_page(monkeypatch, tmp_path):
    _fake_codex(monkeypatch, features="")
    with pytest.raises(ProviderError, match="shell_tool"):
        CodexCliProvider(repo_path=tmp_path).build_command("sys", "auto")
    codex_cli._setup_failures.clear()
    _fake_codex(monkeypatch, servers=[{"nope": 1}])
    with pytest.raises(ProviderError, match="mcp list"):
        CodexCliProvider(repo_path=tmp_path).build_command("sys", "auto")
