"""The change detector reports a tracked symbolic link when the file it leads to changes."""

from __future__ import annotations

from pathlib import Path

import git
import pytest

from repowise.core.ingestion.change_detector import ChangeDetector

_CORE = "def used(value):\n    return value\n"
_LONGER = _CORE + "\n\ndef more(value):\n    if value:\n        return 1\n    return 2\n"
_WHO = ("-c", "user.name=Ada", "-c", "user.email=ada@example.invalid")


def test_a_link_of_a_nested_module_is_found_through_another_link(tmp_path) -> None:
    repo = git.Repo.init(tmp_path)
    module = tmp_path / "svc"
    module.mkdir()
    (module / "core.py").write_text(_CORE, encoding="utf-8")
    try:
        (module / "middle.py").symlink_to("core.py")
        (module / "alias.py").symlink_to("middle.py")
    except OSError:
        pytest.skip("this machine makes no symbolic links")
    repo.git.add("-A")
    repo.git.execute(["git", *_WHO, "commit", "-qm", "start"])
    detector = ChangeDetector(module)
    everything = {"alias.py", "core.py", "middle.py"}

    def found() -> dict[str, str]:
        return {diff.path: diff.status for diff in detector.get_working_tree_changes()}

    assert found() == {}
    (module / "core.py").write_text(_LONGER, encoding="utf-8")
    assert found() == dict.fromkeys(everything, "modified")
    # Each is uncommitted, so a run over commits leaves them for the next one to settle.
    assert detector.uncommitted_paths() == everything
    repo.git.checkout("--", "svc/core.py")
    (module / "middle.py").unlink()
    assert found() == {"alias.py": "deleted", "middle.py": "deleted"}
    repo.close()


@pytest.mark.parametrize("absolute", [False, True], ids=["folder_link", "absolute"])
def test_a_link_is_found_by_the_file_it_ends_at(tmp_path, absolute) -> None:
    repo = git.Repo.init(tmp_path)
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "core.py").write_text(_CORE, encoding="utf-8")
    try:
        (tmp_path / "current").symlink_to("pkg", target_is_directory=True)
        target = tmp_path / "pkg" / "core.py" if absolute else Path("current", "core.py")
        (tmp_path / "alias.py").symlink_to(target)
    except OSError:
        pytest.skip("this machine makes no symbolic links")
    repo.git.add("-A")
    repo.git.execute(["git", *_WHO, "commit", "-qm", "start"])
    (tmp_path / "pkg" / "core.py").write_text(_LONGER, encoding="utf-8")
    found = {diff.path for diff in ChangeDetector(tmp_path).get_working_tree_changes()}
    assert found == {"alias.py", "pkg/core.py"}
    if not absolute:  # the folder link itself goes
        (tmp_path / "current").unlink()
        repo.git.execute(["git", *_WHO, "commit", "-qam", "no folder link"])
        committed = {diff.path for diff in ChangeDetector(tmp_path).get_changed_files()}
        assert committed == {"alias.py", "current", "pkg/core.py"}
    repo.close()


def test_a_link_that_now_leaves_the_folder_is_dropped_unread(tmp_path) -> None:
    repo = git.Repo.init(tmp_path)
    module = tmp_path / "svc"
    for folder in (module / "pkg", tmp_path / "other"):
        folder.mkdir(parents=True)
        (folder / "core.py").write_text(_CORE, encoding="utf-8")
    try:
        (module / "current").symlink_to("pkg", target_is_directory=True)
        (module / "alias.py").symlink_to(Path("current", "core.py"))
    except OSError:
        pytest.skip("this machine makes no symbolic links")
    repo.git.add("-A")
    repo.git.execute(["git", *_WHO, "commit", "-qm", "start"])
    (module / "current").unlink()
    (module / "current").symlink_to(Path("..", "other"), target_is_directory=True)
    repo.git.execute(["git", *_WHO, "commit", "-qam", "another folder"])
    (alias,) = (d for d in ChangeDetector(module).get_changed_files() if d.path == "alias.py")
    assert (alias.status, alias.new_parsed) == ("deleted", None)
    repo.close()


def test_a_link_in_another_casing_is_found(tmp_path) -> None:
    repo = git.Repo.init(tmp_path)
    (tmp_path / "core.py").write_text(_CORE, encoding="utf-8")
    try:
        (tmp_path / "alias.py").symlink_to("Core.py")
    except OSError:
        pytest.skip("this machine makes no symbolic links")
    # A disk that tells cases apart has a link to nothing here, which no index holds.
    status = "modified" if (tmp_path / "alias.py").is_file() else "deleted"
    repo.git.add("-A")
    repo.git.execute(["git", *_WHO, "commit", "-qm", "start"])
    (tmp_path / "core.py").write_text(_LONGER, encoding="utf-8")
    found = {d.path: d.status for d in ChangeDetector(tmp_path).get_working_tree_changes()}
    assert found == {"alias.py": status, "core.py": "modified"}
    repo.close()
