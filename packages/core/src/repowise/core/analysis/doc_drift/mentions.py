"""Which files mention a name as a word, in the working tree and at old commits.

``git grep`` answers both. It gets slower with every name it looks for, so the
files a run already holds are searched here first and git is asked only for the
names they leave. At old commits it would read a file again for each commit
that holds it, so past a few commits it is given each content once.
"""

from __future__ import annotations

import contextlib
import os
import re
import stat
import string
import tempfile
import time
import uuid
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

from .suggest import git_run

#: What one search may take, and how much of it before git's own grep must begin.
_SEARCH_SECONDS, _SETUP_SECONDS = 60, 10
#: Settings that would change what is searched, or how the matches are printed.
_PLAIN = (
    "--no-recurse-submodules",
    "--no-color",
    "--no-full-name",
    "--no-line-number",
    "--no-column",
)
#: Git alone is quicker for fewer names than this.
_MIN_HELD_NAMES = 200
#: At fewer commits than this, reading a shared file again is quicker than listing changes.
_MIN_SHARED_COMMITS = 3
#: Bytes split into words at once.
_SLICE_BYTES = 4 << 20
#: Where git looks for the NUL byte of a binary file.
_HEAD_BYTES = 8000
_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_WORD_END_RE = re.compile(rb"[^A-Za-z0-9_]")
_WORD_BYTES = (string.ascii_letters + string.digits + "_").encode()
_TO_WORDS = bytes(b if b in _WORD_BYTES else 0x20 for b in range(256))

#: ``(path, blob)`` a commit's tree adds to the one before; ``None`` removes the path.
_Changes = list[tuple[str, str | None]]
#: A tree, and the blobs its files stand for.
_Listed = tuple[str, list[str]]


class _Clock(NamedTuple):
    """When the git calls that prepare a search are cut off, and when all of them are."""

    setup: float
    grep: float

    @classmethod
    def start(cls) -> _Clock:
        now = time.monotonic()
        return cls(now + _SETUP_SECONDS, now + _SEARCH_SECONDS)


def tree_mentions(
    root: Path,
    names: Collection[str],
    wanted: Callable[[str], bool],
    contents: Mapping[str, bytes],
    exclude: str,
) -> set[str] | None:
    """Which of *names* a *wanted* file of the working tree mentions, tracked or not.

    *contents* are files already read, by path; the directory *exclude* is left
    out. ``None`` when git failed, so a failure never reads as "absent".
    """
    clock = _Clock.start()
    found: set[str] = set()
    if len(names) >= _MIN_HELD_NAMES:
        own = f"{exclude}/"
        held = [path for path in contents if wanted(path) and not path.startswith(own)]
        found = _held_mentions(root, names, held, contents, clock)
    left = sorted(set(names) - found)
    if not left:
        return found
    where = ("--untracked", "--", ".", f":(exclude){exclude}")
    lines = _grep(root, left, *where, clock=clock, pathspec_magic=True)
    if lines is None:
        return None
    asked = set(left)
    for path, text in lines:
        if wanted(path):
            found |= asked.intersection(_WORD_RE.findall(text))
    return found


def commit_mentions(
    root: Path, shas: Sequence[str], names: Collection[str], wanted: Callable[[str], bool]
) -> dict[tuple[str, str], set[str]] | None:
    """``{(commit, name): wanted paths mentioning it}`` over *shas*; ``None`` when git failed."""
    if not shas:
        return {}
    asked = set(names)
    clock = _Clock.start()
    found = None
    if len(shas) >= _MIN_SHARED_COMMITS:
        # No room for the scratch repository: git can still read each commit.
        with contextlib.suppress(OSError):
            found = _shared_mentions(root, shas, asked, wanted, clock)
    if found is None:
        found = _each_commit_mentions(root, shas, asked, wanted, clock)
    if found is None:
        return None
    return {key: {_shown(path) for path in paths} for key, paths in found.items()}


