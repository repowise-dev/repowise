"""A version computed from source code: it moves when the named modules change.

For a stored result that is only valid under the code that made it. Unlike a
hand-bumped number it cannot be forgotten, and unlike the package version it
holds still across a release that leaves those modules alone.
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path

_CORE = Path(__file__).resolve().parent


@lru_cache(maxsize=32)
def code_digest(*sources: str, skip: tuple[str, ...] = ()) -> str:
    """Hex digest of the Python source under each of *sources*.

    A source is a module or a package directory, relative to ``repowise.core``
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
        files = root.rglob("*.py") if root.is_dir() else [root]
        kept = {
            rel: path.read_bytes().replace(b"\r\n", b"\n")
            for path in files
            if not f"{(rel := path.relative_to(_CORE).as_posix())}/".startswith(skipped)
        }
        if not kept:
            raise FileNotFoundError(f"no source under {source}")
        found.update(kept)
    return sorted(found.items())
