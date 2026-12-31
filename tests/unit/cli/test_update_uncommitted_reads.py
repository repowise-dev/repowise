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
    store_index_reads,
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


def _index(repo: Path, *flags: str) -> None:
    options = "-y --no-prose --index-only --no-editor-setup --no-hook --no-agents --no-workspace"
    result = CliRunner().invoke(cli, ["init", str(repo), *options.split(), *flags])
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
    assert load_state(repo)[UNCOMMITTED_READS] == {"other.py": True, "reader.py": True}

    _git(repo, "checkout", ".")
    if new_commit:
        _commit(repo, "more.py", "B = 1\n")
    _update(repo)
    assert UNCOMMITTED_READS not in load_state(repo)
    fresh = tmp_path / "fresh"
    _git(tmp_path, "clone", str(repo), str(fresh))
    _index(fresh)
    assert _findings(repo) == _findings(fresh)
    assert _edges(repo) == _edges(fresh)

    assert "Already up to date" in _update(repo)


def _is_like_a_fresh_index(repo: Path, fresh: Path) -> bool:
    _git(repo.parent, "clone", str(repo), str(fresh))
    _index(fresh)
    return all(read(repo) == read(fresh) for read in (_names, _findings, _edges))


@pytest.mark.parametrize("new_commit", [True, False], ids=["commit", "no commit"])
def test_an_edit_present_at_init_is_read_again_once_undone(
    tmp_path: Path, new_commit: bool
) -> None:
    repo = _repo(tmp_path / "repo", _NO_LOOP)
    (repo / "reader.py").write_text(_LOOP + "\n\ndef extra():\n    pass\n", encoding="utf-8")
    (repo / "other.py").unlink()
    (repo / "draft.py").write_text(_LOOP, encoding="utf-8")
    _index(repo)
    assert _names(repo) == {"statements", "extra"}
    recorded = {"draft.py": True, "other.py": False, "reader.py": True}
    assert load_state(repo)[UNCOMMITTED_READS] == recorded
    _update(repo)
    assert load_state(repo)[UNCOMMITTED_READS] == recorded

    _git(repo, "checkout", ".")
    (repo / "draft.py").unlink()
    if new_commit:
        _commit(repo, "more.py", "B = 1\n")
    _update(repo)
    assert UNCOMMITTED_READS not in load_state(repo)
    assert _is_like_a_fresh_index(repo, tmp_path / "fresh")
    assert "Already up to date" in _update(repo)


def test_an_edit_undone_while_init_runs_is_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.core.pipeline._run import analysis

    repo = _repo(tmp_path / "repo", _NO_LOOP)
    (repo / "reader.py").write_text(_LOOP, encoding="utf-8")
    (repo / "other.py").unlink()
    run_analysis = analysis.run_analysis_phase

    async def undo_first(run: Any) -> None:
        _git(repo, "checkout", ".")
        await run_analysis(run)

    with monkeypatch.context() as patched:
        patched.setattr(analysis, "run_analysis_phase", undo_first)
        _index(repo)
    assert load_state(repo)[UNCOMMITTED_READS] == {"other.py": False, "reader.py": True}
    _update(repo)
    assert UNCOMMITTED_READS not in load_state(repo)
    assert _is_like_a_fresh_index(repo, tmp_path / "fresh")


