"""Read .NET package declarations: ``<PackageReference>`` in a ``.csproj``, and ``packages.config``.

A ``.csproj`` is read by the MSBuild parser the .NET resolver uses
(:func:`~repowise.core.ingestion.resolvers.dotnet.msbuild.parse_csproj`), so
one parser serves both. ``<ProjectReference>`` entries point at sibling
projects and are skipped: those are containers, not external systems.
A legacy (.NET Framework) project lists its packages in ``packages.config``
instead, one ``<package id version>`` each; ``developmentDependency="true"``
marks a dev dependency.
"""

from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree as ET

from ..resolvers.dotnet.msbuild import parse_csproj
from .base import ExternalSystemRecord
from .classifier import classify, display_name_for
from .io_kind import classify_io_kind

# .csproj filenames are repo-specific; the discovery layer matches "*.csproj".
filenames: tuple[str, ...] = ("packages.config",)
ecosystem: str = "nuget"


def _record(name: str, declared_in: str, version: str | None, is_dev: bool) -> ExternalSystemRecord:
    return ExternalSystemRecord(
        name=name,
        ecosystem=ecosystem,
        declared_in=declared_in,
        version=version.strip() if version and version.strip() else None,
        display_name=display_name_for(name.split(".")[-1]),
        category=classify(name),
        io_kind=classify_io_kind(name),
        is_dev_dep=is_dev,
    )


def parse(manifest_path: Path, repo_root: Path) -> list[ExternalSystemRecord]:
    declared_in = manifest_path.relative_to(repo_root).as_posix()
    if manifest_path.name.lower() == "packages.config":
        return _packages_config(manifest_path, declared_in)
    project = parse_csproj(manifest_path)
    if project is None:
        return []
    records: list[ExternalSystemRecord] = []
    seen: set[str] = set()
    for name, version in project.package_versions:
        if name and name not in seen:
            seen.add(name)
            records.append(_record(name, declared_in, version, False))
    return records


def _packages_config(manifest_path: Path, declared_in: str) -> list[ExternalSystemRecord]:
    try:
        root = ET.parse(manifest_path).getroot()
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
