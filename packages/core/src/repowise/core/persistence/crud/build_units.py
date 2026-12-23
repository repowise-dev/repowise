"""CRUD operations for build units (``build_units``, ``build_unit_deps``, ``build_unit_files``).

A repository's units are written whole by every run that collected them and
read back into the same :class:`BuildUnitIndex`, so no reader re-reads a
manifest. An ecosystem whose reader failed keeps the rows it already had.
A unit's :class:`UnitFacts` are one JSON value in ``build_units.facts_json``
(:func:`facts_to_json`), NULL when it declares none.
"""

from __future__ import annotations

import json
from collections.abc import Collection
from dataclasses import asdict

from sqlalchemy import Select, and_, delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...build_units import BuildUnit, BuildUnitIndex, UnitFacts
from ...ingestion.declared_versions import DeclaredVersion
from ..models import BuildUnitDep, BuildUnitFile, BuildUnitRow
from ._shared import _BATCH_SIZE

_TABLES = (BuildUnitFile.__table__, BuildUnitDep.__table__, BuildUnitRow.__table__)


def _version_dict(version: DeclaredVersion) -> dict:
    out = asdict(version)
    if not out["via"]:
        del out["via"]
    return out


def facts_to_json(facts: UnitFacts) -> str | None:
    """*facts* as the stored JSON object, None when empty. Empty keys are left out.

    ``{"runtimes": [{"id", "version", "file", "line", "via"?}], "frameworks":
    [...], "sdk": {...}, "project_style": "sdk" | "legacy"}``.
    """
    if not facts:
        return None
    out: dict = {}
    if facts.runtimes:
        out["runtimes"] = [_version_dict(v) for v in facts.runtimes]
    if facts.frameworks:
        out["frameworks"] = [_version_dict(v) for v in facts.frameworks]
    if facts.sdk is not None:
        out["sdk"] = _version_dict(facts.sdk)
    if facts.project_style:
        out["project_style"] = facts.project_style
    return json.dumps(out, sort_keys=True)


_VERSION_FIELDS = ("id", "version", "file", "line", "via")


def _version(data: dict) -> DeclaredVersion:
    return DeclaredVersion(**{k: data[k] for k in _VERSION_FIELDS if k in data})


def facts_from_json(text: str | None) -> UnitFacts:
    """The :class:`UnitFacts` a ``facts_json`` value holds; empty for NULL.

    Keys this version does not know are ignored, and a value it cannot read
    gives empty facts rather than failing the whole read of the units.
    """
    if not text:
        return UnitFacts()
    try:
        data = json.loads(text)
        sdk = data.get("sdk")
        return UnitFacts(
            runtimes=tuple(_version(v) for v in data.get("runtimes", ())),
            frameworks=tuple(_version(v) for v in data.get("frameworks", ())),
            sdk=_version(sdk) if sdk else None,
            project_style=data.get("project_style", ""),
        )
    except (ValueError, TypeError, KeyError, AttributeError):
        return UnitFacts()


async def replace_build_units(
    session: AsyncSession, repository_id: str, index: BuildUnitIndex
) -> int:
    """Replace the repository's stored units with *index*; returns the units written.

    One delete per table, then bulk inserts, so a file or unit the index no
    longer has (a deleted file, a removed workspace member) leaves no row.
    The stored rows of each of ``index.failed_ecosystems`` are kept instead
    (:func:`_keep_failed`), so one broken reader never empties its ecosystem.
    """
    if index.failed_ecosystems:
        index = _keep_failed(
            index, await _read(session, repository_id, index.failed_ecosystems)
        )
    units = [
        {
            "repository_id": repository_id,
            "unit_id": unit.id,
            "ecosystem": unit.ecosystem,
            "name": unit.name,
            "root": unit.root,
            "manifest": unit.manifest,
            "source": unit.source,
            "facts_json": facts_to_json(unit.facts),
        }
        for unit in index.units.values()
    ]
    deps = [
        {"repository_id": repository_id, "unit_id": unit.id, "dep_unit_id": dep}
        for unit in index.units.values()
        for dep in unit.deps
    ]
    files = [
        {"repository_id": repository_id, "path": path, "unit_id": unit_id}
        for path, unit_ids in index.file_owners.items()
        for unit_id in unit_ids
    ]
    for table in _TABLES:
        await session.execute(delete(table).where(table.c.repository_id == repository_id))
    for table, rows in (
        (BuildUnitRow.__table__, units),
        (BuildUnitDep.__table__, deps),
        (BuildUnitFile.__table__, files),
    ):
        for i in range(0, len(rows), _BATCH_SIZE):
            await session.execute(insert(table), rows[i : i + _BATCH_SIZE])
    await session.flush()
    return len(units)


