"""Changed-path Bloom filters for blame and path-limited history.

``git blame`` and ``git log -- <path>`` walk every commit and diff its tree
to learn whether the path changed. A commit-graph written with
``--changed-paths`` answers that from a Bloom filter instead, which makes a
blame several times faster on a long history, and the output is identical:
the filters only let git skip work. Git reads these filters only from a
commit-graph.

The graph goes into the repository's own object store, as a split chain under
``.git/objects/info/commit-graphs`` (where ``git commit-graph write --split``
puts it). Git then reads it for every later blame without being told: the
per-file pass, the documentation drift check, ``repowise update`` and the
user's own ``git log -- <path>``. A later run appends only its new commits, as
a small layer. ``commit_graph: false`` in ``.repowise/config.yaml`` keeps ``.git`` untouched: the
graph then goes in a scratch object directory that the per-file workers use
with the repository's objects as an alternate, deleted when the pass ends.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import stat
import subprocess
import tempfile
import time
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
_SETTING = "commit_graph"

# A graph that takes longer than this is abandoned and the pass runs as before.
# Generous on purpose: ClickHouse (321k commits) writes it in 460-570 s, and a
# blame without it ran 24 times slower there, so giving up costs far more.
_WRITE_TIMEOUT_SECS = 1800
# Fewest files to blame for which writing a whole graph pays for itself in the
# same run. Both sides grow with the history, so one count serves every size;
# measured with 4 git workers, the write pays from 68 files on Hermes Agent
# (97,847 commits: 13.6 s write, 0.2 s saved per file), 78 on django (32,749:
# 3.7 s, 0.047 s) and 121 on click (2,291: 0.1 s, 0.001 s, where either way
# costs a tenth of a second). A graph kept in the repository goes on paying in
# later runs. Appending to one already there costs far less and is never held
# to this count.
_MIN_FILES_TO_WRITE = 100
_CLOCK_TICK_SECS = 0.1
_CHUNK_ID_BYTES = 4
_CHUNK_ENTRY_BYTES = 12

_WriteError = str | subprocess.TimeoutExpired | None


class BlameGraph:
    """The commit-graph one run's blames read; ``env`` is set only for a scratch graph.

    :meth:`target` reads the repository (on the thread that owns it),
    :meth:`prepare` writes or extends the graph (on any thread); hand ``env``
    to every git call that walks a path's history, then :meth:`close` to
    delete a scratch directory. A graph in the repository needs neither:
    git finds it there.
    """

    def __init__(
        self,
        env: dict[str, str] | None = None,
        scratch: str | None = None,
        *,
        in_repo: bool = False,
    ) -> None:
        self.env = env
        #: The repository's own changed-path graph covers this run's history.
        self.in_repo = in_repo
        # Also runs when the graph is dropped unclosed (a cancelled or failed
        # run) and at interpreter exit, so the scratch directory never outlives it.
        self._cleanup = weakref.finalize(self, _remove, scratch) if scratch else None

    @staticmethod
    def target(repo: Any) -> tuple[str, Path] | None:
        """``(working_dir, objects_dir)`` for :meth:`prepare`, or ``None`` to skip.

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

    @classmethod
    def prepare(cls, working_dir: str, objects: Path, *, files: int, in_repo: bool) -> BlameGraph:
        """The graph for a run that blames *files* files; best effort, never fetches.

        In the repository, a graph whose every layer has filters gets this
        run's new commits appended; any other gets a whole graph written, when
        *files* is enough to pay for it. *in_repo* is
        :meth:`allowed_in_repo` for the index root.
        """
        if files <= 0:
            return cls()
        if in_repo:
            if _has_changed_paths(objects):
                # Only this run's new commits; a failure leaves the older layers in use.
                _write_in_repo(working_dir, objects, "--split")
                return cls(in_repo=True)
            if files < _MIN_FILES_TO_WRITE:
                return cls()
            error = _write_in_repo(working_dir, objects, "--split=replace")
            if error is None:
                return cls(in_repo=True)
            if isinstance(error, subprocess.TimeoutExpired):
                return cls()
            # Refused (a read-only .git, a git without split graphs): try a scratch one.
        if files < _MIN_FILES_TO_WRITE:
            return cls()
        return cls._write_scratch(working_dir, objects)

    @classmethod
    def _write_scratch(cls, working_dir: str, objects: Path) -> BlameGraph:
        scratch = tempfile.mkdtemp(prefix="repowise-graph-")
        alternates = [str(objects)]
        if os.environ.get(_ALTERNATES_ENV):
            alternates.append(os.environ[_ALTERNATES_ENV])
        env = {_OBJECT_DIR_ENV: scratch, _ALTERNATES_ENV: os.pathsep.join(alternates)}
        if _write(working_dir, env) is not None:
            _remove(scratch)
            return cls()
        return cls(env, scratch)

    @staticmethod
    def allowed_in_repo(index_root: str | Path) -> bool:
        """The ``commit_graph`` setting of the index at *index_root* (a module's own, in a module index)."""
        return _in_repo_allowed(index_root)

    def close(self) -> None:
        """Delete a scratch directory once the per-file pass is over."""
        if self._cleanup is not None:
            self._cleanup()


