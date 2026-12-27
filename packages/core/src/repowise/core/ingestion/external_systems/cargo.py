"""Parse Rust ``Cargo.toml`` manifests.

Captures ``[dependencies]``, ``[dev-dependencies]``, ``[build-dependencies]``,
both at the top level and under every ``[target.<cfg or triple>]`` table.
Workspace members and path/git dependencies are skipped — those are
first-party containers, not external systems. A member dependency with
``workspace = true`` inherits its spec from ``[workspace.dependencies]``
in the workspace root's manifest.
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
    # ``[workspace.dependencies]`` of the workspace root, read once and only
    # if a member actually inherits a spec (most manifests never do).
    workspace_deps: dict[str, object] | None = None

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
        for raw_name, spec in block.items():
            if _is_workspace_spec(spec):
                if workspace_deps is None:
                    workspace_deps = _workspace_dependencies(manifest_path, repo_root)
                inherited = workspace_deps.get(str(raw_name).strip())
                if inherited is not None:
                    spec = inherited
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


def _is_workspace_spec(spec: object) -> bool:
    """``serde = { workspace = true }`` and ``serde.workspace = true`` alike."""
    return isinstance(spec, dict) and spec.get("workspace") is True


def _workspace_dependencies(manifest_path: Path, repo_root: Path) -> dict[str, object]:
    """The ``[workspace.dependencies]`` table of the root above a member manifest.

    The nearest ancestor ``Cargo.toml`` (up to ``repo_root``) that declares a
    ``[workspace]`` table is the workspace root. A missing table or an
    unreadable root gives ``{}``, so the member keeps its unresolved spec.
    """
    current = manifest_path.resolve().parent
    top = repo_root.resolve()
    while True:
        table = _workspace_table(current / "Cargo.toml", skip=manifest_path)
        if table is not None:
            return table
        if current == top or current.parent == current:
            return {}
        current = current.parent


def _workspace_table(manifest: Path, *, skip: Path) -> dict[str, object] | None:
    """``[workspace.dependencies]`` of a root manifest, or ``None`` if not a root.

    A manifest that declares a ``[workspace]`` table with no dependencies
    section is a root with nothing to inherit: ``{}``, which stops the search.
    """
    if manifest == skip or not manifest.is_file():
        return None
    data = _read_toml(manifest)
    workspace = data.get("workspace") if isinstance(data, dict) else None
    if not isinstance(workspace, dict):
        return None
    table = workspace.get("dependencies")
    return dict(table) if isinstance(table, dict) else {}


def _read_toml(manifest: Path) -> object:
    try:
        return load_toml(manifest.read_text(encoding="utf-8"), manifest)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None
