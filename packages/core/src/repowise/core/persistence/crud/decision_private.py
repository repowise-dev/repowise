"""Which stored decisions hold the text of a private file, and so are not served.

An index built before the miners skipped private files can still hold such rows.
"""

from __future__ import annotations

from sqlalchemy import ColumnElement, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.decisions.provenance import NOT_READ_FROM_A_FILE
from repowise.core.private_paths import is_private_path

from ..models import DecisionEvidence, DecisionRecord


async def servable_rows(
    session: AsyncSession, model: type[DecisionRecord] | type[DecisionEvidence] = DecisionRecord
) -> ColumnElement[bool]:
    """The WHERE term that leaves out rows of *model* quoting a private file.

    A term, not a filter over fetched rows, so pages and counts stay right.
    """
    files = await session.scalars(
        select(model.evidence_file).where(model.evidence_file.is_not(None)).distinct()
    )
    private = [f for f in files if is_private_path(f)]
    if not private:
        return true()
    return or_(
        model.evidence_file.is_(None),
        model.evidence_file.notin_(private),
        model.source.in_(NOT_READ_FROM_A_FILE),
    )
