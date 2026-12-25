"""A decision written in an indexed git worktree also reaches its base checkout's index."""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.commands.update_cmd.persistence import accept_landed_decisions
from repowise.cli.main import cli
from repowise.cli.worktree import _adopt_repository_identity
from repowise.core.persistence import database

from .test_decision_cmd import _create_empty_index, _seed_wiki_db
from .test_decision_govern_on_merge import _commit, _git

_SHARED = "aaaaaaaa11111111aaaaaaaa11111111"
_OWN = "bbbbbbbb22222222bbbbbbbb22222222"


@pytest.fixture
def base(tmp_path: Path) -> Path:
    root = tmp_path / "base"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / ".gitignore").write_text(".repowise/\n", encoding="utf-8")
    _git(root, "add", ".gitignore")
    _commit(root, "start", "src/app.py", "x = 1\n")
    _seed_wiki_db(
        root, [{"id": _SHARED, "title": "Shared", "status": "proposed", "evidence_commits": ["a"]}]
    )
    return root


@pytest.fixture
def worktree(base: Path, tmp_path: Path) -> Path:
    """A linked worktree whose index was seeded from the base checkout's."""
    root = tmp_path / "wt"
    _git(base, "worktree", "add", "-q", str(root), "-b", "feature")
    shutil.copytree(base / ".repowise", root / ".repowise")
    _adopt_repository_identity(root / ".repowise", src_repo=base, dest_repo=root)
    return root


def _statuses(repo: Path) -> dict[str, str]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        return dict(conn.execute("SELECT id, status FROM decision_records"))


def _run(repo: Path, *args: str, exit_code: int = 0) -> dict:
    result = CliRunner().invoke(cli, ["decision", *args, str(repo), "--format", "json"])
    assert result.exit_code == exit_code, result.output
    document, _ = json.JSONDecoder().raw_decode(result.output[result.output.index("{") :])
    return document


def _add(repo: Path, *extra: str) -> dict:
    return _run(
        repo, "add", "--title", "Use X", "--decision", "We use X", "--rationale", "Y", *extra
    )["decision"]


def _give_worktree_its_own_record(worktree: Path) -> None:
    with closing(sqlite3.connect(worktree / ".repowise" / "wiki.db")) as conn:
        conn.execute("UPDATE decision_records SET id = ? WHERE id = ?", (_OWN, _SHARED))
        conn.commit()


