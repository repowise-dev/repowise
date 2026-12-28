"""Build units for tests that name a repository's manifests and have no files on disk."""

from __future__ import annotations

import posixpath
from typing import TYPE_CHECKING

from repowise.core.build_units import BuildUnit
from repowise.core.build_units.model import BuildUnitIndex
from repowise.core.build_units.services import RepoServices, services_from_units
from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.core.persistence.crud.build_units import replace_build_units

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from sqlalchemy.ext.asyncio import AsyncSession


def units_at(paths: Iterable[str], names: Mapping[str, str] | None = None) -> list[BuildUnit]:
    """A build unit for each package manifest among *paths*, *names* by manifest."""
    names = names or {}
    return [
        BuildUnit(f"test:{p}", "test", names.get(p) or posixpath.basename(root) or ".", root, p, p)
        for p in paths
        if REGISTRY.is_package_manifest(p)
        for root in (posixpath.dirname(p),)
    ]


def services_at(paths: Iterable[str]) -> RepoServices:
    """The services of a repository whose manifests are among *paths*."""
    return services_from_units(units_at(paths), {}, ())


async def store_units_at(
    session: AsyncSession,
    repository_id: str,
    paths: Iterable[str],
    names: Mapping[str, str] | None = None,
) -> None:
    """Store the build units of a repository holding *paths*."""
    paths = list(paths)
    await replace_build_units(
        session, repository_id, BuildUnitIndex.from_units(units_at(paths, names), paths)
    )
