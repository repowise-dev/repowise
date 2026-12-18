"""A decision in force whose code is in no production file reads as drifted.

Real ``git``: the verdict is a reading of the tree at HEAD.
"""

from __future__ import annotations

import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from repowise.core.analysis.decisions.lifecycle import rule_drift_reason
from repowise.core.analysis.decisions.rule_check import RuleClaim, built_anchors, unbuilt_rules

_MANAGER = """\
export class WorktreeManager {
  create(name: string): string {
    return `worktrees/${name}`;
  }
}
"""

#: Shaped like a real ADR whose implementation stayed on a branch.
_LOCK_ADR = (
    "Each worktree gets a lock file at `.app/locks/<name>.lock`, created with `O_EXCL` "
    "so creation is atomic. A stale lock is found with `process.kill(pid, 0)`; "
    "`WorktreeManager.create()` takes the lock and `pruneStale()` clears dead ones. "
    "We considered `flock`, but it is not portable."
)


def _git(repo: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True, text=True, check=True, env=dict(os.environ)
    )
    return out.stdout.strip()


def _commit(repo: Path, files: dict[str, str]) -> None:
    for name, content in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "change")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "checkout"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    _commit(
        root,
        {
            "src/worktree_manager.ts": _MANAGER,
            "docs/adr/0007-locking.md": f"# Lock worktrees\n\n## Decision\n\n{_LOCK_ADR}\n",
        },
    )
    return root


def _production(path: str) -> str:
    """``code_origin`` by folder, as the store would give it."""
    if path.startswith("tests/"):
        return "test"
    return "production" if path.startswith("src/") or path.startswith(".app/") else "docs_example"


def _verdict(repo: Path, text: str = _LOCK_ADR, set_aside: tuple[str, ...] = ()):
    claim = RuleClaim(
        texts=("Lock worktrees", text),
        quotes=(),
        scope=("src/worktree_manager.ts",),
        anchor=datetime.now(UTC),
        set_aside=set_aside,
    )
    found = unbuilt_rules(repo, {"d": claim}, _production).get("d")
    return (found.verdict, found.basis) if found else None


def test_a_rule_whose_code_never_landed_reads_drifted_naming_what_is_missing(repo: Path) -> None:
    assert _verdict(repo) == ("drifted", "not_in_code:.app/locks/, O_EXCL, pruneStale")
    assert rule_drift_reason("not_in_code:.app/locks/, O_EXCL, pruneStale") == (
        "no file outside tests and docs holds `.app/locks/`, `O_EXCL`, `pruneStale`"
    )


def test_the_record_s_own_document_does_not_hold_the_code_up(repo: Path) -> None:
    # The ADR in docs/ names every anchor, and the verdict stands.
    assert _verdict(repo)[0] == "drifted"


def test_a_name_only_a_test_holds_counts_neither_way(repo: Path) -> None:
    """Decisions name their tests; a test holding a name is no sign the code is missing."""
    _commit(repo, {"tests/lock.test.ts": "open(p, O_EXCL); pruneStale();\n"})

    assert _verdict(repo) is None  # only .app/locks/ is left missing


def test_the_code_landing_anywhere_in_production_clears_it(repo: Path) -> None:
    _commit(repo, {"src/lock.ts": "const LOCKS = '.app/locks/'; open(p, O_EXCL); pruneStale();\n"})

    assert _verdict(repo) is None


def test_one_missing_name_is_a_rename_not_missing_code(repo: Path) -> None:
    _commit(repo, {"src/lock.ts": "const LOCKS = '.app/locks/'; open(p, O_EXCL);\n"})

    assert _verdict(repo) is None


def test_a_path_the_tree_holds_as_a_folder_counts_as_present(repo: Path) -> None:
    _commit(repo, {".app/locks/.gitkeep": "", "src/lock.ts": "pruneStale();\n"})

    assert _verdict(repo) is None


def test_a_rejected_option_and_a_generic_api_are_never_anchors() -> None:
    anchors = built_anchors(["Lock worktrees", _LOCK_ADR], ["Use `advisory_lock` from the OS"])

    assert anchors == {".app/locks/", "O_EXCL", "pruneStale"}
    assert "advisory_lock" not in built_anchors(
        ["Locks are files.", "Lock files hold the pid."], ["Use `advisory_lock` from the OS"]
    )


def test_a_removal_decision_names_what_should_be_gone() -> None:
    assert built_anchors(["Remove `doc_tier` and `is_deterministic` from responses"]) == set()


def test_git_failing_answers_none_never_a_clean_tree(tmp_path: Path) -> None:
    claim = RuleClaim(texts=(_LOCK_ADR,), quotes=(), scope=(), anchor=datetime.now(UTC))

    assert unbuilt_rules(tmp_path, {"d": claim}, _production) is None


def test_two_anchors_overlapping_in_one_line_are_both_found(repo: Path) -> None:
    _commit(repo, {"src/budget.ts": "const retry_budget_window = 1;\n"})
    claim = RuleClaim(
        texts=("Retries use `retry_budget` and `budget_window`.",),
        quotes=(),
        scope=(),
        anchor=datetime.now(UTC),
    )

    assert unbuilt_rules(repo, {"d": claim}, _production) == {}


@pytest.mark.parametrize(
    "span",
    ["text/event-stream", "async/await", "~/.app/config.yaml", "/api/users/", "src/handlers"],
)
def test_a_span_that_names_no_repository_path_is_not_an_anchor(span: str) -> None:
    assert built_anchors([f"Serve `{span}` from the handler."]) == set()


def test_a_file_path_reads_by_its_name_and_a_tracked_file_counts(repo: Path) -> None:
    assert built_anchors(["State lives in `.app/state/index.db`."]) == {"index.db"}
    _commit(repo, {"src/schema/index.db": "", "src/lock.ts": "pruneStale();\n"})
    text = "State lives in `.app/state/index.db`, created with `O_EXCL`; `pruneStale()` clears it."

    assert _verdict(repo, text) is None  # only O_EXCL is missing


def test_a_call_is_named_by_its_callee() -> None:
    assert built_anchors(["Load with `get_user(id)` and store with `save_user(user)`."]) == {
        "get_user",
        "save_user",
    }


def test_a_partial_clone_is_not_read(repo: Path, monkeypatch) -> None:
    """A tree-wide grep there would fetch every missing blob from the remote."""
    from repowise.core.ingestion.git_indexer.indexer import GitIndexer

    monkeypatch.setattr(GitIndexer, "_partial_clone_filter", staticmethod(lambda r: "blob:none"))

    claim = RuleClaim(texts=(_LOCK_ADR,), quotes=(), scope=(), anchor=datetime.now(UTC))
    assert unbuilt_rules(repo, {"d": claim}, _production) is None
