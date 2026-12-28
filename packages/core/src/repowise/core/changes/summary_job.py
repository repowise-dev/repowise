"""Write change summaries in a detached process, off the index's clock.

Started by :func:`repowise.core.changes.summary.start_summaries` once an init or
update has committed. It waits until no update or init runs, holds the per-repo
summary lock, summarises the newest changes that have no summary, and exits. An
update that starts meanwhile wins the store: the run stops writing and the
update starts the next one, which picks up what is left. Bounded: one run per
repo, it waits at most :data:`WAIT_SECONDS` for the index, and once it starts
calling the model it exits after :data:`RUN_SECONDS` whatever it is doing. The
cap starts after the wait on purpose: the run is spawned while its own update
still holds the lock, and that update's later steps (page generation among
them) can outlast the cap. Holding the summary lock while waiting blocks no
one, since any other run would wait on the same index.

Run as ``python -m repowise.core.changes.summary_job <repo_path> <repo_id>``.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import threading
import time
from pathlib import Path

#: Set to ``0`` to never start one (the test suite does).
BACKGROUND_ENV = "REPOWISE_CHANGE_SUMMARIES_BACKGROUND"

#: How long a run waits for a running index to finish before giving up.
WAIT_SECONDS = 1800.0
POLL_SECONDS = 2.0

#: Past this, counted from the end of the wait, a run exits wherever it is;
#: kept summaries stay kept.
RUN_SECONDS = 900.0

#: A reader that finds changes without a summary starts a run at most this
#: often, so a change the model keeps failing on does not start one per view.
READER_COOLDOWN_SECONDS = 600.0


def background_enabled() -> bool:
    return os.environ.get(BACKGROUND_ENV, "1") != "0"


def _log_path(repo_path: Path) -> Path:
    return repo_path / ".repowise" / "change_summaries.log"


def _ran_recently(repo_path: Path) -> bool:
    try:
        return time.time() - _log_path(repo_path).stat().st_mtime < READER_COOLDOWN_SECONDS
    except OSError:
        return False


def start(repo_path: Path, repo_id: str, *, reader: bool = False) -> bool:
    """Spawn the run detached; ``False`` when one already runs or none may start.

    *reader* is a surface that found changes without a summary, not an index
    that just wrote new ones: it waits out :data:`READER_COOLDOWN_SECONDS`.
    """
    from repowise.core.update_lock import read_change_summary_lock

    if not background_enabled() or read_change_summary_lock(repo_path) is not None:
        return False
    if reader and _ran_recently(repo_path):
        return False
    from repowise.core.spawn import spawn_detached

    module = __spec__.name if __spec__ is not None else __name__
    # -P: the cwd is the user's repo, and a top-level module there must not shadow ours.
    with contextlib.suppress(OSError):
        spawn_detached(
            [sys.executable, "-P", "-m", module, str(repo_path), repo_id], str(repo_path)
        )
        _STARTED[str(Path(repo_path).resolve())] = time.monotonic()
        return True
    return False


#: Runs this process spawned, by repo path, and when: a run takes its lock a
#: moment after the spawn, and a reader must not take the gap for "none runs".
_STARTED: dict[str, float] = {}
#: How long a spawned run counts as starting before its lock must show.
STARTING_SECONDS = 30.0


def just_started(repo_path: Path | str) -> bool:
    """Whether this process spawned a run for *repo_path* in the last :data:`STARTING_SECONDS`."""
    at = _STARTED.get(str(Path(repo_path).resolve()))
    return at is not None and time.monotonic() - at < STARTING_SECONDS


def _index_running(repo_path: Path) -> bool:
    from repowise.core.pipeline.commit_health_drain import _run_active

    return _run_active(repo_path)


def _wait_for_index(repo_path: Path) -> bool:
    deadline = time.monotonic() + WAIT_SECONDS
    while _index_running(repo_path):
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_SECONDS)
    return True


async def _run(repo_path: Path, repo_id: str) -> int:
    from repowise.core.generation.cost_tracker import CostTracker
    from repowise.core.persistence import create_engine, create_session_factory
    from repowise.core.persistence.database import existing_db_url

    from .summary import build_provider, summaries_wanted, summarize_pending

    # Read again after the wait: the switch, offline mode or the model may have changed.
    if not summaries_wanted(repo_path):
        return 0
    engine = create_engine(existing_db_url(repo_path))
    try:
        factory = create_session_factory(engine)
        # Unbuffered: each call's cost row lands with it, so a run cut off at its
        # cap or by an error still records what it spent. A busy store drops the
        # row rather than waiting (CostTracker._persist).
        tracker = CostTracker(session_factory=factory, repo_id=repo_id)
        provider = build_provider(repo_path, tracker)
        if provider is None:
            return 0
        return await summarize_pending(
            factory, repo_id, repo_path, provider, stop=lambda: _index_running(repo_path)
        )
    finally:
        await engine.dispose()


def _log(repo_path: Path, text: str) -> None:
    # Detached with stdio on DEVNULL, so anything worth reading goes to a file.
    with contextlib.suppress(OSError), _log_path(repo_path).open("a", encoding="utf-8") as f:
        f.write(text + "\n")


def _arm_deadline(repo_path: Path) -> threading.Timer:
    def _expire() -> None:
        from repowise.core.update_lock import release_change_summary_lock

        _log(repo_path, f"change summaries stopped at their {RUN_SECONDS:.0f} s cap")
        # Every reply is kept as it lands, so exiting loses only calls in flight.
        release_change_summary_lock(repo_path)
        os._exit(0)

    timer = threading.Timer(RUN_SECONDS, _expire)
    timer.daemon = True
    timer.start()
    return timer


def main(argv: list[str]) -> int:
    from repowise.core.background_jobs import ending_with_index, index_present

    repo_path, repo_id = Path(argv[0]), argv[1]
    if not index_present(repo_path):
        return 0
    with ending_with_index(repo_path):
        return _summarize(repo_path, repo_id)


def _summarize(repo_path: Path, repo_id: str) -> int:
    from repowise.core.update_lock import (
        release_change_summary_lock,
        try_acquire_change_summary_lock,
    )

    if try_acquire_change_summary_lock(repo_path) is not None:
        return 0
    deadline = None
    try:
        if not _wait_for_index(repo_path):
            return 0
        deadline = _arm_deadline(repo_path)
        kept = asyncio.run(_run(repo_path, repo_id))
        # Every run leaves a line: it is what a reader's cooldown is timed from.
        _log(repo_path, f"{time.strftime('%Y-%m-%dT%H:%M:%S')} kept {kept} change summaries")
    except Exception:
        import traceback

        _log(repo_path, traceback.format_exc())
        return 1
    finally:
        if deadline is not None:
            deadline.cancel()
        release_change_summary_lock(repo_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