def test_a_full_upgrade_reads_an_undone_edit_again(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo", _NO_LOOP)
    (repo / "reader.py").write_text(_LOOP + "\n\ndef extra():\n    pass\n", encoding="utf-8")
    _index(repo, "--mode", "fast")
    assert "extra" in _names(repo)
    _git(repo, "checkout", "reader.py")
    args = ["update", str(repo), "--no-workspace", "--full", "--yes"]
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 0, result.output
    assert _names(repo) == {"statements"}
    assert UNCOMMITTED_READS not in load_state(repo)


def test_an_init_forgets_what_an_earlier_run_read(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo", _LOOP)
    (repo / "reader.py").write_text(_NO_LOOP, encoding="utf-8")
    _index(repo)
    assert load_state(repo)[UNCOMMITTED_READS] == {"reader.py": True}
    _git(repo, "checkout", "reader.py")
    _index(repo)
    assert UNCOMMITTED_READS not in load_state(repo)


def test_an_init_records_only_what_git_could_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parsed = [SimpleNamespace(file_info=SimpleNamespace(path=p)) for p in ("a.py", "b.py")]
    began = {"a.py": True, "gone.py": False, "photo.png": True}
    result = SimpleNamespace(parsed_files=parsed, uncommitted_at_start=began)
    state = {"last_sync_commit": "abc", UNCOMMITTED_READS: {"b.py": True}}
    monkeypatch.setattr(ChangeDetector, "uncommitted_paths", lambda self: None)
    store_index_reads(state, tmp_path, result)
    assert state[UNCOMMITTED_READS] == {"a.py": True, "gone.py": False}


def test_an_edit_that_stays_is_not_judged_on_each_update(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo", _LOOP)
    _index(repo)
    (repo / "reader.py").write_text(_NO_LOOP, encoding="utf-8")
    _commit(repo, "sink.py", _SINK.replace("SELECT 1", "SELECT 2"))
    _update(repo)
    assert "Already up to date" in _update(repo)
    _commit(repo, "more.py", "B = 1\n")
    assert "reader.py" not in _update(repo, "--verbose")
    assert load_state(repo)[UNCOMMITTED_READS] == {"reader.py": True}

    # Committed as it is, it is a changed file like any other.
    _commit(repo, "reader.py", _NO_LOOP)
    _update(repo)
    assert UNCOMMITTED_READS not in load_state(repo)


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


def _names(repo: Path) -> set[str]:
    nodes = _rows(repo, "SELECT file_path, name FROM wiki_symbols")
    return {name for path, name in nodes if path == "reader.py"}


def test_an_edited_file_that_is_deleted_loses_its_rows_once(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo", _NO_LOOP)
    _index(repo)
    (repo / "reader.py").write_text(_LOOP, encoding="utf-8")
    _commit(repo, "sink.py", _SINK.replace("SELECT 1", "SELECT 2"))
    _update(repo)
    assert _in_loop(repo)
    (repo / "reader.py").unlink()
    _update(repo)
    assert not _names(repo)
    assert "reader.py" not in {row[0] for row in _findings(repo)}
    assert load_state(repo)[UNCOMMITTED_READS] == {"reader.py": False}
    assert "Already up to date" in _update(repo)

    _git(repo, "checkout", "reader.py")
    _update(repo)
    assert UNCOMMITTED_READS not in load_state(repo)
    fresh = tmp_path / "fresh"
    _git(tmp_path, "clone", str(repo), str(fresh))
    _index(fresh)
    assert _names(repo) == _names(fresh) == {"statements"}
    assert (_findings(repo), _edges(repo)) == (_findings(fresh), _edges(fresh))


def test_working_tree_runs_drop_an_edit_with_its_file(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo", _NO_LOOP)
    _index(repo)
    (repo / "reader.py").write_text("def edited():\n    return 1\n", encoding="utf-8")
    _update(repo, "--working-tree")
    assert _names(repo) == {"edited"}
    (repo / "reader.py").unlink()
    _update(repo, "--working-tree")
    assert not _names(repo)
    _update(repo)
    assert load_state(repo)[UNCOMMITTED_READS] == {"reader.py": False}

    # Written again, its new text is one the index can hold.
    (repo / "reader.py").write_text("def again():\n    return 1\n", encoding="utf-8")
    _update(repo, "--working-tree")
    assert _names(repo) == {"again"}
    assert load_state(repo)[UNCOMMITTED_READS] == {"reader.py": True}


def test_a_file_deleted_without_an_edit_keeps_its_rows_until_a_commit(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo", _LOOP)
    _index(repo)
    (repo / "reader.py").unlink()
    _commit(repo, "other.py", "A = 2\n")
    _update(repo)
    assert _names(repo) == {"statements"}
    assert "Already up to date" in _update(repo)


_MODELS = """from django.db import models


class Owner(models.Model):
    name = models.CharField(max_length=20)


class Ticket(models.Model):
    owner = {}
"""
_KEY = "models.ForeignKey(Owner, on_delete=models.CASCADE)"
_OWNERS = """from models import Ticket


def owners():
    names = []
    for ticket in Ticket.objects.all():
        names.append(ticket.owner.name)
    return names
"""


def test_an_undone_edit_judged_for_its_model_is_judged_again(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo", _OWNERS)
    _commit(repo, "models.py", _MODELS.format("models.IntegerField()"))
    _index(repo)
    (repo / "reader.py").write_text("from models import Ticket\n", encoding="utf-8")
    _commit(repo, "models.py", _MODELS.format(_KEY))
    _update(repo)
    assert "reader.py" in load_state(repo)[UNCOMMITTED_READS]
    _git(repo, "checkout", "reader.py")
    _update(repo)
    assert "lazy_load_in_loop" in {kind for _, kind, _ in _findings(repo)}
    assert UNCOMMITTED_READS not in load_state(repo)


def test_an_untracked_file_that_is_deleted_again_leaves_the_store(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo", _NO_LOOP)
    _index(repo)
    (repo / "draft.py").write_text(_LOOP, encoding="utf-8")
    _commit(repo, "sink.py", _SINK.replace("SELECT 1", "SELECT 2"))
    _update(repo)
    (repo / "draft.py").unlink()
    _update(repo)
    assert "draft.py" not in {row[0] for row in _findings(repo)}
    assert UNCOMMITTED_READS not in load_state(repo)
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
    recorded = {"gone.py": True, "late.py": True, "old.py": True}
    state = {UNCOMMITTED_READS: recorded}
    kept = uncommitted_reads(state, git, patched | {"gone.py"})
    assert kept == {"a.py": True, "deleted.py": False, "late.py": True, "old.py": True}
    failed = uncommitted_reads(state, git, patched | {"gone.py"}, failed=True)
    assert failed == {**kept, "gone.py": True}
    back = uncommitted_reads({UNCOMMITTED_READS: {"a.py": False}}, git, patched, failed=True)
    assert back["a.py"] is True


def test_what_a_run_redid_is_recorded_when_git_cannot_answer(tmp_path: Path) -> None:
    unknown = SimpleNamespace(uncommitted_paths=lambda: None, repo_path=tmp_path)
    recorded = {"gone.py": False, "old.py": False}
    state = {"last_sync_commit": "abc", UNCOMMITTED_READS: recorded}
    kept = uncommitted_reads(state, unknown, {"a.py", "old.py"})
    assert kept == {"a.py": True, "gone.py": False, "old.py": True}
    # A folder without git has no commit to compare with.
    assert uncommitted_reads({}, unknown, {"a.py"}) == {}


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
    assert undone_reads({UNCOMMITTED_READS: {}}, None) == []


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
    assert load_state(repo)[UNCOMMITTED_READS] == {"reader.py": True}
    assert "All repos are up to date" in update()
    _git(repo, "checkout", "reader.py")
    update()
    assert _in_loop(repo)
    assert UNCOMMITTED_READS not in load_state(repo)
    assert "All repos are up to date" in update()
