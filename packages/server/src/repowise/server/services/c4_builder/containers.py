"""Detect C4 L2 containers for an indexed repository.

A container is one of the repository's services, read from its stored build
units, with top-level directories standing in when it has no package
(:func:`repowise.core.analysis.c4.containers.assign_containers`). One read
decides both the containers and which one each file is in, so every level of the
model agrees.

Each container's ``language``, ``file_count``, and ``symbol_count`` are
aggregated from its files' ``graph_nodes`` rows; ``language`` counts code files
only. The name is the manifest's declared package name when the checkout is
readable.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.c4.containers import assign_containers, container_name
from repowise.core.analysis.kg_inputs import _dominant_language as _most_common_language
from repowise.core.build_units.services import NO_SERVICES, load_repo_services
from repowise.core.ids import ContainerId, render
from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.core.persistence import GraphNode

from .models import Container

_CODE_LANGUAGES = REGISTRY.code_languages()


async def detect_containers(
    session: AsyncSession,
    repository_id: str,
    *,
    root_name: str | None = None,
    local_path: str | None = None,
) -> tuple[list[Container], dict[str, str], list[GraphNode]]:
    """The containers of ``repository_id``, the container id of each file in one, and all files.

    A container is named by its manifest's package name, read from
    ``local_path`` when that checkout exists. Otherwise ``root_name`` (the
    repository name) labels the root container, which would serialize as the
    uninformative ``"."``, and any other container is named by its path.

    Stable ordering by ``path`` so the C4 diagram doesn't reshuffle between
    requests.
    """
    services = await load_repo_services(session, repository_id) or NO_SERVICES
    file_nodes = await _file_nodes(session, repository_id)
    owner = assign_containers(services, (n.node_id for n in file_nodes))

    grouped: dict[str, list[GraphNode]] = defaultdict(list)
    for node in file_nodes:
        if node.node_id in owner:
            grouped[owner[node.node_id]].append(node)

    fallback_root_name = (root_name or ".").strip() or "."
    checkout = Path(local_path) if local_path else None
    containers: list[Container] = []
    for root in sorted(grouped):
        nodes = grouped[root]
        lang = _dominant_language(nodes)
        name = container_name(checkout, services, root, fallback_root_name)
        containers.append(
            Container(
                id=container_id(root),
                name=name or root or fallback_root_name,
                path=root,
                language=lang,
                file_count=len(nodes),
                symbol_count=sum(n.symbol_count or 0 for n in nodes),
            )
        )
    return containers, {path: container_id(root) for path, root in owner.items()}, file_nodes


def container_id(path: str) -> str:
    """Stable id for a container path. Edge sources/targets use this form."""
    return render(ContainerId(path or "."))


async def _file_nodes(session: AsyncSession, repository_id: str) -> list[GraphNode]:
    """Every source file's graph row."""
    result = await session.execute(
        select(GraphNode).where(
            GraphNode.repository_id == repository_id,
            GraphNode.node_type == "file",
            # ``external:*`` nodes are unresolved-import / dependency targets,
            # not real source files — they must not become containers or inflate
            # file counts. Real external deps surface via the ext: mechanism.
            ~GraphNode.node_id.like("external:%"),
        )
    )
    return list(result.scalars())


def _dominant_language(nodes: list[GraphNode]) -> str:
    """Most common code language; markdown and config never name a container."""
    langs = [n.language for n in nodes if n.language in _CODE_LANGUAGES]
    return _most_common_language(langs) or "unknown"
