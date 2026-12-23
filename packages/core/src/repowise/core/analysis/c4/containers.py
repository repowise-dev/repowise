"""Assign files to C4 containers.

A container is a service of the repository (:mod:`repowise.core.build_units.services`):
a package its build declares, or a folder deployed from a Dockerfile. A package
at the repository root holds what no service below it does, and without one those
files are in no container. With no package and no service at all, the top-level
directories holding production files stand in.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from repowise.core.build_units.services import RepoServices
from repowise.core.ingestion.workspace_members import manifest_package_name
from repowise.core.support_paths import is_test_or_example_path


def assign_containers(services: RepoServices, file_paths: Iterable[str]) -> dict[str, str]:
    """Map each file in a container to the container's path, ``""`` for the repository root."""
    paths = list(file_paths)
    if not services.paths and "" not in services.manifests:
        tops = {_top_level(p) for p in paths if not is_test_or_example_path(p)}
        return {p: top for p in paths if (top := _top_level(p)) in tops}
    outside = "" if "" in services.manifests else None
    owner: dict[str, str] = {}
    for path in paths:
        container = services.service_of(path) or outside
        if container is not None:
            owner[path] = container
    return owner


def container_name(repo_root: Path | None, services: RepoServices, container: str) -> str | None:
    """The package name the container's manifest declares, read from the checkout."""
    # Ceiling: needs the checkout on disk; persisting names at index time lifts it.
    manifest = services.manifests.get(container)
    if manifest is None or repo_root is None or not repo_root.is_dir():
        return None
    return manifest_package_name(repo_root / manifest) or None


def _top_level(path: str) -> str:
    return path.split("/", 1)[0] if "/" in path else ""
