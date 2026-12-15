"""Parse PHP ``composer.json`` manifests through :class:`~..composer.ComposerManifest`.

``require`` is runtime and ``require-dev`` dev; a package in both is runtime.
Platform requirements (``php``, ``ext-*``, ``lib-*``, ``composer-plugin-api``)
are no package: every Composer package is named ``vendor/name``. A manifest in
``vendor/``, a test, fixture or example tree is not one the repo ships
(:func:`~..composer.is_package_dir`), and packages the repo's own manifests
name are dropped by the extractor (:func:`own_packages`).
"""

from __future__ import annotations

from pathlib import Path

from ..composer import COMPOSER_JSON, find_composer_manifests, is_package_dir, read_composer
from .base import ExternalSystemRecord
from .classifier import classify, display_name_for
from .io_kind import classify_io_kind

filenames: tuple[str, ...] = (COMPOSER_JSON,)
ecosystem: str = "composer"


def parse(manifest_path: Path, repo_root: Path) -> list[ExternalSystemRecord]:
    rel_dir = manifest_path.parent.relative_to(repo_root).as_posix()
    rel_dir = "" if rel_dir == "." else rel_dir
    if not is_package_dir(rel_dir):
        return []
    manifest = read_composer(manifest_path, rel_dir)
    if manifest is None:
        return []
    declared_in = manifest_path.relative_to(repo_root).as_posix()
    records: list[ExternalSystemRecord] = []
    seen: set[str] = set()
    for requires, is_dev in ((manifest.require, False), (manifest.require_dev, True)):
        for name, constraint in requires.items():
            key = name.lower()  # Composer compares package names case-insensitively
            if "/" not in key or key in seen:
                continue
            seen.add(key)
            records.append(
                ExternalSystemRecord(
                    name=name,
                    ecosystem=ecosystem,
                    declared_in=declared_in,
                    version=constraint.strip() or None,
                    display_name=display_name_for(name),
                    category=classify(name),
                    io_kind=classify_io_kind(name),
                    is_dev_dep=is_dev,
                )
            )
    return records


def own_packages(repo_root: Path) -> set[str]:
    """The lowercased names of the repo's own Composer packages."""
    return {m.name.lower() for m in find_composer_manifests(repo_root) if m.name}
