"""Unit tests for ``resolve_command_target`` — the workspace/single-repo router.

Covers every decision branch listed in the docstring of
``repowise.cli.helpers.resolve_command_target`` so the workspace
auto-detection contract stays stable across refactors.
"""

from __future__ import annotations

import json
from pathlib import Path

import click
import pytest

from repowise.cli.helpers import (
    WorkspaceNotFound,
    resolve_command_target,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_workspace(tmp_path: Path) -> Path:
    """Build a workspace root with two child repos.

    Layout:
        tmp/
          .repowise-workspace.yaml
          backend/.git
          backend/.repowise/state.json
          frontend/.git
    """
    ws_root = tmp_path
    backend = ws_root / "backend"
    frontend = ws_root / "frontend"
    (backend / ".git").mkdir(parents=True)
    (frontend / ".git").mkdir(parents=True)

    # Backend has been indexed (has its own state.json) — frontend has not.
    (backend / ".repowise").mkdir()
    (backend / ".repowise" / "state.json").write_text(
        json.dumps({"last_sync_commit": "abc123", "docs_enabled": True}),
        encoding="utf-8",
    )

    (ws_root / ".repowise-workspace.yaml").write_text(
        "version: 1\n"
        "default_repo: backend\n"
        "repos:\n"
        "  - path: backend\n"
        "    alias: backend\n"
        "    is_primary: true\n"
        "  - path: frontend\n"
        "    alias: frontend\n",
        encoding="utf-8",
    )
    return ws_root


@pytest.fixture
def chdir(monkeypatch):
    """Convenience: chdir helper that uses monkeypatch.chdir."""

    def _chdir(path: Path) -> None:
        monkeypatch.chdir(path)

    return _chdir


# ---------------------------------------------------------------------------
# Rule 1: --no-workspace forces single-repo mode
# ---------------------------------------------------------------------------


def test_no_workspace_flag_forces_single(fake_workspace, chdir):
    chdir(fake_workspace)
    target = resolve_command_target(no_workspace_flag=True)
    assert target.mode == "single"
    assert target.repo_path == fake_workspace
    assert target.auto_detected is False


def test_workspace_and_no_workspace_conflict(fake_workspace, chdir):
    chdir(fake_workspace)
    with pytest.raises(click.UsageError):
        resolve_command_target(workspace_flag=True, no_workspace_flag=True)


def test_repo_with_no_workspace_conflict(fake_workspace, chdir):
    chdir(fake_workspace)
    with pytest.raises(click.UsageError):
        resolve_command_target(repo_alias="backend", no_workspace_flag=True)


# ---------------------------------------------------------------------------
# Rule 2: --workspace / --repo
# ---------------------------------------------------------------------------


def test_workspace_flag_loads_config(fake_workspace, chdir):
    chdir(fake_workspace)
    target = resolve_command_target(workspace_flag=True)
    assert target.mode == "workspace"
    assert target.ws_root == fake_workspace
    assert target.ws_config is not None
    assert target.auto_detected is False
    assert target.repo_filter is None


def test_repo_alias_implies_workspace(fake_workspace, chdir):
    chdir(fake_workspace)
    target = resolve_command_target(repo_alias="backend")
    assert target.mode == "workspace"
    assert target.repo_filter == "backend"


def test_workspace_flag_reaches_the_workspace_from_a_non_member_repo(fake_workspace, chdir):
    clone = fake_workspace / "clones" / "other"
    (clone / ".git").mkdir(parents=True)
    chdir(clone)
    assert resolve_command_target().ws_root is None
    target = resolve_command_target(workspace_flag=True)
    assert target.mode == "workspace"
    assert target.ws_root == fake_workspace


def test_indexed_root_with_a_broken_workspace_config_names_no_workspace(tmp_path, chdir):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".repowise-workspace.yaml").write_text("repos: [", encoding="utf-8")
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "state.json").write_text("{}", encoding="utf-8")
    chdir(tmp_path)
    target = resolve_command_target()
    assert target.mode == "single"
    assert target.ws_root is None


def test_workspace_flag_raises_when_no_workspace(tmp_path, chdir):
    chdir(tmp_path)
    with pytest.raises(WorkspaceNotFound):
        resolve_command_target(workspace_flag=True)


def test_unknown_repo_alias_raises(fake_workspace, chdir):
    chdir(fake_workspace)
    with pytest.raises(click.UsageError):
        resolve_command_target(repo_alias="bogus")


