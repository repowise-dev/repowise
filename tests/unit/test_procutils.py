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
import time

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


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="read from /proc")
def test_pid_alive_reads_an_uncollected_child_as_dead() -> None:
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        deadline = time.monotonic() + 30
        while pid_alive(child.pid) is not False:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        os.kill(child.pid, 0)  # still in the process table: a zombie, not gone
    finally:
        child.wait(timeout=30)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps no zombies")
def test_a_detached_child_is_collected_when_it_ends(tmp_path) -> None:
    from repowise.core.spawn import spawn_detached

    out = tmp_path / "pid"
    code = "import os, sys; open(sys.argv[1], 'w').write(f'{os.getpid()} ')"
    spawn_detached([sys.executable, "-c", code, str(out)], str(tmp_path))
    deadline = time.monotonic() + 30
    while not (out.exists() and out.read_text().endswith(" ")):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    pid = int(out.read_text())
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        assert time.monotonic() < deadline
        time.sleep(0.05)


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

    V2 = ("", "memory.max", "memory.current", "inactive_file")
    V1 = ("memory", "memory.limit_in_bytes", "memory.usage_in_bytes", "total_inactive_file")

    @staticmethod
    def _group(folder, layout, limit, used):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / layout[1]).write_text(f"{limit}\n")
        (folder / layout[2]).write_text(f"{used}\n")

    @pytest.mark.parametrize("layout", [V2, V1], ids=["v2", "v1"])
    def test_a_container_limit_less_its_use(self, tmp_path, layout):
        group = tmp_path / layout[0]
        none = tmp_path / "none"
        self._group(group, layout, 1000, 700)
        assert procutils._container_memory_left(tmp_path, none) == 300
        (group / "memory.stat").write_text(f"anon 5\n{layout[3]} 200\n")
        assert procutils._container_memory_left(tmp_path, none) == 500
        self._group(group, layout, 1000, 1100)
        (group / "memory.stat").unlink()
        assert procutils._container_memory_left(tmp_path, none) == 0

    @pytest.mark.parametrize(
        ("layout", "limit"), [(V2, "max"), (V1, 9223372036854771712)], ids=["v2", "v1"]
    )
    def test_no_limit_is_unknown(self, tmp_path, layout, limit):
        self._group(tmp_path / layout[0], layout, limit, 700)
        assert procutils._container_memory_left(tmp_path, tmp_path / "none") is None

    @pytest.mark.parametrize(
        ("layout", "line"), [(V2, "0::/jobs/a"), (V1, "4:cpu,memory:/jobs/a")], ids=["v2", "v1"]
    )
    def test_the_tightest_group_above_the_process_counts(self, tmp_path, layout, line):
        mount = tmp_path / layout[0]
        membership = tmp_path / "self"
        membership.write_text(f"9:pids:/other\n{line}\n")
        self._group(mount / "jobs" / "a", layout, 1000, 100)
        assert procutils._container_memory_left(tmp_path, membership) == 900
        self._group(mount / "jobs", layout, 2000, 1950)
        assert procutils._container_memory_left(tmp_path, membership) == 50

    def test_a_group_the_container_cannot_see_leaves_its_own_mount(self, tmp_path):
        membership = tmp_path / "self"
        mount = tmp_path / "mount"
        self._group(mount, self.V2, 1000, 700)
        self._group(tmp_path / "other", self.V2, 1000, 999)
        for path in ("/docker/0123", "/../other"):
            membership.write_text(f"0::{path}\n")
            assert procutils._container_memory_left(mount, membership) == 300

    def test_a_file_that_cannot_be_read_is_unknown(self, tmp_path):
        none = tmp_path / "none"
        (tmp_path / "memory.max").write_text("1000")
        (tmp_path / "memory.current").mkdir()  # opening it fails for every user, root too
        assert procutils._container_memory_left(tmp_path, none) is None
        assert procutils._proc_mem_available(tmp_path / "memory.current") is None
        assert procutils._container_memory_left(none, none) is None

    def test_unreadable_statistics_leave_the_cache_as_used(self, tmp_path):
        self._group(tmp_path, self.V2, 1000, 700)
        (tmp_path / "memory.stat").mkdir()
        assert procutils._container_memory_left(tmp_path, tmp_path / "none") == 300

    @pytest.mark.skipif(os.name == "nt", reason="Windows asks the kernel directly")
    @pytest.mark.parametrize(
        ("machine", "container", "expected"),
        [(900, 300, 300), (300, 900, 300), (900, None, 900), (None, 300, 300)],
    )
    def test_the_smaller_one_counts(self, monkeypatch, machine, container, expected):
        monkeypatch.setattr(procutils, "_proc_mem_available", lambda: machine)
        monkeypatch.setattr(procutils, "_container_memory_left", lambda: container)
        assert procutils.available_memory_bytes() == expected
