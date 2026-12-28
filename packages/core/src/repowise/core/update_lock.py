"""Per-repo update lock — single-flight guard for ``repowise update``.

One implementation shared by the CLI update command (``cli/helpers.py``
re-exports these) and the core workspace updater, which previously carried a
hand-synced copy. The lock file records the owning PID, its creation-time
token, and the target commit so readers can tell a live update apart from a
crashed one (and the augment hook can suppress redundant stale-wiki warnings).
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
import platform
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, NamedTuple

UPDATE_LOCK_FILENAME = ".update.lock"

#: Held for the length of an ``init``, so ``status`` can tell a run still
#: going from one that was killed. Advisory: it never blocks anything.
INIT_LOCK_FILENAME = ".init.lock"

#: Held by whichever process is scanning commit health, so one scanner runs per repo.
COMMIT_HEALTH_LOCK_FILENAME = ".commit_health.lock"

#: Held by the one process writing change summaries, so one runs per repo.
CHANGE_SUMMARY_LOCK_FILENAME = ".change_summaries.lock"

#: Held by the one commit-health drain waiting for its turn, so a burst of
#: updates queues one drain behind the running one instead of one per update.
DRAIN_QUEUE_LOCK_FILENAME = ".commit_health_queue.lock"

# Wall-clock ceiling, applied only when the owner's liveness cannot be
# established: no PID in the payload (legacy writer) or a probe that could not
# decide. A lock this old whose owner we cannot find is treated as abandoned.
#
# It is deliberately NOT applied to an owner we can positively see running.
# Breaking a live owner's lock puts two updates on one index at once, and both
# write the same state and the same page rows; a full update on a large repo
# can legitimately outrun any ceiling worth setting, so age alone is not
# evidence of abandonment. A provably dead or recycled owner is a different
# matter and is still cleared immediately, which is the common crash case.
UPDATE_LOCK_STALE_AFTER_SECONDS = 30 * 60

# Past this age a live owner is reported as suspect rather than broken. It
# changes no behaviour, only what the user is told: "held for 9 hours" is the
# fact that makes a wedged update actionable, where a bare "still running"
# leaves them with nothing to act on.
UPDATE_LOCK_SUSPECT_AFTER_SECONDS = 30 * 60

# A pid means nothing to a process in another container or on another machine
# sharing the volume, so such a holder proves it is alive by touching the lock
# file. Its lock stands until the touches stop for the expiry. A holder that
# shares this process's pids is still judged by its pid, at once.
# Ceiling: the expiry compares the file's mtime with this machine's clock, so
# machines sharing a network volume need clocks within about a minute.
LOCK_HEARTBEAT_SECONDS = 15
FOREIGN_LOCK_EXPIRY_SECONDS = 120


@functools.cache
def holder_id() -> str:
    """Where this process's pid can be checked: its Linux boot and pid namespace,
    else the machine's name. Containers in one pod share a host name, not a pid
    namespace."""
    try:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
        return f"{boot}:{os.readlink('/proc/self/ns/pid')}"
    except OSError:
        return platform.node() or "unknown"


def _is_own(payload: dict[str, Any] | None) -> bool:
    """Whether *payload* was written by this process."""
    return (
        payload is not None
        and payload.get("pid") == os.getpid()
        and payload.get("holder", holder_id()) == holder_id()
    )


def _keep_alive(lock_path: Path, data: str) -> None:
    """Touch the lock every :data:`LOCK_HEARTBEAT_SECONDS` while it holds *data*."""

    def beat() -> None:
        while True:
            time.sleep(LOCK_HEARTBEAT_SECONDS)
            try:
                if lock_path.read_text(encoding="utf-8") != data:
                    return  # released, or taken by another run
                os.utime(lock_path)
            except FileNotFoundError:
                return
            except OSError:
                continue  # a passing error; the next beat tries again

    threading.Thread(target=beat, name="repowise-lock-heartbeat", daemon=True).start()


def update_lock_path(repo_path: Path) -> Path:
    return Path(repo_path) / ".repowise" / UPDATE_LOCK_FILENAME


def workspace_update_lock_path(workspace_root: Path) -> Path:
    """Path of the workspace-level single-flight update lock.

    Unlike :func:`update_lock_path` (per-repo), this guards the whole
    workspace so a rebase's N post-commit hooks coalesce into one full
    ``update_workspace`` pass instead of N redundant ones. Lives under the
    workspace data dir (``.repowise-workspace/``) so it is shared by every
    member repo's update.
    """
    return Path(workspace_root) / ".repowise-workspace" / UPDATE_LOCK_FILENAME


def _try_acquire_lock_at(
    lock_path: Path,
    target_commit: str | None,
    *,
    make_folder: bool = True,
) -> dict[str, Any] | None:
    """Core exclusive-create acquire against an explicit lock path.

    A background job passes ``make_folder=False``: its index may have been
    deleted, and a lock must not bring the folder back.

    Shared by the per-repo (:func:`try_acquire_update_lock`) and workspace
    (:func:`update_workspace_lock`) single-flight guards — one
    implementation for both, so the workspace guard inherits the same
    crash/liveness/coalescing semantics as the per-repo one.
    """
    from repowise.core.procutils import process_create_token

    payload = {
        "pid": os.getpid(),
        "pid_create_token": process_create_token(os.getpid()),
        "holder": holder_id(),
        "target_commit": target_commit,
        "started_at": time.time(),
    }
    data = json.dumps(payload)
    tmp_path = lock_path.with_name(
        f"{UPDATE_LOCK_FILENAME}.{os.getpid()}.{threading.get_ident()}.{os.urandom(4).hex()}.tmp"
    )

    def _read_existing() -> dict[str, Any] | None:
        return _read_lock_at(lock_path)

    for _ in range(2):
        try:
            if make_folder:
                lock_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path.write_text(data, encoding="utf-8")
            # Atomic create-with-content: the lock either doesn't exist or
            # holds a complete payload — contenders can never read a
            # half-written file.
            os.link(tmp_path, lock_path)
            _keep_alive(lock_path, data)
        except FileExistsError:
            existing = _read_existing()
            if existing is not None:
                return existing
            # Stale lock: clear it and retry the exclusive create.
            with contextlib.suppress(OSError):
                lock_path.unlink(missing_ok=True)
            continue
        except OSError:
            return None
        finally:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)
        return None
    # Both create attempts lost a race against a stale lock that was then
    # unlinked. Rather than falling through to a bare read — which can return
    # ``None`` ("acquired") with *no lock file on disk*, letting a caller
    # proceed without holding the lock — make one final exclusive create.
    # Winner: return ``None`` (owned). Loser: report the fresh winner.
    # Still-unreadable degrades to acquired, as everywhere.
    try:
        if make_folder:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path.write_text(data, encoding="utf-8")
        os.link(tmp_path, lock_path)
        _keep_alive(lock_path, data)
    except FileExistsError:
        return _read_existing()
    except OSError:
        return None
    finally:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
    return None


def try_acquire_update_lock(repo_path: Path, target_commit: str | None) -> dict[str, Any] | None:
    """Atomically acquire the update lock. ``None`` means acquired.

    Returns the live owner's payload when another update already holds the
    lock, so the caller can report who it lost to and bail. The payload is
    written to a private temp file and hard-linked into place, so the lock
    only ever becomes visible with its full content — an exclusive create
    followed by a write leaves a window where a contender reads the still
    empty file, mistakes it for a corrupt lock, and deletes the winner's
    live lock (two "winners"). A stale lock (dead or recycled PID, or past
    the wall-clock ceiling) is cleared and the create retried.

    The payload contains the PID and target commit so the augment hook can
    decide whether a stale-wiki warning is redundant, plus the writing
    process's creation-time token so ``read_update_lock`` can tell a live
    lock owner apart from an unrelated process that recycled the PID.
    Best-effort: unexpected ``OSError`` (read-only fs, permissions) counts
    as acquired — the lock is advisory and must never block an update.
    Callers must still call ``release_update_lock`` in a finally block.
    """
    return _try_acquire_lock_at(update_lock_path(repo_path), target_commit)


def update_workspace_lock(workspace_root: Path) -> dict[str, Any] | None:
    """Acquire the workspace-level single-flight guard. ``None`` means acquired.

    See :func:`try_acquire_update_lock` for the semantics; this is the same
    guard held against ``workspace_update_lock_path`` so two concurrent
    ``update_workspace`` runs coalesce instead of both re-indexing every
    member.
    """
    return _try_acquire_lock_at(workspace_update_lock_path(workspace_root), None)


def _release_lock_at(lock_path: Path) -> None:
    """Remove the lock, unless a holder in another container or machine has it:
    then this run's own lock was taken over after its heartbeat stopped."""
    with contextlib.suppress(OSError, ValueError, AttributeError):
        holder = json.loads(lock_path.read_text(encoding="utf-8")).get("holder")
        if holder is not None and holder != holder_id():
            return
    # Windows refuses to delete a file another reader (a heartbeat) has open
    # for that moment, so try again briefly.
    for attempt in range(3):
        try:
            lock_path.unlink(missing_ok=True)
            return
        except PermissionError:
            time.sleep(0.05 * (attempt + 1))
        except OSError:
            return


