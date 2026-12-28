"""Which files a graph build opens, recorded while it opens them.

A graph patch must know every file outside the parses that decided an edge. The
interpreter reports each open to an audit hook, so a reader nobody listed is
recorded like any other, and so is a file a step looked for by opening it and
did not find. A step that only asks whether a path exists is not seen.
"""

from __future__ import annotations

import os
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

# The recordings under way; other builds may run on other threads, and each then
# holds a few names of the others, which outside its root are dropped.
_recordings: list[set[str]] = []
_installed = False
_lock = threading.Lock()


def _note_open(event: str, args: tuple[Any, ...]) -> None:
    if event == "open" and _recordings and isinstance(args[0], (str, bytes, os.PathLike)):
        name = os.fsdecode(args[0])
        for opened in tuple(_recordings):
            opened.add(name)


@contextmanager
def recording_opens() -> Iterator[set[str]]:
    """Collect every path this process opens inside the block, as it was spelled."""
    global _installed
    opened: set[str] = set()
    with _lock:
        if not _installed:
            # A hook cannot be removed: one serves the process, idle between builds.
            _installed = True
            sys.addaudithook(_note_open)
        _recordings.append(opened)
    try:
        yield opened
    finally:
        with _lock:  # by identity: two recordings may hold equal sets
            _recordings[:] = [held for held in _recordings if held is not opened]


def paths_inside(root: Path, opened: set[str]) -> frozenset[str]:
    """The repo-relative posix paths of *opened* under *root*, links in *root* followed or not."""
    bases = {os.path.abspath(root), os.path.realpath(root)}
    prefixes = tuple(os.path.normcase(os.path.join(base, "")) for base in bases)
    found = set()
    for name in tuple(opened):  # another thread may still hold the set
        path = os.path.abspath(name)
        prefix = next((p for p in prefixes if os.path.normcase(path).startswith(p)), None)
        if prefix is not None:
            found.add(path[len(prefix) :].replace(os.sep, "/"))
    return frozenset(found)
