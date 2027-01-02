"""What the stored findings' loops asked of the models (``analysis.health.perf.model_reads``).

One ``read_snapshots`` row. It is true only beside the findings it was judged with,
so the writers of those store it in their own transaction, or drop it.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete

from ....models import ReadSnapshot
from ....read_snapshots import MODEL_READS_KIND, read_snapshot

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


def _key() -> str:
    from repowise.core.analysis.health.version import HEALTH_ANALYZER_VERSION

    return str(HEALTH_ANALYZER_VERSION)


async def load_model_reads(session: AsyncSession, repo_id: str) -> dict[str, Any] | None:
    """The stored questions and answers by file; None when unknown, or another version's."""
    return await read_snapshot(session, repo_id, MODEL_READS_KIND, _key())


async def save_model_reads(session: AsyncSession, repo_id: str, report: Any) -> None:
    """Store what *report* asked. One that says nothing, or is incomplete, drops the row."""
    await session.execute(
        delete(ReadSnapshot).where(
            ReadSnapshot.repository_id == repo_id, ReadSnapshot.kind == MODEL_READS_KIND
        )
    )
    reads = getattr(report, "model_reads", None)
    if reads is None or getattr(report, "incomplete", None):
        return
    text = json.dumps(reads, ensure_ascii=False, separators=(",", ":"))
    session.add(
        ReadSnapshot(repository_id=repo_id, kind=MODEL_READS_KIND, key=_key(), payload_json=text)
    )
    await session.flush()
