"""Parse npm/yarn/pnpm ``package.json`` manifests.

Captures ``dependencies``, ``devDependencies``, ``peerDependencies``, and
``optionalDependencies``. A dep pinned by a local protocol (``workspace:``,
``link:``, ``portal:``, ``file:``) is first-party; named workspace members are
dropped repo-wide by the extractor. A ``catalog:`` dep takes its version from
the workspace's catalog: ``pnpm-workspace.yaml``, Yarn's ``.yarnrc.yml`` or, for
Bun, the root ``package.json``.
"""

from __future__ import annotations

import json
from pathlib import Path

import structlog

from repowise.core.config_text import load_json, load_yaml
from repowise.core.fsutils import link_leaves

from ..declared_versions import DeclaredVersion, json_key_line
from ..resolvers.pnpm_workspace import PNPM_WORKSPACE_FILENAME
from .base import ExternalSystemRecord
from .classifier import classify, display_name_for
from .io_kind import classify_io_kind

log = structlog.get_logger(__name__)

_YARN_CONFIG = ".yarnrc.yml"

filenames: tuple[str, ...] = ("package.json",)
version_inputs: tuple[str, ...] = (PNPM_WORKSPACE_FILENAME, _YARN_CONFIG)
ecosystem: str = "npm"

_DEP_FIELDS: tuple[tuple[str, bool], ...] = (
    ("dependencies", False),
    ("peerDependencies", False),
    ("optionalDependencies", False),
    ("devDependencies", True),
)

# ``{catalog name: {package: version}}`` of a folder, empty when it declares none.
_Catalogs = dict[str, dict[str, object]]
_DEFAULT_CATALOG = "default"


def parse(manifest_path: Path, repo_root: Path) -> list[ExternalSystemRecord]:
    return parse_many([manifest_path], repo_root)


def parse_many(manifest_paths: list[Path], repo_root: Path) -> list[ExternalSystemRecord]:
    """Declared packages of several manifests, each folder's catalogs read once."""
    cache: dict[Path, _Catalogs] = {}
    records: list[ExternalSystemRecord] = []
    for path in manifest_paths:
        try:
            records.extend(_parse(path, repo_root, cache))
        except Exception as exc:  # one unreadable file must not lose the others' packages
            log.warning("npm manifest skipped", path=str(path), error=str(exc))
    return records


def _parse(
    manifest_path: Path, repo_root: Path, cache: dict[Path, _Catalogs]
) -> list[ExternalSystemRecord]:
    try:
        data = load_json(manifest_path.read_text(encoding="utf-8"), manifest_path)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return []
    if not isinstance(data, dict):
        return []

    declared_in = manifest_path.relative_to(repo_root).as_posix()

    records: list[ExternalSystemRecord] = []
    seen: set[str] = set()
    for field_name, is_dev in _DEP_FIELDS:
        block = data.get(field_name)
        if not isinstance(block, dict):
            continue
        for raw_name, raw_version in block.items():
            name = str(raw_name).strip()
            if not name or name in seen or _is_local(raw_version):
                continue
            seen.add(name)
            version = _normalize_version(raw_version)
            if version is not None and version.startswith(_CATALOG_PROTOCOL):
                version = _catalog_version(name, version, manifest_path.parent, repo_root, cache)
            package = _alias_package(version)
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


_LOCAL_PROTOCOLS = ("workspace:", "link:", "portal:", "file:")
_ALIAS_PROTOCOL = "npm:"
_CATALOG_PROTOCOL = "catalog:"


def _catalog_version(
    name: str, version: str, directory: Path, repo_root: Path, cache: dict[Path, _Catalogs]
) -> str:
    """The version the nearest catalog at or above *directory* gives *name*.

    *version* is ``catalog:`` for the default catalog or ``catalog:<name>``; it is
    returned as written when no catalog has the package.
    """
    catalog = version[len(_CATALOG_PROTOCOL) :].strip() or _DEFAULT_CATALOG
    for folder in (directory, *directory.parents):
        if folder not in cache:
            cache[folder] = _read_catalogs(folder, repo_root)
        if cache[folder]:
            return _normalize_version(cache[folder].get(catalog, {}).get(name)) or version
        if folder == repo_root:
            break
    return version


def _read_catalogs(folder: Path, repo_root: Path) -> _Catalogs:
    import yaml

    for filename in (PNPM_WORKSPACE_FILENAME, _YARN_CONFIG):
        if link_leaves(folder / filename, repo_root):
            continue
        try:
            text = (folder / filename).read_text(encoding="utf-8")
            # BaseLoader keeps an unquoted ``3.10`` as written instead of the number 3.1.
            found = _catalogs(load_yaml(text, folder / filename, loader=yaml.BaseLoader))
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            continue
        if found:
            return found
    path = folder / "package.json"
    if link_leaves(path, repo_root):
        return {}
    try:
        data = load_json(path.read_text(encoding="utf-8"), path)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    # Bun reads them beside ``workspaces`` or inside its object form.
    workspaces = data.get("workspaces") if isinstance(data, dict) else None
    return _catalogs(workspaces) or _catalogs(data)


def _catalogs(data: object) -> _Catalogs:
    """The ``catalog`` and ``catalogs`` tables of a parsed file."""
    if not isinstance(data, dict):
        return {}
    named = data.get("catalogs")
    tables = dict(named) if isinstance(named, dict) else {}
    if isinstance(data.get("catalog"), dict):
        tables[_DEFAULT_CATALOG] = data["catalog"]
    return {str(name): table for name, table in tables.items() if isinstance(table, dict)}


def _alias_package(version: str | None) -> str | None:
    """The package of an alias version (``npm:pg@^8``, ``npm:@sentry/node@^8``), else None."""
    if version is None or not version.startswith(_ALIAS_PROTOCOL):
        return None
    spec = version[len(_ALIAS_PROTOCOL) :]
    # The range follows the last "@" that is not the leading "@" of a scope.
    at = spec.find("@", 1)
    package = (spec if at == -1 else spec[:at]).strip()
    return package or None


def _is_local(version: object) -> bool:
    return isinstance(version, str) and version.strip().startswith(_LOCAL_PROTOCOLS)


def _normalize_version(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    v = value.strip()
    return v or None


def node_engine(data: dict) -> str | None:
    """``engines.node`` of a parsed ``package.json``, as written, or None."""
    engines = data.get("engines")
    node = engines.get("node") if isinstance(engines, dict) else None
    return node.strip() if isinstance(node, str) and node.strip() else None


def declared_node_engine(manifest_path: Path, repo_root: Path) -> DeclaredVersion | None:
    """The ``node`` runtime a ``package.json`` declares in ``engines.node``, or None."""
    try:
        text = manifest_path.read_text(encoding="utf-8")
        data = load_json(text, manifest_path)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    version = node_engine(data) if isinstance(data, dict) else None
    if version is None:
        return None
    file = manifest_path.relative_to(repo_root).as_posix()
    return DeclaredVersion("node", version, file, json_key_line(text, "engines", "node"))
