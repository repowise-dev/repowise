"""Read ingestion's test flags from file nodes.

A file's path is its node_id. Only symbols have file_path, and their own
is_test defaults to False even in test files. Use the owning file's flag.
"""

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.persistence.models import GraphNode
from repowise.core.test_paths import is_test_path, is_test_related_path, is_test_support_path


class FileTestFlags(dict[str, bool]):
    """Stored test material by path, with path rules for unindexed files."""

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
    """Fetch one batch, or the whole file projection for repository-wide scans."""
    stmt = select(GraphNode.node_id, GraphNode.is_test).where(
        GraphNode.repository_id == repo_id, GraphNode.node_type == "file"
    )
    if paths is None:
        stmt = stmt.where(~GraphNode.node_id.startswith("external:"))
    else:
        wanted = {p for p in paths if p}
        if not wanted:
            return FileTestFlags()
        stmt = stmt.where(GraphNode.node_id.in_(wanted))
    rows = await session.execute(stmt)
    return FileTestFlags((path, flag) for path, flag in rows.all())
