"""The one border between git's paths and the index's, for an index of a subfolder.

Git names a file from the top of the working tree, the index from the folder it
covers. :class:`GitIndexer` asks git and matches renames, fixes and partners with
git's paths, and hands out rows under the index's. At the top of a repository the
two are the same and nothing is touched.
"""

from __future__ import annotations

import json
import posixpath
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .prior_defects import FixWalk

_PARTNERS = "co_change_partners_json"


@dataclass(frozen=True)
class IndexPaths:
    """Translates paths for an index that covers *prefix* ("" for the whole repository)."""

    prefix: str = ""

    def to_git(self, path: str) -> str:
        return posixpath.normpath(f"{self.prefix}/{path}") if self.prefix else path

    def to_index(self, path: str) -> str:
        """*path* as the index names it; one outside the folder leads with ``../``.

        The form ``checkout_relative`` gives it, which no indexed file has.
        """
        if not self.prefix:
            return path
        inside = path.removeprefix(f"{self.prefix}/")
        return inside if inside != path else "../" * (self.prefix.count("/") + 1) + path

    def partners(self, partners: list[dict]) -> list[dict]:
        return [{**p, "file_path": self.to_index(p["file_path"])} for p in partners]

    def rows(self, rows: Iterable[dict]) -> None:
        """Re-key *rows* in place: their file, where it came from, and its partners."""
        if not self.prefix:
            return
        for row in rows:
            row["file_path"] = self.to_index(row["file_path"])
            if row.get("original_path"):
                row["original_path"] = self.to_index(row["original_path"])
            if stored := row.get(_PARTNERS):
                row[_PARTNERS] = json.dumps(self.partners(json.loads(stored)))

    def fix_walk(self, walk: FixWalk) -> FixWalk:
        """*walk* with its fixes' files under the index's names, for a reader that stores them."""
        if not self.prefix:
            return walk
        return replace(
            walk,
            fixes=[replace(f, paths=[self.to_index(p) for p in f.paths]) for f in walk.fixes],
        )


def folder_prefix(repo_path: Path | str) -> str:
    """Where *repo_path* sits below the top of its git working tree; "" at the top or outside git."""
    from repowise.core.git_refs import toplevel

    folder = Path(repo_path)
    if (folder / ".git").exists() or not (top := toplevel(str(folder))):
        return ""
    try:
        prefix = folder.resolve().relative_to(Path(top).resolve()).as_posix()
    except ValueError:
        return ""
    return "" if prefix == "." else prefix


def keyed_by_git_root(repo_path: Path | str, paths: Iterable[str]) -> bool:
    """Whether *paths*, the stored git rows of a subfolder's index, still carry git's names.

    Such rows join nothing else in the index. One file decides: it is there under
    git's reading of its key and not under the index's.
    """
    prefix = folder_prefix(repo_path)
    if not prefix:
        return False
    folder = Path(repo_path).resolve()
    top = folder.parents[prefix.count("/")]
    return any(
        (top / path).exists() and not (folder / path).exists()
        for path in paths
        if path.startswith(f"{prefix}/")
    )
