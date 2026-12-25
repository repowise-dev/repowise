"""What the stored index and the manifests say each service of a repository starts."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from repowise.core.build_units.services import RepoServices
from repowise.core.code_origin import path_origin

from .model import PROGRAM
from .programs import is_imported, is_plugin
from .store import load_entries

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

_EXTERNAL = "external:"
#: Modules a file imports to put an application on a web page, and for little else.
_MOUNTS = ("react-dom/client", "@angular/platform-browser", "@angular/platform-browser-dynamic")
#: Packages that draw into a web page. A component of a library imports them too.
_RENDERERS = (*_MOUNTS, "react-dom", "vue", "svelte", "preact", "solid-js/web")
#: The same packages where a server renders the page.
_SERVER_RENDERERS = ("react-dom/server", "vue/server-renderer", "svelte/server")


@dataclass(frozen=True)
class ServiceStarts:
    """What starts the code of one service. The default is a service nothing starts."""

    #: The kinds of its entries (:data:`.model.KINDS`).
    kinds: frozenset[str] = frozenset()
    #: A person starts it by name: a manifest installs its command, or Go builds it.
    is_command: bool = False
    #: A web page starts it, and nothing else does.
    in_browser: bool = False
    #: Its manifest says another program loads it.
    is_plugin: bool = False


async def load_service_starts(
    session: AsyncSession, repo_id: str, repo_path: Path, services: RepoServices
) -> dict[str, ServiceStarts] | None:
    """The starts of each service, by path (``""`` for the repo itself).

    None when the index has no entry list yet: that a service starts nothing is then
    not known.
    """
    listed = await load_entries(session, repo_id)
    if listed is None:
        return None
    kinds: dict[str, set[str]] = defaultdict(set)
    programs: dict[str, set[str]] = defaultdict(set)
    commands: set[str] = set()
    for entry in listed.entries:
        service = entry.program or ""
        kinds[service].add(entry.kind)
        if entry.kind == PROGRAM:
            programs[service].add(entry.file)
            if entry.source != entry.file or entry.file.endswith(".go"):
                commands.add(service)
    pages: dict[str, set[str]] = defaultdict(set)
    for file in await _page_starts(session, repo_id, set().union(*programs.values())):
        pages[services.service_of(file) or ""].add(file)

    def in_browser(path: str) -> bool:
        if programs[path]:
            return programs[path] <= pages[path]
        # A file that mounts a page may be what a library offers.
        return bool(pages[path]) and not is_imported(repo_path, services.manifests.get(path, ""))

    return {
        path: ServiceStarts(
            frozenset(kinds[path]),
            path in commands,
            in_browser(path),
            is_plugin(repo_path, services.manifests.get(path, "")),
        )
        for path in ("", *services.paths)
    }


async def _page_starts(session: AsyncSession, repo_id: str, programs: set[str]) -> set[str]:
    """The files a web page starts: a program an HTML page loads or that draws into a page,
    and a file that mounts one and that no other file imports."""
    from sqlalchemy import or_, select

    from repowise.core.persistence.models import GraphEdge

    imports: Any = select(GraphEdge.source_node_id, GraphEdge.target_node_id).where(
        GraphEdge.repository_id == repo_id, GraphEdge.edge_type == "imports"
    )
    drawn = or_(*(GraphEdge.target_node_id.like(f"{_EXTERNAL}{name}%") for name in _RENDERERS))
    found, mounting = set(), set()
    for source, target in await session.execute(
        imports.where(or_(GraphEdge.source_node_id.like("%.html"), drawn))
    ):
        package = target.removeprefix(_EXTERNAL)
        if package == target:
            found.add(target)
        elif not package.startswith(_SERVER_RENDERERS) and _is_one_of(package, _RENDERERS):
            found.add(source)
            if _is_one_of(package, _MOUNTS) and path_origin(source) == "production":
                mounting.add(source)
    rows = await session.execute(imports.where(GraphEdge.target_node_id.in_(sorted(mounting))))
    return (found & programs) | (mounting - {target for _, target in rows})


def _is_one_of(package: str, names: tuple[str, ...]) -> bool:
    return any(package == name or package.startswith(f"{name}/") for name in names)


__all__ = ["ServiceStarts", "load_service_starts"]