@pytest.fixture
def base_lock(base: Path, worktree: Path, monkeypatch: pytest.MonkeyPatch):
    """The base index, held by another writer until this connection rolls back."""
    monkeypatch.setattr(database, "_SQLITE_BUSY_TIMEOUT_MS", 100)
    with closing(sqlite3.connect(base / ".repowise" / "wiki.db", isolation_level=None)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        yield conn


def test_add_reaches_both_indexes_and_survives_the_worktree(base: Path, worktree: Path) -> None:
    added = _add(worktree, "--affects", "src/app.py")

    assert "warnings" not in added
    assert _statuses(worktree)[added["id"]] == "proposed"
    _git(base, "worktree", "remove", "--force", str(worktree))
    assert _statuses(base)[added["id"]] == "proposed"


@pytest.mark.parametrize(
    ("verb", "status"), [("confirm", "active"), ("dismiss", "dismissed"), ("deprecate", "deprecated")]
)
def test_a_verb_applies_in_both_indexes(
    base: Path, worktree: Path, verb: str, status: str
) -> None:
    _run(worktree, verb, _SHARED[:8])

    assert _statuses(base)[_SHARED] == status
    assert _statuses(worktree)[_SHARED] == status


def test_a_preview_writes_neither_index(base: Path, worktree: Path) -> None:
    result = _run(worktree, "dismiss", _SHARED, "--preview")["results"][0]

    assert result["action"] == "would_dismiss"
    assert _statuses(base)[_SHARED] == _statuses(worktree)[_SHARED] == "proposed"


def test_a_worktree_decision_governs_in_the_base_once_merged(base: Path, worktree: Path) -> None:
    commit = _commit(worktree, "feat: use X", "src/app.py", "x = 2\n")
    added = _add(
        worktree, "--affects", "src/app.py", "--evidence-commit", commit, "--agent", "claude_code"
    )
    assert accept_landed_decisions(base) == 0

    _git(base, "merge", "-q", "--no-ff", "-m", "Merge feature", "feature")

    assert accept_landed_decisions(base) == 1
    assert _statuses(base)[added["id"]] == "active"


def test_an_id_only_in_the_worktree_is_applied_there_and_says_so(
    base: Path, worktree: Path
) -> None:
    _give_worktree_its_own_record(worktree)

    result = _run(worktree, "dismiss", _OWN[:8])["results"][0]

    assert result["given"] == _OWN[:8]
    assert f"Applies only to the index at {worktree}" in result["note"]
    assert _statuses(worktree)[_OWN] == "dismissed"
    assert _statuses(base) == {_SHARED: "proposed"}


def test_a_prefix_names_the_worktrees_record_in_both_indexes(base: Path, worktree: Path) -> None:
    _give_worktree_its_own_record(worktree)
    with closing(sqlite3.connect(base / ".repowise" / "wiki.db")) as conn:
        conn.execute("UPDATE decision_records SET id = ?", (_OWN[:8] + "f" * 24,))
        conn.commit()

    _run(worktree, "dismiss", _OWN[:8])

    assert list(_statuses(base).values()) == ["proposed"]


def test_the_base_refusing_leaves_the_worktree_unchanged(base: Path, worktree: Path) -> None:
    _run(worktree, "confirm", _SHARED)
    _run(base, "pin", _SHARED)

    result = _run(worktree, "dismiss", _SHARED, exit_code=1)["results"][0]

    assert "base checkout's index" in result["message"]
    assert _statuses(base)[_SHARED] == _statuses(worktree)[_SHARED] == "active"


def test_the_bases_approval_rule_holds_for_an_agent_in_the_worktree(
    base: Path, worktree: Path
) -> None:
    _run(base, "config", "approval", "--on")

    _run(worktree, "confirm", _SHARED, "--agent", "claude_code", exit_code=1)

    assert _statuses(base)[_SHARED] == _statuses(worktree)[_SHARED] == "proposed"


def test_add_while_the_base_is_locked_is_kept_in_the_worktree(
    base: Path, worktree: Path, base_lock
) -> None:
    added = _add(worktree)

    assert added["id"] in _statuses(worktree)
    assert added["id"] not in _statuses(base)
    assert f"Recorded only in the index at {worktree}" in added["warnings"][0]
    assert str(base) in added["warnings"][0]


def test_confirm_while_the_base_is_locked_can_be_repeated(
    base: Path, worktree: Path, base_lock
) -> None:
    locked = _run(worktree, "confirm", _SHARED)["results"][0]
    assert f"Applies only to the index at {worktree}" in locked["note"]
    assert _statuses(base)[_SHARED] == "proposed"
    base_lock.execute("ROLLBACK")

    repeated = _run(worktree, "confirm", _SHARED)["results"][0]

    assert f"Applies only to the index at {base}" in repeated["note"]
    assert _statuses(base)[_SHARED] == _statuses(worktree)[_SHARED] == "active"


@pytest.mark.parametrize("broken", ["base", "worktree"])
def test_an_unreadable_index_does_not_lose_the_decision(
    base: Path, worktree: Path, broken: str
) -> None:
    bad, good = (base, worktree) if broken == "base" else (worktree, base)
    for leftover in (bad / ".repowise").glob("wiki.db*"):
        leftover.unlink()
    (bad / ".repowise" / "wiki.db").write_bytes(b"not a database" * 100)

    added = _add(worktree)

    assert added["id"] in _statuses(good)
    assert f"Recorded only in the index at {good}" in added["warnings"][0]
    result = _run(worktree, "dismiss", _SHARED)["results"][0]
    assert f"Applies only to the index at {good}" in result["note"]
    assert _statuses(good)[_SHARED] == "dismissed"


@pytest.mark.parametrize("verb", ["dismiss", "deprecate"])
def test_a_prefix_is_refused_when_the_worktree_index_cannot_read_it(
    base: Path, worktree: Path, verb: str
) -> None:
    for leftover in (worktree / ".repowise").glob("wiki.db*"):
        leftover.unlink()
    (worktree / ".repowise" / "wiki.db").write_bytes(b"not a database" * 100)

    result = _run(worktree, verb, _SHARED[:8], exit_code=1)["results"][0]

    assert result["error"] == "decision_store_busy"
    assert "Pass the full id" in result["message"]
    assert _statuses(base)[_SHARED] == "proposed"


def test_confirming_what_the_base_has_in_force_updates_the_worktree_and_says_so(
    base: Path, worktree: Path
) -> None:
    _run(base, "confirm", _SHARED)

    result = _run(worktree, "confirm", _SHARED)["results"][0]

    assert f"At {base}: already a decision" in result["note"]
    assert _statuses(worktree)[_SHARED] == "active"


def test_a_successor_prefix_is_read_in_the_worktree(base: Path, worktree: Path) -> None:
    successor = _add(worktree, "--affects", "src/app.py")["id"]
    _run(worktree, "confirm", _SHARED)

    _run(worktree, "deprecate", _SHARED, "--superseded-by", successor[:8])

    assert _statuses(base)[_SHARED] == _statuses(worktree)[_SHARED] == "superseded"


def test_a_base_without_an_index_is_left_alone(base: Path, worktree: Path) -> None:
    shutil.rmtree(base / ".repowise")

    added = _add(worktree)

    assert added["id"] in _statuses(worktree)
    assert "warnings" not in added
    assert not (base / ".repowise").exists()


@pytest.mark.parametrize("indexed", [True, False])
def test_a_path_only_on_the_branch_gives_no_warning(
    base: Path, tmp_path: Path, indexed: bool
) -> None:
    root = tmp_path / "wt"
    _git(base, "worktree", "add", "-q", str(root), "-b", "feature")
    if indexed:
        _create_empty_index(root)
    _commit(root, "feat: new", "src/new.py", "y = 1\n")

    assert "warnings" not in _add(root, "--affects", "src/new.py")
