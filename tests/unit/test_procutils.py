"""Tests for repowise.core.procutils — cross-platform process probes.

These run real probes against the test process itself and short-lived
child processes, so they exercise the platform-specific code path of
whatever OS the suite runs on (kernel32 on Windows, /proc on Linux,
``ps`` on macOS).
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from repowise.core import procutils
from repowise.core.procutils import (
    ancestor_chain,
    parent_pid,
    pid_alive,
    process_create_token,
    process_name,
)


def _spawn_and_reap() -> int:
    """Run a trivial child to completion and return its (now dead) PID."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait(timeout=30)
    return proc.pid


# ---------------------------------------------------------------------------
# pid_alive
# ---------------------------------------------------------------------------


def test_pid_alive_self() -> None:
    assert pid_alive(os.getpid()) is True


def test_pid_alive_dead_child() -> None:
    dead_pid = _spawn_and_reap()
    assert pid_alive(dead_pid) is False


def test_pid_alive_rejects_garbage() -> None:
    assert pid_alive(0) is None
    assert pid_alive(-5) is None
    assert pid_alive("123") is None  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# process_create_token
# ---------------------------------------------------------------------------


def test_create_token_self_is_stable() -> None:
    first = process_create_token(os.getpid())
    second = process_create_token(os.getpid())
    assert first is not None
    assert first == second


def test_create_token_dead_pid_is_none_or_differs_from_live() -> None:
    """A dead PID must never return the same token as a live process.

    (On most platforms it returns None; a racy PID reuse would return a
    *different* token — both are acceptable, equality would be a bug.)
    """
    dead_pid = _spawn_and_reap()
    token = process_create_token(dead_pid)
    assert token is None or token != process_create_token(os.getpid())


def test_create_token_distinguishes_processes() -> None:
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        child_token = process_create_token(proc.pid)
        own_token = process_create_token(os.getpid())
        assert child_token is not None
        assert child_token != own_token
    finally:
        proc.kill()
        proc.wait(timeout=30)


# ---------------------------------------------------------------------------
# parent_pid / process_name / ancestor_chain
# ---------------------------------------------------------------------------


def test_parent_pid_of_child_is_us() -> None:
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert parent_pid(proc.pid) == os.getpid()
    finally:
        proc.kill()
        proc.wait(timeout=30)


def test_process_name_of_child_is_python() -> None:
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        name = process_name(proc.pid)
        assert name is not None
        assert "python" in name.lower()
    finally:
        proc.kill()
        proc.wait(timeout=30)


def test_ancestor_chain_starts_at_parent() -> None:
    if os.getppid() <= 1:
        pytest.skip("test process has no live parent to walk")
    chain = ancestor_chain()
    assert chain, "expected at least one resolvable ancestor"
    assert chain[0].pid == os.getppid()
    # Every entry carries a usable identity for the watchdog.
    for info in chain:
        assert info.pid > 1


def test_ancestor_chain_excludes_self_and_has_no_duplicates() -> None:
    chain = ancestor_chain()
    pids = [info.pid for info in chain]
    assert os.getpid() not in pids
    assert len(pids) == len(set(pids))


class TestAvailableMemory:
    """Linux counts what it can free, and a container counts its own limit."""

    def test_page_cache_counts_as_available(self, tmp_path):
        meminfo = tmp_path / "meminfo"
        meminfo.write_text("MemTotal: 16000 kB\nMemFree: 100 kB\nMemAvailable: 9000 kB\n")
        assert procutils._proc_mem_available(meminfo) == 9000 * 1024
        assert procutils._proc_mem_available(tmp_path / "none") is None

    @pytest.mark.parametrize(
        ("folder", "names", "cache_key"),
        [
            ("", ("memory.max", "memory.current"), "inactive_file"),
            (
                "memory",
                ("memory.limit_in_bytes", "memory.usage_in_bytes"),
                "total_inactive_file",
            ),
        ],
        ids=["v2", "v1"],
    )
    def test_a_container_limit_less_its_use(self, tmp_path, folder, names, cache_key):
        group = tmp_path / folder
        group.mkdir(exist_ok=True)
        (group / names[0]).write_text("1000\n")
        (group / names[1]).write_text("700\n")
        assert procutils._container_memory_left(tmp_path) == 300
        (group / "memory.stat").write_text(f"anon 5\n{cache_key} 200\n")
        assert procutils._container_memory_left(tmp_path) == 500

    @pytest.mark.parametrize("limit", ["max", str(9223372036854771712)])
    def test_no_limit_is_unknown(self, tmp_path, limit):
        (tmp_path / "memory.max").write_text(limit)
        (tmp_path / "memory.current").write_text("700")
        assert procutils._container_memory_left(tmp_path) is None
        assert procutils._container_memory_left(tmp_path / "none") is None

    def test_a_file_that_cannot_be_read_is_unknown(self, tmp_path):
        (tmp_path / "memory.max").write_text("1000")
        (tmp_path / "memory.current").mkdir()  # opening it fails for every user, root too
        assert procutils._container_memory_left(tmp_path) is None
        assert procutils._proc_mem_available(tmp_path / "memory.current") is None

    def test_unreadable_statistics_leave_the_cache_as_used(self, tmp_path):
        (tmp_path / "memory.max").write_text("1000")
        (tmp_path / "memory.current").write_text("700")
        (tmp_path / "memory.stat").mkdir()
        assert procutils._container_memory_left(tmp_path) == 300

    @pytest.mark.skipif(os.name == "nt", reason="Windows asks the kernel directly")
    def test_the_smaller_one_counts(self, monkeypatch):
        monkeypatch.setattr(procutils, "_proc_mem_available", lambda: 900)
        monkeypatch.setattr(procutils, "_container_memory_left", lambda: 300)
        assert procutils.available_memory_bytes() == 300
