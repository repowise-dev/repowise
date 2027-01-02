"""Where repowise finds the programs and modules it starts. Stdlib only: hooks import it."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from multiprocessing.context import SpawnContext

#: Makes Windows, in ``CreateProcess`` as in cmd.exe, find a bare name such as
#: ``git`` on PATH only.
_LOOKUP_ENV = {"NoDefaultCurrentDirectoryInExePath": "1"} if os.name == "nt" else {}

#: Git uses a bare repository only when it is named (``--git-dir``, ``GIT_DIR``), not
#: because it was started in a folder that looks like one. Git before 2.38 ignores it.
_GIT_SETTING = ("safe.bareRepository", "explicit")

#: What :func:`look_outside_the_working_folder` set, with the value the user had, if any.
_users: dict[str, str | None] = {}


def look_outside_the_working_folder() -> None:
    """Make this process and its children find programs on PATH.

    A command runs in the folder of the repository it reads, which can hold files of
    the same names. For modules, a Python that repowise starts gets ``-P``, and a pool
    comes from :func:`spawn_context`. ``PYTHONSAFEPATH`` would do both, but git hands
    it on to the filters and hooks of the user, which import their own neighbours.
    Git reads the repository that folder belongs to, not one that is among its files.
    """
    for name, value in _LOOKUP_ENV.items():
        if not os.environ.get(name):
            _set(name, value)
    _add_git_setting(*_GIT_SETTING)


def _set(name: str, value: str) -> None:
    _users[os.path.normcase(name)] = os.environ.get(name)
    os.environ[name] = value


def _add_git_setting(key: str, value: str) -> None:
    """Put *key* after the settings the user has in ``GIT_CONFIG_*``, unless it is one of them."""
    try:
        count = int(os.environ.get("GIT_CONFIG_COUNT") or 0)
        if any(os.environ[f"GIT_CONFIG_KEY_{i}"].lower() == key.lower() for i in range(count)):
            return
    except (ValueError, KeyError):  # git itself reports a list like that and stops
        return
    if count < 0:
        return
    _set(f"GIT_CONFIG_KEY_{count}", key)
    _set(f"GIT_CONFIG_VALUE_{count}", value)
    _set("GIT_CONFIG_COUNT", str(count + 1))


def user_environ() -> dict[str, str]:
    """The environment for a command the user typed: theirs, without what was set here."""
    env = {k: _users.get(os.path.normcase(k), v) for k, v in os.environ.items()}
    return {k: v for k, v in env.items() if v is not None}


def spawn_context() -> SpawnContext:
    """The ``spawn`` context, whose workers import installed modules only (``-P``).

    Holds for every worker this process starts from then on, a library's included.
    A Python without the private function it wraps gets the plain context.
    """
    import multiprocessing
    from multiprocessing import util

    flags = getattr(util, "_args_from_interpreter_flags", None)
    if flags is not None and "-P" not in flags():
        util._args_from_interpreter_flags = lambda: ["-P", *flags()]
    return multiprocessing.get_context("spawn")


def find_program(name: str, path: str | None = None) -> str | None:
    """Path to the program *name* on PATH, or ``None``; never one in the working folder.

    *path* is searched in place of the PATH of this process.

    ``shutil.which`` on Windows looks in the working folder too, and Python 3.11
    has no way to turn that off.
    """
    import shutil  # slow to import, and the shell hook, which starts nothing, loads this module

    found = shutil.which(name) if path is None else shutil.which(name, path=path)
    if found is None or os.path.dirname(found) not in ("", os.curdir) or not os.path.exists(found):
        return found
    suffixes = os.environ.get("PATHEXT", "").split(os.pathsep) if os.name == "nt" else [""]
    folders = os.environ.get("PATH", "") if path is None else path
    for folder in folders.split(os.pathsep):
        for suffix in suffixes:
            candidate = os.path.join(folder, name + suffix)
            if (
                os.path.realpath(folder) != os.path.realpath(os.curdir)
                and os.path.isfile(candidate)
                and os.access(candidate, os.X_OK)
            ):
                return candidate
    return None
