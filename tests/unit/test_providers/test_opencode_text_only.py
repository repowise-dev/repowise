"""What leaves an ``opencode run`` page run without tools."""

from __future__ import annotations

import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from repowise.core.providers.llm import agent_cli, opencode
from repowise.core.providers.llm.base import ProviderError
from repowise.core.providers.llm.opencode import OpenCodeProvider

# before the folder's stub replaces them
_private_server_args = opencode._private_server_args
_user_configs = opencode._user_configs

V1, V2 = "1.19.6", "opencode v2.6.7"
_LOCAL = {"type": "local", "command": ["x"]}
V1_CONFIG = {
    "provider": {"corp": {"options": {"apiKey": "k"}}},
    "agent": {"build": {"permission": {"bash": "allow"}}},
    "mcp": {"files": _LOCAL, "tracker": {"type": "remote", "url": "y"}},
}
V2_CONFIG = [
    {"type": "document", "info": {"agents": {}, "mcp": {"servers": {"files": _LOCAL}}}},
    {"type": "directory", "path": "z"},
    {"type": "document", "info": {"mcp": {"servers": {"tracker": {"type": "remote"}}}}},
]


@pytest.fixture(autouse=True)
def real_setup_queries(monkeypatch, no_opencode_setup_queries):
    monkeypatch.setattr(opencode, "_private_server_args", _private_server_args)
    monkeypatch.setattr(opencode, "_user_configs", _user_configs)
    monkeypatch.setattr("shutil.which", lambda cmd: cmd)
    caches = (_private_server_args, opencode._page_config, opencode._load_opencode_model_catalog)
    for cached in caches:
        cached.cache_clear()
    yield
    for cached in caches:
        cached.cache_clear()


def _fake_opencode(monkeypatch, version, config=""):
    calls: list[tuple[list[str], dict]] = []

    def run(args, **kwargs):
        calls.append((args[1:], {**kwargs, "files": os.listdir(kwargs["cwd"])}))
        time.sleep(0.02)  # long enough for the other pages to ask too
        out = version if "--version" in args else config
        if isinstance(out, Exception):
            raise out
        if isinstance(out, subprocess.CompletedProcess):
            return out
        return subprocess.CompletedProcess(
            args, 0, out if isinstance(out, str) else json.dumps(out), ""
        )

    monkeypatch.setattr(opencode.subprocess, "run", run)
    return calls


def _failed(stderr: str) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], 1, "", stderr)


def _page(tmp_path) -> tuple[list[str], dict]:
    provider = OpenCodeProvider(repo_path=tmp_path)
    cmd = provider.build_command("sys", "auto")
    return cmd, json.loads(provider.subprocess_env()["OPENCODE_CONFIG_CONTENT"])


@pytest.mark.parametrize(
    ("version", "config", "off"),
    [
        (V1, V1_CONFIG, {"enabled": False}),
        # v2 ignores an entry that is not complete.
        (V2, V2_CONFIG, {"type": "local", "command": ["disabled"], "enabled": False}),
    ],
    ids=["v1", "v2"],
)
def test_a_page_runs_as_an_agent_without_tools(monkeypatch, tmp_path, version, config, off):
    _fake_opencode(monkeypatch, version, config)
    cmd, sent = _page(tmp_path)

    # An agent of its own: the settings of the user's agents stay theirs.
    agent = sent["agent"][cmd[cmd.index("--agent") + 1]]
    assert agent == {"mode": "primary", "permission": {"*": "deny"}}
    assert sent["permission"] == {"*": "deny"}
    assert sent["mcp"] == {"files": off, "tracker": off}
    # The user's provider and login come from their config, which still loads.
    assert set(sent) == {"permission", "agent", "mcp"}


@pytest.mark.parametrize(("version", "private"), [(V1, False), (V2, True)])
def test_a_v2_page_does_not_use_the_background_server(monkeypatch, tmp_path, version, private):
    _fake_opencode(monkeypatch, version, {})
    assert ("--standalone" in _page(tmp_path)[0]) is private


@pytest.mark.parametrize(
    ("version", "config"),
    [
        (V1, {"default_agent": "mine", "agent": {"mine": {"model": "corp/m#high"}}}),
        (
            V2,
            [
                {"info": {"agents": {"mine": {"model": {"providerID": "corp", "model": "old"}}}}},
                {
                    "info": {
                        "default_agent": "mine",
                        "agents": {
                            "mine": {
                                "model": {"providerID": "corp", "model": "m", "variant": "high"}
                            }
                        },
                    }
                },
            ],
        ),
    ],
    ids=["v1", "v2"],
)
def test_a_page_keeps_the_model_of_the_default_agent(monkeypatch, tmp_path, version, config):
    _fake_opencode(monkeypatch, version, config)
    _, sent = _page(tmp_path)
    assert sent["agent"]["repowise-page"]["model"] == "corp/m#high"


def test_opencode_is_asked_once_and_never_from_the_repo(monkeypatch, tmp_path):
    (tmp_path / "opencode.json").write_text("{}", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    calls = _fake_opencode(monkeypatch, V2, V2_CONFIG)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _n: _page(tmp_path), range(8)))
    opencode._load_opencode_model_catalog("opencode")

    assert [args for args, _ in calls] == [
        ["--version"],
        ["debug", "config", "--standalone"],
        ["models"],
    ]
    assert all(kwargs["files"] == [] for _, kwargs in calls)
    # Nor from the folders above: the empty folder lies under the home folder on Windows.
    # The model lists keep the plain environment, as a v2 server they start keeps it.
    assert [
        (kwargs["env"] or {}).get("OPENCODE_DISABLE_PROJECT_CONFIG") for _, kwargs in calls
    ] == ["true", "true", None]


def test_a_page_keeps_the_variant_of_the_default_agent(monkeypatch, tmp_path):
    _fake_opencode(monkeypatch, V1, {"agent": {"build": {"model": "corp/m", "variant": "high"}}})
    agent = _page(tmp_path)[1]["agent"]["repowise-page"]
    assert (agent["model"], agent["variant"]) == ("corp/m", "high")


def test_a_version_that_cannot_list_its_config_still_gets_no_tools(monkeypatch, tmp_path):
    _fake_opencode(monkeypatch, "opencode v2.0.0", _failed("Unrecognized flag: --standalone in x"))
    cmd, sent = _page(tmp_path)
    assert "--standalone" in cmd
    assert sent["agent"]["repowise-page"]["permission"] == {"*": "deny"}


@pytest.mark.parametrize(
    ("version", "config"),
    [
        ("", {}),
        (subprocess.TimeoutExpired("x", 1), {}),
        (V1, OSError()),
        (V1, _failed("bad config")),
        (V2, _failed("bad config")),
        (V2, "not JSON"),
        (V2, "null"),
    ],
    ids=["no version", "version timeout", "config error", "v1 exit", "v2 exit", "text", "null"],
)
def test_a_failed_query_stops_the_page(monkeypatch, tmp_path, version, config):
    calls = _fake_opencode(monkeypatch, version, config)

    def page() -> None:
        with pytest.raises(ProviderError, match=r"opencode (--version|debug config)"):
            _page(tmp_path)

    page()
    asked = len(calls)
    page()
    assert len(calls) == asked  # the next page does not wait for the same failure
    monkeypatch.setattr(agent_cli, "SETUP_RETRY_SECONDS", 0)
    page()
    assert len(calls) > asked