def release_update_lock(repo_path: Path) -> None:
    """Remove the per-repo update lock file. Safe to call if it doesn't exist."""
    _release_lock_at(update_lock_path(repo_path))


def release_own_update_lock(repo_path: Path) -> None:
    """Remove the per-repo update lock, only when this process holds it: another run may now."""
    if _is_own(read_update_lock(repo_path)):
        release_update_lock(repo_path)


@contextlib.contextmanager
def holding_update_lock(repo_path: Path) -> Iterator[bool]:
    """Yield whether this process holds the repo's update lock for the block.

    A free lock is taken and released on exit; one this process already holds
    is kept. ``False`` when another live run owns it, so work that is only safe
    for the lock owner (closing that run's job rows) is left to the owner.
    """
    owner = try_acquire_update_lock(repo_path, None)
    acquired = owner is None
    try:
        yield owner is None or _is_own(owner)
    finally:
        if acquired:
            release_update_lock(repo_path)


def release_workspace_lock(workspace_root: Path) -> None:
    """Remove the workspace-level update lock. Safe to call if it doesn't exist."""
    _release_lock_at(workspace_update_lock_path(workspace_root))


def release_own_workspace_lock(workspace_root: Path) -> None:
    """Remove the workspace lock, only when this process holds it: another run may now."""
    lock_path = workspace_update_lock_path(workspace_root)
    if _is_own(_read_lock_at(lock_path)):
        _release_lock_at(lock_path)


