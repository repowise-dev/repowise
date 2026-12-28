"""Parse Rust ``Cargo.toml`` manifests.

Captures ``[dependencies]``, ``[dev-dependencies]``, ``[build-dependencies]``,
both at the top level and under every ``[target.<cfg or triple>]`` table.
Workspace members and path/git dependencies are skipped — those are
first-party containers, not external systems. A ``{ workspace = true }``
dependency takes its version, rename and path or git source from the
``[workspace.dependencies]`` entry of its name.
"""

from __future__ import annotations

from pathlib import Path

from repowise.core.config_text import load_toml

try:
    import tomllib  # type: ignore[import-not-found]
except ModuleNotFoundError:  # pragma: no cover — Python <3.11
    import tomli as tomllib  # type: ignore[no-redef]

import structlog

from .base import ExternalSystemRecord
from .classifier import classify, display_name_for
from .io_kind import classify_io_kind

log = structlog.get_logger(__name__)

filenames: tuple[str, ...] = ("Cargo.toml",)
ecosystem: str = "cargo"

# The parsed ``Cargo.toml`` of each directory looked at, None when unreadable.
_Manifests = dict[Path, "dict | None"]

_SECTIONS: tuple[tuple[str, bool], ...] = (
    ("dependencies", False),
    ("dev-dependencies", True),
    # Build dependencies only run in build.rs. A crate also declared under
    # [dependencies] keeps its runtime record, as the first section wins.
    ("build-dependencies", True),
)


def parse(manifest_path: Path, repo_root: Path) -> list[ExternalSystemRecord]:
    return parse_many([manifest_path], repo_root)


def parse_many(manifest_paths: list[Path], repo_root: Path) -> list[ExternalSystemRecord]:
    """Declared crates of several manifests, each workspace root read once."""
    cache: _Manifests = {}
    records: list[ExternalSystemRecord] = []
    for path in manifest_paths:
        try:
            records.extend(_parse(path, repo_root, cache))
        except Exception as exc:  # one unreadable file must not lose the others' crates
            log.warning("Cargo manifest skipped", path=str(path), error=str(exc))
    return records


def _parse(manifest_path: Path, repo_root: Path, cache: _Manifests) -> list[ExternalSystemRecord]:
    data = _read(manifest_path.parent, cache)
    if data is None:
        return []

    inherited = _workspace_dependencies(manifest_path.parent, repo_root, cache)
    declared_in = manifest_path.relative_to(repo_root).as_posix()
    records: list[ExternalSystemRecord] = []
    seen: set[str] = set()

    # Platform-specific tables (``[target.'cfg(windows)'.dependencies]``) hold the
    # same three sections. Sections stay the outer loop so a runtime declaration
    # wins over a dev one wherever it sits.
    targets = data.get("target")
    tables = [data]
    if isinstance(targets, dict):
        tables.extend(t for t in targets.values() if isinstance(t, dict))

    blocks = ((table.get(section), is_dev) for section, is_dev in _SECTIONS for table in tables)
    for block, is_dev in blocks:
        if not isinstance(block, dict):
            continue
        for raw_name, raw_spec in block.items():
            name = str(raw_name).strip()
            spec = inherited.get(name, raw_spec) if _is_inherited(raw_spec) else raw_spec
            if _is_path_or_git(spec):
                continue
            if not name or name in seen:
                continue
            seen.add(name)
            version = _spec_version(spec)
            package = _renamed_package(spec)
            if package == name:
                package = None
            records.append(
                ExternalSystemRecord(
                    name=name,
                    ecosystem=ecosystem,
                    declared_in=declared_in,
                    version=version,
                    display_name=display_name_for(name),
                    category=classify(package or name),
                    io_kind=classify_io_kind(package or name),
                    is_dev_dep=is_dev,
                    package=package,
                )
            )
    return records


def _read(directory: Path, cache: _Manifests) -> dict | None:
    if directory not in cache:
        path = directory / "Cargo.toml"
        try:
            cache[directory] = load_toml(path.read_text(encoding="utf-8"), path)
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
            cache[directory] = None
    return cache[directory]


def _workspace_dependencies(directory: Path, repo_root: Path, cache: _Manifests) -> dict:
    """``[workspace.dependencies]`` of the nearest workspace at or above *directory*."""
    for folder in (directory, *directory.parents):
        workspace = (_read(folder, cache) or {}).get("workspace")
        if isinstance(workspace, dict):
            dependencies = workspace.get("dependencies")
            return dependencies if isinstance(dependencies, dict) else {}
        if folder == repo_root:
            break
    return {}


def _is_inherited(spec: object) -> bool:
    return isinstance(spec, dict) and spec.get("workspace") is True


def _renamed_package(spec: object) -> str | None:
    """The crate of a renamed dependency (``{ package = "tokio-postgres" }``), else None."""
    if isinstance(spec, dict):
        package = spec.get("package")
        if isinstance(package, str):
            return package.strip() or None
    return None


def _spec_version(spec: object) -> str | None:
    if isinstance(spec, str):
        s = spec.strip()
        return s or None
    if isinstance(spec, dict):
        v = spec.get("version")
        if isinstance(v, str):
            return v.strip() or None
    return None


def _is_path_or_git(spec: object) -> bool:
    return isinstance(spec, dict) and ("path" in spec or "git" in spec)
