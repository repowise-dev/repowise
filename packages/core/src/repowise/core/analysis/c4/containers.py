"""Assign files to C4 containers.

A container is a service of the repository (:mod:`repowise.core.build_units.services`):
a package its build declares, or a folder deployed from a Dockerfile. A package
at the repository root holds what no service below it does, and without one those
files are in no container. With no package at all, the top-level directories
holding production files stand in for what no deployed folder holds.
"""

from __future__ import annotations

import posixpath
from collections.abc import Iterable
from pathlib import Path

from repowise.core.build_units.services import RepoServices
from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.core.ingestion.workspace_members import manifest_package_name
from repowise.core.support_paths import is_test_or_example_path


def assign_containers(services: RepoServices, file_paths: Iterable[str]) -> dict[str, str]:
    """Map each file in a container to the container's path, ``""`` for the repository root."""
    paths = list(file_paths)
    stand_ins: set[str] = set()
    if not services.manifests:
        stand_ins = {_top_level(p) for p in paths if not is_test_or_example_path(p)}
    outside = "" if "" in services.manifests or "" in stand_ins else None
    owner: dict[str, str] = {}
    for path in paths:
        top = _top_level(path)
        container = services.service_of(path) or (top if top in stand_ins else outside)
        if container is not None:
            owner[path] = container
    return owner


def container_name(
    repo_root: Path | None, services: RepoServices, container: str, repo_name: str
) -> str | None:
    """The package name the container's manifest declares, read from the checkout.

    A second package in a folder goes by its manifest when both have one name.
    """
    name = _declared_name(repo_root, services, container)
    if name and REGISTRY.is_package_manifest(container):
        folder = posixpath.dirname(container)
        if name == (_declared_name(repo_root, services, folder) or folder or repo_name):
            return container
    return name


def _declared_name(repo_root: Path | None, services: RepoServices, container: str) -> str | None:
    # Ceiling: needs the checkout on disk. Without it only a package that shares
    # its folder has a name; persisting them all at index time lifts it.
    manifest = services.manifests.get(container)
    if manifest is not None and repo_root is not None and repo_root.is_dir():
        name = manifest_package_name(repo_root / manifest)
        if name:
            return name
    return services.names.get(container)


def _top_level(path: str) -> str:
    return path.split("/", 1)[0] if "/" in path else ""
