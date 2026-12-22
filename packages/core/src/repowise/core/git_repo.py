"""GitPython's ``Repo`` with paths printed as they are, and no Windows ``gc.collect()`` on close."""

from __future__ import annotations

import contextlib
from typing import Any

import git
import gitdb.util


class Repo(git.Repo):
    """A ``git.Repo`` that reads paths unquoted and whose ``close()`` skips garbage collection.

    Git prints a path with a non-ASCII byte as ``"caf\\303\\251.py"`` by default, a
    name no indexed file has, so every command here runs with that quoting off.

    GitPython's close runs two full ``gc.collect()`` passes on Windows so a
    caller can delete the checkout. Nothing here deletes one, and with a parsed
    graph on the heap each pass costs about a second.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.set_config()

    def set_config(self, *settings: str) -> None:
        """Run every later command with *settings* (``name=value``) beside the unquoted paths."""
        self.git.set_persistent_git_options(c=["core.quotepath=off", *settings])

    def close(self) -> None:
        if self.git:
            with contextlib.suppress(Exception):
                self.git.clear_cache()
            with contextlib.suppress(Exception):
                gitdb.util.mman.collect()