def _keep_failed(fresh: BuildUnitIndex, kept: BuildUnitIndex) -> BuildUnitIndex:
    """*fresh* with the stored units of its failed ecosystems, *kept*, put back.

    A specific unit wins at a root over a ``manifest:`` fallback unit, in
    both directions. A failed reader left its manifests undecided, so the
    fallback may have given their roots ``manifest:`` units: one at the root
    of a kept unit stands in for it and is dropped, with the fresh units of a
    failed ecosystem (a reader that failed produced none). When the fallback
    itself failed, a kept ``manifest:`` unit at the root of a fresh unit is
    dropped instead. A kept unit keeps its stored deps. A kept file row stays
    only while *fresh* still owns the path, so a deleted file leaves no row; a
    path *fresh* gave only to a dropped unit goes back to its kept owners.
    """
    dropped = {uid for uid, unit in fresh.units.items() if unit.ecosystem in fresh.failed_ecosystems}
    dropped |= set(kept.units) & set(fresh.units)
    dropped |= _fallbacks_at(fresh, {unit.root for unit in kept.units.values()})
    units = {uid: unit for uid, unit in fresh.units.items() if uid not in dropped}
    stale = _fallbacks_at(kept, {unit.root for unit in units.values()})
    units.update((uid, unit) for uid, unit in kept.units.items() if uid not in stale)
    owners: dict[str, tuple[str, ...]] = {}
    for path, ids in fresh.file_owners.items():
        merged = tuple(uid for uid in ids if uid not in dropped) + tuple(
            uid for uid in kept.file_owners.get(path, ()) if uid not in stale
        )
        if merged:
            owners[path] = merged
    return BuildUnitIndex(units=units, file_owners=owners)


def _fallbacks_at(index: BuildUnitIndex, roots: set[str]) -> set[str]:
    """Ids of *index*'s ``manifest:`` fallback units whose root is one of *roots*."""
    return {
        uid for uid, unit in index.units.items() if unit.ecosystem == "manifest" and unit.root in roots
    }


async def load_build_units(session: AsyncSession, repository_id: str) -> BuildUnitIndex:
    """The repository's stored units as a :class:`BuildUnitIndex`; empty when none are stored."""
    return await _read(session, repository_id)


async def _read(
    session: AsyncSession, repository_id: str, ecosystems: Collection[str] | None = None
) -> BuildUnitIndex:
    """The stored units of *repository_id*, only those of *ecosystems* when given."""
    units = await _read_units(session, repository_id, ecosystems)
    owners: dict[str, list[str]] = {}
    file_rows = select(BuildUnitFile.path, BuildUnitFile.unit_id).where(
        BuildUnitFile.repository_id == repository_id
    )
    for path, unit_id in await session.execute(_kept(file_rows, BuildUnitFile, ecosystems)):
        owners.setdefault(path, []).append(unit_id)
    return BuildUnitIndex(units=units, file_owners={p: tuple(ids) for p, ids in owners.items()})


async def _read_units(
    session: AsyncSession, repository_id: str, ecosystems: Collection[str] | None = None
) -> dict[str, BuildUnit]:
    """The stored units by id with their deps, without the files they own."""
    unit_filter = BuildUnitRow.repository_id == repository_id
    if ecosystems is not None:
        unit_filter = and_(unit_filter, BuildUnitRow.ecosystem.in_(sorted(ecosystems)))
    deps: dict[str, list[str]] = {}
    dep_rows = select(BuildUnitDep.unit_id, BuildUnitDep.dep_unit_id).where(
        BuildUnitDep.repository_id == repository_id
    )
    for unit_id, dep in await session.execute(_kept(dep_rows, BuildUnitDep, ecosystems)):
        deps.setdefault(unit_id, []).append(dep)
    return {
        row.unit_id: BuildUnit(
            id=row.unit_id,
            ecosystem=row.ecosystem,
            name=row.name,
            root=row.root,
            manifest=row.manifest,
            source=row.source,
            deps=tuple(sorted(deps.get(row.unit_id, ()))),
            facts=facts_from_json(row.facts_json),
        )
        for row in await session.execute(
            select(
                BuildUnitRow.unit_id,
                BuildUnitRow.ecosystem,
                BuildUnitRow.name,
                BuildUnitRow.root,
                BuildUnitRow.manifest,
                BuildUnitRow.source,
                BuildUnitRow.facts_json,
            ).where(unit_filter)
        )
    }


async def has_build_units(session: AsyncSession, repository_id: str) -> bool:
    """Whether any unit is stored for the repository."""
    rows = select(BuildUnitRow.unit_id).where(BuildUnitRow.repository_id == repository_id)
    return await session.scalar(rows.limit(1)) is not None


async def load_build_unit_rows(session: AsyncSession, repository_id: str) -> list[BuildUnit]:
    """The repository's stored units alone, for a reader that needs no file owners."""
    units = await _read_units(session, repository_id)
    return [units[uid] for uid in sorted(units)]


async def load_owned_files(
    session: AsyncSession, repository_id: str, unit_ids: Collection[str]
) -> dict[str, list[str]]:
    """The stored files of each of *unit_ids*, by unit id."""
    out: dict[str, list[str]] = {}
    rows = select(BuildUnitFile.unit_id, BuildUnitFile.path).where(
        BuildUnitFile.repository_id == repository_id, BuildUnitFile.unit_id.in_(sorted(unit_ids))
    )
    for unit_id, path in await session.execute(rows):
        out.setdefault(unit_id, []).append(path)
    return out


def _kept(stmt: Select, model: type, ecosystems: Collection[str] | None) -> Select:
    """*stmt* over *model*'s rows, limited to units of *ecosystems* when given."""
    if ecosystems is None:
        return stmt
    return stmt.join(
        BuildUnitRow,
        and_(
            BuildUnitRow.repository_id == model.repository_id,
            BuildUnitRow.unit_id == model.unit_id,
        ),
    ).where(BuildUnitRow.ecosystem.in_(sorted(ecosystems)))


__all__ = [
    "load_build_unit_rows",
    "load_build_units",
    "load_owned_files",
    "replace_build_units",
]
