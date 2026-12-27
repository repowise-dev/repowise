"""Parse Rust ``Cargo.toml`` manifests.

Captures ``[dependencies]``, ``[dev-dependencies]``, ``[build-dependencies]``,
both at the top level and under every ``[target.<cfg or triple>]`` table.
Workspace members and path/git dependencies are skipped — those are
first-party containers, not external systems.
"""

from __future__ import annotations

from pathlib import Path

from repowise.core.config_text import load_toml

try:
    import tomllib  # type: ignore[import-not-found]
except ModuleNotFoundError:  # pragma: no cover — Python <3.11
    import tomli as tomllib  # type: ignore[no-redef]

from .base import ExternalSystemRecord
from .classifier import classify, display_name_for
from .io_kind import classify_io_kind

filenames: tuple[str, ...] = ("Cargo.toml",)
ecosystem: str = "cargo"

_SECTIONS: tuple[tuple[str, bool], ...] = (
    ("dependencies", False),
    ("dev-dependencies", True),
    # Build dependencies only run in build.rs. A crate also declared under
    # [dependencies] keeps its runtime record, as the first section wins.
    ("build-dependencies", True),
)


def parse(manifest_path: Path, repo_root: Path) -> list[ExternalSystemRecord]:
    try:
        data = load_toml(manifest_path.read_text(encoding="utf-8"), manifest_path)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return []
    if not isinstance(data, dict):
        return []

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

    inheritable = _workspace_dependencies(manifest_path, repo_root)
    blocks = ((table.get(section), is_dev) for section, is_dev in _SECTIONS for table in tables)
    for block, is_dev in blocks:
        if not isinstance(block, dict):
            continue
        for raw_name, spec in block.items():
            spec = _inherit(spec, inheritable.get(raw_name))
            if _is_path_or_git(spec):
                continue
            name = str(raw_name).strip()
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


def _workspace_dependencies(manifest_path: Path, repo_root: Path) -> dict[str, object]:
    """``[workspace.dependencies]`` of the nearest manifest above this one that has them."""
    for folder in manifest_path.parents:
        root = folder / "Cargo.toml"
        if root != manifest_path and root.is_file():
            try:
                data = load_toml(root.read_text(encoding="utf-8"), root)
            except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
                data = None
            table = data.get("workspace") if isinstance(data, dict) else None
            deps = table.get("dependencies") if isinstance(table, dict) else None
            if isinstance(deps, dict):
                return deps
        if folder == repo_root:
            break
    return {}


def _inherit(spec: object, shared: object) -> object:
    """A ``{ workspace = true }`` spec takes the workspace entry; its own keys still win."""
    if not (isinstance(spec, dict) and spec.get("workspace") is True) or shared is None:
        return spec
    base = {"version": shared} if isinstance(shared, str) else shared
    if not isinstance(base, dict):
        return spec
    return {**base, **{k: v for k, v in spec.items() if k != "workspace"}}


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
