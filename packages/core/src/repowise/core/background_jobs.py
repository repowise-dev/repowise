"""When a detached job ends early: its index is gone, or ``uninstall`` asks it to.

The commit-health drain and the change summaries outlive the command that
started them, so the index can be deleted under them. They must never bring the
folder back, and ``uninstall`` must be able to end them before it deletes.
"""

from __future__ import annotations

import contextlib
import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from repowise.core.update_lock import background_job_running

#: Written by :func:`stop_background_jobs`, read by every job of the repo.
STOP_FILENAME = ".stop_background_jobs"

#: How long the request stands. One left by a killed ``uninstall`` must not
#: keep later jobs from running.
STOP_VALID_SECONDS = 60.0

#: How often a job looks whether it should end.
WATCH_SECONDS = 0.5

#: How long :func:`stop_background_jobs` waits. A job of this version ends
#: within a second or two; one an older version started does not read the mark.
STOP_WAIT_SECONDS = 20.0


def _stop_path(repo_path: Path) -> Path:
    return Path(repo_path) / ".repowise" / STOP_FILENAME


def _told_to_stop(repo_path: Path) -> bool:
    try:
        return time.time() - _stop_path(repo_path).stat().st_mtime < STOP_VALID_SECONDS
    except OSError:
        return False


def may_run(repo_path: Path) -> bool:
    """Whether a background job may work on this repo's index, asked before and during it."""
    return index_present(repo_path) and not _told_to_stop(repo_path)


def index_present(repo_path: Path) -> bool:
    """Whether the index a job was started for is still there.

    The folder counts too: under a configured database the store always exists.
    """
    from repowise.core.persistence.database import has_db_store

    return (Path(repo_path) / ".repowise").is_dir() and has_db_store(repo_path)


@contextlib.contextmanager
def ending_with_index(repo_path: Path) -> Iterator[None]:
    """While the block runs, exit this process once its index is gone or it is told to stop.

    For a detached job only. Every row and reply it keeps lands in its own
    transaction, so the exit loses the work in flight and nothing else.
    """

    done = threading.Event()

    def watch() -> None:
        while may_run(repo_path):
            if done.wait(WATCH_SECONDS):
                return
        if not done.is_set():
            # The locks stay: a dead owner reads as free, and until this process
            # is gone it may still hold files of the index open.
            os._exit(0)

    threading.Thread(target=watch, name="repowise-index-watch", daemon=True).start()
    try:
        yield
    finally:
        done.set()


def stop_background_jobs(repo_path: Path, timeout: float = STOP_WAIT_SECONDS) -> bool:
    """Ask this repo's background jobs to end and wait for them; ``False`` if one still runs.

    On ``True`` the request stands, so a job that starts now ends at once: the
    caller deletes the index, and the request with it.
    """
    stop = _stop_path(repo_path)
    with contextlib.suppress(OSError):
        stop.touch()
    deadline = time.monotonic() + timeout
    while background_job_running(repo_path):
        if time.monotonic() >= deadline:
            allow_background_jobs(repo_path)
            return False
        time.sleep(0.1)
    return True


def allow_background_jobs(repo_path: Path) -> None:
    """Take the request back, for a caller that did not delete the index."""
    with contextlib.suppress(OSError):
        _stop_path(repo_path).unlink(missing_ok=True)
