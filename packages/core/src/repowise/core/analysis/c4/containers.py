"""Assign files to C4 containers.

A container is a service of the repository (:mod:`repowise.core.build_units.services`):
a package its build declares, or a folder deployed from a Dockerfile. A package
at the repository root holds what no service below it does, and without one those
files are in no container. With no package at all, the top-level directories
holding production files stand in for what no deployed folder holds.
"""

from __future__ import annotations

from collections.abc import Iterable

from repowise.core.build_units.services import RepoServices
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


def _top_level(path: str) -> str:
    return path.split("/", 1)[0] if "/" in path else ""
