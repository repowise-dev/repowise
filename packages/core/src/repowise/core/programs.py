"""Where repowise finds the programs it starts. Stdlib only: hooks import it."""

from __future__ import annotations

import os
import shutil


def find_program(name: str) -> str | None:
    """Path to the program *name* on PATH, or ``None``; never one in the working folder.

    ``shutil.which`` on Windows looks in the working folder too, and Python 3.11
    has no way to turn that off.
    """
    found = shutil.which(name)
    if found is None or os.path.dirname(found) != os.curdir:
        return found
    suffixes = os.environ.get("PATHEXT", "").split(os.pathsep) if os.name == "nt" else [""]
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        for suffix in suffixes:
            candidate = os.path.join(folder, name + suffix)
            if (
                os.path.isabs(folder)
                and os.path.isfile(candidate)
                and os.access(candidate, os.X_OK)
            ):
                return candidate
    return None
