"""Changed-path Bloom filters for the per-file pass, kept out of the user's ``.git``.

``git blame`` and ``git log -- <path>`` walk every commit and diff its tree
to learn whether the path changed. A commit-graph written with
``--changed-paths`` answers that from a Bloom filter instead, which makes a
blame several times faster on a long history. Git reads these filters only
from a commit-graph, so the graph goes in a scratch object directory: the
per-file workers run with that directory as their object store and the
repository's own objects as an alternate. Nothing in the repository is
written, and the output is identical; the filters only let git skip work.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import stat
import subprocess
import tempfile
import weakref
from pathlib import Path
from typing import Any

import structlog
from git.exc import GitCommandError

from repowise.core.analysis.git_cli import run_git

from ._constants import _GRAPH_PACK_WINDOW_OPTIONS

logger = structlog.get_logger(__name__)

__all__ = ["BlameGraph"]

_OBJECT_DIR_ENV = "GIT_OBJECT_DIRECTORY"
_ALTERNATES_ENV = "GIT_ALTERNATE_OBJECT_DIRECTORIES"

# A graph that takes longer than this is abandoned and the pass runs as before.
# Generous on purpose: ClickHouse (321k commits) writes it in 460-570 s, and a
# blame without it ran 24 times slower there, so giving up costs far more.
_WRITE_TIMEOUT_SECS = 1800


class BlameGraph:
    """A scratch commit-graph for one index run; ``env`` is ``None`` when unavailable.

    :meth:`target` reads the repository (on the thread that owns it),
    :meth:`write` builds the graph (on any thread); hand ``env`` to every git
    call that walks a path's history, then :meth:`close` to delete the scratch
    directory.
    """

    def __init__(self, env: dict[str, str] | None = None, scratch: str | None = None) -> None:
        self.env = env
        # Also runs when the graph is dropped unclosed (a cancelled or failed
        # run) and at interpreter exit, so the scratch directory never outlives it.
        self._cleanup = weakref.finalize(self, _remove, scratch) if scratch else None

    @staticmethod
    def target(repo: Any) -> tuple[str, Path] | None:
        """``(working_dir, objects_dir)`` for :meth:`write`, or ``None`` to skip.

        Skipped when the caller already points git at another object
        directory, and on shallow clones, where git ignores commit-graphs.
        """
        if os.environ.get(_OBJECT_DIR_ENV):
            return None
        try:
            if repo.git.rev_parse("--is-shallow-repository").strip() == "true":
                return None
            return str(repo.working_dir), Path(repo.common_dir) / "objects"
        except (GitCommandError, OSError):
            return None

    @staticmethod
    def target_at(root: Path, timeout: float = 60.0) -> tuple[str, Path] | None:
        """:meth:`target` for a caller with a path, not a repository object."""
        if os.environ.get(_OBJECT_DIR_ENV):
            return None
        try:
            proc = run_git(
                ["rev-parse", "--is-shallow-repository", "--git-common-dir"],
                str(root),
                timeout=timeout,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        # One answer per line: a path may hold spaces.
        lines = proc.stdout.splitlines() if proc.returncode == 0 else []
        if len(lines) != 2 or lines[0] != "false":
            return None
        return str(root), (root / lines[1]).resolve() / "objects"

    @classmethod
    def write(
        cls, working_dir: str, objects: Path, timeout: float = _WRITE_TIMEOUT_SECS
    ) -> BlameGraph:
        """Write the graph for every commit reachable from a ref; best effort.

        Past *timeout* seconds the write is abandoned and an empty graph returned.
        """
        try:
            scratch = tempfile.mkdtemp(prefix="repowise-graph-")
        except OSError as exc:  # a full or unwritable temp directory: blame as before
            logger.debug("blame_graph_skipped", error=str(exc))
            return cls()
        alternates = [str(objects)]
        if os.environ.get(_ALTERNATES_ENV):
            alternates.append(os.environ[_ALTERNATES_ENV])
        env = {_OBJECT_DIR_ENV: scratch, _ALTERNATES_ENV: os.pathsep.join(alternates)}
        # An optimisation never fetches: in a partial clone the write fails and
        # the caller blames without it.
        no_fetch = {"GIT_NO_LAZY_FETCH": "1"}
        try:
            proc = run_git(
                [
                    *(arg for option in _GRAPH_PACK_WINDOW_OPTIONS for arg in ("-c", option)),
                    "commit-graph",
                    "write",
                    "--reachable",
                    "--changed-paths",
                ],
                working_dir,
                env={**os.environ, **env, **no_fetch},
                timeout=timeout,
            )
            error = (proc.stderr.strip() or f"exit {proc.returncode}") if proc.returncode else ""
        except (OSError, subprocess.TimeoutExpired) as exc:
            error = str(exc)
        if error:
            logger.debug("blame_graph_skipped", error=error)
            _remove(scratch)
            return cls()
        return cls(env, scratch)

    def close(self) -> None:
        """Delete the scratch directory once the per-file pass is over."""
        if self._cleanup is not None:
            self._cleanup()


def _remove(scratch: str) -> None:
    """Delete *scratch*; git writes the graph read-only, which Windows will not unlink."""
    with contextlib.suppress(OSError):
        os.chmod(Path(scratch, "info", "commit-graph"), stat.S_IWRITE)
    shutil.rmtree(scratch, ignore_errors=True)