def _each_commit_mentions(
    root: Path, shas: Sequence[str], names: set[str], wanted: Callable[[str], bool], clock: _Clock
) -> dict[tuple[str, str], set[str]] | None:
    lines = _grep(root, sorted(names), *shas, clock=clock)
    if lines is None:
        return None
    out: dict[tuple[str, str], set[str]] = {}
    for location, text in lines:
        sha, _, path = location.partition(":")
        if wanted(path):
            for name in names.intersection(_WORD_RE.findall(text)):
                out.setdefault((sha, name), set()).add(path)
    return out


def _shared_mentions(
    root: Path, shas: Sequence[str], names: set[str], wanted: Callable[[str], bool], clock: _Clock
) -> dict[tuple[str, str], set[str]] | None:
    """What :func:`_each_commit_mentions` finds, reading a file once for all commits that share it."""
    trees = _trees(root, shas, wanted, clock)
    if trees is None:
        return None
    (first, _), *later = trees
    hits = _blob_mentions(root, [row for _, rows in later for row in rows], names, clock)
    if hits is None:
        return None
    out = _each_commit_mentions(root, [first], names, wanted, clock)
    if out is None:
        return None
    # What each path mentions at the commit at hand.
    here: dict[str, set[str]] = {}
    for (_, name), paths in out.items():
        for path in paths:
            here.setdefault(path, set()).add(name)
    for sha, rows in later:
        for path, blob in rows:
            if blob and (path, blob) in hits:
                here[path] = hits[path, blob]
            else:
                here.pop(path, None)
        for path, found in here.items():
            for name in found:
                out.setdefault((sha, name), set()).add(path)
    return out


