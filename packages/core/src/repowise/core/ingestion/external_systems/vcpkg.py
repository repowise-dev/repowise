"""Read top-level dependencies from vcpkg manifests, without evaluating features."""

from __future__ import annotations

import json
import re
from pathlib import Path

from repowise.core.config_text import load_json

from .base import ExternalSystemRecord
from .classifier import classify, display_name_for
from .io_kind import classify_io_kind

filenames: tuple[str, ...] = ("vcpkg.json",)
ecosystem: str = "vcpkg"

_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def _dependency(value: object) -> tuple[str, str | None, bool] | None:
    """A literal package name, minimum version and host-tool flag, if readable."""
    if isinstance(value, str):
        return (value, None, False) if _NAME.fullmatch(value) else None
    if not isinstance(value, dict):
        return None
    name, host, minimum = value.get("name"), value.get("host", False), value.get("version>=")
    if not isinstance(name, str) or not _NAME.fullmatch(name) or not isinstance(host, bool):
        return None
    if minimum is not None and (not isinstance(minimum, str) or not minimum.strip()):
        return None
    return name, f">={minimum.strip()}" if minimum is not None else None, host


def parse(manifest_path: Path, repo_root: Path) -> list[ExternalSystemRecord]:
    """Extract declared packages; features and version overrides are not packages."""
    try:
        data = load_json(manifest_path.read_text(encoding="utf-8"), manifest_path)
    except (OSError, UnicodeError, json.JSONDecodeError):
        return []
    dependencies = data.get("dependencies") if isinstance(data, dict) else None
    if not isinstance(dependencies, list):
        return []
    declared_in = manifest_path.relative_to(repo_root).as_posix()
    records: dict[str, ExternalSystemRecord] = {}
    for value in dependencies:
        dependency = _dependency(value)
        if dependency is None:
            continue
        name, version, is_dev = dependency
        # A package needed by the target is not only a build-host tool.
        if name in records and (not records[name].is_dev_dep or is_dev):
            continue
        records[name] = ExternalSystemRecord(
            name=name, ecosystem=ecosystem, declared_in=declared_in, version=version,
            display_name=display_name_for(name), category=classify(name),
            io_kind=classify_io_kind(name), is_dev_dep=is_dev,
        )
    return list(records.values())
