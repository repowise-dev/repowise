"""Tell a dependency that ``PYTHONPATH`` hides from one that is broken.

A folder on ``PYTHONPATH`` is searched before the install's own packages. When it
is the site-packages of another Python, the compiled half of a package found there
does not load, and a reinstall of repowise changes nothing.
"""

from __future__ import annotations

import os
import sys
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


def _module_in(folder: Path, failed: ImportError) -> tuple[str, ...]:
    """The dotted name of the module that failed, in parts, as *folder* holds it.

    A library file that does not load names only itself, so its path says where it is.
    """
    if failed.path:
        path = Path(failed.path).resolve()
        if path.is_relative_to(folder):
            return (*path.relative_to(folder).parts[:-1], path.name.partition(".")[0])
    return tuple(str(failed.name).split("."))


def _holds(folder: Path, module: tuple[str, ...]) -> bool:
    spec = PathFinder.find_spec(module[-1], [str(folder.joinpath(*module[:-1]))])
    # A bare directory is a namespace package, which hides nothing.
    return spec is not None and spec.origin is not None


def hidden_dependency(exc: BaseException) -> tuple[str, str] | None:
    """What went wrong and what to do when ``PYTHONPATH`` caused *exc*, else ``None``.

    Said only when the package that failed comes from a ``PYTHONPATH`` folder and
    this install has its own copy of the module that failed: then the folder is the
    cause, and clearing it is a fix.
    """
    own = {Path(sysconfig.get_path(kind)).resolve() for kind in ("purelib", "platlib")}
    # What Python searches: under ``python -E`` the variable is set and not used.
    searched = {Path(entry).resolve() for entry in sys.path if entry}
    named = os.environ.get("PYTHONPATH", "").split(os.pathsep)
    folders = [folder for entry in named if entry and (folder := Path(entry).resolve()) in searched]
    for failed in _failed_imports(exc):
        for folder in folders:
            module = _module_in(folder, failed)
            if not _holds(folder, module[:1]):
                continue
            # The first folder that has the package is the one Python used. One that
            # repowise itself runs from cannot be cleared.
            if (
                folder in own
                or Path(__file__).resolve().is_relative_to(folder)
                or not any(_holds(mine, module) for mine in own)
            ):
                break
            return (
                f"the package '{module[0]}' was loaded from {folder}, a folder the PYTHONPATH "
                f"variable names, and it does not work with this Python ({failed}). "
                "Repowise has its own copy, which that folder hides.",
                "Clear PYTHONPATH, or take that folder out of it, then run the command again.",
            )
    return None