def _held_mentions(
    root: Path,
    names: Collection[str],
    paths: Iterable[str],
    contents: Mapping[str, bytes],
    clock: _Clock,
) -> set[str]:
    """Which of *names* the files at *paths* mention, where ``git grep`` would see it.

    Reads their bytes from *contents*. Nothing when git failed: it is asked again.
    """
    listed = _git(root, clock, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    ignored = _git(root, clock, "ls-files", "-z", "--cached", "--ignored", "--exclude-standard")
    if listed is None or ignored is None:
        return set()
    seen = set(_text(listed).split("\0")).difference(_text(ignored).split("\0"))
    files = [path for path in paths if path in seen]
    binary = _binary_by_attribute(root, files, clock)
    if binary is None:
        return set()
    left = {name.encode() for name in names}
    for path in files:
        if not left:
            break
        data = contents[path]
        if binary.get(path, b"\0" in data[:_HEAD_BYTES]):
            continue
        hits = _named_in(data, left)
        if hits and _is_file_of(root / path, data):
            left -= hits
    return {name for name in names if name.encode() not in left}


def _is_file_of(path: Path, data: bytes) -> bool:
    """Whether *path* is a plain file as long as *data*: no link, no converted document."""
    try:
        found = path.lstat()
    except OSError:
        return False
    return stat.S_ISREG(found.st_mode) and found.st_size == len(data)


def _named_in(data: bytes, names: set[bytes]) -> set[bytes]:
    found: set[bytes] = set()
    start = 0
    while start < len(data):
        end = _WORD_END_RE.search(data, start + _SLICE_BYTES)
        stop = end.start() if end else len(data)
        found |= names.intersection(data[start:stop].translate(_TO_WORDS).split())
        start = stop
    return found


def _blob_mentions(
    root: Path, rows: Iterable[tuple[str, str | None]], names: set[str], clock: _Clock
) -> dict[tuple[str, str], set[str]] | None:
    """The *names* each ``(path, blob)`` mentions, reading a blob once."""
    # By path: versions of one file lie together in git's storage.
    pairs = sorted({(path, blob) for path, blob in rows if blob})
    binary = _binary_by_attribute(root, sorted({path for path, _ in pairs}), clock)
    if binary is None:
        return None
    # Under other names the blobs have no attributes, so those are applied here.
    as_text = [pair for pair in pairs if binary.get(pair[0]) is False]
    undecided = [pair for pair in pairs if pair[0] not in binary]
    out: dict[tuple[str, str], set[str]] = {}
    with tempfile.TemporaryDirectory(prefix="repowise-", ignore_cleanup_errors=True) as made:
        scratch = Path(made)
        if not _borrow_objects(root, scratch, clock):
            return None
        groups = [
            (group, options, _tree_of(scratch, list({blob: None for _, blob in group}), clock))
            for group, options in ((undecided, ("-I",)), (as_text, ("-a",)))
            if group
        ]
        for group, options, listed in groups:
            hits = _listed_mentions(scratch, listed, names, options, clock) if listed else None
            if hits is None:
                return None
            out.update({pair: hits[pair[1]] for pair in group if pair[1] in hits})
    return out


def _borrow_objects(root: Path, scratch: Path, clock: _Clock) -> bool:
    """Make *scratch* an empty repository that reads the objects of the one at *root*."""
    objects = _git(root, clock, "rev-parse", "--path-format=absolute", "--git-path", "objects")
    kind = _git(root, clock, "rev-parse", "--show-object-format")
    replaced = _git(root, clock, "for-each-ref", "--count=1", "refs/replace")
    if objects is None or kind is None or replaced != b"":
        return False
    options = ("--bare", "--template=", f"--object-format={kind.decode('ascii').strip()}")
    if _git(scratch, clock, "init", "-q", *options, ".", env=_own_env()) is None:
        return False
    info = scratch / "objects" / "info"
    info.mkdir(exist_ok=True)
    (info / "alternates").write_bytes(objects.rstrip(b"\r\n") + b"\n")
    return True


def _own_env() -> dict[str, str]:
    """This process's environment without what points git elsewhere or sets it up."""
    own = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    nowhere = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return {**own, **nowhere, "GIT_ATTR_NOSYSTEM": "1", "XDG_CONFIG_HOME": os.devnull}


def _tree_of(scratch: Path, blobs: list[str], clock: _Clock) -> _Listed | None:
    """One tree of *blobs*, each named by its place in the list."""
    rows = "".join(f"100644 blob {blob}\t{at:08}\n" for at, blob in enumerate(blobs))
    # Fails on a blob that is not there, which a grep would pass over.
    tree = _git(scratch, clock, "mktree", stdin=rows.encode("ascii"), env=_own_env())
    return None if tree is None else (tree.decode("ascii").strip(), blobs)


def _listed_mentions(
    scratch: Path, listed: _Listed, names: set[str], options: Sequence[str], clock: _Clock
) -> dict[str, set[str]] | None:
    """The *names* each listed blob mentions, by one ``git grep``."""
    tree, blobs = listed
    lines = _grep(scratch, sorted(names), tree, options=options, clock=clock, env=_own_env())
    if lines is None:
        return None
    hits: dict[str, set[str]] = {}
    for location, text in lines:
        blob = blobs[int(location.partition(":")[2])]
        hits.setdefault(blob, set()).update(names.intersection(_WORD_RE.findall(text)))
    return hits


def _grep(
    root: Path,
    names: Sequence[str],
    *where: str,
    options: Sequence[str] = ("-I",),
    pathspec_magic: bool = False,
    clock: _Clock,
    env: Mapping[str, str] | None = None,
) -> list[tuple[str, str]] | None:
    """``(location, line)`` for every line mentioning one of *names* as a word.

    ``None`` when git failed or was not done in time.
    """
    # One alternation on one line: git tries each ``-f`` line as a separate
    # pattern, so a line per name costs a pass per name.
    alternation = "|".join(re.escape(n) for n in names)
    pattern = f"(^|[^A-Za-z0-9_])({alternation})([^A-Za-z0-9_]|$)\n".encode()
    left = clock.grep - time.monotonic()
    if left <= 0:
        return None
    ran = git_run(
        root,
        "grep",
        "-E",
        *_PLAIN,
        *options,
        "-z",
        "-f",
        "-",
        *where,
        stdin=pattern,
        timeout=left,
        pathspec_magic=pathspec_magic,
        # By bytes, as the pattern is written: in a UTF-8 locale the time of
        # glibc's matcher climbs with every name.
        env={**(os.environ if env is None else env), "LC_ALL": "C"},
    )
    if ran is None or ran[0] not in (0, 1):
        return None
    lines = _text(ran[1]).split("\n")
    return [(loc, text) for loc, sep, text in (ln.partition("\0") for ln in lines) if sep]


def _git(root: Path, clock: _Clock, *args: str, ok: Sequence[int] = (0,), **run) -> bytes | None:
    left = clock.setup - time.monotonic()
    if left <= 0:
        return None
    ran = git_run(root, *args, timeout=left, **run)
    return ran[1] if ran is not None and ran[0] in ok else None


def _binary_by_attribute(root: Path, paths: Sequence[str], clock: _Clock) -> dict[str, bool] | None:
    """Whether each path is binary, for those ``.gitattributes`` decides."""
    if not paths:
        return {}
    # ``git grep`` reads the attribute files on disk only, not those in the index.
    nowhere = os.path.join(tempfile.gettempdir(), f"repowise-{uuid.uuid4().hex}")
    env = {**os.environ, "GIT_INDEX_FILE": nowhere}
    stdin = "".join(f"{path}\0" for path in paths).encode("utf-8", "surrogateescape")
    raw = _git(root, clock, "check-attr", "-z", "--stdin", "diff", stdin=stdin, env=env)
    if raw is None:
        return None
    fields = _text(raw).split("\0")
    asked = ("config", "-z", "--type=bool", "--get-regexp", r"^diff\..*\.binary$")
    drivers = _git(root, clock, *asked, ok=(0, 1))  # 1: no driver says so
    if drivers is None:
        return None
    says = {"set": False, "unset": True}
    for setting in filter(None, _text(drivers).split("\0")):
        key, _, value = setting.partition("\n")
        driver = key.removeprefix("diff.").removesuffix(".binary")
        if driver in ("set", "unset", "unspecified", "default"):
            return None  # git's own words, and the driver of files that name none
        says[driver] = value == "true"
    of = dict(zip(fields[0::3], fields[2::3], strict=False))
    return {path: says[value] for path, value in of.items() if value in says}


def _trees(
    root: Path, shas: Collection[str], wanted: Callable[[str], bool], clock: _Clock
) -> list[tuple[str, _Changes]] | None:
    """Each commit with the *wanted* files its tree changes against the one listed before it.

    The first one's changes are left empty.
    """
    # By date, so that neighbours share most of their files.
    order = _git(root, clock, "rev-list", "--no-walk", *shas)
    if order is None:
        return None
    first, *rest = order.decode("ascii").split()
    # ``<commit> <parent>``: what the commit's tree changes against the other.
    stdin = "".join(f"{b} {a}\n" for a, b in zip([first, *rest], rest, strict=False))
    options = ("-r", "-z", "--raw", "--no-renames", "--no-abbrev", "--relative")
    raw = _git(root, clock, "diff-tree", "--stdin", *options, stdin=stdin.encode("ascii"))
    if raw is None:
        return None
    changed = _parse_changes(_text(raw), wanted)
    if [sha for sha, _ in changed] != rest:
        return None
    return [(first, []), *changed]


def _parse_changes(raw: str, wanted: Callable[[str], bool]) -> list[tuple[str, _Changes]]:
    out: list[tuple[str, _Changes]] = []
    tokens = iter(raw.split("\0"))
    for token in tokens:
        if not token.startswith(":"):
            # The commit's own line, which its first row may follow directly.
            sha, _, token = token.partition("\n")
            if sha:
                out.append((sha, []))
            if not token:
                continue
        path = next(tokens, "")
        _, mode, _, blob, _ = token.split(" ")
        if wanted(path):
            out[-1][1].append((path, blob if mode.startswith("100") else None))
    return out


def _text(raw: bytes) -> str:
    # Keeps two paths that are no UTF-8 apart.
    return raw.decode("utf-8", errors="surrogateescape")


def _shown(path: str) -> str:
    return path.encode("utf-8", "surrogateescape").decode("utf-8", errors="replace")
