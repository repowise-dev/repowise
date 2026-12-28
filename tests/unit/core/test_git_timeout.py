"""A git run under a timeout is asked to stop before it is killed.

Git removes ``.git/index.lock`` when it gets SIGTERM; SIGKILL, which
``subprocess.run`` sends on a timeout, leaves the empty lock and every later
``git add`` fails with exit 128.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

from repowise.core.git_timeout import run_git_bounded


def test_a_finished_run_reads_like_subprocess_run():
    code = "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"
    out = run_git_bounded([sys.executable, "-c", code], timeout=30, text=True)
    assert (out.returncode, out.stdout.strip(), out.stderr.strip()) == (3, "out", "err")

    echoed = run_git_bounded(
        [sys.executable, "-c", "import sys; print(sys.stdin.read())"], timeout=30, input=b"in"
    )
    assert echoed.stdout.strip() == b"in"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no SIGTERM to clean up on")
def test_a_timeout_stops_the_process_before_it_kills_it(tmp_path):
    marker = tmp_path / "stopped"
    # Stands in for git: removes its "lock" when asked to stop, as git does.
    child = (
        "import signal, sys, time\n"
        "def stop(*_):\n"
        f"    open({str(marker)!r}, 'w').close()\n"
        "    sys.exit(143)\n"
        "signal.signal(signal.SIGTERM, stop)\n"
        "print('ready', flush=True)\n"
        "time.sleep(60)\n"
    )
    with pytest.raises(subprocess.TimeoutExpired):
        # Room for interpreter start-up before the handler is in place.
        run_git_bounded([sys.executable, "-c", child], timeout=5)
    assert marker.exists()


def test_the_mcp_dirty_paths_probe_runs_through_it(tmp_path, monkeypatch):
    from repowise.server.mcp_server import _meta

    (tmp_path / ".git").mkdir()
    calls: list[list[str]] = []

    def spy(cmd, **_kw):
        calls.append(cmd)
        raise subprocess.TimeoutExpired(cmd, 0.5)

    monkeypatch.setattr("repowise.core.git_timeout.run_git_bounded", spy)
    monkeypatch.setattr(_meta, "_dirty_paths_cache", {})
    assert _meta._working_tree_dirty_paths(str(tmp_path)) is None
    assert calls and "status" in calls[0]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no SIGTERM to ignore")
def test_a_process_that_ignores_the_stop_is_killed(tmp_path):
    child = "import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\ntime.sleep(60)\n"
    with pytest.raises(subprocess.TimeoutExpired):
        run_git_bounded([sys.executable, "-c", child], timeout=5)


def test_a_status_with_no_optional_locks_never_writes_the_index(tmp_path):
    import os
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not installed")
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)

    git("init", "-q")
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    git("add", "a.py")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    # Same content, older mtime: a status refreshes the stat cache, and writes
    # it back under the index lock unless told not to.
    os.utime(repo / "a.py", (1_600_000_000, 1_600_000_000))
    index = repo / ".git" / "index"
    before = index.read_bytes()
    git("--no-optional-locks", "status", "--porcelain")
    assert index.read_bytes() == before
    git("status", "--porcelain")
    assert index.read_bytes() != before
