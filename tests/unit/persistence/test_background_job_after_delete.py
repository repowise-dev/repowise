"""A detached job ends with its index: a deleted ``.repowise`` stays deleted, and ``uninstall`` stops the job first."""

from __future__ import annotations

import errno
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import repowise.core.pipeline.commit_health_drain as drain_mod
from repowise.core import background_jobs
from repowise.core.background_jobs import index_present, may_run, stop_background_jobs
from repowise.core.changes import summary_job
from repowise.core.update_lock import (
    background_job_running,
    release_commit_health_lock,
    release_update_lock,
    try_acquire_change_summary_lock,
    try_acquire_commit_health_lock,
    try_acquire_drain_queue,
    try_acquire_update_lock,
)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "wiki.db").touch()
    return tmp_path


def _start(code: str, repo: Path) -> subprocess.Popen:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    job = subprocess.Popen([sys.executable, "-c", code, str(repo)], env=env)
    # Collected when it ends, as ``spawn_detached`` does: a zombie reads as alive on macOS.
    threading.Thread(target=job.wait, daemon=True).start()
    return job


def _until(check, seconds: float = 30.0) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


def _delete_index(repo: Path) -> None:
    """Delete the folder as a user would, again if the job wrote a file into it meanwhile."""

    def deleted() -> bool:
        try:
            shutil.rmtree(repo / ".repowise")
        except OSError:
            return False
        return True

    _until(deleted)


#: Each job, held in the middle of its work.
_JOBS = {
    "drain": """
import asyncio, sys
import repowise.core.pipeline.commit_health_drain as job
async def busy(*_a, **_k):
    await asyncio.sleep(120)
job._drain_store = busy
sys.exit(job.main([sys.argv[1], "rid"]))
""",
    "summaries": """
import asyncio, sys
import repowise.core.changes.summary_job as job
async def busy(*_a, **_k):
    await asyncio.sleep(120)
job._run = busy
sys.exit(job.main([sys.argv[1], "rid"]))
""",
}


@pytest.mark.parametrize("name", list(_JOBS))
def test_a_job_ends_when_its_index_is_deleted(repo: Path, name: str) -> None:
    job = _start(_JOBS[name], repo)
    try:
        _until(lambda: background_job_running(repo))
        _delete_index(repo)
        assert job.wait(timeout=15) == 0
        assert not (repo / ".repowise").exists()
    finally:
        job.kill()
        job.wait()


def test_a_drain_waiting_for_an_update_ends_when_the_index_is_deleted(repo: Path) -> None:
    assert try_acquire_update_lock(repo, None) is None
    job = _start(_JOBS["drain"], repo)
    try:
        _until(lambda: background_job_running(repo))
        _delete_index(repo)
        assert job.wait(timeout=15) == 0
        assert not (repo / ".repowise").exists()
    finally:
        release_update_lock(repo)
        job.kill()
        job.wait()


@pytest.mark.parametrize("name", list(_JOBS))
def test_uninstall_stops_a_running_job_before_it_deletes(repo: Path, name: str) -> None:
    from repowise.cli.agent_targets.types import FileAction
    from repowise.cli.uninstall.inventory import Group, Item
    from repowise.cli.uninstall.runner import _remove_index

    item = Item(group=Group.INDEX, path=repo / ".repowise", label="index", exists=True)
    job = _start(_JOBS[name], repo)
    try:
        _until(lambda: background_job_running(repo))
        assert _remove_index(repo, item).action is FileAction.REMOVED
        assert job.wait(timeout=15) == 0
        assert not (repo / ".repowise").exists()
    finally:
        job.kill()
        job.wait()


