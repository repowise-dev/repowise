"""The services of one repo: the parts links, maps and containers are drawn between.

A service is a build unit below the repo root, named by :mod:`.names`. A repo with
none is one service, the repo itself (``None``). Four cases the unit list alone
does not settle:

- **Two package units on one root** (a Python server and its npm workspace):
  the file's language picks. Of the units with code of their own, the first by
  manifest name keeps the folder, so the ids do not move as the code grows, and
  the others are named by their manifest (``pyproject.toml``).
- **A Dockerfile with code beside it and no package around it** is a service: a
  Go program without a ``go.mod`` is still built and run on its own.
- **Tests, examples, vendored and tooling folders** are not (``code_origin``).
- **A unit declared in a build file** (``CMakeLists.txt``, a Bazel ``BUILD``) is
  a target inside a program, not a package root, so it is not one either.

A service's path is all it takes to place a file, so a stored graph's nodes
rebuild the same answer (:meth:`RepoServices.from_paths`).
"""

from __future__ import annotations

import hashlib
import json
import posixpath
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from repowise.core.build_units.model import (
    BuildUnit,
    BuildUnitIndex,
    build_file_languages,
    path_language,
)
from repowise.core.build_units.names import assign_names, root_name
from repowise.core.code_origin import NON_SERVING_ORIGINS, path_origin
from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.core.support_paths import is_example_path

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

_DOCKERFILE = "dockerfile"
_CODE_LANGUAGES = (
    frozenset(spec.tag for spec in REGISTRY.all_specs() if spec.is_code)
    - REGISTRY.infra_languages()
)