# ---------------------------------------------------------------------------
# Rule 3: explicit path argument
# ---------------------------------------------------------------------------


def test_explicit_path_to_workspace_root_auto_promotes(fake_workspace, tmp_path, monkeypatch):
    # Run from somewhere unrelated, but point path at the workspace root.
    monkeypatch.chdir(tmp_path)
    target = resolve_command_target(path=str(fake_workspace))
    assert target.mode == "workspace"
    assert target.ws_root == fake_workspace
    assert target.auto_detected is True


def test_explicit_path_to_child_repo_stays_single(fake_workspace):
    target = resolve_command_target(path=str(fake_workspace / "backend"))
    assert target.mode == "single"
    assert target.repo_path == fake_workspace / "backend"
    # Workspace context surfaced for downstream commands' notice.
    assert target.ws_root == fake_workspace


# ---------------------------------------------------------------------------
# Rule 4: no path, no flags — auto-detect
# ---------------------------------------------------------------------------


def test_cwd_is_workspace_root_auto_routes(fake_workspace, chdir):
    chdir(fake_workspace)
    target = resolve_command_target()
    assert target.mode == "workspace"
    assert target.auto_detected is True
    assert "cwd is the workspace root" in target.reason


def test_cwd_indexed_child_repo_stays_single(fake_workspace, chdir):
    """If cwd has its own state.json, cd-into-repo wins over workspace."""
    chdir(fake_workspace / "backend")
    target = resolve_command_target()
    assert target.mode == "single"
    assert target.repo_path == fake_workspace / "backend"
    # Workspace context retained for transparency notice.
    assert target.ws_root == fake_workspace


def test_cwd_unindexed_child_routes_to_workspace(fake_workspace, chdir):
    """If cwd is under a workspace but has no .repowise/state.json, the
    workspace is the more useful target."""
    chdir(fake_workspace / "frontend")
    target = resolve_command_target()
    assert target.mode == "workspace"
    assert target.auto_detected is True


def test_plain_dir_stays_single(tmp_path, chdir):
    plain = tmp_path / "plain"
    plain.mkdir()
    chdir(plain)
    target = resolve_command_target()
    assert target.mode == "single"
    assert target.repo_path == plain
    assert target.ws_root is None
    assert target.auto_detected is False


def test_nested_non_member_repo_is_its_own_target(fake_workspace, chdir):
    """A git repo cloned under the workspace, but not one of its members,
    is targeted itself even before it is indexed."""
    clone = fake_workspace / "test-repos" / "clone"
    (clone / ".git").mkdir(parents=True)
    (clone / "src").mkdir()

    for cwd in (clone, clone / "src"):
        chdir(cwd)
        target = resolve_command_target()
        assert target.mode == "single"
        assert target.repo_path == cwd
        assert target.ws_root is None

    # Indexed, it stays single and names no upstream workspace either.
    (clone / ".repowise").mkdir()
    (clone / ".repowise" / "state.json").write_text("{}", encoding="utf-8")
    chdir(clone)
    target = resolve_command_target()
    assert (target.mode, target.ws_root) == ("single", None)


# ---------------------------------------------------------------------------
# CommandTarget helpers
# ---------------------------------------------------------------------------


def test_primary_path_resolution(fake_workspace, chdir):
    chdir(fake_workspace)
    target = resolve_command_target()
    assert target.primary_path() == fake_workspace / "backend"


def test_resolve_repo_alias(fake_workspace, chdir):
    chdir(fake_workspace)
    target = resolve_command_target()
    assert target.resolve_repo_alias("frontend") == fake_workspace / "frontend"
    assert target.resolve_repo_alias("unknown") is None


def test_is_workspace_property(fake_workspace, chdir):
    chdir(fake_workspace)
    assert resolve_command_target().is_workspace is True
    chdir(fake_workspace / "backend")
    assert resolve_command_target().is_workspace is False


# ---------------------------------------------------------------------------
# single_repo_path — the narrowing every read-only command needs
# ---------------------------------------------------------------------------


def test_single_repo_path_honours_repo_alias(fake_workspace, chdir):
    """``--repo`` resolves to workspace mode with ``repo_path`` left None, so a
    command reading ``repo_path`` directly refuses every ``--repo`` call it
    advertises. That is the bug this method exists to stop repeating."""
    chdir(fake_workspace)
    target = resolve_command_target(repo_alias="frontend")

    assert target.repo_path is None
    assert target.single_repo_path() == fake_workspace / "frontend"


