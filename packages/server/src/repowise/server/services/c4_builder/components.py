"""Detect C4 L3 components inside a single container.

A component is a meaningful child directory of the container. Two refinements
keep the view legible:

* **Pass-through roots are skipped.** A leading build-convention directory
  (``src``/``lib``/``app``/…) carries no architectural meaning, so a file at
  ``packages/ui/src/health/x.tsx`` is grouped under ``health`` rather than a
  single giant ``src``. This is the "one more level where it adds clarity"
  rule — the displayed level tracks the real feature directory.
* **Files at the container root** (or only inside pass-through dirs) collapse
  into one synthetic bucket labeled ``(root)`` — never the leaky ``_root``
  token, which used to reach the API verbatim.

A container's files are the ones the container detection gave it, so a
root container does not absorb another container's tree.

Returns the components plus a ``file_index`` mapping each owned file path to
its component id — relations.py reuses this index to roll file->file edges up
to component->component edges.
"""

from __future__ import annotations

import logging
import posixpath
from collections import defaultdict
from collections.abc import Iterable, Mapping

from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.fsutils import strip_dir_prefix
from repowise.core.ids import ComponentId, InvalidNodeIdError, render
from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.core.persistence import GraphNode

from .containers import container_id, file_nodes_of
from .models import Component, Container

logger = logging.getLogger(__name__)

# Source-root directories that carry no architectural meaning — skipped so a
# component reflects the real feature directory beneath them. Deliberately only
# genuine source roots (not build-output dirs like ``dist``, which we do want
# to surface as their own component if indexed).
_PASS_THROUGH_DIRS = frozenset({"src", "lib", "app", "source"})

# Display label for the bucket of files that sit at the container root.
# Chosen so it never serializes the old "_root" token.
ROOT_BUCKET_LABEL = "(root)"


def component_id(component_path: str, *, is_root_bucket: bool = False) -> str:
    """Stable id for a component, keyed on its repo-relative directory."""
    return render(ComponentId(component_path or ".", is_root_bucket=is_root_bucket))


def _component_for(
    file_path: str, container_path: str, root_label: str
) -> tuple[str, str, str] | None:
    """Return ``(component_id, name, path)`` for a file's owning component.

    Skips leading pass-through directories; files with no meaningful directory
    fall into the ``(root)`` bucket.

    ``None`` when the directory name has no unambiguous id — a directory
    ending in the reserved root marker. One odd directory costs its own
    component, not the whole view.
    """
    # Two packages in one folder: the second is named by its manifest, and the
    # directories are the same, so its ids start with the manifest.
    by_manifest = REGISTRY.is_package_manifest(container_path)
    folder = posixpath.dirname(container_path) if by_manifest else container_path
    rel = strip_dir_prefix(file_path, folder)
    dirs = rel.split("/")[:-1]  # directory segments only (drop the filename)

    i = 0
    while i < len(dirs) and dirs[i] in _PASS_THROUGH_DIRS:
        i += 1

    if i >= len(dirs):
        base = container_path or "."
        return component_id(base, is_root_bucket=True), root_label, base

    name = dirs[i]
    rel_dir = "/".join(dirs[: i + 1])
    path = f"{folder}/{rel_dir}" if folder else rel_dir
    try:
        return component_id(f"{container_path}/{rel_dir}" if by_manifest else path), name, path
    except InvalidNodeIdError:
        logger.warning("c4_component_path_unrenderable path=%s", path)
        return None


async def detect_components(
    session: AsyncSession,
    repository_id: str,
    containers: Iterable[Container],
    file_to_container: Mapping[str, str],
    *,
    root_label: str = ROOT_BUCKET_LABEL,
) -> dict[str, tuple[list[Component], dict[str, str]]]:
    """``{container id: (components, file_index)}`` for *containers*, in one query.

    ``file_to_container`` is :func:`.containers.detect_containers`'s, and
    ``file_index`` maps every file of the container to the id of its component.
    ``root_label`` names the container-root bucket.
    """
    owned: dict[str, list[GraphNode]] = defaultdict(list)
    for node in await file_nodes_of(session, repository_id):
        if node.node_id in file_to_container:
            owned[file_to_container[node.node_id]].append(node)
    return {
        c.id: _bucket_into_components(owned.get(c.id, []), c.path, root_label)
        for c in containers
    }


def _bucket_into_components(
    file_nodes: list[GraphNode], container_path: str, root_label: str
) -> tuple[list[Component], dict[str, str]]:
    """Group a container's files into components. Pure — no session."""
    bucket: dict[str, list[GraphNode]] = defaultdict(list)
    meta: dict[str, tuple[str, str]] = {}  # comp_id -> (name, path)
    file_owner: dict[str, str] = {}
    cid = container_id(container_path)
    for node in file_nodes:
        resolved = _component_for(node.node_id, container_path, root_label)
        if resolved is None:
            continue
        comp_id, name, path = resolved
        bucket[comp_id].append(node)
        meta[comp_id] = (name, path)
        file_owner[node.node_id] = comp_id

    components: list[Component] = []
    for comp_id in sorted(bucket, key=lambda c: meta[c][1]):
        nodes = bucket[comp_id]
        name, path = meta[comp_id]
        components.append(
            Component(
                id=comp_id,
                name=name,
                path=path,
                container_id=cid,
                file_count=len(nodes),
                symbol_count=sum(n.symbol_count or 0 for n in nodes),
            )
        )
    return components, file_owner


__all__ = [
    "ROOT_BUCKET_LABEL",
    "component_id",
    "detect_components",
]
