"""The sync block also runs when HEAD moves without a commit: pull, merge, rebase."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from repowise.cli import hooks
from repowise.cli.commands.doctor_cmd._checks.core import _autosync_hook_check

SIBLINGS = hooks.SYNC_HOOK_NAMES[1:]


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(hooks, "_pinned_repowise", lambda: "repowise")
    path = tmp_path / "repo"
    path.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    return path


def _hook(repo: Path, name: str) -> Path:
    return repo / ".git" / "hooks" / name


def _post_commit_only(repo: Path) -> None:
    """A repo set up by a release that wrote only the post-commit block."""
    hook = _hook(repo, "post-commit")
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\n" + hooks._HOOK_SCRIPT, encoding="utf-8", newline="\n")


def test_sync_hooks_cover_pull_merge_and_rebase_not_branch_switch() -> None:
    assert hooks.SYNC_HOOK_NAMES == ("post-commit", "post-merge", "post-rewrite")


def test_install_writes_the_block_into_every_sync_hook(repo: Path) -> None:
    assert hooks.install(repo) == "installed"
    for name in hooks.SYNC_HOOK_NAMES:
        assert hooks._HOOK_SCRIPT.rstrip() in _hook(repo, name).read_text(encoding="utf-8")
    assert hooks.status(repo) == "installed"
    assert hooks.install(repo) == "already installed"


def test_an_older_post_commit_only_install_is_named_and_upgraded(repo: Path) -> None:
    _post_commit_only(repo)
    state = hooks.status(repo)
    assert state.startswith("installed")
    assert "post-merge and post-rewrite not set up" in state
    assert hooks.install(repo) == "upgraded"
    assert hooks.status(repo) == "installed"


def test_heal_adds_the_missing_hooks_once(repo: Path) -> None:
    _post_commit_only(repo)
    assert hooks.heal(repo) is True
    for name in SIBLINGS:
        assert hooks._HOOK_MARKER in _hook(repo, name).read_text(encoding="utf-8")
    assert hooks.heal(repo) is False


def test_heal_adds_nothing_where_sync_was_never_set_up(repo: Path) -> None:
    assert hooks.heal(repo) is False
    for name in hooks.SYNC_HOOK_NAMES:
        assert not _hook(repo, name).exists()


def test_heal_mirrors_a_post_commit_block_owned_by_another_install(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = tmp_path / "other" / "repowise"
    other.parent.mkdir()
    other.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(hooks, "_pinned_repowise", lambda: str(other).replace("\\", "/"))
    hooks.install(repo)
    for name in SIBLINGS:
        _hook(repo, name).unlink()
    monkeypatch.setattr(hooks, "_pinned_repowise", lambda: "/elsewhere/bin/repowise")
    assert hooks.heal(repo) is True
    block = hooks._installed_post_commit(repo)[2]
    for name in SIBLINGS:
        assert block.rstrip() in _hook(repo, name).read_text(encoding="utf-8")


def test_existing_hook_content_is_kept_around_the_block(repo: Path) -> None:
    merge = _hook(repo, "post-merge")
    merge.parent.mkdir(parents=True, exist_ok=True)
    merge.write_text("#!/bin/sh\necho mine\n", encoding="utf-8")
    hooks.install(repo)
    body = merge.read_text(encoding="utf-8")
    assert body.startswith("#!/bin/sh\necho mine\n") and hooks._HOOK_MARKER in body
    assert hooks.uninstall(repo) == "removed (other hook content preserved)"
    assert merge.read_text(encoding="utf-8") == "#!/bin/sh\necho mine\n"
    assert not _hook(repo, "post-commit").exists()
    assert not _hook(repo, "post-rewrite").exists()


def test_a_sibling_that_is_not_shell_is_named_not_clobbered(repo: Path) -> None:
    rewrite = _hook(repo, "post-rewrite")
    rewrite.parent.mkdir(parents=True, exist_ok=True)
    rewrite.write_text("#!/usr/bin/env node\nconsole.log(1)\n", encoding="utf-8")
    state = hooks.install(repo)
    assert state.startswith("installed")
    assert (
        "post-rewrite not installed: the existing post-rewrite hook is not a shell script" in state
    )
    assert rewrite.read_text(encoding="utf-8") == "#!/usr/bin/env node\nconsole.log(1)\n"


def test_a_post_commit_that_cannot_be_decoded_is_reported_not_raised(repo: Path) -> None:
    """A non-UTF-8 post-commit leaves install() returning a reason, not crashing (#7467)."""
    post_commit = _hook(repo, "post-commit")
    post_commit.parent.mkdir(parents=True, exist_ok=True)
    post_commit.write_bytes(b"\xff\xfe#!/bin/sh\nexit 0\n")
    assert hooks.install(repo) == "not installed: the existing post-commit hook could not be read"
    assert post_commit.read_bytes() == b"\xff\xfe#!/bin/sh\nexit 0\n"


def test_a_post_commit_that_cannot_be_written_is_reported_not_raised(repo: Path) -> None:
    """A readable post-commit whose write fails is not misreported as a read failure (#7468)."""
    post_commit = _hook(repo, "post-commit")
    post_commit.parent.mkdir(parents=True, exist_ok=True)
    post_commit.write_text("#!/bin/sh\necho mine\n", encoding="utf-8")
    post_commit.chmod(0o444)
    try:
        assert (
            hooks.install(repo)
            == "not installed: the existing post-commit hook could not be read or updated"
        )
    finally:
        post_commit.chmod(0o644)
    assert post_commit.read_text(encoding="utf-8") == "#!/bin/sh\necho mine\n"


def test_uninstall_removes_a_sibling_left_without_post_commit(repo: Path) -> None:
    hooks.install(repo)
    _hook(repo, "post-commit").unlink()
    assert hooks.uninstall(repo) == "removed"
    for name in SIBLINGS:
        assert not _hook(repo, name).exists()


def test_doctor_warns_when_only_post_commit_is_set_up(repo: Path) -> None:
    _post_commit_only(repo)
    check = _autosync_hook_check(repo)
    assert check.level == "warn" and check.fix == "repowise hook install"
    hooks.install(repo)
    assert _autosync_hook_check(repo).level == "ok"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@t.t", "-c", "user.name=t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def test_a_fast_forward_pull_runs_the_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end: a pull fires post-merge only, and that now runs ``update``."""
    sh = shutil.which("sh")
    if sh is None or Path(sh).parent.name.lower() == "system32":
        pytest.skip("no POSIX sh to run the hook under")
    fake = tmp_path / "bin" / "repowise"
    fake.parent.mkdir()
    fake.write_text(
        '#!/bin/sh\necho "$@" > "$PWD/.repowise/ran.tmp" && mv "$PWD/.repowise/ran.tmp" "$PWD/.repowise/ran"\n',
        encoding="utf-8",
        newline="\n",
    )
    fake.chmod(0o755)
    monkeypatch.setattr(hooks, "_pinned_repowise", lambda: str(fake).replace("\\", "/"))

    upstream = tmp_path / "upstream"
    upstream.mkdir()
    _git(upstream, "init", "-q")
    _git(upstream, "commit", "-q", "--allow-empty", "-m", "one")
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(upstream), str(clone))
    (clone / ".repowise").mkdir()
    (clone / ".repowise" / "state.json").write_text("{}", encoding="utf-8")
    hooks.install(clone)
    _git(upstream, "commit", "-q", "--allow-empty", "-m", "two")

    env = {**os.environ, "PATH": os.pathsep.join([str(Path(sh).parent), os.environ["PATH"]])}
    subprocess.run(["git", "pull", "-q", "--ff-only"], cwd=clone, env=env, check=True)
    ran = clone / ".repowise" / "ran"
    deadline = time.monotonic() + 20
    while not ran.exists() and time.monotonic() < deadline:
        time.sleep(0.2)
    assert ran.read_text(encoding="utf-8").strip() == "update"


def test_heal_adds_no_new_file_to_a_committed_hooks_dir(repo: Path) -> None:
    """husky's ``.husky`` is committed: a new hook file there is a change the
    team sees, so it waits for an explicit ``repowise hook install``."""
    husky = repo / ".husky"
    husky.mkdir()
    subprocess.run(["git", "config", "core.hooksPath", ".husky"], cwd=repo, check=True)
    (husky / "post-commit").write_text("#!/bin/sh\n" + hooks._HOOK_SCRIPT, encoding="utf-8")
    assert hooks.heal(repo) is False
    for name in SIBLINGS:
        assert not (husky / name).exists()
    assert "not set up" in hooks.status(repo)
    hooks.install(repo)
    for name in SIBLINGS:
        assert hooks._HOOK_MARKER in (husky / name).read_text(encoding="utf-8")


def test_an_unreadable_sibling_is_named_not_raised(repo: Path) -> None:
    merge = _hook(repo, "post-merge")
    merge.parent.mkdir(parents=True, exist_ok=True)
    merge.write_bytes(b"#!/bin/sh\n\xff\xfe binary\n")
    state = hooks.install(repo)
    assert state.startswith("installed")
    assert "post-merge not installed: the existing post-merge hook could not be read" in state
    assert merge.read_bytes() == b"#!/bin/sh\n\xff\xfe binary\n"


def test_uninstall_inventory_lists_a_sibling_left_without_post_commit(repo: Path) -> None:
    from repowise.cli.uninstall.inventory import _hook_items

    hooks.install(repo)
    _hook(repo, "post-commit").unlink()
    items = _hook_items(repo)
    assert items and all(item.exists for item in items)
    assert {Path(item.path).name for item in items} == set(SIBLINGS)
