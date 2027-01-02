"""A settings file nested too deeply reads as any other broken file, and is named."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import click
import pytest
import yaml

from repowise.cli._helpers.config import load_workspace_config
from repowise.cli._helpers.state import read_state
from repowise.cli.agent_targets.formats import yaml_merge
from repowise.cli.commands.augment_cmd.read_skeleton import MODE_KEY, configured_mode
from repowise.core.distill.toml_filter import parse_toml_filters
from repowise.core.index_scope import load_index_scope, resolve_index_scope
from repowise.core.persistence.decision_manifest import _committed_ids
from repowise.core.repo_config import (
    RepoConfigError,
    carry_config_fingerprints,
    load_repo_config,
)
from repowise.core.settings.writers import parse_text
from repowise.core.setup_state import read_setup_state
from repowise.core.workspace.config import WORKSPACE_CONFIG_FILENAME, WorkspaceConfig
from repowise.server.auth import load_scoped_tokens
from repowise.server.job_state import newer_health_analyzer, stored_health_analyzer

_BRACKETS = "[" * 2000 + "]" * 2000
_DEEP = f"a: {_BRACKETS}\n"


@pytest.fixture
def index_dir(tmp_path: Path) -> Path:
    folder = tmp_path / ".repowise"
    folder.mkdir()
    (folder / "state.json").write_text("{}", encoding="utf-8")
    return folder


def test_the_index_scope_reads_a_deep_config_as_empty_and_a_deep_state_as_none(
    tmp_path: Path, index_dir: Path
) -> None:
    (index_dir / "config.yaml").write_text(_DEEP, encoding="utf-8")
    assert load_index_scope(tmp_path) == resolve_index_scope({}, {})
    (index_dir / "state.json").write_text("[" * 120_000, encoding="utf-8")
    assert load_index_scope(tmp_path) is None


def test_a_deep_state_file_is_reported_unreadable(tmp_path: Path, index_dir: Path) -> None:
    (index_dir / "state.json").write_text("[" * 120_000, encoding="utf-8")
    (index_dir / "setup.json").write_text("[" * 120_000, encoding="utf-8")
    assert read_state(tmp_path).status == "unreadable"
    assert read_setup_state(tmp_path) == {}
    carry_config_fingerprints(tmp_path, ("", {}))


@pytest.mark.parametrize("text", [_BRACKETS, "2026-99-99"])
def test_a_command_line_value_yaml_cannot_build_stays_text(text: str) -> None:
    assert parse_text(SimpleNamespace(key="a.b", type="mapping"), text) == text


def test_a_server_job_names_the_deep_state_file(tmp_path: Path, index_dir: Path) -> None:
    (index_dir / "state.json").write_text("[" * 120_000, encoding="utf-8")
    assert stored_health_analyzer(tmp_path) is None
    with pytest.raises(ValueError, match=r"state\.json"):
        newer_health_analyzer(tmp_path)


@pytest.mark.parametrize("depth", [150, 2000])
def test_a_deep_config_is_refused_before_a_command_writes_it_back(
    tmp_path: Path, index_dir: Path, depth: int
) -> None:
    (index_dir / "config.yaml").write_text(f"a: {'[' * depth}{']' * depth}\n", encoding="utf-8")
    with pytest.raises(RepoConfigError, match=r"config\.yaml.*nested deeper"):
        load_repo_config(tmp_path)


def test_a_deep_committed_decisions_file_names_no_id(tmp_path: Path, index_dir: Path) -> None:
    (index_dir / "decisions.yaml").write_text(_DEEP, encoding="utf-8")
    for args in (
        ["init", "-q"],
        ["add", ".repowise/decisions.yaml"],
        ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x"],
    ):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, stdin=subprocess.DEVNULL)
    assert _committed_ids(tmp_path) is None


@pytest.mark.parametrize("text", [_DEEP, "a: [1"])
def test_a_workspace_file_that_does_not_parse_is_named(tmp_path: Path, text: str) -> None:
    path = tmp_path / WORKSPACE_CONFIG_FILENAME
    path.write_text(text, encoding="utf-8")
    with pytest.raises(yaml.YAMLError) as raised:
        WorkspaceConfig.load(tmp_path)
    assert str(path) in str(raised.value)
    with pytest.raises(click.ClickException) as shown:
        load_workspace_config(tmp_path)
    assert str(path) in shown.value.message


def test_a_deep_tokens_file_raises_what_the_caller_catches(tmp_path: Path) -> None:
    path = tmp_path / "tokens.yaml"
    path.write_text(_DEEP, encoding="utf-8")
    with pytest.raises(ValueError, match="nested deeper"):
        load_scoped_tokens(path)


def test_the_read_hook_keeps_its_default_mode(tmp_path: Path, index_dir: Path) -> None:
    (index_dir / "config.yaml").write_text(f"# {MODE_KEY}\n{_DEEP}", encoding="utf-8")
    assert configured_mode(tmp_path) == "smart"


def test_a_deep_filter_file_is_skipped(tmp_path: Path) -> None:
    path = tmp_path / "deep.toml"
    path.write_text(f"a = {_BRACKETS}", encoding="utf-8")
    assert parse_toml_filters(path) == []


def test_an_agent_config_nested_too_deeply_is_refused() -> None:
    with pytest.raises(ValueError, match="not valid YAML"):
        yaml_merge.load_mapping(_DEEP)
    # Whether the parser gets through depends on the stack left: either way, no crash.
    assert yaml_merge._trailing_comment(f"{_DEEP.strip()} # note") in ("", "# note")
