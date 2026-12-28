"""The update lock across containers and machines that share a volume.

A pid is checked only where it means something: a holder in another pid
namespace or on another machine is alive while it keeps touching the lock.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core import update_lock as ul

OTHER = "another-boot:pid:[4026532999]"


def _lock(repo: Path) -> Path:
    return repo / ".repowise" / ".update.lock"


def _write(repo: Path, *, holder: str | None, pid: int, touched_ago: float = 0.0) -> Path:
    path = _lock(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"pid": pid, "pid_create_token": "t", "target_commit": "c", "started_at": time.time()}
    if holder is not None:
        payload["holder"] = holder
    path.write_text(json.dumps(payload), encoding="utf-8")
    when = time.time() - touched_ago
    os.utime(path, (when, when))
    return path


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait(timeout=30)
    return proc.pid


def test_a_lock_names_where_its_pid_can_be_checked(tmp_path: Path) -> None:
    assert ul.try_acquire_update_lock(tmp_path, "c") is None
    assert json.loads(_lock(tmp_path).read_text(encoding="utf-8"))["holder"] == ul.holder_id()
    ul.release_update_lock(tmp_path)


def test_a_holder_elsewhere_with_this_processes_pid_keeps_its_lock(tmp_path: Path) -> None:
    # Every container numbers its first processes alike, so the pid can collide.
    path = _write(tmp_path, holder=OTHER, pid=os.getpid())
    owner = ul.try_acquire_update_lock(tmp_path, "c")
    assert owner is not None and owner["holder"] == OTHER
    with ul.holding_update_lock(tmp_path) as mine:
        assert mine is False
    ul.release_own_update_lock(tmp_path)
    ul.release_update_lock(tmp_path)
    assert path.exists()


def test_advice_on_a_stuck_holder_elsewhere_names_no_local_process() -> None:
    old = time.time() - ul.UPDATE_LOCK_SUSPECT_AFTER_SECONDS - 60
    line = ul.describe_stuck_lock({"pid": 7, "holder": OTHER, "started_at": old})
    assert line is not None and "pid 7 in another container or on another machine" in line
    mine = ul.describe_stuck_lock({"pid": 7, "holder": ul.holder_id(), "started_at": old})
    assert mine is not None and "pid 7 is stuck" in mine


def test_a_holder_elsewhere_that_stopped_touching_its_lock_is_gone(tmp_path: Path) -> None:
    _write(tmp_path, holder=OTHER, pid=os.getpid(), touched_ago=ul.FOREIGN_LOCK_EXPIRY_SECONDS + 5)
    assert ul.read_update_lock(tmp_path) is None
    assert ul.try_acquire_update_lock(tmp_path, "c") is None
    assert json.loads(_lock(tmp_path).read_text(encoding="utf-8"))["holder"] == ul.holder_id()
    ul.release_update_lock(tmp_path)


def test_a_dead_holder_on_this_machine_is_seen_at_once(tmp_path: Path) -> None:
    _write(tmp_path, holder=ul.holder_id(), pid=_dead_pid())
    assert ul.try_acquire_update_lock(tmp_path, "c") is None
    ul.release_update_lock(tmp_path)


def test_a_lock_without_a_holder_is_judged_by_its_pid(tmp_path: Path) -> None:
    _write(tmp_path, holder=None, pid=_dead_pid(), touched_ago=0)
    assert ul.read_update_lock(tmp_path) is None


def test_the_holder_touches_its_lock_until_it_lets_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The test lets each beat run, so none is halfway through when the lock changes hands.
    others = set(threading.enumerate())
    asleep, wake = threading.Semaphore(0), threading.Semaphore(0)
    waits: list[float] = []

    def sleep(seconds: float) -> None:
        if threading.current_thread() in others:
            time.sleep(seconds)
            return
        waits.append(seconds)
        asleep.release()
        wake.acquire()

    monkeypatch.setattr(ul, "time", SimpleNamespace(time=time.time, sleep=sleep))
    assert ul.try_acquire_update_lock(tmp_path, "c") is None
    assert asleep.acquire(timeout=10)
    [heartbeat] = set(threading.enumerate()) - others
    path = _lock(tmp_path)
    for _ in range(2):
        os.utime(path, (1.0, 1.0))
        wake.release()
        assert asleep.acquire(timeout=10)
        assert path.stat().st_mtime > time.time() - 60
    assert set(waits) == {ul.LOCK_HEARTBEAT_SECONDS}
    # Another run's lock at the same path is never touched by this one.
    ul.release_update_lock(tmp_path)
    other = _write(tmp_path, holder=OTHER, pid=1, touched_ago=1000)
    wake.release()
    heartbeat.join(timeout=10)
    assert not heartbeat.is_alive()
    assert other.stat().st_mtime < time.time() - 900
