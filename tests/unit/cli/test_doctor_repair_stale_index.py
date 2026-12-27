"""``doctor --repair`` brings an index behind HEAD up to date, before it repairs the stores."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from repowise.cli.commands.update_cmd import command
from repowise.cli.helpers import load_state, release_update_lock
from repowise.core.update_lock import holder_id, read_update_lock, update_lock_path

from .test_update_lost_base import (  # noqa: F401 - ``world`` is a fixture
    INIT,
    _change,
    _git,
    _lose,
    _run,
    _stale,
    _symbols,
    _update,
    _vectors,
    world,
)


def _doctor(repo: Path, *args: str) -> tuple[int, str]:
    result = _run(repo, "doctor", "--no-workspace", *args)
    return result.exit_code, " ".join(result.output.split())


@pytest.mark.parametrize("lost", [False, True])
def test_a_stale_index_is_updated(world, lost) -> None:  # noqa: F811
    repo, _embedder, calls = world
    assert _run(repo, "init", "--index-only", *INIT).exit_code == 0
    head = _change(repo)
    if lost:
        _lose(repo, "last_sync_commit", "last_docs_commit")

    code, output = _doctor(repo, "--repair")
    # The incremental update leaves a page stale here, so that row still fails.
    stale = "Stale pages │ ✗ FAIL" in output
    assert (code, stale) == ((0, False) if lost else (1, True)), output
    assert "Updating the code index" in output
    assert ("Rebuilding the index" in output) is lost
    assert "did not finish" not in output
    assert load_state(repo)["last_sync_commit"] == head
    assert _symbols(repo) == {"alpha", "added", "beta", "delta"}
    assert read_update_lock(repo) is None
    assert calls == []

    # Nothing left for the update, and no store drift it left behind.
    code, output = _doctor(repo, "--repair")
    assert code == (0 if lost else 1)
    assert "Updating the code index" not in output
    assert "Repairing store mismatches" not in output


@pytest.mark.parametrize("wiki", ["template", "model"])
def test_a_paid_embedder_and_model_are_not_called(world, monkeypatch, wiki) -> None:  # noqa: F811
    repo, embedder, calls = world
    monkeypatch.setenv("OPENAI_API_KEY", "unused")
    mode = ("--provider", "mock") if wiki == "model" else ("--index-only",)
    result = _run(repo, "init", *mode, "--embedder", "openai", *INIT)
    assert result.exit_code == 0, result.output
    head = _change(repo)
    vectors = _vectors(repo)
    embedder.requests = 0
    calls.clear()

    _, output = _doctor(repo, "--repair")
    assert "wait for the next `repowise update`" in output
    assert (embedder.requests, calls) == (0, [])
    assert load_state(repo)["last_sync_commit"] == head
    kept = _vectors(repo)
    assert kept == {page_id: vectors[page_id] for page_id in kept}
    assert "file_page:pkg/alpha.py" in _stale(repo)

    docs = ("--docs", "--provider", "mock", "--yes") if wiki == "model" else ()
    _update(repo, *docs)
    assert "file_page:pkg/alpha.py" not in _stale(repo)
    assert "file_page:pkg/delta.py" in _vectors(repo)


def test_a_failed_update_is_said_and_the_other_repairs_still_run(world, monkeypatch) -> None:  # noqa: F811
    from repowise.cli.commands.doctor_cmd import _repair

    repo, _embedder, _calls = world
    assert _run(repo, "init", "--index-only", *INIT).exit_code == 0
    base = load_state(repo)["last_sync_commit"]
    _change(repo)
    config = repo / ".repowise" / "config.yaml"
    config.write_text(config.read_text(encoding="utf-8") + "\nmax_file_pages: nope\n", "utf-8")
    reread = []
    monkeypatch.setattr(_repair, "_report_store_repair", lambda ctx, **_k: reread.append(ctx))

    def broken(*_a, **_k):
        raise RuntimeError("disk [full]")

    monkeypatch.setattr(command, "_persist_index_only", broken)
    code, output = _doctor(repo, "--repair")
    assert code == 1
    assert "The update did not finish: disk [full]" in output
    assert reread
    assert load_state(repo)["last_sync_commit"] == base
    assert read_update_lock(repo) is None


def test_stores_that_cannot_be_compared_after_the_update_fail(world, monkeypatch) -> None:  # noqa: F811
    from repowise.cli.commands.doctor_cmd import _repair
    from repowise.cli.commands.doctor_cmd._checks import stores

    repo, _embedder, _calls = world
    assert _run(repo, "init", "--index-only", *INIT).exit_code == 0
    head = _change(repo)
    update_index = _repair._update_index

    async def unreadable(*_a):
        raise OSError("page [7] is torn")

    def then_unreadable(ctx):
        monkeypatch.setattr(stores, "_reconcile", unreadable)
        return update_index(ctx)

    monkeypatch.setattr(_repair, "_update_index", then_unreadable)
    code, output = _doctor(repo, "--repair")
    assert code == 1
    assert "Store repair skipped: OSError: page [7] is torn" in output
    assert load_state(repo)["last_sync_commit"] == head


def test_a_commit_made_during_the_repair_is_indexed_too(world, monkeypatch) -> None:  # noqa: F811
    from repowise.cli.helpers import write_update_pending

    repo, _embedder, _calls = world
    assert _run(repo, "init", "--index-only", *INIT).exit_code == 0
    _change(repo)
    persist = command._persist_index_only
    later = []

    def commit_meanwhile(run, *args):
        if not later:
            (repo / "pkg" / "late.py").write_text("def late():\n    return 5\n", "utf-8")
            _git(repo, "add", "pkg")
            _git(repo, "commit", "-qm", "late")
            later.append(_git(repo, "rev-parse", "HEAD"))
            write_update_pending(repo, later[0])  # what the turned-away hook leaves
        return persist(run, *args)

    monkeypatch.setattr(command, "_persist_index_only", commit_meanwhile)
    _doctor(repo, "--repair")
    assert load_state(repo)["last_sync_commit"] == later[0]
    assert "late" in _symbols(repo)


def test_a_held_lock_leaves_the_index_to_its_holder(world) -> None:  # noqa: F811
    repo, _embedder, _calls = world
    assert _run(repo, "init", "--index-only", *INIT).exit_code == 0
    base = load_state(repo)["last_sync_commit"]
    _change(repo)
    release_update_lock(repo)
    lock = update_lock_path(repo)
    held = {"pid": 1, "holder": "another-machine", "started_at": 4102444800, "target_commit": "x"}
    assert held["holder"] != holder_id()
    lock.write_text(json.dumps(held), encoding="utf-8")
    from click.testing import CliRunner

    from repowise.cli.main import cli

    result = CliRunner().invoke(cli, ["doctor", str(repo), "--no-workspace", "--repair"])
    assert result.exit_code == 1
    assert "Not updated: another repowise run is writing" in " ".join(result.output.split())
    assert load_state(repo)["last_sync_commit"] == base
    assert lock.is_file()


def test_json_stays_read_only(world) -> None:  # noqa: F811
    repo, _embedder, _calls = world
    assert _run(repo, "init", "--index-only", *INIT).exit_code == 0
    base = load_state(repo)["last_sync_commit"]
    _change(repo)
    result = _run(repo, "doctor", "--no-workspace", "--format", "json")
    row = next(c for c in json.loads(result.stdout)["checks"] if c["id"] == "index-freshness")
    assert (row["level"], row["fix"]) == ("warn", "repowise update")
    assert load_state(repo)["last_sync_commit"] == base


def test_one_failing_workspace_repo_does_not_stop_the_next(world, tmp_path, monkeypatch) -> None:  # noqa: F811
    from repowise.core.workspace import RepoEntry, WorkspaceConfig

    repo, _embedder, _calls = world
    assert _run(repo, "init", "--index-only", *INIT).exit_code == 0
    # Moved, not copied from the outside: update adopts the store at its new path.
    root = tmp_path / "ws"
    for alias in ("one", "two"):
        shutil.copytree(repo, root / alias)
    WorkspaceConfig(
        version=1,
        repos=[RepoEntry(path=alias, alias=alias) for alias in ("one", "two")],
        default_repo="one",
    ).save(root)
    heads = {alias: _change(root / alias) for alias in ("one", "two")}
    persist = command._persist_index_only

    def broken(run, *args):
        if run.repo_path.name == "one":
            raise RuntimeError("no space")
        return persist(run, *args)

    monkeypatch.setattr(command, "_persist_index_only", broken)
    result = _run(root, "doctor", "--workspace", "--repair")
    assert result.exit_code == 1
    assert "no space" in result.output
    assert load_state(root / "one")["last_sync_commit"] != heads["one"]
    assert load_state(root / "two")["last_sync_commit"] == heads["two"]
