"""The text a document had at the last index, for an index of a folder inside a repository."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from repowise.cli.commands.update_cmd import command


def _git(root, *args: str) -> str:
    who = ("-c", "user.name=Ada", "-c", "user.email=ada@example.invalid")
    done = subprocess.run(
        ["git", *who, *args], cwd=root, check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


@pytest.mark.parametrize("folder", ["", "packages/shop"])
def test_a_changed_document_is_read_where_git_keeps_it(tmp_path, folder) -> None:
    _git(tmp_path, "init", "-q")
    index = tmp_path / folder
    (index / "docs").mkdir(parents=True)
    (index / "docs/guide.md").write_bytes(b"Call `old_total`")
    (index / "notes.md").write_bytes(b"See ./a.py")
    if folder:
        # The same path from the top of the repository is another document.
        (tmp_path / "docs").mkdir()
        (tmp_path / "docs/guide.md").write_bytes(b"The other guide")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "docs: guide")
    run = SimpleNamespace(
        repo_path=index,
        base_ref=_git(tmp_path, "rev-parse", "HEAD"),
        file_diffs=[
            SimpleNamespace(path="docs/guide.md", old_path=None),
            SimpleNamespace(path="docs/notes.md", old_path="notes.md"),
            SimpleNamespace(path="new.md", old_path=None),
        ],
        source_map={"docs/guide.md": b"Plain", "docs/notes.md": b"See ./a.py", "new.md": b"New"},
    )
    assert command._prose_before_and_now(run) == [
        ("docs/guide.md", False, b"Call `old_total`", b"Plain"),
        ("docs/notes.md", True, b"See ./a.py", b"See ./a.py"),
        ("new.md", False, b"", b"New"),
    ]
