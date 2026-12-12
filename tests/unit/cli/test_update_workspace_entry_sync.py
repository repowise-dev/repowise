"""An update of one workspace member carries its new commit into the workspace config.

A whole-workspace update stamps each member it syncs. An update run inside a
member, or ``update --full --repo <alias>``, left ``last_commit_at_index`` on
the old commit, and doctor reported the member as drifted right after it was
brought up to date.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from repowise.cli.commands.update_cmd import command as update_cmd
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig

_NEW = "f" * 40


def _workspace(tmp_path: Path) -> Path:
    """A workspace whose root is itself the primary member, at path ``.``."""
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "state.json").write_text(
        json.dumps({"last_sync_commit": _NEW}), encoding="utf-8"
    )
    WorkspaceConfig(repos=[RepoEntry(path=".", alias="main", last_commit_at_index="0" * 40)]).save(
        tmp_path
    )
    return tmp_path


def _recorded_commit(ws_root: Path) -> str | None:
    return WorkspaceConfig.load(ws_root).get_repo("main").last_commit_at_index


def test_member_update_writes_its_commit_to_the_workspace_config(tmp_path) -> None:
    ws_root = _workspace(tmp_path)

    update_cmd._sync_workspace_entry(ws_root)

    assert _recorded_commit(ws_root) == _NEW


def test_a_repo_outside_any_workspace_is_left_alone(tmp_path) -> None:
    update_cmd._sync_workspace_entry(tmp_path)

    assert not (tmp_path / ".repowise-workspace.yaml").exists()


def test_full_update_of_one_member_syncs_the_config(monkeypatch, tmp_path) -> None:
    ws_root = _workspace(tmp_path)
    monkeypatch.setattr(
        update_cmd, "_full_upgrade", lambda _opts, _run: update_cmd.UpdateOutcome.REGENERATED
    )
    opts = SimpleNamespace(
        refresh_git=False,
        defer_docs=False,
        full=True,
        repo_alias="main",
        dry_run=False,
        render_budget=None,
    )
    target = SimpleNamespace(ws_root=ws_root, ws_config=WorkspaceConfig.load(ws_root))

    update_cmd._update_workspace_target(opts, SimpleNamespace(repo_path=None), target)

    assert _recorded_commit(ws_root) == _NEW