@dataclass(frozen=True)
class RepoServices:
    """Every service path of one repo, and which one a file belongs to.

    ``names`` are names already settled, as a stored graph shows them.
    ``manifests`` is the package manifest of each service that has one, and
    ``packages`` the name it declares; ``""`` is a package at the repo root.
    """

    paths: tuple[str, ...] = ()
    names: Mapping[str, str] = field(default_factory=dict)
    manifests: Mapping[str, str] = field(default_factory=dict, compare=False)
    packages: Mapping[str, str] = field(default_factory=dict, compare=False)
    _assigned: dict[str, str] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )
    _folders: frozenset[str] = field(init=False, repr=False, compare=False)
    _manifests: Mapping[str, tuple[tuple[str, frozenset[str]], ...]] = field(
        init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        folders: set[str] = set()
        manifests: dict[str, list[tuple[str, frozenset[str]]]] = {}
        for path in sorted(set(self.paths)):
            if REGISTRY.is_package_manifest(path):
                manifests.setdefault(posixpath.dirname(path), []).append(
                    (path, REGISTRY.package_manifest_languages(path))
                )
            else:
                folders.add(path)
        object.__setattr__(self, "paths", tuple(sorted(set(self.paths))))
        object.__setattr__(self, "_folders", frozenset(folders))
        object.__setattr__(self, "_manifests", {d: tuple(m) for d, m in manifests.items()})

    @classmethod
    def from_paths(cls, paths: Iterable[str]) -> RepoServices:
        """The services at *paths*, as a stored graph's nodes name them."""
        return cls(tuple(paths))

    def service_of(self, file_path: str) -> str | None:
        """The path of the service *file_path* belongs to, None for the repo itself."""
        path = file_path.replace("\\", "/")
        language = path_language(path) if self._manifests else ""
        parts = path.split("/")[:-1]
        for depth in range(len(parts), -1, -1):
            folder = "/".join(parts[:depth])
            for manifest, languages in self._manifests.get(folder, ()):
                if path == manifest or language in languages:
                    return manifest
            if folder in self._folders:
                return folder
        return None

    def name_of(self, service: str | None, repo: str = "") -> str:
        """What to call the service at *service* (:mod:`.names`), on every surface.

        The repo itself goes by *repo* (:func:`.names.root_name`). A second package at the repo root that has
        the repo's name goes by its manifest.
        """
        if not service:
            return root_name(repo, (self.name_of(path, repo) for path in self.paths))
        if service in self.names:
            return self.names[service]
        if not self._assigned:
            self._assigned.update(assign_names({p: self.packages.get(p, "") for p in self.paths}))
        name = self._assigned.get(service) or posixpath.basename(service)
        return service if name == repo and REGISTRY.is_package_manifest(service) else name

    def fingerprint(self) -> str:
        """Changes when a file could be placed in another service."""
        return hashlib.sha256(json.dumps(self.paths).encode()).hexdigest()[:16]


#: A repo that is one service.
NO_SERVICES = RepoServices()


def services_from_units(
    units: Iterable[BuildUnit],
    owned_files: Mapping[str, Iterable[str]],
    files: Iterable[str],
) -> RepoServices:
    """The services among *units*.

    *owned_files* maps a unit id to its stored files and is read only for units
    sharing a root (:func:`shared_root_units`). *files* are the repo's indexed
    files, read only to find Dockerfile folders (:func:`dockerfile_folders`).
    """
    packages = [u for u in units if not build_file_languages(u) and _serves(u.root)]
    paths: set[str] = set()
    declared: dict[str, str] = {}
    manifests: dict[str, str] = {}
    by_root: dict[str, list[BuildUnit]] = {}
    for unit in packages:
        by_root.setdefault(unit.root, []).append(unit)
    for root, at_root in by_root.items():
        if root:
            paths.add(root)
        first, secondary = _first_and_others(at_root, owned_files)
        for unit in secondary:
            paths.add(unit.manifest)
            declared[unit.manifest] = unit.name
            manifests[unit.manifest] = unit.manifest
        declared[root] = first.name
        manifests[root] = first.manifest
    folders = {root for root in by_root if root}
    paths.update(d for d in dockerfile_folders(files) if not _inside(d, folders))
    return RepoServices(tuple(paths), {}, manifests, declared)


def services_of_index(index: BuildUnitIndex, files: Iterable[str]) -> RepoServices:
    """The services among the units a build just collected, before they are stored."""
    shared = shared_root_units(index.units.values())
    owned: dict[str, list[str]] = {}
    for path, unit_ids in index.file_owners.items() if shared else ():
        for unit_id in shared.intersection(unit_ids):
            owned.setdefault(unit_id, []).append(path)
    return services_from_units(index.units.values(), owned, files)


def services_of_build(graph_builder: Any) -> RepoServices:
    """The services :func:`load_repo_services` reads once *graph_builder*'s index is stored."""
    from repowise.core.analysis.external_systems.links import IMPORT_TARGET_LANGUAGES

    units = getattr(graph_builder, "build_units", None)
    if units is None:
        return NO_SERVICES
    files = (
        node
        for node, data in graph_builder.graph().nodes(data=True)
        if data.get("node_type") == "file"
        and data.get("language", "unknown") not in IMPORT_TARGET_LANGUAGES
    )
    return services_of_index(units, files)


def shared_root_units(units: Iterable[BuildUnit]) -> set[str]:
    """Ids of the package units that share their root with another."""
    by_root: dict[str, list[str]] = {}
    for unit in units:
        if not build_file_languages(unit):
            by_root.setdefault(unit.root, []).append(unit.id)
    return {uid for ids in by_root.values() if len(ids) > 1 for uid in ids}


def _first_and_others(
    at_root: list[BuildUnit], owned_files: Mapping[str, Iterable[str]]
) -> tuple[BuildUnit, list[BuildUnit]]:
    """The first unit with code at one root, and the others that need a name of their own.

    Units building the same languages are one program (a Maven and a Gradle
    build of it), and one with no shipped code in its languages is build tooling.
    """
    ordered = sorted(at_root, key=lambda u: (u.manifest, u.id))
    first = ordered[0]
    if len(ordered) == 1:
        return first, []
    taken: set[str] = set()
    out: list[BuildUnit] = []
    for unit in ordered:
        languages = REGISTRY.package_manifest_languages(unit.manifest)
        if not any(
            path_language(path) in languages and _ships(path)
            for path in owned_files.get(unit.id, ())
        ):
            continue
        if not taken:
            first = unit
        elif taken.isdisjoint(languages):
            out.append(unit)
        taken |= languages
    return first, out


def dockerfile_folders(files: Iterable[str]) -> set[str]:
    """Folders below the repo root holding a Dockerfile and, at any depth, shipped code."""
    paths = list(files)
    folders = {
        folder
        for path in paths
        if path_language(path) == _DOCKERFILE
        and (folder := posixpath.dirname(path))
        and _serves(folder)
    }
    found: set[str] = set()
    for path in paths:
        if len(found) == len(folders):
            break
        parts = path.split("/")
        around = {"/".join(parts[:depth]) for depth in range(1, len(parts))} & folders
        # One file is enough for a folder, and whether it ships is the slow question.
        if around - found and path_language(path) in _CODE_LANGUAGES and _ships(path):
            found |= around
    return found


def _inside(folder: str, roots: set[str]) -> bool:
    parts = folder.split("/")
    return any("/".join(parts[:depth]) in roots for depth in range(1, len(parts) + 1))


def _ships(path: str) -> bool:
    # By path alone, so the answer does not wait for the health pass that stores
    # origins. Ceiling: a file only its header marks generated counts as shipped.
    return path_origin(path) not in NON_SERVING_ORIGINS and not is_example_path(path)


def _serves(folder: str) -> bool:
    """Whether code in *folder* can be a service of the system, judged by its path."""
    return not folder or _ships(f"{folder}/_")


async def load_repo_services(session: AsyncSession, repository_id: str) -> RepoServices | None:
    """The services of a repository, from its stored build units and files.

    None when they are not known: the index has no units, and an older build
    wrote it, so it cannot say that the repo has none. A caller with stored rows
    keeps the services those were placed in.
    """
    from sqlalchemy import select

    from repowise.core.ingestion.graph_fingerprint import graph_fingerprint
    from repowise.core.persistence.crud.build_units import load_build_unit_rows
    from repowise.core.persistence.models import Repository

    units = await load_build_unit_rows(session, repository_id)
    if not units:
        # Ceiling: a repo of Dockerfile folders alone, with an older index and no
        # stored rows, is one service until it is indexed again.
        written_by = await session.scalar(
            select(Repository.graph_edges_parser_fingerprint).where(Repository.id == repository_id)
        )
        if written_by != graph_fingerprint():
            return None
    return await services_of_units(session, repository_id, units)


async def services_of_units(
    session: AsyncSession, repository_id: str, units: Sequence[BuildUnit]
) -> RepoServices:
    """The services among *units*, a repository's stored build units already read."""
    from sqlalchemy import select

    from repowise.core.persistence.crud import indexed_file
    from repowise.core.persistence.crud.build_units import load_owned_files
    from repowise.core.persistence.models import GraphNode

    shared = shared_root_units(units)
    owned: Mapping[str, Iterable[str]] = (
        await load_owned_files(session, repository_id, shared) if shared else {}
    )
    file_rows: Any = select(GraphNode.node_id).where(
        GraphNode.repository_id == repository_id, indexed_file()
    )
    has_docker = await session.scalar(file_rows.where(GraphNode.language == _DOCKERFILE).limit(1))
    files = list(await session.scalars(file_rows)) if has_docker else []
    return services_from_units(units, owned, files)


async def load_libraries(
    session: AsyncSession, repository_id: str, services: RepoServices
) -> dict[str, tuple[str, ...]]:
    """The other services whose code each service ships, by path (``""`` for the repo itself).

    What a package depends on inside the repo, and what that depends on
    (:func:`load_package_dependencies`).
    """
    deps: dict[str, set[str]] = {}
    for source, target in await load_package_dependencies(session, repository_id, services):
        deps.setdefault(source, set()).add(target)
    return {path: tuple(sorted(found)) for path in deps if (found := _reachable(path, deps))}


async def load_package_dependencies(
    session: AsyncSession, repository_id: str, services: RepoServices
) -> dict[tuple[str, str], BuildUnit]:
    """``(service, another its manifest declares a dependency on)``, with the package declaring it.

    By path, ``""`` for the repo itself, which is never the one depended on. A
    package that is no service, a test or an example, is on neither side. An npm
    manifest names its linter settings and test helpers beside what it runs, so
    there a dependency counts when shipped code imports it.
    """
    from repowise.core.persistence.crud.build_units import load_build_unit_rows

    packages = [
        u
        for u in await load_build_unit_rows(session, repository_id)
        if not build_file_languages(u)
    ]
    at = {u.id: u.manifest if u.manifest in services.paths else u.root for u in packages}
    known = {"", *services.paths}
    declared: dict[tuple[str, str], BuildUnit] = {}
    # An npm manifest first: what it and another both declare needs the import too.
    for unit in sorted(packages, key=lambda u: (u.ecosystem != "npm", u.id)):
        source = at[unit.id]
        if source not in known:
            continue
        for target in {at[d] for d in unit.deps if d in at} & known - {source, ""}:
            declared.setdefault((source, target), unit)
    by_import = {pair for pair, unit in declared.items() if unit.ecosystem == "npm"}
    if by_import:
        by_import -= await _imports_between(session, repository_id, services)
    return {pair: declared[pair] for pair in sorted(declared.keys() - by_import)}


async def _imports_between(
    session: AsyncSession, repository_id: str, services: RepoServices
) -> set[tuple[str, str]]:
    """``(service, another one it imports)`` over the shipped files of the stored graph."""
    from sqlalchemy import select

    from repowise.core.persistence.models import GraphEdge

    rows: Any = select(GraphEdge.source_node_id, GraphEdge.target_node_id).where(
        GraphEdge.repository_id == repository_id,
        GraphEdge.edge_type == "imports",
        GraphEdge.target_node_id.not_like("external:%"),
    )
    placed: dict[str, str] = {}

    def place(path: str) -> str:
        if path not in placed:
            placed[path] = services.service_of(path) or ""
        return placed[path]

    # Most imports stay inside one service, and judging a path is the slow part.
    between: dict[str, set[str]] = {}
    for source, target in await session.execute(rows):
        if place(source) != (imported := place(target)):
            between.setdefault(source, set()).add(imported)
    return {(place(s), t) for s, targets in between.items() if _ships(s) for t in targets}


def _reachable(start: str, deps: Mapping[str, set[str]]) -> set[str]:
    found: set[str] = set()
    todo = [start]
    while todo:
        new = deps.get(todo.pop(), set()) - found - {start}
        found |= new
        todo.extend(new)
    return found


__all__ = [
    "NO_SERVICES",
    "RepoServices",
    "dockerfile_folders",
    "load_libraries",
    "load_package_dependencies",
    "load_repo_services",
    "services_from_units",
    "services_of_index",
    "services_of_units",
    "shared_root_units",
]