class RepoUpdateLocks(NamedTuple):
    """Result of :func:`try_acquire_update_locks`.

    ``workspace_root`` is the workspace the repo belongs to, or ``None`` for
    a standalone repo (no workspace lock exists to hold). ``blocking_owner``
    is ``None`` when both locks were acquired; otherwise ``blocking_scope``
    names the lock that lost (``"workspace"`` or ``"repo"``) and
    ``blocking_owner`` is its holder's payload.
    """

    workspace_root: Path | None
    blocking_owner: dict[str, Any] | None
    blocking_scope: str | None


def try_acquire_update_locks(
    repo_path: Path,
    target_commit: str | None,
    *,
    workspace_root: Path | None = None,
) -> RepoUpdateLocks:
    """Acquire the per-repo lock and, for a workspace member, the workspace lock.

    One lock domain for the two entry points that used to race (#5341): a
    repo-level ``repowise update`` — exactly what the post-commit hook spawns —
    took only the per-repo lock, so it could run alongside a workspace pass
    holding the workspace lock and rewrite the cross-repo layer under it.
    ``workspace add`` indexes under the same guard. Both locks are taken here
    so neither entry point can run while the other holds the workspace lock.

    The workspace lock is taken first — the same order the workspace pass
    uses — so the two never wait on each other in opposite order. Both
    acquires are non-blocking try-acquires; a loss is reported, never waited
    on. When the per-repo acquire loses after the workspace lock was taken,
    the workspace lock is released again, so a loss never leaves a lock held.

    *workspace_root* guards an explicit workspace (``workspace add`` passes
    the workspace it is adding to, which need not contain the added repo);
    when omitted it is resolved by walking up from *repo_path*, which is how
    a member update finds its workspace. A repo outside any workspace takes
    only the per-repo lock.

    Callers must release with :func:`release_update_locks` when
    ``blocking_owner`` is ``None``.
    """
    from repowise.core.workspace.config import find_workspace_root

    if workspace_root is None:
        workspace_root = find_workspace_root(repo_path)
    if workspace_root is not None:
        workspace_owner = update_workspace_lock(workspace_root)
        if workspace_owner is not None:
            return RepoUpdateLocks(workspace_root, workspace_owner, "workspace")
    repo_owner = try_acquire_update_lock(repo_path, target_commit)
    if repo_owner is not None:
        if workspace_root is not None:
            release_workspace_lock(workspace_root)
        return RepoUpdateLocks(workspace_root, repo_owner, "repo")
    return RepoUpdateLocks(workspace_root, None, None)


