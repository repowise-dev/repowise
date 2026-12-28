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

from repowise.core.update_lock import (
    ask_background_jobs_to_stop,
    background_job_running,
    release_own_background_locks,
    told_to_stop,
)

#: How often a job looks whether it should end.
WATCH_SECONDS = 0.5

#: How long :func:`stop_background_jobs` waits. A job of this version ends
#: within a second or two; one an older version started does not read the mark.
STOP_WAIT_SECONDS = 20.0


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
        while index_present(repo_path) and not told_to_stop(repo_path):
            if done.wait(WATCH_SECONDS):
                return
        if not done.is_set():
            release_own_background_locks(repo_path)
            os._exit(0)

    threading.Thread(target=watch, name="repowise-index-watch", daemon=True).start()
    try:
        yield
    finally:
        done.set()


def stop_background_jobs(repo_path: Path, timeout: float = STOP_WAIT_SECONDS) -> bool:
    """Ask this repo's background jobs to end and wait for them; ``False`` if one still runs."""
    deadline = time.monotonic() + timeout
    while background_job_running(repo_path):
        if time.monotonic() >= deadline:
            return False
        # Each time round: a drain may take its next lock after the first ask.
        ask_background_jobs_to_stop(repo_path)
        time.sleep(0.1)
    return True
