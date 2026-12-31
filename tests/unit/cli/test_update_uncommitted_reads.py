"""An update that read an uncommitted edit reads the file again once the edit is undone.

An edit elsewhere has the update judge a file it does not name, and it reads that file
from disk. The state remembers the ones that were not as committed.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from click.testing import CliRunner

from repowise.cli.helpers import load_state
from repowise.cli.main import cli
from repowise.core.ingestion.change_detector import ChangeDetector
from repowise.core.pipeline.uncommitted_reads import (
    UNCOMMITTED_READS,
    redone_paths,
    uncommitted_reads,
    undone_reads,
)
from tests.unit.cli.test_update_e2e import _git

_SINK = """import sqlite3


def balance(db, account):
    return db.execute("SELECT 1 WHERE id = ?", (account,)).fetchone()
"""
_LOOP = """from sink import balance


def statements(db, accounts):
    rows = []
    for account in accounts:
        rows.append(balance(db, account))
    return rows
"""
_NO_LOOP = """from sink import balance


def statements(db, accounts):
    return balance(db, accounts)
"""


def _commit(repo: Path, name: str, text: str) -> None:
    (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-m", f"change {name}")


def _repo(root: Path, reader: str) -> Path:
    root.mkdir()
    _git(root, "init")
    _git(root, "config", "user.email", "test@test.com")
    _git(root, "config", "user.name", "Test")
    for name, text in {"sink.py": _SINK, "reader.py": reader, "other.py": "A = 1\n"}.items():
        _commit(root, name, text)
    return root


def _index(repo: Path) -> None:
    options = "-y --no-prose --index-only --no-editor-setup --no-hook --no-agents --no-workspace"
    result = CliRunner().invoke(cli, ["init", str(repo), *options.split()])
    assert result.exit_code == 0, result.output


def _update(repo: Path, *flags: str) -> str:
    args = ["update", str(repo), "--no-workspace", "--index-only", *flags]
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 0, result.output
    return result.output


def _rows(repo: Path, sql: str) -> list[tuple]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db:
        return sorted(db.execute(sql).fetchall())


def _findings(repo: Path) -> list[tuple]:
    return _rows(repo, "SELECT file_path, biomarker_type, function_name FROM health_findings")


def _edges(repo: Path) -> list[tuple]:
    return _rows(repo, "SELECT source_node_id, target_node_id, edge_type FROM graph_edges")


def _in_loop(repo: Path) -> bool:
    return any(kind == "io_in_loop" for _, kind, _ in _findings(repo))


@pytest.mark.parametrize(
    ("committed", "edited"), [(_LOOP, _NO_LOOP), (_NO_LOOP, _LOOP)], ids=["lost", "added"]
)
@pytest.mark.parametrize("new_commit", [True, False], ids=["commit", "no commit"])
def test_an_undone_edit_is_judged_again(
    tmp_path: Path, committed: str, edited: str, new_commit: bool
) -> None:
    repo = _repo(tmp_path / "repo", committed)
    _index(repo)
    assert _in_loop(repo) is (committed is _LOOP)
    (repo / "reader.py").write_text(edited, encoding="utf-8")
    (repo / "other.py").write_text(_NO_LOOP, encoding="utf-8")
    _commit(repo, "sink.py", _SINK.replace("SELECT 1", "SELECT 2"))
    _update(repo)
    assert _in_loop(repo) is (edited is _LOOP), "the update reads the file from disk"
    # The graph is built in full here, so the edges of other.py are of its edit too.
    assert load_state(repo)[UNCOMMITTED_READS] == ["other.py", "reader.py"]

    _git(repo, "checkout", ".")
    if new_commit:
        _commit(repo, "more.py", "B = 1\n")
    _update(repo)
    assert load_state(repo)[UNCOMMITTED_READS] == []
    fresh = tmp_path / "fresh"
    _git(tmp_path, "clone", str(repo), str(fresh))
    _index(fresh)
    assert _findings(repo) == _findings(fresh)
    assert _edges(repo) == _edges(fresh)

    assert "Already up to date" in _update(repo)


def test_an_edit_that_stays_is_not_judged_on_each_update(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo", _LOOP)
    _index(repo)
    (repo / "reader.py").write_text(_NO_LOOP, encoding="utf-8")
    _commit(repo, "sink.py", _SINK.replace("SELECT 1", "SELECT 2"))
    _update(repo)
    assert "Already up to date" in _update(repo)
    _commit(repo, "more.py", "B = 1\n")
    assert "reader.py" not in _update(repo, "--verbose")
    assert load_state(repo)[UNCOMMITTED_READS] == ["reader.py"]

    # Committed as it is, it is a changed file like any other.
    _commit(repo, "reader.py", _NO_LOOP)
    _update(repo)
    assert load_state(repo)[UNCOMMITTED_READS] == []


def test_an_edit_indexed_by_a_working_tree_run_is_judged_again(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo", _LOOP)
    _index(repo)
    committed = _edges(repo)
    (repo / "reader.py").write_text("A = 1\n", encoding="utf-8")
    _update(repo, "--working-tree")
    assert _edges(repo) != committed
    assert "Already up to date" in _update(repo)
    _git(repo, "checkout", "reader.py")
    _update(repo)
    assert _edges(repo) == committed
    assert _in_loop(repo)
    assert load_state(repo)["working_tree_paths"] == []
    assert "Already up to date" in _update(repo)


def test_an_untracked_file_that_is_deleted_again_leaves_the_store(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo", _NO_LOOP)
    _index(repo)
    (repo / "draft.py").write_text(_LOOP, encoding="utf-8")
    _commit(repo, "sink.py", _SINK.replace("SELECT 1", "SELECT 2"))
    _update(repo)
    (repo / "draft.py").unlink()
    _update(repo)
    assert "draft.py" not in {row[0] for row in _findings(repo)}
    assert load_state(repo)[UNCOMMITTED_READS] == []
    assert "Already up to date" in _update(repo)


def test_only_the_uncommitted_files_a_run_redid_are_recorded(tmp_path: Path) -> None:
    def redone(scope: frozenset[str] | None, report: Any) -> set[str]:
        diff = SimpleNamespace(path="sink.py", old_path=None)
        parsed = [SimpleNamespace(file_info=SimpleNamespace(path=f"{n}.py")) for n in "abcd"]
        return redone_paths([diff], SimpleNamespace(external_call_scope=scope), parsed, report)

    report = SimpleNamespace(
        authoritative_paths={"sink.py"}, performance_authoritative_paths={"b.py"}
    )
    patched = redone(frozenset({"a.py"}), report)
    assert patched == {"sink.py", "a.py", "b.py"}
    assert redone(None, report) == redone(frozenset(), None) == {"sink.py", "a.py", "b.py", "c.py", "d.py"}

    for name in ("a.py", "c.py", "notes.txt", "old.py"):
        (tmp_path / name).touch()
    # "deleted.py" is no longer on disk, so no run can have read it as committed.
    dirty = {"a.py", "c.py", "notes.txt", "old.py", "deleted.py"}
    git = SimpleNamespace(uncommitted_paths=lambda: dirty, repo_path=tmp_path)
    # "gone.py" was undone and redone, "late.py" undone too late for this run to redo it.
    state = {UNCOMMITTED_READS: ["gone.py", "late.py", "old.py"]}
    kept = uncommitted_reads(state, git, patched | {"gone.py"})
    assert kept == ["a.py", "deleted.py", "late.py", "old.py"]
    failed = uncommitted_reads(state, git, patched | {"gone.py"}, failed=True)
    assert failed == sorted([*kept, "gone.py"])
    unknown = SimpleNamespace(uncommitted_paths=lambda: None)
    assert uncommitted_reads(state, unknown, patched) == ["gone.py", "late.py", "old.py"]


def test_a_staged_edit_whose_file_is_as_committed_again_is_undone(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo", _LOOP)
    (repo / "reader.py").write_text(_NO_LOOP, encoding="utf-8")
    _git(repo, "add", "reader.py")
    detector = ChangeDetector(repo)
    assert detector.uncommitted_paths() == {"reader.py"}
    _git(repo, "restore", "--source=HEAD", "--worktree", "reader.py")
    (repo / "new file.py").write_text("C = 1\n", encoding="utf-8")
    assert detector.uncommitted_paths() == {"new file.py"}


def test_a_state_without_a_record_asks_git_nothing() -> None:
    assert undone_reads({}, None) == []
    assert undone_reads({UNCOMMITTED_READS: []}, None) == []


def test_a_workspace_update_records_and_judges_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.unit.cli.test_workspace_docs_pointer import _make_workspace

    repo = _make_workspace(tmp_path)
    for name, text in {"sink.py": _SINK, "reader.py": _LOOP}.items():
        _commit(repo, name, text)
    _index(repo)
    monkeypatch.chdir(repo)

    def update() -> str:
        result = CliRunner().invoke(cli, ["update", "--workspace"])
        assert result.exit_code == 0, result.output
        return result.output

    update()
    (repo / "reader.py").write_text(_NO_LOOP, encoding="utf-8")
    _commit(repo, "sink.py", _SINK.replace("SELECT 1", "SELECT 2"))
    update()
    assert not _in_loop(repo)
    assert load_state(repo)[UNCOMMITTED_READS] == ["reader.py"]
    assert "All repos are up to date" in update()
    _git(repo, "checkout", "reader.py")
    update()
    assert _in_loop(repo)
    assert load_state(repo)[UNCOMMITTED_READS] == []
    assert "All repos are up to date" in update()
