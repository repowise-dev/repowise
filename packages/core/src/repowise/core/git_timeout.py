"""Run git under a timeout without leaving ``.git/index.lock`` behind.

``git status`` (and ``git diff`` against the working tree) refreshes the
index's stat cache and writes it back under ``.git/index.lock``. On a timeout
``subprocess.run`` kills git with SIGKILL, and git killed while it holds that
lock leaves the empty lock file: every later ``git add``, ``checkout`` or
``commit`` in the repository then fails with "Unable to create
'.git/index.lock': File exists" until someone deletes it. The first status
after a fresh clone or container start re-reads every file, so it is the one
most likely to run past a short timeout (an MCP tool's dirty-paths probe
allows 0.5 s).

Git removes its lock files when it is asked to stop (SIGTERM), so a timeout
here terminates first and kills only a git that has not exited after
:data:`STOP_GRACE_S`. Measured on Linux, killing ``git status`` at times
across its run: SIGKILL left a stale lock in 6 of 38 runs, SIGTERM in 0 of 40.
On Windows terminating and killing are the same call, which is why the
``git status`` callers also pass ``--no-optional-locks``: that status never
takes the lock at all. ``git diff`` refreshes the index under its lock with no
such switch, so for it the stop before the kill is the guard.
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from typing import Any

#: How long a git asked to stop may take to remove its locks before it is killed.
STOP_GRACE_S = 1.0


def run_git_bounded(
    cmd: Sequence[str], *, timeout: float | None, input: Any = None, **popen: Any
) -> subprocess.CompletedProcess:
    """``subprocess.run(cmd, capture_output=True, timeout=timeout, ...)`` for git,
    except that a timeout terminates git before it kills it. Raises
    ``subprocess.TimeoutExpired`` on a timeout, as ``subprocess.run`` does."""
    popen.setdefault("stdout", subprocess.PIPE)
    popen.setdefault("stderr", subprocess.PIPE)
    if input is not None:
        popen["stdin"] = subprocess.PIPE
    with subprocess.Popen(list(cmd), **popen) as proc:
        try:
            out, err = proc.communicate(input, timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=STOP_GRACE_S)
            except subprocess.TimeoutExpired:
                proc.kill()
                # wait, not communicate: a grandchild holding the pipes open
                # must not hold the caller too (as subprocess.run does on POSIX).
                proc.wait()
            raise
        except BaseException:
            proc.kill()
            raise
    return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)
