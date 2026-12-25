"""Which files mention a name as a word, in the working tree and at old commits.

``git grep`` answers both, but it tries an alternation of every name on every
line, and at old commits it reads a file again for each commit that holds it:
minutes on a large repository. Here each distinct content is read once and its
words are looked up in the set of names, so neither more names nor more commits
cost another read.

A word is a run of ASCII letters, digits and underscores. A binary file holds
none, by git's own rule: what ``.gitattributes`` says of its diffs, else whether
there is a NUL byte early on.
"""

from __future__ import annotations

import os
import string
import tempfile
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from pathlib import Path

from repowise.core.analysis.git_cat_file import cat_file_batch

from .suggest import git_run

_GIT_TIMEOUT_SECONDS = 60
#: File contents held at once, in bytes.
_BATCH_BYTES = 16 << 20
#: Where git looks for the NUL byte of a binary file.
_HEAD_BYTES = 8000
_WORD_BYTES = (string.ascii_letters + string.digits + "_").encode()
_TO_WORDS = bytes(b if b in _WORD_BYTES else 0x20 for b in range(256))

#: ``(path, blob)`` a commit's tree adds to the one before; ``None`` removes the path.
_Changes = list[tuple[str, str | None]]


def tree_mentions(
    root: Path,
    names: Collection[str],
    wanted: Callable[[str], bool],
    contents: Mapping[str, bytes],
) -> set[str] | None:
    """Which of *names* a *wanted* file of the working tree mentions.

    Tracked or not, but no ignored file, link or file of a nested repository.
    *contents* are files already read, by path; the others are read here.
    ``None`` when git failed, so a failure never reads as "absent".
    """
    files = _tree_files(root)
    if files is None:
        return None
    files = [path for path in files if wanted(path)]
    binary = _binary_by_attribute(root, files)
    if binary is None:
        return None
    files = [path for path in files if not binary.get(path)]
    left = {name.encode() for name in names}
    found: set[bytes] = set()
    # Files at hand first: they may leave nothing to open the others for.
    for path in sorted(files, key=lambda path: path not in contents):
        if not left:
            break
        data = contents.get(path)
        if data is None:
            data = _read(root / path)
        if path in binary or not _looks_binary(data):
            hits = _named_in(data, left)
            if hits and not (root / path).is_symlink():
                found |= hits
                left -= hits
    return {name.decode() for name in found}


def commit_mentions(
    root: Path, shas: Collection[str], names: Collection[str], wanted: Callable[[str], bool]
) -> dict[tuple[str, str], set[str]] | None:
    """``{(commit, name): wanted paths mentioning it}`` over *shas*; ``None`` when git failed."""
    trees = _trees(root, shas, wanted)
    if trees is None:
        return None
    asked = {name.encode() for name in names}
    hits: dict[str, set[str]] = {}
    unlike_text: set[str] = set()
    for blob, data in _contents(root, {blob for _, rows in trees for _, blob in rows if blob}):
        if data is None:
            return None  # a partial clone: nothing can be said of this commit
        if found := _named_in(data, asked):
            hits[blob] = {name.decode() for name in found}
            if _looks_binary(data):
                unlike_text.add(blob)
    binary = _binary_by_attribute(
        root, sorted({path for _, rows in trees for path, blob in rows if blob in hits})
    )
    if binary is None:
        return None
    out: dict[tuple[str, str], set[str]] = {}
    here: dict[str, str] = {}
    for sha, rows in trees:
        for path, blob in rows:
            if blob in hits and not binary.get(path, blob in unlike_text):
                here[path] = blob
            else:
                here.pop(path, None)
        for path, blob in here.items():
            for name in hits[blob]:
                out.setdefault((sha, name), set()).add(path)
    return out


def _named_in(data: bytes, names: set[bytes]) -> set[bytes]:
    return names.intersection(data.translate(_TO_WORDS).split())


def _looks_binary(data: bytes) -> bool:
    return b"\0" in data[:_HEAD_BYTES]


def _read(path: Path) -> bytes:
    """The file's bytes; none for one that is gone or cannot be read."""
    try:
        return path.read_bytes()
    except OSError:
        return b""


