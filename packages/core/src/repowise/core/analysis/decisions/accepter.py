"""Who is accepting a decision, when a command line is the surface.

An acceptance without an identity is not auditable, and asking for one on every
confirm would make the common case worse than the current unattributed promote.
So it is resolved: the repository's own git identity first, because that is the
name the decision's commits will carry, then the OS user, then a last-resort
constant that at least says the acceptance was local and manual.
"""

from __future__ import annotations

import getpass
import subprocess
from pathlib import Path

__all__ = ["is_tracked", "resolve_accepter"]

_FALLBACK = "local"


def _git_identity(repo_path: Path) -> str:
    try:
        proc = subprocess.run(
            ["git", "config", "user.name"],
            cwd=repo_path,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


def resolve_accepter(repo_path: Path | str, *, override: str = "") -> str:
    """The identity to stamp on an acceptance, never empty."""
    if override.strip():
        return override.strip()
    name = _git_identity(Path(repo_path))
    if name:
        return name
    try:
        return getpass.getuser() or _FALLBACK
    except Exception:
        return _FALLBACK


def _git(repo_path: Path | str, *args: str) -> subprocess.CompletedProcess[str] | None:
    """``git *args`` in *repo_path*; ``None`` when there is no git binary to ask.

    A timeout raises: git was there and did not answer, which is not the same
    as no git at all.
    """
    try:
        return subprocess.run(
            ["git", *args],
            cwd=Path(repo_path),
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            timeout=10,
            check=False,
        )
    except OSError:
        return None


def is_tracked(repo_path: Path | str, rel_path: str) -> bool:
    """Whether *rel_path* is committed as it stands, so somebody other than this machine saw it.

    The tracked-artifact acceptance rests entirely on this: an ADR a coding
    agent wrote and never committed is a file on one machine, not a statement
    the team reviewed. Staged is not committed, and neither is an edit to a
    committed file: the bytes on disk, through git's own filters, must hash
    to the blob at ``HEAD``. Comparing hashes rather than asking the index
    keeps index flags (``assume-unchanged``, ``skip-worktree``) and pathspec
    magic out of it, and a symlink, whose blob is the link, never matches the
    file it points to.

    Only an actual "git tracks this repository and not this file" is a refusal.
    Where there is no git to ask (an unversioned directory, no git binary)
    there is no commit gate to fail, and the document is exactly as
    authoritative as anything else the user put on disk. A git that does not
    answer in time is a refusal: the gate could not be checked.
    """
    if not rel_path:
        return False
    try:
        inside = _git(repo_path, "rev-parse", "--is-inside-work-tree")
        if inside is None or inside.returncode != 0:
            return True
        committed = _git(repo_path, "rev-parse", "--verify", "--quiet", f"HEAD:{rel_path}")
        on_disk = _git(repo_path, "hash-object", f"--path={rel_path}", "--", rel_path)
    except subprocess.TimeoutExpired:
        return False
    if not committed or not on_disk or committed.returncode or on_disk.returncode:
        return False
    return committed.stdout.strip() == on_disk.stdout.strip()
