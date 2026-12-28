"""Which members of the workspace file a run works on."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from repowise.cli.main import cli
from repowise.core.workspace import WORKSPACE_CONFIG_FILENAME, WorkspaceConfig
from repowise.core.workspace.members import why_left_out


def _git(cwd: Path, *args: str) -> None:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    subprocess.run(["git", *identity, *args], cwd=cwd, check=True, capture_output=True)


def _repo(path: Path) -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-q")
    (path / "a.py").write_text("def a():\n    return 1\n", encoding="utf-8")
    _git(path, "add", "a.py")
    _git(path, "commit", "-q", "-m", "a")
    return path


def _indexed(path: Path) -> Path:
    (path / ".repowise").mkdir(parents=True)
    (path / ".repowise" / "state.json").write_text("{}", encoding="utf-8")
    return path


def _bare(path: Path) -> Path:
    """The files of a bare repository, as a checkout can hold them."""
    for name in ("objects", "refs"):
        (path / name).mkdir(parents=True)
    (path / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    return path


def _list_members(root: Path, *members: str, default: str = "inside") -> None:
    repos = [{"path": m, "alias": Path(m).name or "root"} for m in members]
    root.mkdir(exist_ok=True)
    (root / WORKSPACE_CONFIG_FILENAME).write_text(
        yaml.safe_dump({"version": 1, "default_repo": default, "repos": repos}), encoding="utf-8"
    )


@pytest.fixture
def ws(tmp_path) -> Path:
    root = tmp_path / "ws"
    _repo(root / "inside")
    _repo(tmp_path / "sibling")
    return root


def _aliases(root: Path) -> tuple[list[str], list[str]]:
    config = WorkspaceConfig.load(root)
    return config.repo_aliases(), [m.entry.alias for m in config.left_out]


@pytest.mark.parametrize("absolute", [False, True])
def test_an_outside_member_counts_once_it_was_indexed(ws, tmp_path, absolute) -> None:
    _list_members(ws, "inside", str(tmp_path / "sibling") if absolute else "../sibling")
    assert _aliases(ws) == (["inside"], ["sibling"])
    _indexed(tmp_path / "sibling")
    assert _aliases(ws) == (["inside", "sibling"], [])


def test_a_settings_folder_is_no_index(ws, tmp_path) -> None:
    (tmp_path / "sibling" / ".repowise").mkdir()
    (tmp_path / "sibling" / ".repowise" / "config.yaml").write_text("{}", encoding="utf-8")
    _list_members(ws, "inside", "../sibling")
    assert _aliases(ws) == (["inside"], ["sibling"])


def test_a_link_counts_as_the_folder_it_leads_to(ws, tmp_path) -> None:
    link = ws / "linked"
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(tmp_path / "sibling")],
            check=True,
            capture_output=True,
        )
    else:
        link.symlink_to(tmp_path / "sibling", target_is_directory=True)
    _list_members(ws, "inside", "linked")
    assert _aliases(ws) == (["inside"], ["linked"])


def test_a_missing_inside_member_is_reported_as_before(ws) -> None:
    _list_members(ws, "inside", "gone")
    assert _aliases(ws) == (["inside", "gone"], [])


def test_the_line_names_the_command(ws, tmp_path) -> None:
    _list_members(ws, "inside", "../sibling", "../gone")
    sibling, gone = WorkspaceConfig.load(ws).left_out
    assert "has no index" in sibling.line and "repowise init " in sibling.line
    assert str((tmp_path / "sibling").resolve()) in sibling.line
    assert "does not exist here" in gone.line and "repowise init " in gone.line


@pytest.mark.parametrize("member", ["store", "store/docs"])
def test_a_bare_repository_is_no_member(ws, member) -> None:
    _bare(ws / "store")
    (ws / "store" / "docs").mkdir()
    _list_members(ws, "inside", member)
    assert _aliases(ws) == (["inside"], [Path(member).name])


def test_a_bare_repository_with_a_common_folder_is_no_member(ws) -> None:
    (ws / "store").mkdir()
    (ws / "store" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (ws / "store" / "commondir").write_text("../inside/.git\n", encoding="utf-8")
    _list_members(ws, "inside", "store")
    assert _aliases(ws) == (["inside"], ["store"])


def test_a_checkout_that_holds_such_names_is_a_member(ws) -> None:
    _bare(ws / "inside")
    _list_members(ws, "inside")
    assert _aliases(ws) == (["inside"], [])


def test_a_worktree_of_a_bare_repository_is_a_member(ws, tmp_path) -> None:
    _git(tmp_path, "clone", "-q", "--bare", str(ws / "inside"), str(ws / "store.git"))
    _git(tmp_path, f"--git-dir={ws / 'store.git'}", "worktree", "add", "-q", str(ws / "tree"))
    _list_members(ws, "inside", "tree")
    assert _aliases(ws) == (["inside", "tree"], [])


def test_a_path_that_cannot_be_read_does_not_stop_the_others(ws) -> None:
    _list_members(ws, "inside", "no\0path")
    assert "inside" in _aliases(ws)[0]


def test_a_save_keeps_what_was_left_out_in_its_place(ws) -> None:
    _list_members(ws, "../sibling", "inside", "../gone", default="sibling")
    before = (ws / WORKSPACE_CONFIG_FILENAME).read_text(encoding="utf-8")
    config = WorkspaceConfig.load(ws)
    config.save(ws)
    after = yaml.safe_load((ws / WORKSPACE_CONFIG_FILENAME).read_text(encoding="utf-8"))
    assert [r["path"] for r in after["repos"]] == ["../sibling", "inside", "../gone"]
    assert after["default_repo"] == yaml.safe_load(before)["default_repo"]


def test_a_left_out_alias_is_taken_and_can_be_removed(ws) -> None:
    from repowise.core.workspace import RepoEntry

    _list_members(ws, "inside", "../sibling")
    config = WorkspaceConfig.load(ws)
    with pytest.raises(ValueError, match="already exists"):
        config.add_repo(RepoEntry(path="other", alias="sibling"))
    assert config.remove_repo("sibling").path == "../sibling"
    assert config.left_out == []


def test_a_removal_keeps_the_order_of_the_others(ws) -> None:
    _repo(ws / "second")
    _repo(ws / "third")
    _list_members(ws, "inside", "../sibling", "second", "../gone", "third")
    config = WorkspaceConfig.load(ws)
    config.remove_repo("inside")
    assert [e.alias for e in config.listed] == ["sibling", "second", "gone", "third"]
    config.remove_repo("sibling")
    assert [e.alias for e in config.listed] == ["second", "gone", "third"]


def _run(cwd: Path, monkeypatch, *args: str):
    monkeypatch.chdir(cwd)
    return CliRunner().invoke(cli, list(args), catch_exceptions=False)


def test_update_skips_an_outside_member_that_was_never_indexed(ws, tmp_path, monkeypatch) -> None:
    _list_members(ws, "inside", "../sibling")
    result = _run(ws, monkeypatch, "update", "--index-only")
    assert result.exit_code == 0, result.output
    assert result.output.count("Skipped sibling:") == 1
    assert (ws / "inside" / ".repowise" / "state.json").is_file()
    assert not (tmp_path / "sibling" / ".repowise").exists()


def test_update_works_on_it_after_it_was_indexed_by_name(ws, tmp_path, monkeypatch) -> None:
    _list_members(ws, "inside", "../sibling")
    sibling = tmp_path / "sibling"
    named = _run(
        ws, monkeypatch, "init", str(sibling), "--yes", "--index-only", "--no-editor-setup"
    )
    assert named.exit_code in (0, 2), named.output
    result = _run(ws, monkeypatch, "update", "--index-only")
    assert result.exit_code == 0, result.output
    assert "Skipped" not in result.output
    assert why_left_out(ws, WorkspaceConfig.load(ws).get_repo("sibling")) is None


def test_naming_the_alias_says_how_to_include_it(ws, monkeypatch) -> None:
    _list_members(ws, "inside", "../sibling")
    result = _run(ws, monkeypatch, "update", "--repo", "sibling")
    assert result.exit_code != 0
    assert "Skipped sibling:" in result.output


def test_workspace_commands_show_and_remove_it(ws, monkeypatch) -> None:
    _list_members(ws, "inside", "../sibling")
    listed = _run(ws, monkeypatch, "workspace", "list")
    assert "Skipped sibling:" in listed.output
    again = _run(ws, monkeypatch, "workspace", "add", "../sibling")
    assert again.exit_code != 0 and "repowise init" in again.output
    removed = _run(ws, monkeypatch, "workspace", "remove", "sibling")
    assert removed.exit_code == 0, removed.output
    assert _aliases(ws) == (["inside"], [])


def test_add_without_an_index_names_a_command_that_works(ws, monkeypatch) -> None:
    _list_members(ws, "inside")
    result = _run(ws, monkeypatch, "workspace", "add", "../sibling", "--no-index")
    assert result.exit_code == 0, result.output
    assert "repowise init ../sibling" in result.output
    assert "Skipped sibling:" in _run(ws, monkeypatch, "workspace", "list").output


def test_a_server_says_when_the_index_is_newer_than_itself(ws, tmp_path) -> None:
    from repowise.core.workspace.registry import RepoRegistry

    _list_members(ws, "inside", "../sibling")
    registry = RepoRegistry(workspace_root=ws, ws_config=WorkspaceConfig.load(ws))
    with pytest.raises(ValueError, match="Skipped sibling"):
        registry.resolve_repo_param("sibling")
    _indexed(tmp_path / "sibling")
    with pytest.raises(ValueError, match="Restart"):
        registry.resolve_repo_param("sibling")


def test_init_names_a_skipped_member_whose_alias_it_takes(ws, monkeypatch) -> None:
    _repo(ws / "sibling")
    _list_members(ws, "../sibling", "inside")
    flags = ("--yes", "--index-only", "--no-editor-setup")
    result = _run(ws, monkeypatch, "init", ".", *flags)
    assert "Dropped sibling" in result.output
    assert _aliases(ws) == (["inside", "sibling"], [])


def test_init_keeps_it_listed(ws, monkeypatch) -> None:
    _repo(ws / "second")
    _list_members(ws, "../sibling", "inside")
    flags = ("--yes", "--index-only", "--no-editor-setup")
    result = _run(ws, monkeypatch, "init", ".", *flags)
    assert result.exit_code in (0, 2), result.output
    assert _aliases(ws) == (["inside", "second"], ["sibling"])
