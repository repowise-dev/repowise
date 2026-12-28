"""A commit that lands while an update runs is indexed when that update ends.

Its own update finds the lock held and exits after leaving a marker, so the
commit used to wait for whichever update came next.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from click.testing import CliRunner

from repowise.cli.commands.update_cmd import command
from repowise.cli.commands.update_cmd.pending import update_pending_commits
from repowise.cli.exit_codes import EXIT_DEGRADED
from repowise.cli.helpers import (
    load_state,
    read_update_pending,
    save_state,
    update_pending_since,
    write_update_pending,
)
from repowise.cli.main import cli
from repowise.core.update_lock import (
    read_update_lock,
    release_update_lock,
    try_acquire_update_lock,
    update_lock_path,
    workspace_update_lock_path,
)
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig
from tests.unit._cli_runner import split_runner
from tests.unit.cli.test_update_progress_json import _events


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()


def _commit(repo: Path, text: str) -> str:
    (repo / "a.py").write_text(text, encoding="utf-8")
    _git(repo, "add", "a.py")
    _git(repo, "commit", "-q", "-m", "change")
    return _git(repo, "rev-parse", "HEAD")


def _repo(root: Path) -> str:
    """A repository with one commit, which its state names as indexed."""
    root.mkdir(parents=True)
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "T")
    head = _commit(root, "def alpha():\n    return 1\n")
    save_state(root, {"last_sync_commit": head})
    return head


def _single(repo: Path) -> SimpleNamespace:
    return SimpleNamespace(repo_path=repo, ws_root=None, is_workspace=False)


def test_only_a_lock_this_run_took_is_freed(tmp_path) -> None:
    repo = tmp_path / "repo"
    _repo(repo)
    head = _commit(repo, "def alpha():\n    return 2\n")
    assert try_acquire_update_lock(repo, head) is None
    held = read_update_lock(repo)
    assert held is not None
    write_update_pending(repo, head)
    runs: list[Path] = []

    # Taken before the run began: the update that turned it away still holds it.
    update_pending_commits(
        _single(repo), held["started_at"] + 0.01, lambda path, _covered: runs.append(path)
    )
    assert (runs, read_update_lock(repo)) == ([], held)

    update_pending_commits(
        _single(repo), held["started_at"], lambda path, _covered: runs.append(path)
    )
    assert (runs, read_update_lock(repo)) == ([repo], None)


@pytest.mark.parametrize("progress", ["rich", "json"])
@pytest.mark.parametrize("mode", ["--docs", "--index-only"])
def test_a_commit_made_during_an_update_is_indexed_by_it(
    tmp_path, monkeypatch, mode: str, progress: str
) -> None:
    monkeypatch.setenv("REPOWISE_SKIP_EDITOR_SETUP", "1")
    repo = tmp_path / "repo"
    _repo(repo)
    (repo / ".repowise" / "state.json").unlink()
    init = CliRunner().invoke(cli, ["init", str(repo), "--provider", "mock", "--yes"])
    assert init.exit_code == 0, init.output
    release_update_lock(repo)

    heads = [_commit(repo, "def alpha():\n    return 2\n")]
    real, seen = command._analyze_changes, []

    def analyze(run: Any) -> None:
        if not seen:
            # What the post-commit hook runs while this update is still going.
            heads.append(_commit(repo, "def alpha():\n    return 2\n\n\ndef late():\n    pass\n"))
            seen.append(command.run_update(path=str(repo), no_workspace=True))
        real(run)

    monkeypatch.setattr(command, "_analyze_changes", analyze)
    args = ["update", str(repo), "--no-workspace", mode, "--provider", "mock"]
    result = split_runner().invoke(cli, [*args, "--progress", progress])
    release_update_lock(repo)

    assert result.exit_code == 0, result.output
    assert seen == [command.UpdateOutcome.DEFERRED]
    assert load_state(repo)["last_sync_commit"] == heads[-1]
    assert read_update_pending(repo) is None
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        assert conn.execute("SELECT 1 FROM wiki_symbols WHERE name = 'late'").fetchone()
    if progress == "json":
        assert [event["event"] for event in _events(result)].count("done") == 1


def test_full_refreshes_dependents_of_a_commit_arriving_during_the_last_pass(
    tmp_path, monkeypatch
) -> None:
    from repowise.cli.commands._page_freshness import stale_page_count
    from repowise.cli.commands.update_cmd import catch_up
    from repowise.cli.helpers import run_async

    monkeypatch.setenv("REPOWISE_SKIP_EDITOR_SETUP", "1")
    repo = tmp_path / "repo"
    _repo(repo)
    # A plain update of a single file caps the cascade at ten pages.
    for i in range(12):
        (repo / f"consumer_{i}.py").write_text(
            f"from a import alpha\n\ndef use_{i}():\n    return alpha()\n", encoding="utf-8"
        )
    _git(repo, "add", "--", "consumer_*.py")
    _git(repo, "commit", "-qm", "add callers")
    (repo / ".repowise" / "state.json").unlink()
    runner = CliRunner()
    init = runner.invoke(cli, ["init", str(repo), "--provider", "mock", "--yes"])
    assert init.exit_code == 0, init.output
    release_update_lock(repo)

    _commit(repo, "def alpha():\n    return 2\n")
    report, seen = catch_up._report_remaining, []

    def report_after_commit(path: Path) -> None:
        if not seen:
            _commit(repo, "def alpha(value=3):\n    return value\n")
            seen.append(command.run_update(path=str(repo), no_workspace=True))
        report(path)

    monkeypatch.setattr(catch_up, "_report_remaining", report_after_commit)
    args = ["update", str(repo), "--no-workspace", "--full", "--yes", "--provider", "mock"]
    result = runner.invoke(cli, args)
    release_update_lock(repo)

    assert result.exit_code == 0, result.output
    assert seen == [command.UpdateOutcome.DEFERRED]
    assert load_state(repo)["last_sync_commit"] == _git(repo, "rev-parse", "HEAD")
    assert read_update_pending(repo) is None
    assert run_async(stale_page_count(repo)) == 0, result.output


@pytest.fixture
def indexed(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("REPOWISE_SKIP_EDITOR_SETUP", "1")
    repo = tmp_path / "ws" / "api"
    _repo(repo)
    (repo / ".repowise" / "state.json").unlink()
    init = CliRunner().invoke(cli, ["init", str(repo), "--index-only", "--yes"])
    assert init.exit_code == 0, init.output
    release_update_lock(repo)
    return repo


def test_an_amend_that_changes_no_file_is_recorded_once(indexed, monkeypatch) -> None:
    _commit(indexed, "def alpha():\n    return 2\n")
    real, runs = command.run_update, []

    def run_update(**options: Any) -> command.UpdateOutcome:
        outcome = real(**options)
        runs.append(outcome)
        if len(runs) == 1:
            _git(indexed, "commit", "-q", "--amend", "-m", "reworded")
            write_update_pending(indexed, _git(indexed, "rev-parse", "HEAD"))
        return outcome

    monkeypatch.setattr(command, "run_update", run_update)
    args = ["update", str(indexed), "--no-workspace", "--index-only"]
    result = CliRunner().invoke(cli, args)
    release_update_lock(indexed)

    assert result.exit_code == 0, result.output
    assert len(runs) == 2
    assert load_state(indexed)["last_sync_commit"] == _git(indexed, "rev-parse", "HEAD")
    assert read_update_pending(indexed) is None


def test_a_member_is_picked_up_through_the_workspace(indexed, monkeypatch) -> None:
    """Its links to the other repos are refreshed for the second commit too."""
    from repowise.core.workspace import update as workspace_update

    root = indexed.parent
    _repo(root / "web")
    names = ("api", "web")
    WorkspaceConfig(repos=[RepoEntry(path=name, alias=name) for name in names]).save(root)
    _commit(indexed, "def alpha():\n    return 2\n")
    real_analyze, seen = command._analyze_changes, []
    real_hooks, linked = workspace_update.run_cross_repo_hooks, []

    def analyze(run: Any) -> None:
        if not seen:
            _commit(indexed, "def late():\n    pass\n")
            seen.append(command.run_update(path=str(indexed), no_workspace=True))
        real_analyze(run)

    async def hooks(ws_config: Any, ws_root: Path, changed: list[str], **kwargs: Any) -> Any:
        linked.append(changed)
        return await real_hooks(ws_config, ws_root, changed, **kwargs)

    monkeypatch.setattr(command, "_analyze_changes", analyze)
    monkeypatch.setattr(workspace_update, "run_cross_repo_hooks", hooks)
    result = CliRunner().invoke(cli, ["update", str(root), "--repo", "api"])
    release_update_lock(indexed)

    assert result.exit_code == 0, result.output
    assert seen == [command.UpdateOutcome.DEFERRED]
    assert load_state(indexed)["last_sync_commit"] == _git(indexed, "rev-parse", "HEAD")
    assert linked == [["api"], ["api"]]


def test_a_dry_run_leaves_no_commit_for_another_update(indexed) -> None:
    _commit(indexed, "def alpha():\n    return 2\n")
    holder = {"pid": os.getppid(), "target_commit": "def", "started_at": time.time()}
    update_lock_path(indexed).write_text(json.dumps(holder), encoding="utf-8")

    result = CliRunner().invoke(cli, ["update", str(indexed), "--no-workspace", "--dry-run"])

    assert result.exit_code == 0, result.output
    assert "already running" in result.output
    assert "marked as pending" not in result.output
    assert read_update_pending(indexed) is None


def test_an_update_that_missed_the_holder_runs_itself(indexed, monkeypatch) -> None:
    """The holder looked for waiting commits, then ended, before the marker was written."""
    head = _commit(indexed, "def alpha():\n    return 2\n")
    holder = {"pid": os.getppid(), "target_commit": "def", "started_at": time.time()}
    update_lock_path(indexed).write_text(json.dumps(holder), encoding="utf-8")
    real = command.write_update_pending

    def write(repo: Path, commit: str) -> None:
        real(repo, commit)
        update_lock_path(indexed).unlink()

    monkeypatch.setattr(command, "write_update_pending", write)
    result = CliRunner().invoke(cli, ["update", str(indexed), "--no-workspace"])
    release_update_lock(indexed)

    assert result.exit_code == 0, result.output
    assert load_state(indexed)["last_sync_commit"] == head
    assert read_update_pending(indexed) is None


def test_a_repo_another_update_holds_is_left_to_it(tmp_path) -> None:
    repo = tmp_path / "repo"
    _repo(repo)
    write_update_pending(repo, _commit(repo, "x = 1\n"))
    holder = {"pid": os.getppid(), "target_commit": "def", "started_at": time.time()}
    update_lock_path(repo).write_text(json.dumps(holder), encoding="utf-8")

    update_pending_commits(_single(repo), 0, lambda *_: pytest.fail("another update runs"))


def test_a_workspace_another_update_holds_is_handed_its_commits(tmp_path) -> None:
    """That update only counts commits turned away since it began."""
    for name in ("api", "web"):
        _repo(tmp_path / name)
    WorkspaceConfig(repos=[RepoEntry(path=n, alias=n) for n in ("api", "web")]).save(tmp_path)
    api, web = tmp_path / "api", tmp_path / "web"
    waiting = _commit(api, "x = 1\n")
    for repo, written in ((api, 5000), (web, 1000)):
        write_update_pending(repo, waiting)
        os.utime(repo / ".repowise" / ".update.pending", (written, written))
    holder = {"pid": os.getppid(), "target_commit": None, "started_at": time.time()}
    lock = workspace_update_lock_path(tmp_path)
    lock.parent.mkdir(exist_ok=True)
    lock.write_text(json.dumps(holder), encoding="utf-8")
    assert try_acquire_update_lock(api, None) is None
    began = time.time()

    update_pending_commits(_single(api), 4000, lambda *_: pytest.fail("another update runs"))

    assert read_update_lock(api) is None  # the holder can index it
    assert read_update_pending(api) == waiting
    assert update_pending_since(api, began)
    assert not update_pending_since(web, began)  # not this run's


def test_it_stops_when_an_update_cannot_advance_the_index(tmp_path) -> None:
    repo = tmp_path / "repo"
    _repo(repo)
    write_update_pending(repo, _commit(repo, "x = 1\n"))
    calls: list[Path] = []

    update_pending_commits(_single(repo), 0, lambda path, _covered: calls.append(path))

    assert calls == [repo]


def test_a_commit_already_indexed_starts_nothing(tmp_path) -> None:
    repo = tmp_path / "repo"
    write_update_pending(repo, _repo(repo))

    update_pending_commits(_single(repo), 0, lambda *_: pytest.fail("nothing is waiting"))


def test_a_commit_turned_away_before_this_update_is_left_alone(tmp_path) -> None:
    """The update that finds it may be of another repo, and pages cost model calls."""
    repo = tmp_path / "repo"
    _repo(repo)
    write_update_pending(repo, _commit(repo, "x = 1\n"))

    update_pending_commits(_single(repo), time.time() + 60, lambda *_: pytest.fail("too old"))


def test_a_workspace_config_that_does_not_load_holds_nobody_up(tmp_path) -> None:
    repo = tmp_path / "api"
    _repo(repo)
    WorkspaceConfig(repos=[RepoEntry(path="api", alias="api")]).save(tmp_path)
    (tmp_path / ".repowise-workspace.yaml").write_text("repos: [", encoding="utf-8")
    write_update_pending(repo, _commit(repo, "x = 1\n"))
    calls: list[Path] = []

    update_pending_commits(_single(repo), 0, lambda path, _covered: calls.append(path))

    assert calls == [repo]


def test_every_member_the_workspace_lock_turned_away_is_updated(tmp_path) -> None:
    """The finished run's options are kept for the repos it was asked to update only."""
    for name in ("api", "web", "docs"):
        _repo(tmp_path / name)
    WorkspaceConfig(repos=[RepoEntry(path=n, alias=n) for n in ("api", "web", "docs")]).save(
        tmp_path
    )
    api, web = tmp_path / "api", tmp_path / "web"
    calls: list[tuple[str, bool]] = []

    def update(path: Path, covered: bool) -> None:
        assert read_update_lock(path) is None
        calls.append((path.name, covered))

    def leave_commits(text: str) -> None:
        for repo in (api, web):
            write_update_pending(repo, _commit(repo, text))
        assert try_acquire_update_lock(api, None) is None

    leave_commits("x = 1\n")
    update_pending_commits(_single(api), 0, update)
    assert calls == [("api", True), ("web", False)]

    calls.clear()
    workspace = SimpleNamespace(
        repo_path=None,
        ws_root=tmp_path,
        ws_config=WorkspaceConfig.load(tmp_path),
        repo_filter=None,
        is_workspace=True,
    )
    leave_commits("x = 2\n")
    update_pending_commits(workspace, 0, update)
    assert calls == [("api", True), ("web", True)]


def test_a_failing_member_is_named_after_the_finished_update(tmp_path, monkeypatch) -> None:
    for name in ("api", "web"):
        _repo(tmp_path / name)
    WorkspaceConfig(repos=[RepoEntry(path=n, alias=n) for n in ("api", "web")]).save(tmp_path)
    waiting = _commit(tmp_path / "web", "x = 1\n")
    updated: list[str] = []
    given: dict[str, Any] = {}

    def run_update(path: str, **options: Any) -> command.UpdateOutcome:
        updated.append(Path(path).name)
        write_update_pending(tmp_path / "web", waiting)
        if updated[-1] == "web":
            given.update(options)
            raise RuntimeError("no provider here")
        return command.UpdateOutcome.REGENERATED

    monkeypatch.setattr(command, "run_update", run_update)
    result = CliRunner().invoke(
        cli,
        ["update", str(tmp_path / "api"), "--no-workspace", "--no-docs", "--model", "m", "--yes"],
    )

    assert updated == ["api", "web"]
    # No pages, as asked; the rest of the options were for the other repo.
    assert given["docs_flag"] is False
    assert not {"model", "yes", "full", "include_working_tree"} & set(given)
    assert "no provider here" in result.output
    assert result.exit_code == EXIT_DEGRADED