def release_update_locks(repo_path: Path, workspace_root: Path | None) -> None:
    """Release what :func:`try_acquire_update_locks` acquired.

    Safe to call when nothing is held: each release tolerates a missing file.
    """
    release_update_lock(repo_path)
    if workspace_root is not None:
        release_workspace_lock(workspace_root)


def _read_lock_at(lock_path: Path) -> dict[str, Any] | None:
    """Read a lock payload from an explicit path, applying liveness/staleness.

    Mirrors :func:`read_update_lock` against an arbitrary lock path so the
    workspace guard gets the same crash recovery: a dead or recycled owner's
    lock is treated as absent, a live owner's is honored regardless of age.
    """
    from repowise.core.procutils import pid_alive, process_create_token

    if not lock_path.exists():
        return None
    try:
        payload = json.loads(lock_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None

    age = lock_age_seconds(payload)
    if age is None:
        return None
    holder = payload.get("holder")
    if holder is not None and holder != holder_id():
        return payload if _foreign_holder_alive(lock_path) else None

    pid = payload.get("pid")
    if isinstance(pid, int) and pid > 0:
        alive = pid_alive(pid)
        if alive is False:
            return None
        if alive is True:
            stored_token = payload.get("pid_create_token")
            if isinstance(stored_token, str) and stored_token:
                current_token = process_create_token(pid)
                if current_token is not None and current_token != stored_token:
                    return None
            return payload

    # Liveness unknown: fall back to the wall clock.
    if age > UPDATE_LOCK_STALE_AFTER_SECONDS:
        return None
    return payload


def _foreign_holder_alive(lock_path: Path) -> bool:
    """Whether a holder this process cannot probe touched the lock within the expiry."""
    try:
        touched = lock_path.stat().st_mtime
    except OSError:
        return False
    return time.time() - touched <= FOREIGN_LOCK_EXPIRY_SECONDS


def read_update_lock(repo_path: Path) -> dict[str, Any] | None:
    """Return the lock payload if present and not stale, else ``None``.

    A lock is stale when its owning PID is positively dead or has been
    recycled by an unrelated process. That probe is what stops a crashed or
    killed update (SIGKILL, power loss — paths atexit cannot cover) from
    blocking every later update.

    An owner we can positively see running is honoured no matter how old the
    lock is. The wall clock applies only when liveness cannot be established:
    a payload with no usable PID (written by an older version) or a probe that
    returned "unknown". Age on its own is not evidence that an update has
    stopped: a full update on a large repo can outrun any ceiling worth
    setting, and clearing the lock underneath it would put two updates on one
    index, both writing the same state and the same page rows. A live owner
    that has held the lock unreasonably long is surfaced to the user by the
    callers instead (see :func:`lock_is_suspect`), which is the reporting half
    of the same problem and cannot corrupt anything.
    """
    return _read_lock_at(update_lock_path(repo_path))


def read_workspace_update_lock(workspace_root: Path) -> dict[str, Any] | None:
    """:func:`read_update_lock` for the lock a workspace update holds."""
    return _read_lock_at(workspace_update_lock_path(workspace_root))


def lock_age_seconds(payload: dict[str, Any] | None) -> float | None:
    """Wall-clock age of a lock payload, or ``None`` when it cannot be told.

    One implementation because every reporting site needs the same number and
    each one deriving it separately is how the deferral message ended up
    quoting no age at all.
    """
    if not payload:
        return None
    started = payload.get("started_at")
    if not isinstance(started, (int, float)):
        return None
    return max(0.0, time.time() - started)


def lock_is_suspect(age: float | None) -> bool:
    """Whether a live owner has held a lock past :data:`UPDATE_LOCK_SUSPECT_AFTER_SECONDS`."""
    return age is not None and age > UPDATE_LOCK_SUSPECT_AFTER_SECONDS


def stuck_lock_advice(payload: dict[str, Any], log: str = ".repowise/.update.log") -> str:
    """Where to look once :func:`lock_is_suspect`; a Rich caller passes *log* marked up."""
    pid = payload.get("pid")
    holder = payload.get("holder")
    if holder is not None and holder != holder_id():
        # This pid names another container's or machine's process, not one here.
        who = f"the update (pid {pid} in another container or on another machine)"
    else:
        who = f"pid {pid}"
    return (
        "That is longer than an update normally takes. If "
        f"{log} has not been written to in that time, {who} is stuck and can be "
        "stopped; this repo will update on the next run."
    )


def describe_stuck_lock(payload: dict[str, Any] | None) -> str | None:
    """One line for a live update lock held past the suspect age, else ``None``.

    ``doctor`` and ``status`` print it as is; ``update`` prints the same advice
    after its own "already running" line.
    """
    age = lock_age_seconds(payload)
    if payload is None or not lock_is_suspect(age):
        return None
    pid = payload.get("pid")
    target = (payload.get("target_commit") or "")[:8]
    owner = f"pid {pid}, target {target}" if target else f"pid {pid}"
    return f"An update ({owner}) has held the lock {format_lock_age(age)}. {stuck_lock_advice(payload)}"


def stuck_update_line(repo_path: Path) -> str | None:
    """:func:`describe_stuck_lock` for this repo's update lock."""
    return describe_stuck_lock(read_update_lock(repo_path))


def format_lock_age(age: float | None) -> str:
    """Human phrasing for how long a lock has been held.

    Takes the seconds rather than the payload so a caller that already carries
    the age (a deferred repo result) does not have to rebuild a payload to ask.

    Coarsens with age on purpose: a lock held for seconds is normal and the
    seconds are the interesting part, while one held for hours is the whole
    point of the message and "32700s" buries it.
    """
    if age is None:
        return "for an unknown time"
    if age < 90:
        return f"for {int(age)}s"
    if age < 90 * 60:
        return f"for {int(age / 60)}m"
    return f"for {age / 3600:.1f}h"


def _init_lock_path(repo_path: Path) -> Path:
    return Path(repo_path) / ".repowise" / INIT_LOCK_FILENAME


@contextlib.contextmanager
def init_in_progress(repo_path: Path) -> Iterator[None]:
    """Mark an ``init`` as running for its duration; released on any exit.

    A killed process leaves the file behind, and :func:`read_init_lock` reads
    a dead or recycled owner as absent, so a stale mark means "interrupted".
    """
    path = _init_lock_path(repo_path)
    held = _try_acquire_lock_at(path, None) is None
    try:
        yield
    finally:
        if held:
            _release_lock_at(path)


def read_init_lock(repo_path: Path) -> dict[str, Any] | None:
    """The running ``init``'s lock payload, or ``None`` when no live one holds it."""
    return _read_lock_at(_init_lock_path(repo_path))


def holds_init_lock(repo_path: Path) -> bool:
    """True when this process is the ``init`` that holds the repo's init lock."""
    return _is_own(read_init_lock(repo_path))


def _commit_health_lock_path(repo_path: Path) -> Path:
    return Path(repo_path) / ".repowise" / COMMIT_HEALTH_LOCK_FILENAME


def try_acquire_commit_health_lock(repo_path: Path) -> dict[str, Any] | None:
    """Take the commit-health scan lock. ``None`` means acquired; see :func:`try_acquire_update_lock`."""
    return _try_acquire_lock_at(_commit_health_lock_path(repo_path), None, make_folder=False)


def release_commit_health_lock(repo_path: Path) -> None:
    _release_lock_at(_commit_health_lock_path(repo_path))


def _drain_queue_lock_path(repo_path: Path) -> Path:
    return Path(repo_path) / ".repowise" / DRAIN_QUEUE_LOCK_FILENAME


def try_acquire_drain_queue(repo_path: Path) -> dict[str, Any] | None:
    """Take the one waiting-drain slot. ``None`` means taken; see :func:`try_acquire_update_lock`."""
    return _try_acquire_lock_at(_drain_queue_lock_path(repo_path), None, make_folder=False)


def read_drain_queue(repo_path: Path) -> dict[str, Any] | None:
    """The waiting drain's lock payload, or ``None`` when no live drain waits."""
    return _read_lock_at(_drain_queue_lock_path(repo_path))


def release_drain_queue(repo_path: Path) -> None:
    """Free the slot, only when this process holds it: the next waiter may already."""
    if _is_own(read_drain_queue(repo_path)):
        _release_lock_at(_drain_queue_lock_path(repo_path))


def _change_summary_lock_path(repo_path: Path) -> Path:
    return Path(repo_path) / ".repowise" / CHANGE_SUMMARY_LOCK_FILENAME


def try_acquire_change_summary_lock(repo_path: Path) -> dict[str, Any] | None:
    """Take the change-summary lock. ``None`` means acquired; see :func:`try_acquire_update_lock`."""
    return _try_acquire_lock_at(_change_summary_lock_path(repo_path), None, make_folder=False)


def read_change_summary_lock(repo_path: Path) -> dict[str, Any] | None:
    """The running summariser's lock payload, or ``None`` when none runs."""
    return _read_lock_at(_change_summary_lock_path(repo_path))


def release_change_summary_lock(repo_path: Path) -> None:
    """Free the lock, only when this process holds it."""
    if _is_own(read_change_summary_lock(repo_path)):
        _release_lock_at(_change_summary_lock_path(repo_path))


def _background_lock_paths(repo_path: Path) -> tuple[Path, ...]:
    return (
        _drain_queue_lock_path(repo_path),
        _commit_health_lock_path(repo_path),
        _change_summary_lock_path(repo_path),
    )


def _background_locks(repo_path: Path) -> list[tuple[Path, dict[str, Any]]]:
    """The live locks of this repo's background jobs, with their payloads."""
    return [
        (path, payload)
        for path in _background_lock_paths(repo_path)
        if (payload := _read_lock_at(path)) is not None
    ]


def background_job_running(repo_path: Path) -> bool:
    """Whether a live process scans commits or writes change summaries for this repo."""
    return bool(_background_locks(repo_path))


def ask_background_jobs_to_stop(repo_path: Path) -> None:
    """Mark the lock of each background job; its holder reads the mark and exits."""
    for path, payload in _background_locks(repo_path):
        if not payload.get("stop"):
            with contextlib.suppress(OSError):
                path.write_text(json.dumps({**payload, "stop": True}), encoding="utf-8")


def told_to_stop(repo_path: Path) -> bool:
    """Whether a lock this process holds as a background job carries the stop mark."""
    for path in _background_lock_paths(repo_path):
        # Read as is: a job asks often, and its own lock needs no liveness probe.
        with contextlib.suppress(OSError, ValueError):
            payload = json.loads(path.read_text(encoding="utf-8"))
            if payload.get("stop") and _is_own(payload):
                return True
    return False


def release_own_background_locks(repo_path: Path) -> None:
    """Free the background-job locks this process holds."""
    for path, payload in _background_locks(repo_path):
        if _is_own(payload):
            _release_lock_at(path)