@pytest.mark.parametrize("name", list(_JOBS))
def test_uninstall_deletes_again_when_a_job_was_still_starting(
    repo: Path, monkeypatch, name: str
) -> None:
    """The job took its lock after the wait and wrote it into the folder being deleted."""
    from repowise.cli.agent_targets.types import FileAction
    from repowise.cli.uninstall import runner
    from repowise.cli.uninstall.inventory import Group, Item

    jobs: list[subprocess.Popen] = []
    rmtree = shutil.rmtree

    def beaten_once(path: Path) -> None:
        if jobs:
            return rmtree(path)
        (repo / ".repowise" / background_jobs.STOP_FILENAME).unlink()
        jobs.append(_start(_JOBS[name], repo))
        _until(lambda: background_job_running(repo))
        raise OSError(errno.ENOTEMPTY, "Directory not empty")

    monkeypatch.setattr(runner.shutil, "rmtree", beaten_once)
    item = Item(group=Group.INDEX, path=repo / ".repowise", label="index", exists=True)
    try:
        assert runner._remove_index(repo, item).action is FileAction.REMOVED
        assert jobs[0].wait(timeout=15) == 0
        assert not (repo / ".repowise").exists()
    finally:
        for job in jobs:
            job.kill()
            job.wait()


def test_uninstall_keeps_the_whole_index_while_a_job_does_not_stop(repo: Path, monkeypatch) -> None:
    """A job an older version started does not read the mark."""
    from repowise.cli.agent_targets.types import FileAction
    from repowise.cli.uninstall import runner
    from repowise.cli.uninstall.inventory import Group, Item

    monkeypatch.setattr(background_jobs, "stop_background_jobs", lambda _p: False)
    result = runner._remove_index(
        repo, Item(group=Group.INDEX, path=repo / ".repowise", label="index", exists=True)
    )
    assert result.action is FileAction.KEPT
    assert "background job" in (result.reason or "")
    assert index_present(repo)


def test_waiting_for_a_job_is_bounded(repo: Path) -> None:
    assert try_acquire_commit_health_lock(repo) is None  # held by this process, which never stops
    try:
        assert stop_background_jobs(repo, timeout=0.3) is False
    finally:
        release_commit_health_lock(repo)
    assert may_run(repo)  # the request is taken back with the refusal
    assert stop_background_jobs(repo, timeout=0.3) is True


def test_a_job_that_starts_after_the_request_leaves_at_once(repo: Path) -> None:
    assert stop_background_jobs(repo)
    assert drain_mod.main([str(repo), "rid"]) == 0
    assert summary_job.main([str(repo), "rid"]) == 0
    # One left behind by a killed uninstall does not stop jobs for good.
    old = time.time() - background_jobs.STOP_VALID_SECONDS - 1
    os.utime(repo / ".repowise" / background_jobs.STOP_FILENAME, (old, old))
    assert may_run(repo)


@pytest.mark.parametrize("main", [drain_mod.main, summary_job.main])
def test_a_job_started_after_the_delete_creates_nothing(tmp_path: Path, monkeypatch, main) -> None:
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)
    assert main([str(tmp_path), "rid"]) == 0
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "acquire",
    [try_acquire_commit_health_lock, try_acquire_drain_queue, try_acquire_change_summary_lock],
)
def test_a_background_lock_never_makes_the_folder(tmp_path: Path, acquire) -> None:
    acquire(tmp_path)
    assert not (tmp_path / ".repowise").exists()


async def test_opening_the_store_never_brings_the_folder_back(tmp_path: Path, monkeypatch) -> None:
    """The delete lands between a job's check and its next look at the store."""
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)
    with pytest.raises(Exception, match="unable to open database file"):
        await drain_mod._drain_store(tmp_path, "rid")
    assert not (tmp_path / ".repowise").exists()


def test_saving_a_comparison_never_brings_the_folder_back(tmp_path: Path) -> None:
    from repowise.core.analysis.change_health.analyzer import AnalysisCaches

    index = tmp_path / ".repowise"
    index.mkdir()
    caches = AnalysisCaches.open(index / "change_health")
    index.rmdir()
    caches.save()
    assert not index.exists()
