"""Where repowise finds the programs and modules it starts. Stdlib only: hooks import it."""

from __future__ import annotations

import os

#: ``PYTHONSAFEPATH``: a child ``python -c`` or ``-m``, pool workers included,
#: imports installed modules only. The other makes Windows, in ``CreateProcess``
#: as in cmd.exe, find a bare name such as ``git`` on PATH only.
_LOOKUP_ENV = {"PYTHONSAFEPATH": "1"}
if os.name == "nt":
    _LOOKUP_ENV["NoDefaultCurrentDirectoryInExePath"] = "1"

#: What :func:`look_outside_the_working_folder` set, with the value the user had, if any.
_users: dict[str, str | None] = {}


def look_outside_the_working_folder() -> None:
    """Make this process and its children find programs and modules by PATH and installation.

    A command runs in the folder of the repository it reads, which can hold files of
    the same names.
    """
    for name, value in _LOOKUP_ENV.items():
        if not os.environ.get(name):
            _users[os.path.normcase(name)] = os.environ.get(name)
            os.environ[name] = value


def user_environ() -> dict[str, str]:
    """The environment for a command the user typed: theirs, without what was set here."""
    env = {k: _users.get(os.path.normcase(k), v) for k, v in os.environ.items()}
    return {k: v for k, v in env.items() if v is not None}


def find_program(name: str) -> str | None:
    """Path to the program *name* on PATH, or ``None``; never one in the working folder.

    ``shutil.which`` on Windows looks in the working folder too, and Python 3.11
    has no way to turn that off.
    """
    import shutil  # slow to import, and the shell hook, which starts nothing, loads this module

    found = shutil.which(name)
    if found is None or os.path.dirname(found) not in ("", os.curdir):
        return found
    suffixes = os.environ.get("PATHEXT", "").split(os.pathsep) if os.name == "nt" else [""]
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        for suffix in suffixes:
            candidate = os.path.join(folder, name + suffix)
            if (
                os.path.realpath(folder) != os.path.realpath(os.curdir)
                and os.path.isfile(candidate)
                and os.access(candidate, os.X_OK)
            ):
                return candidate
    return None
