"""Which members of the workspace file a run works on.

``.repowise-workspace.yaml`` can come with a clone, so its list alone never
creates an index outside the workspace folder. :func:`why_left_out` is the one
rule; :meth:`WorkspaceConfig.load` applies it, so every reader has the same list.
"""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from repowise.core.workspace.config import RepoEntry


@dataclass(frozen=True)
class LeftOutMember:
    """A listed member this run does not work on; it keeps its place in the file."""

    entry: RepoEntry
    position: int
    reason: str

    @property
    def line(self) -> str:
        """What a command prints for it."""
        return f"Skipped {self.entry.alias}: {self.reason}"


def why_left_out(workspace_root: Path, entry: RepoEntry) -> str | None:
    """Why *entry* is not worked on, with the command that changes it; None for a member that is.

    Judged by the resolved path, so a link counts as the folder it leads to.
    """
    try:
        root = Path(workspace_root).resolve()
        path = (root / entry.path).resolve()
        bare = _bare_repository_around(path, root)
        if bare is not None:
            return f"{bare} is a bare git repository. Add a clone that has its files checked out."
        if path.is_relative_to(root) or _was_indexed(path):
            return None
        if path.is_dir():
            return (
                f"{path} is outside the workspace folder and has no index. "
                f"To include it, run: repowise init {quoted_path(path)}"
            )
    except (OSError, RuntimeError, ValueError) as exc:  # a link loop, a path no system takes
        return f"its path cannot be read ({exc})."
    return (
        f"{path} is outside the workspace folder and does not exist here. "
        f"To include it, clone it there and run: repowise init {quoted_path(path)}"
    )


def _was_indexed(path: Path) -> bool:
    """Whether a run finished or stored an index here. The folder alone does not say
    so: the home folder has a ``.repowise`` with the user's own settings."""
    return any((path / ".repowise" / name).is_file() for name in ("state.json", "wiki.db"))


def _bare_repository_around(path: Path, root: Path) -> Path | None:
    """The bare repository git would use when started in *path*, looking up to *root*."""
    for folder in (path, *path.parents):
        if (folder / ".git").exists():
            return None
        if _is_git_folder(folder):
            return folder
        if folder == root:
            return None
    return None


def _is_git_folder(folder: Path) -> bool:
    """Git's own test: a ``HEAD``, with objects and refs here or in a common folder."""
    if not os.path.lexists(folder / "HEAD"):
        return False
    return (folder / "commondir").is_file() or all(
        (folder / name).is_dir() for name in ("objects", "refs")
    )


def quoted_path(path: Path) -> str:
    """*path* as one argument in the shell of this system."""
    if os.name == "nt":  # a Windows path cannot hold a double quote
        return str(path) if re.fullmatch(r"[\w:.\\-]+", str(path)) else f'"{path}"'
    return shlex.quote(str(path))