def _in_repo_allowed(index_root: str | Path) -> bool:
    from repowise.core.settings.writers import current

    try:
        return bool(current(index_root, _SETTING).value)
    # A config file that does not parse (RepoConfigError, a ValueError) or
    # cannot be read is reported by the run's own config read; here it only
    # means the default.
    except (ValueError, OSError):
        return True


def _write(working_dir: str, env: dict[str, str], *split: str) -> _WriteError:
    """Run one graph write; ``None`` when it succeeded, else why it did not.

    ``--reachable`` covers what a ref reaches. Ceiling: commits only a
    detached HEAD reaches stay outside the graph, so blame reads them the
    slow way (with the same result) until a ref points past them.
    """
    try:
        proc = run_git(
            [
                *(arg for option in _GRAPH_PACK_WINDOW_OPTIONS for arg in ("-c", option)),
                "commit-graph",
                "write",
                "--reachable",
                "--changed-paths",
                *split,
            ],
            working_dir,
            env={**os.environ, **env, "GIT_NO_LAZY_FETCH": "1"},
            timeout=_WRITE_TIMEOUT_SECS,
        )
    except subprocess.TimeoutExpired as exc:
        logger.debug("blame_graph_skipped", error=str(exc))
        return exc
    except OSError as exc:
        logger.debug("blame_graph_skipped", error=str(exc))
        return str(exc)
    if proc.returncode:
        error = proc.stderr.strip() or f"exit {proc.returncode}"
        logger.debug("blame_graph_skipped", error=error)
        return error
    return None


def _write_in_repo(working_dir: str, objects: Path, split: str) -> _WriteError:
    started = time.time()
    error = _write(working_dir, {}, split)
    if isinstance(error, subprocess.TimeoutExpired):
        _clear_abandoned_write(objects, started)
    return error


def _clear_abandoned_write(objects: Path, started: float) -> None:
    """Remove the lock a killed write left behind.

    Git deletes its lock as it exits, but a killed process cannot, and a lock
    left in place makes git refuse every later graph write (``git gc``
    included). Only a lock taken after *started* goes, less one clock tick
    (a file time can read up to ~16 ms behind ``time.time()`` on Windows): an
    older one was not this write's. Ceiling: a graph write another git
    process began during ours would lose its lock too, and with it that write
    (git renames the lock into place, so nothing is corrupted). A temp graph
    file a killed write leaves is only disk, and stays.
    """
    info = objects / "info"
    for path in (info / "commit-graph.lock", info / "commit-graphs" / "commit-graph-chain.lock"):
        with contextlib.suppress(OSError):
            if path.stat().st_mtime >= started - _CLOCK_TICK_SECS:
                path.unlink()


def _has_changed_paths(objects: Path) -> bool:
    """Whether every layer of the repository's commit-graph carries Bloom filters.

    A graph ``git gc`` wrote has none, and appending to it would filter only
    the new commits, so that case writes the whole graph again.
    """
    info = objects / "info"
    chain = info / "commit-graphs" / "commit-graph-chain"
    try:
        if chain.is_file():
            layers = [
                info / "commit-graphs" / f"graph-{line}.graph"
                for line in chain.read_text(encoding="ascii").split()
            ]
        elif (info / "commit-graph").is_file():
            layers = [info / "commit-graph"]
        else:
            return False
        return bool(layers) and all(_layer_has_filters(layer) for layer in layers)
    except (OSError, UnicodeDecodeError):
        return False


def _layer_has_filters(path: Path) -> bool:
    """Read one graph file's chunk table (git's commit-graph format) for the filter chunks."""
    with path.open("rb") as fh:
        header = fh.read(8)
        if len(header) < 8 or header[:4] != b"CGPH":
            return False
        table = fh.read(header[6] * _CHUNK_ENTRY_BYTES)
    ids = {table[i : i + _CHUNK_ID_BYTES] for i in range(0, len(table), _CHUNK_ENTRY_BYTES)}
    return b"BIDX" in ids and b"BDAT" in ids


def _remove(scratch: str) -> None:
    """Delete *scratch*; git writes the graph read-only, which Windows will not unlink."""
    with contextlib.suppress(OSError):
        os.chmod(Path(scratch, "info", "commit-graph"), stat.S_IWRITE)
    shutil.rmtree(scratch, ignore_errors=True)
