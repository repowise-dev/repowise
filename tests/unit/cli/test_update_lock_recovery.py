from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from repowise.core import update_lock as locks


@pytest.fixture(params=["repo", "workspace"])
def update_guard(request, tmp_path):
    if request.param == "workspace":
        return (
            locks.workspace_update_lock_path(tmp_path),
            lambda: locks.update_workspace_lock(tmp_path),
            lambda: locks.release_workspace_lock(tmp_path),
        )
    return (
        locks.update_lock_path(tmp_path),
        lambda: locks.try_acquire_update_lock(tmp_path, "HEAD"),
        lambda: locks.release_update_lock(tmp_path),
    )


def _abandon(path: Path) -> None:
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(timeout=30)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"pid": child.pid, "started_at": time.time()}), encoding="utf-8")


def test_delayed_recovery_cannot_unlink_the_winner(update_guard, monkeypatch):
    path, acquire, release = update_guard
    _abandon(path)
    observed = Event()
    resume = Event()
    read = locks._read_lock_at

    def pause_after_stale_read(current):
        owner = read(current)
        if current == path and owner is None and not observed.is_set():
            observed.set()
            assert resume.wait(10)
        return owner

    monkeypatch.setattr(locks, "_read_lock_at", pause_after_stale_read)
    with ThreadPoolExecutor(max_workers=1) as pool:
        contender = pool.submit(acquire)
        try:
            assert observed.wait(10)
            assert acquire() is None
            winner = read(path)
            assert winner and winner["pid"] == os.getpid()
        finally:
            resume.set()
        assert contender.result(timeout=10) == winner
    assert read(path) == winner
    release()
    assert not path.exists()
    assert acquire() is None
    release()


def test_release_preserves_the_lock_of_another_local_process(update_guard):
    path, acquire, release = update_guard
    assert acquire() is None
    owner = locks._read_lock_at(path)
    owner["pid"] = os.getppid()
    owner.pop("pid_create_token")
    path.write_text(json.dumps(owner), encoding="utf-8")
    release()
    assert locks._read_lock_at(path) == owner


def test_recovery_defers_while_another_worker_is_removing_the_dead_owner(update_guard, monkeypatch):
    path, acquire, release = update_guard
    _abandon(path)
    removing = Event()
    resume = Event()
    unlink = Path.unlink

    def pause_before_unlink(current, *args, **kwargs):
        if current == path and not removing.is_set():
            removing.set()
            assert resume.wait(10)
        return unlink(current, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", pause_before_unlink)
    with ThreadPoolExecutor(max_workers=1) as pool:
        recovering = pool.submit(acquire)
        try:
            assert removing.wait(10)
            assert acquire() is not None
        finally:
            resume.set()
        assert recovering.result(timeout=10) is None
    assert locks._read_lock_at(path)["pid"] == os.getpid()
    release()


def test_crash_in_recovery_does_not_block_the_next_update(update_guard):
    path, acquire, release = update_guard
    _abandon(path)
    script = """
import os
import sys
from pathlib import Path
from repowise.core import update_lock

def crash(*args, **kwargs):
    os._exit(17)

Path.unlink = crash
update_lock._try_acquire_lock_at(Path(sys.argv[1]), None)
"""
    child = subprocess.run([sys.executable, "-c", script, str(path)], timeout=30)
    assert child.returncode == 17
    assert acquire() is None
    assert locks._read_lock_at(path)["pid"] == os.getpid()
    release()


def test_inconclusive_pid_probe_preserves_an_old_lock(update_guard, monkeypatch):
    path, acquire, release = update_guard
    assert acquire() is None
    owner = locks._read_lock_at(path)
    owner["started_at"] -= locks.UPDATE_LOCK_STALE_AFTER_SECONDS + 60
    path.write_text(json.dumps(owner), encoding="utf-8")
    monkeypatch.setattr("repowise.core.procutils.pid_alive", lambda pid: None)

    assert locks._read_lock_at(path) == owner
    assert acquire() == owner
    assert not locks._remove_stale_lock(path)
    assert locks._read_lock_at(path) == owner
    release()


def test_delayed_release_succeeds_if_the_lock_is_already_gone(update_guard, caplog):
    path, acquire, release = update_guard
    assert acquire() is None
    owner = locks._read_payload(path)
    release()
    assert not path.exists()

    assert locks._release_with_retries(path, owner, (0,))
    assert str(path) not in caplog.text


def test_release_warns_and_preserves_an_unreadable_lock(update_guard, monkeypatch, caplog):
    path, acquire, release = update_guard
    assert acquire() is None
    original = path.read_bytes()

    def deny_read(current):
        raise PermissionError(current)

    with monkeypatch.context() as patch:
        patch.setattr(locks, "_read_payload", deny_read)
        release()

    assert f"Could not read {path} during release" in caplog.messages
    assert path.read_bytes() == original
    release()
    assert not path.exists()


def test_release_retries_when_the_guard_stays_busy(update_guard, monkeypatch, caplog):
    path, acquire, release = update_guard
    assert acquire() is None
    attempts = 0
    released = Event()
    remove = locks._remove_lock_at

    def busy_then_free(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts <= 3:
            raise BlockingIOError
        result = remove(*args, **kwargs)
        released.set()
        return result

    monkeypatch.setattr(locks, "_remove_lock_at", busy_then_free)
    release()
    assert str(path) in caplog.text
    assert released.wait(5)
    assert not path.exists()


def test_delayed_release_spares_a_new_run_in_the_same_process(update_guard, monkeypatch):
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    path, acquire, release = update_guard
    assert acquire() is None
    previous = locks._read_lock_at(path)
    release()
    assert acquire() is None
    current = locks._read_lock_at(path)
    assert current != previous
    assert locks._release_with_retries(path, previous, (0,))
    assert locks._read_lock_at(path) == current
    release()
