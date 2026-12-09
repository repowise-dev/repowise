"""On-disk size of a repo's ``.repowise/`` directory, for the Stats page."""

from __future__ import annotations

import asyncio
from pathlib import Path

from repowise.core.fsutils import directory_bytes


async def index_storage_bytes(local_path: str | None) -> int | None:
    """:func:`~repowise.core.fsutils.directory_bytes` of a repo checkout's
    ``.repowise/``, off the event loop; ``None`` when there is no local index
    to measure.

    The walk lists a directory that holds the vectors,
    the wiki and the symbol store, routinely hundreds of megabytes and tens of
    thousands of files, so it runs in a thread rather than blocking the loop.

    Ceiling: the walk still happens once per Stats page load. The real fix is
    to stamp the size when the index is written and read the number back.
    """
    if not local_path:
        return None
    repowise_dir = Path(local_path) / ".repowise"
    if not repowise_dir.is_dir():
        return None
    return await asyncio.to_thread(directory_bytes, repowise_dir)