def _git(root: Path, *args: str, **options) -> bytes | None:
    ran = git_run(root, *args, timeout=_GIT_TIMEOUT_SECONDS, **options)
    return ran[1] if ran is not None and ran[0] == 0 else None


def _tree_files(root: Path) -> list[str] | None:
    """Every file in the working tree that ``.gitignore`` lets through, tracked or not."""
    # Under an index that is not there every file is untracked, which is one
    # listing without the files repositories inside this one hold.
    none = os.path.join(tempfile.gettempdir(), "repowise-no-such-index")
    args = ("ls-files", "-z", "--others", "--exclude-standard", "--", ".")
    listed = _git(root, *args, extra_env={"GIT_INDEX_FILE": none})
    if listed is None:
        return None
    return [path for path in os.fsdecode(listed).split("\0") if path and not path.endswith("/")]


def _binary_by_attribute(root: Path, paths: Sequence[str]) -> dict[str, bool] | None:
    """Whether each path is binary, for those ``.gitattributes`` decides."""
    if not paths:
        return {}
    stdin = os.fsencode("".join(f"{path}\0" for path in paths))
    raw = _git(root, "check-attr", "-z", "--stdin", "diff", stdin=stdin)
    if raw is None:
        return None
    fields = os.fsdecode(raw).split("\0")
    of = dict(zip(fields[0::3], fields[2::3], strict=False))
    says = {"set": False, "unset": True}
    for driver in set(of.values()) - {"unspecified", "set", "unset"}:
        setting = _git(root, "config", "--type=bool", "--get", f"diff.{driver}.binary")
        if setting is not None:
            says[driver] = setting.strip() == b"true"
    return {path: says[value] for path, value in of.items() if value in says}


def _trees(
    root: Path, shas: Collection[str], wanted: Callable[[str], bool]
) -> list[tuple[str, _Changes]] | None:
    """Each commit with the *wanted* files its tree changes against the one listed before it."""
    if not shas:
        return []
    # By date, so that neighbours share most of their files.
    order = _git(root, "rev-list", "--no-walk", *shas)
    if order is None:
        return None
    first, *rest = order.decode("ascii").split()
    listed = _git(root, "ls-tree", "-r", "-z", first)
    if listed is None:
        return None
    rows: _Changes = []
    for line in _text(listed).split("\0"):
        entry, _, path = line.partition("\t")
        if entry.startswith("100") and wanted(path):
            rows.append((path, entry.split(" ")[2]))
    out = [(first, rows)]
    if not rest:
        return out
    # ``<commit> <parent>``: what the commit's tree changes against the other.
    stdin = "".join(f"{b} {a}\n" for a, b in zip([first, *rest], rest, strict=False))
    options = ("-r", "-z", "--raw", "--no-renames", "--no-abbrev", "--relative")
    raw = _git(root, "diff-tree", "--stdin", *options, stdin=stdin.encode("ascii"))
    if raw is None:
        return None
    changed = _parse_changes(_text(raw), wanted)
    if [sha for sha, _ in changed] != rest:
        return None
    return out + changed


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


def _contents(root: Path, blobs: Iterable[str]) -> Iterator[tuple[str, bytes | None]]:
    """Each blob with its bytes, a batch at a time; ``None`` for one that cannot be read."""
    asked = sorted(blobs)
    given = "".join(f"{blob}\n" for blob in asked).encode("ascii")
    sizes = _git(root, "cat-file", "--batch-check=%(objectsize)", stdin=given) if asked else b""
    lines = (sizes or b"").split(b"\n")[: len(asked)]
    if len(lines) != len(asked) or not all(line.isdigit() for line in lines):
        yield from ((blob, None) for blob in asked)
        return
    batch: list[str] = []
    held = 0
    for blob, size in zip([*asked, ""], [*map(int, lines), 0], strict=True):
        if batch and (not blob or held + size > _BATCH_BYTES):
            read = cat_file_batch(str(root), batch, timeout=_GIT_TIMEOUT_SECONDS)
            yield from read if read is not None else ((b, None) for b in batch)
            batch, held = [], 0
        batch.append(blob)
        held += size


def _text(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")
