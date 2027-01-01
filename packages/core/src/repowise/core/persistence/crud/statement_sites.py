"""CRUD for the statement-site index (``statement_sites``), see :mod:`repowise.core.workspace.statement_sites`.

Holds one whole read, with the fingerprint of that read in
``statement_sites_stamp``, and read back as
:class:`~repowise.core.evidence.statement_join.StatementSite`.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from functools import cache
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...evidence.statement_join import Clauses, Columns, SiteRelationship, StatementSite
from ..batches import chunked
from ..models import StatementSiteRow, StatementSitesStamp
from ._shared import _bulk_insert

#: What a row says besides its repository, in the order :func:`replace_statement_sites` builds it.
_ROW = (
    "ordinal", "file_path", "line", "channel", "target", "name", "schema_name", "verb", "via",
    "symbol_id", "columns_json", "filters_json", "clauses_json", "relationship_json",
)  # fmt: skip


def _json(said: Columns | Clauses | SiteRelationship) -> str:
    return json.dumps(said.as_json(), sort_keys=True)


def _columns(raw: str | None) -> Columns | None:
    return Columns.from_json(json.loads(raw)) if raw else None


def _clauses(raw: str | None) -> Clauses | None:
    return Clauses.from_json(json.loads(raw)) if raw else None


async def replace_statement_sites(
    session: AsyncSession,
    repository_id: str,
    sites: Sequence[StatementSite],
    fingerprint: str,
    inputs: Mapping[str, Any] | None = None,
) -> int:
    """Replace the repository's sites with *sites* and stamp *fingerprint* and the
    read's *inputs* (the files and names it used); returns how many there are.

    With as many sites as before, and at most half of them changed, only the rows
    that differ are written."""
    spelled = cache(_json)  # many sites say the same columns
    rows = [
        (
            i,
            s.file_path,
            s.line,
            s.channel,
            s.target,
            s.name,
            s.schema,
            s.verb,
            s.via,
            s.symbol_id,
            *(
                spelled(said) if said is not None else None
                for said in (s.columns, s.filters, s.clauses, s.relationship)
            ),
        )
        for i, s in enumerate(sites)
    ]
    # Two writers in turn: the rows compared below must be the last one's.
    await session.execute(
        select(StatementSitesStamp.repository_id)
        .where(StatementSitesStamp.repository_id == repository_id)
        .with_for_update()
    )
    ours = StatementSiteRow.repository_id == repository_id
    order = StatementSiteRow.ordinal
    # A row's place is its key: a site more or less moves every row after it.
    count = await session.scalar(select(func.count()).select_from(StatementSiteRow).where(ours))
    stored: Sequence[Any] = ()
    if count == len(rows):
        columns = (getattr(StatementSiteRow, name) for name in _ROW)
        stored = (await session.execute(select(*columns).where(ours).order_by(order))).all()
    in_place = count == len(rows) and all(was.ordinal == i for i, was in enumerate(stored))
    moved = [row for row, was in zip(rows, stored, strict=False) if row != tuple(was)]
    if not in_place or 2 * len(moved) > len(rows):
        moved = rows
        await session.execute(delete(StatementSiteRow).where(ours))
    else:
        for some in chunked([row[0] for row in moved]):
            await session.execute(delete(StatementSiteRow).where(ours, order.in_(some)))
    await _bulk_insert(
        session,
        StatementSiteRow,
        [{"repository_id": repository_id, **dict(zip(_ROW, row, strict=True))} for row in moved],
    )
    await stamp_sites_fingerprint(session, repository_id, fingerprint, inputs)
    return len(rows)


async def stamp_sites_fingerprint(
    session: AsyncSession,
    repository_id: str,
    fingerprint: str | None,
    inputs: Mapping[str, Any] | None = None,
) -> None:
    """Record the read the stored sites come from; None makes the next update re-read."""
    await session.merge(
        StatementSitesStamp(
            repository_id=repository_id,
            fingerprint=fingerprint,
            inputs_json=json.dumps(dict(inputs), sort_keys=True) if inputs is not None else None,
        )
    )
    await session.flush()


async def clear_statement_sites(session: AsyncSession, repository_id: str) -> None:
    """Delete the repository's rows and their stamp: the table reads as never read.

    Writes nothing when there are none, since any write drops the stored views
    (``read_snapshots``) a finished run left for its readers.
    """
    for model in (StatementSiteRow, StatementSitesStamp):
        ours = model.repository_id == repository_id
        if (await session.execute(select(model.repository_id).where(ours).limit(1))).first():
            await session.execute(delete(model).where(ours))


async def list_statement_sites(
    session: AsyncSession, repository_id: str, files: Collection[str] | None = None
) -> list[StatementSite]:
    """The repository's stored statement sites (only those in *files*, when given),
    in the order they were read."""
    rows = select(StatementSiteRow).where(StatementSiteRow.repository_id == repository_id)
    if files is not None:
        rows = rows.where(StatementSiteRow.file_path.in_(files))
    result = await session.execute(rows.order_by(StatementSiteRow.ordinal))
    return [
        StatementSite(
            file_path=row.file_path,
            line=row.line,
            channel=row.channel,
            target=row.target,
            name=row.name,
            verb=row.verb,
            via=row.via,
            symbol_id=row.symbol_id,
            schema=row.schema_name,
            columns=_columns(row.columns_json),
            filters=_columns(row.filters_json),
            clauses=_clauses(row.clauses_json),
            relationship=(
                SiteRelationship.from_json(json.loads(row.relationship_json))
                if row.relationship_json
                else None
            ),
        )
        for row in result.scalars()
    ]


async def relationship_loads(
    session: AsyncSession, repository_id: str, keys: Collection[str] | None
) -> dict[str, StatementSite]:
    """The stored site of each relationship in *keys* (``SiteRelationship.key``),
    every relationship's with None: where it is declared and who reads it. One
    read, none with no *keys*."""
    if keys is not None and not keys:
        return {}
    result = await session.execute(
        select(StatementSiteRow)
        .where(
            StatementSiteRow.repository_id == repository_id,
            StatementSiteRow.relationship_json.is_not(None),
        )
        .order_by(StatementSiteRow.ordinal)
    )
    out: dict[str, StatementSite] = {}
    for row in result.scalars():
        rel = SiteRelationship.from_json(json.loads(row.relationship_json))
        if rel is not None and (keys is None or rel.key in keys) and rel.key not in out:
            out[rel.key] = StatementSite(
                row.file_path, row.line, row.channel, row.target, row.name, row.verb, row.via,
                relationship=rel,
            )  # fmt: skip
    return out


async def stored_sites_stamp(
    session: AsyncSession, repository_id: str
) -> tuple[str | None, dict[str, Any] | None]:
    """The fingerprint and inputs of the read that last wrote the sites, or Nones."""
    row = (
        await session.execute(
            select(StatementSitesStamp.fingerprint, StatementSitesStamp.inputs_json).where(
                StatementSitesStamp.repository_id == repository_id
            )
        )
    ).one_or_none()
    if row is None:
        return None, None
    return row.fingerprint, json.loads(row.inputs_json) if row.inputs_json else None


async def stored_sites_fingerprint(session: AsyncSession, repository_id: str) -> str | None:
    """The fingerprint of the read that last wrote the repository's sites, or None."""
    return (
        await session.execute(
            select(StatementSitesStamp.fingerprint).where(
                StatementSitesStamp.repository_id == repository_id
            )
        )
    ).scalar_one_or_none()


__all__ = [
    "clear_statement_sites",
    "list_statement_sites",
    "relationship_loads",
    "replace_statement_sites",
    "stamp_sites_fingerprint",
    "stored_sites_fingerprint",
    "stored_sites_stamp",
]
