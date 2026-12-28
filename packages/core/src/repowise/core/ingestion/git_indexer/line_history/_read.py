"""When the one-pass read may run, and running it."""

from __future__ import annotations

import os
import re
import time
from collections.abc import Collection, Sequence
from pathlib import Path

import structlog

from ..function_blame import parse_blame
from ._attributes import DiffAttributes
from ._changes import head_versions, read_changes
from ._git import Git, GiveUpError, StopSignal
from ._result import LineHistory, to_bytes
from ._scratch import Scratch
from ._trace import Tracer

logger = structlog.get_logger(__name__)

#: The oldest git whose blame this pass was compared with.
_MIN_GIT = (2, 34)
#: Below this many files the pass costs more than their blames, however short
#: the history: starting its own dozen git processes.
_MIN_FILES = 40
#: Reading one commit's changed paths costs about this fraction of one blame.
_COMMITS_PER_FILE = 40
#: Seconds the pass may take: about what the blames it saves would.
_BASE_SECONDS, _SECONDS_PER_FILE = 30, 0.05
#: Files compared with git's own blame before the rest is believed.
_CHECKED = 3
_CHECK_CANDIDATES = 100

_OTHER_OBJECTS = ("GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_DIR")
#: Settings that change whose a line is, or which objects are here at all.
_BLOCKING = (
    r"^(blame\.ignorerevsfile|extensions\.partialclone|remote\..*\.promisor"
    r"|diff\.algorithm|diff\.indentheuristic|blame\.showroot)$"
)


def read_line_history(
    root: str | Path,
    files: Collection[str],
    *,
    ignore_revs: Path | None = None,
    stop: StopSignal | None = None,
) -> LineHistory | None:
    """The owner of every line of *files* at HEAD, or ``None`` to blame them one by one.

    *root* is the top of the working tree and *files* are relative to it.
    *ignore_revs* is a ``.git-blame-ignore-revs`` file: a file with a line of a
    commit it lists gets no answer. *stop* ends the pass early. Writes nothing to
    the repository, fetches nothing, and never raises.
    """
    if len(files) < _MIN_FILES:
        return None
    started = time.monotonic()
    env = {**os.environ, "GIT_NO_LAZY_FETCH": "1"}
    git = Git(root, started + _BASE_SECONDS + _SECONDS_PER_FILE * len(files), env, stop)
    try:
        history = _read(git, files, ignore_revs)
    except Exception as exc:
        # Not only GiveUpError: git may print something this code cannot read,
        # or memory run out, and the files can still be blamed one by one.
        logger.debug("line_history_skipped", reason=f"{type(exc).__name__}: {exc}")
        return None
    logger.debug("line_history_read", files=len(files), seconds=time.monotonic() - started)
    return history


def _read(git: Git, files: Collection[str], ignore_revs: Path | None) -> LineHistory:
    indent_heuristic = _refuse_unsupported(git)
    head = git.run("rev-parse", "--verify", "HEAD").decode("ascii").strip()
    if int(git.run("rev-list", "--count", head)) > _COMMITS_PER_FILE * len(files):
        raise GiveUpError("few files for so long a history")
    wanted = list(head_versions(git, head, set(map(to_bytes, files))).items())
    changes = read_changes(git, head)
    objects = git.run("rev-parse", "--path-format=absolute", "--git-path", "objects")
    folder = Path(os.fsdecode(objects.rstrip(b"\r\n")))
    scratch = Scratch(folder, sha256=len(head) == 64, git=git)
    try:
        tracer = Tracer(git, scratch, changes, DiffAttributes(git))
        first = tracer.trace(wanted)
        wanted = [(path, blob) for path, blob in wanted if path in first]
        counts = scratch.line_counts([blob for _, blob in wanted])
        history = LineHistory(
            commits=changes.commits,
            roots={i for i, older in enumerate(changes.parents) if not older},
            first=first,
            edges=tracer.edges,
            hunks=scratch.hunks(list(tracer.pairs), indent_heuristic=indent_heuristic),
            line_counts=dict(zip((path for path, _ in wanted), counts, strict=True)),
        )
    finally:
        scratch.close()
    _check(git, head, history)
    if ignore_revs is not None:
        history.ignored = _listed_commits(git, ignore_revs)
    return history


def _refuse_unsupported(git: Git) -> bool:
    """Raise :class:`GiveUpError` where blame follows more than the plain history.

    Returns whether blame's diffs use the indent heuristic (git's default).
    """
    if any(os.environ.get(name) for name in _OTHER_OBJECTS):
        raise GiveUpError("git reads another repository's objects")
    found = re.search(rb"(\d+)\.(\d+)", git.run("version"))
    if found is None or (int(found[1]), int(found[2])) < _MIN_GIT:
        raise GiveUpError("an old git")
    if git.run("rev-parse", "--is-shallow-repository").strip() != b"false":
        raise GiveUpError("a shallow clone")
    if git.run("for-each-ref", "--count=1", "refs/replace").strip():
        raise GiveUpError("replaced objects")
    grafts = git.run("rev-parse", "--path-format=absolute", "--git-path", "info/grafts")
    if Path(os.fsdecode(grafts.rstrip(b"\r\n"))).exists():
        raise GiveUpError("grafted history")
    indent_heuristic = True
    settings = git.run("config", "-z", "--get-regexp", _BLOCKING, ok=(0, 1))
    for entry in filter(None, settings.split(b"\0")):
        key, _, value = entry.partition(b"\n")
        value = value.strip().lower()
        if key == b"diff.indentheuristic":
            indent_heuristic = value not in (b"false", b"no", b"off", b"0")
        elif key != b"diff.algorithm" or value not in (b"myers", b"default"):
            raise GiveUpError(f"the setting {key.decode('utf-8', 'replace')}")
    return indent_heuristic


def _listed_commits(git: Git, ignore_revs: Path) -> frozenset[str]:
    """The commits an ignore-revs file names, a tag as the commit behind it."""
    try:
        lines = ignore_revs.read_bytes().splitlines()
    except OSError as exc:
        raise GiveUpError("an unreadable ignore-revs file") from exc
    names = [name for line in lines if (name := line.partition(b"#")[0].strip())]
    given = b"".join(name + b"^{commit}\n" for name in names)
    answers = git.run("cat-file", "--batch-check=%(objectname)", given=given).splitlines()
    return frozenset(a.decode("ascii") for a in answers if b" " not in a)


def _check(git: Git, head: str, history: LineHistory) -> None:
    """Compare the files with the most owners with git's blame.

    A git newer than this code may follow history by other rules. Then no
    answer of the pass is used.
    """
    paths: Sequence[str] = sorted(history.paths())
    candidates = paths[:: max(1, len(paths) // _CHECK_CANDIDATES)]
    owners: dict[str, int] = {}
    for path in candidates:
        git.left()
        if (index := history.blame(path)) is not None:
            owners[path] = len(index.authors)
    if not owners:
        raise GiveUpError("no file could be answered")
    for path in sorted(owners, key=lambda p: -owners[p])[:_CHECKED]:
        # Without the ignore-revs file: that is applied on top, by falling back.
        raw = git.run("blame", "--line-porcelain", head, "--", path)
        if parse_blame(raw.decode("utf-8", "surrogateescape")) != history.blame(path):
            logger.warning("line_history_disagrees_with_blame", path=path)
            raise GiveUpError("git blame says otherwise")
