"""Tell a dependency that ``PYTHONPATH`` hides from one that is broken.

A folder on ``PYTHONPATH`` is searched before the install's own packages. When it
is the site-packages of another Python, the compiled half of a package found there
does not load, and a reinstall of repowise changes nothing.
"""

from __future__ import annotations

import os
import sysconfig
from collections.abc import Iterator
from importlib.machinery import PathFinder
from pathlib import Path


def _failed_imports(exc: BaseException | None) -> Iterator[ImportError]:
    """Each failed import behind *exc* that names its module."""
    while exc is not None:
        if isinstance(exc, ImportError) and exc.name:
            yield exc
        exc = exc.__cause__


def _found_in(package: str, folder: str) -> bool:
    spec = PathFinder.find_spec(package, [folder])
    # A bare directory is a namespace package, which hides nothing.
    return spec is not None and spec.origin is not None


def hidden_dependency(exc: BaseException) -> tuple[str, str] | None:
    """What went wrong and what to do when ``PYTHONPATH`` caused *exc*, else ``None``.

    Said only when the package that failed comes from a ``PYTHONPATH`` folder and
    this install has its own copy: then the folder is the cause, and clearing it
    is a fix.
    """
    own = {Path(sysconfig.get_path(kind)).resolve() for kind in ("purelib", "platlib")}
    folders = [entry for entry in os.environ.get("PYTHONPATH", "").split(os.pathsep) if entry]
    for failed in _failed_imports(exc):
        package = str(failed.name).partition(".")[0]
        first = next((folder for folder in folders if _found_in(package, folder)), None)
        if (
            first is not None
            and Path(first).resolve() not in own
            and any(_found_in(package, str(folder)) for folder in own)
        ):
            return (
                f"the package '{package}' was loaded from {first}, a folder the PYTHONPATH "
                f"variable names, and it does not work with this Python ({failed}). "
                "Repowise has its own copy, which that folder hides.",
                "Clear PYTHONPATH, or take that folder out of it, then run the command again.",
            )
    return None