def test_single_repo_path_falls_back_to_the_primary(fake_workspace, chdir):
    chdir(fake_workspace)
    assert resolve_command_target().single_repo_path() == fake_workspace / "backend"


def test_single_repo_path_passes_a_single_repo_through(fake_workspace, chdir):
    chdir(fake_workspace / "backend")
    target = resolve_command_target()

    assert target.single_repo_path() == target.repo_path


def test_single_repo_path_refuses_an_unknown_alias(fake_workspace, chdir):
    chdir(fake_workspace)
    target = resolve_command_target()
    object.__setattr__(target, "repo_filter", "nope")

    with pytest.raises(click.ClickException):
        target.single_repo_path()


# ---------------------------------------------------------------------------
# narrow: the one repo, with the scope said in one line
# ---------------------------------------------------------------------------


def _said(target, **kwargs) -> tuple[Path, str]:
    from io import StringIO

    from rich.console import Console

    buf = StringIO()
    picked = target.narrow(Console(file=buf, width=300), command="health", **kwargs)
    return picked, buf.getvalue()


def test_narrow_from_the_root_names_the_primary_not_the_workspace(fake_workspace, chdir):
    chdir(fake_workspace)
    picked, said = _said(resolve_command_target())

    assert picked == fake_workspace / "backend"
    assert said.strip() == (
        f"[workspace] health reads one repo: backend (primary) of 2 in {fake_workspace.name}; "
        "pass --repo <alias> for another"
    )


def test_narrow_names_the_picked_alias(fake_workspace, chdir):
    chdir(fake_workspace)
    picked, said = _said(resolve_command_target(repo_alias="frontend"))

    assert picked == fake_workspace / "frontend"
    assert "reads one repo: frontend of 2" in said and "--repo" not in said


def test_narrow_hint_matches_a_command_without_repo_option(fake_workspace, chdir):
    chdir(fake_workspace)
    _, said = _said(resolve_command_target(), repo_option=False)

    assert "--repo" not in said and "run it inside another member repo" in said


def test_narrow_inside_a_member_repo_says_so(fake_workspace, chdir):
    chdir(fake_workspace / "backend")
    picked, said = _said(resolve_command_target())

    assert picked == fake_workspace / "backend"
    # The tag survives Rich markup, and no --workspace promise is made.
    assert said.strip() == (
        f"[single-repo] health reads backend, a repo inside workspace {fake_workspace.name}"
    )


def test_narrow_is_silent_for_an_explicit_single_repo(fake_workspace):
    picked, said = _said(resolve_command_target(path=str(fake_workspace / "backend")))

    assert picked == fake_workspace / "backend" and said == ""


def test_decision_json_skips_the_workspace_line(fake_workspace, chdir, capsys):
    from repowise.cli.commands.decision_cmd import _resolve_decision_repo

    chdir(fake_workspace)
    picked = _resolve_decision_repo(None, "json", needs_store=False)

    assert picked == fake_workspace / "backend"
    out, err = capsys.readouterr()
    assert "reads one repo" not in out + err


def test_narrow_from_a_folder_inside_an_indexed_repo_reads_its_index(tmp_path, chdir):
    # An agent's shell often sits in a subfolder: the index is the repo's.
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".repowise").mkdir()
    (repo / "src" / "pkg").mkdir(parents=True)
    chdir(repo / "src" / "pkg")

    picked, said = _said(resolve_command_target(no_workspace_flag=True))

    assert picked == repo.resolve()
    assert said.strip() == f"[single-repo] health reads the index at {repo.resolve()}"


def test_narrow_keeps_a_nested_unindexed_repo_off_the_outer_index(tmp_path, chdir):
    outer = tmp_path / "outer"
    (outer / ".git").mkdir(parents=True)
    (outer / ".repowise").mkdir()
    inner = outer / "vendor" / "lib"
    (inner / ".git").mkdir(parents=True)
    chdir(inner)

    picked, said = _said(resolve_command_target())

    assert picked == inner.resolve() and said == ""


def test_narrow_reads_an_indexed_subproject_of_a_checkout(tmp_path, chdir):
    root = tmp_path / "mono"
    (root / ".git").mkdir(parents=True)
    pkg = root / "pkg"
    (pkg / ".repowise").mkdir(parents=True)
    (pkg / "src").mkdir()
    chdir(pkg / "src")

    picked, _ = _said(resolve_command_target(no_workspace_flag=True))

    assert picked == pkg.resolve()
