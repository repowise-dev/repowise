"""Read .NET package declarations: ``<PackageReference>`` in a ``.csproj``, and ``packages.config``.

A ``.csproj`` is read by the MSBuild parser the .NET resolver uses
(:func:`~repowise.core.ingestion.resolvers.dotnet.msbuild.parse_csproj`), so
one parser serves both. ``<ProjectReference>`` entries point at sibling
projects and are skipped: those are containers, not external systems.
A legacy (.NET Framework) project lists its packages in ``packages.config``
instead, one ``<package id version>`` each; ``developmentDependency="true"``
marks a dev dependency. With central package management the versions come from
``Directory.Packages.props``, which declares no package by itself.
"""

from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree as ET

import structlog

from repowise.core.config_text import load_xml

from ..resolvers.dotnet.msbuild import (
    BUILD_PROPS,
    CENTRAL_PACKAGES,
    SharedProps,
    package_versions,
    parse_csproj,
)
from .base import ExternalSystemRecord
from .classifier import classify, display_name_for
from .io_kind import classify_io_kind

log = structlog.get_logger(__name__)

# .csproj filenames are repo-specific; the discovery layer matches "*.csproj".
filenames: tuple[str, ...] = ("packages.config", CENTRAL_PACKAGES)
version_inputs: tuple[str, ...] = (BUILD_PROPS,)
ecosystem: str = "nuget"
#: MSBuild project files that carry ``<PackageReference>`` entries.
PROJECT_SUFFIXES: tuple[str, ...] = (".csproj", ".fsproj", ".vbproj")


def _record(name: str, declared_in: str, version: str | None, is_dev: bool) -> ExternalSystemRecord:
    return ExternalSystemRecord(
        name=name,
        ecosystem=ecosystem,
        declared_in=declared_in,
        version=version.strip() if version else None,
        display_name=display_name_for(name.split(".")[-1]),
        category=classify(name),
        io_kind=classify_io_kind(name),
        is_dev_dep=is_dev,
    )


def parse(manifest_path: Path, repo_root: Path) -> list[ExternalSystemRecord]:
    return parse_many([manifest_path], repo_root)


def parse_many(manifest_paths: list[Path], repo_root: Path) -> list[ExternalSystemRecord]:
    """Declared packages of several manifests, each shared ``.props`` file read once."""
    cache: SharedProps = {}
    records: list[ExternalSystemRecord] = []
    for path in manifest_paths:
        try:
            records.extend(_parse(path, repo_root, cache))
        except Exception as exc:  # one unreadable file must not lose the others' packages
            log.warning("NuGet manifest skipped", path=str(path), error=str(exc))
    return records


def _parse(manifest_path: Path, repo_root: Path, cache: SharedProps) -> list[ExternalSystemRecord]:
    if manifest_path.name == CENTRAL_PACKAGES:
        return []
    declared_in = manifest_path.relative_to(repo_root).as_posix()
    if manifest_path.name.lower() == "packages.config":
        return _packages_config(manifest_path, declared_in)
    project = parse_csproj(manifest_path)
    if project is None:
        return []
    versions = package_versions(project, repo_root, cache)
    return [_record(name, declared_in, version, False) for name, version in versions.items()]


def _packages_config(manifest_path: Path, declared_in: str) -> list[ExternalSystemRecord]:
    try:
        root = load_xml(manifest_path.read_bytes(), manifest_path)
    except (OSError, ET.ParseError):
        return []
    records: list[ExternalSystemRecord] = []
    seen: set[str] = set()
    for elem in root.iter("package"):
        name = (elem.get("id") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        is_dev = (elem.get("developmentDependency") or "").strip().lower() == "true"
        records.append(_record(name, declared_in, elem.get("version"), is_dev))
    return records
