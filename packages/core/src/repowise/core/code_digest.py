"""A version computed from source code: it moves when the named modules change.

For a stored result that is only valid under the code that made it. Unlike a
hand-bumped number it cannot be forgotten, and unlike the package version it
holds still across a release that leaves those modules alone.
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path

from repowise.core.fs_walk import iter_glob

_CORE = Path(__file__).resolve().parent


@lru_cache(maxsize=32)
def code_digest(*sources: str, skip: tuple[str, ...] = ()) -> str:
    """Hex digest of each of *sources*.

    A source is a file, or a package directory standing for the ``.py`` files
    below it; name a data file the code loads on its own. Both are relative to ``repowise.core``
    with forward slashes (``"ids.py"``, ``"ingestion/graph"``). *skip* leaves
    out files and directories below them, spelled the same way. A checkout and
    an installed wheel of the same code give the same digest: line endings are
    read as ``\\n`` and only the relative path is hashed beside the text.
    """
    h = hashlib.sha256()
    for path, data in _source_files(sources, skip):
        h.update(f"{path}\0{len(data)}\0".encode())
        h.update(data)
    return h.hexdigest()


def _source_files(sources: tuple[str, ...], skip: tuple[str, ...]) -> list[tuple[str, bytes]]:
    """``(relative path, text)`` of every source file, each once, in path order."""
    skipped = tuple(f"{name}/" for name in skip)
    found: dict[str, bytes] = {}
    for source in sources:
        root = _CORE / source
        files = iter_glob(root, "*.py") if root.is_dir() else [root]
        kept = {
            rel: _content(path)
            for path in files
            if not f"{(rel := path.relative_to(_CORE).as_posix())}/".startswith(skipped)
        }
        if not kept:
            raise FileNotFoundError(f"no source under {source}")
        found.update(kept)
    return sorted(found.items())


def _content(path: Path) -> bytes:
    """The file's bytes; Python source with ``\n`` line endings, data as it is."""
    data = path.read_bytes()
    return data.replace(b"\r\n", b"\n") if path.suffix == ".py" else data
