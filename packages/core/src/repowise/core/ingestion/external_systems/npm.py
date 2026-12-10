"""Parse npm/yarn/pnpm ``package.json`` manifests.

Captures ``dependencies``, ``devDependencies``, ``peerDependencies``, and
``optionalDependencies``. A dep pinned by a local protocol (``workspace:``,
``link:``, ``file:``) is first-party; named workspace members are dropped
repo-wide by the extractor.

npm aliases (``"foo": "npm:bar@^1"``) are recorded under the real package
name (``bar``) so suggestions match the actual package, not the alias.
"""

from __future__ import annotations

import json
from pathlib import Path

from .base import ExternalSystemRecord
from .classifier import classify, display_name_for
from .io_kind import classify_io_kind

filenames: tuple[str, ...] = ("package.json",)
ecosystem: str = "npm"

_DEP_FIELDS: tuple[tuple[str, bool], ...] = (
    ("dependencies", False),
    ("devDependencies", True),
    ("peerDependencies", False),
    ("optionalDependencies", False),
)


def parse(manifest_path: Path, repo_root: Path) -> list[ExternalSystemRecord]:
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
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
            if not name or _is_local(raw_version):
                continue
            name, version = _resolve_alias(name, raw_version)
            if not name or name in seen:
                continue
            seen.add(name)
            records.append(
                ExternalSystemRecord(
                    name=name,
                    ecosystem=ecosystem,
                    declared_in=declared_in,
                    version=version,
                    display_name=display_name_for(name),
                    category=classify(name),
                    io_kind=classify_io_kind(name),
                    is_dev_dep=is_dev,
                )
            )
    return records


_LOCAL_PROTOCOLS = ("workspace:", "link:", "file:")
_ALIAS_PREFIX = "npm:"


def _is_local(version: object) -> bool:
    return isinstance(version, str) and version.strip().startswith(_LOCAL_PROTOCOLS)


def _resolve_alias(name: str, version: object) -> tuple[str, str | None]:
    """Return the real package name and version for an npm alias spec.

    ``"foo": "npm:bar@^1.2.3"`` declares the package ``bar``; the alias
    ``foo`` is only a local binding. Non-alias specs are returned unchanged.
    """
    if not isinstance(version, str):
        return name, _normalize_version(version)
    spec = version.strip()
    if not spec.startswith(_ALIAS_PREFIX):
        return name, _normalize_version(version)
    target = spec[len(_ALIAS_PREFIX) :].strip()
    if not target:
        return name, _normalize_version(version)
    if target.startswith("@"):
        # Scoped package: the version separator is the last '@'.
        at = target.rfind("@")
        if at > 0:
            real_name, real_version = target[:at], target[at + 1 :]
        else:
            real_name, real_version = target, ""
    else:
        real_name, _, real_version = target.partition("@")
    real_name = real_name.strip()
    if not real_name:
        return name, _normalize_version(version)
    return real_name, _normalize_version(real_version)


def _normalize_version(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    v = value.strip()
    return v or None
