"""Read ingestion's test flags from file nodes.

A file's path is its node_id. Only symbols have file_path, and their own
is_test defaults to False even in test files. Use the owning file's flag.
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.persistence.batches import rows_in
from repowise.core.persistence.models import GraphNode
from repowise.core.test_paths import is_test_path, is_test_related_path, is_test_support_path


_UNCLASSIFIED = (None, "", "unknown")


class FileTestFlags(dict[str, bool]):
    """Stored test material by path, with path rules for unindexed files."""

    @classmethod
    def from_nodes(cls, rows: Iterable[tuple[str, bool, str | None]]) -> FileTestFlags:
        """From each file node's path, stored flag and language.

        A file only an edge names was never classified (no known language):
        its stored False is a default, so the path rule answers for it.
        """
        return cls(
            (path, flag or (language in _UNCLASSIFIED and is_test_related_path(path)))
            for path, flag, language in rows
        )

    def is_test_material(self, path: str, language: str | None = None) -> bool:
        """Include test support, as ingestion does."""
        stored = self.get(path)
        return stored if stored is not None else is_test_related_path(path, language)

    def is_test(self, path: str, language: str | None = None) -> bool:
        """Exclude test support so fixtures stay findable."""
        stored = self.get(path)
        if stored is None:
            return is_test_path(path, language)
        return stored and not is_test_support_path(path, language)


async def file_test_flags(
    session: AsyncSession, repo_id: str, paths: Iterable[str] | None = None
) -> FileTestFlags:
    """The flags of *paths*, or of every indexed file for repository-wide scans."""
    stmt = select(GraphNode.node_id, GraphNode.is_test, GraphNode.language).where(
        GraphNode.repository_id == repo_id, GraphNode.node_type == "file"
    )
    if paths is None:
        stmt = stmt.where(~GraphNode.node_id.startswith("external:"))
    wanted = None if paths is None else (p for p in paths if p)
    rows = await rows_in(session, stmt, GraphNode.node_id, wanted)
    return FileTestFlags.from_nodes(rows)
