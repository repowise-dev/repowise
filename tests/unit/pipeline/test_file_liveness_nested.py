"""The deleted-file prune of an index that covers a subfolder asks about that folder's files.

Every table names a file from the indexed folder, the git rows too. One that the
repository has elsewhere under the same name says nothing about it.
"""

from __future__ import annotations

from pathlib import Path

import git as gitpython
import pytest

from repowise.core.pipeline.persist import _FileLiveness


@pytest.fixture
def nested(tmp_path: Path) -> Path:
    r = gitpython.Repo.init(tmp_path)
    with r.config_writer() as cw:
        cw.set_value("user", "name", "Alice")
        cw.set_value("user", "email", "alice@example.com")
    (tmp_path / "svc" / "module").mkdir(parents=True)
    (tmp_path / "other").mkdir()
    (tmp_path / "svc" / "module" / "a.py").write_text("a = 1\n", encoding="utf-8")
    (tmp_path / "other" / "b.py").write_text("b = 1\n", encoding="utf-8")
    r.index.add(["svc/module/a.py", "other/b.py"])
    r.index.commit("init")
    r.close()
    return tmp_path


def test_a_file_of_the_folder_is_live(nested: Path) -> None:
    assert _FileLiveness(nested / "svc" / "module").is_live("a.py")


def test_a_file_outside_the_folder_is_live_under_its_relative_path(nested: Path) -> None:
    # The form a git row has when the whole repository's history is indexed.
    assert _FileLiveness(nested / "svc" / "module").is_live("../../other/b.py")


def test_a_missing_path_is_dead(nested: Path) -> None:
    liveness = _FileLiveness(nested / "svc" / "module")
    assert not liveness.is_live("gone.py")
    assert not liveness.is_live("svc/module/a.py")


def test_a_path_is_not_resolved_against_the_git_root(nested: Path) -> None:
    (nested / "a.py").write_text("root = 1\n", encoding="utf-8")
    (nested / "svc" / "module" / "a.py").unlink()
    r = gitpython.Repo(nested)
    r.git.rm("--cached", "-q", "svc/module/a.py")
    r.close()

    assert not _FileLiveness(nested / "svc" / "module").is_live("a.py")


def test_the_repo_root(nested: Path) -> None:
    liveness = _FileLiveness(nested)
    assert liveness.is_live("other/b.py")
    assert not liveness.is_live("nope.py")
