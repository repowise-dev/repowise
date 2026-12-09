"""Read Conan text manifests; Python recipes are deliberately never executed."""

from __future__ import annotations

import re
from pathlib import Path

from .base import ExternalSystemRecord
from .classifier import classify, display_name_for
from .io_kind import classify_io_kind

filenames: tuple[str, ...] = ("conanfile.txt",)
ecosystem: str = "conan"

_SECTIONS = (("requires", False), ("tool_requires", True), ("build_requires", True),
             ("test_requires", True))
_REFERENCE = re.compile(
    r"(?P<name>[A-Za-z0-9_][A-Za-z0-9_.+-]*)/"
    r"(?P<version>\[[^\]\r\n]+\]|[A-Za-z0-9_][A-Za-z0-9_.+-]*)"
    r"(?:@[A-Za-z0-9_][A-Za-z0-9_.+-]*/[A-Za-z0-9_][A-Za-z0-9_.+-]*)?"
    r"(?:#[A-Za-z0-9_][A-Za-z0-9_.+-]*)?"
)


def _sections(text: str) -> dict[str, list[str]]:
    """Read bare-reference sections without treating version operators as INI assignments."""
    sections: dict[str, list[str]] = {name: [] for name, _ in _SECTIONS}
    section = ""
    for raw in text.splitlines():
        # A revision's adjacent '#hash' belongs to the reference, not a comment.
        line = re.split(r"\s+#", raw.strip(), maxsplit=1)[0].strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            section = line[1:-1].strip() if line.endswith("]") else ""
        elif section in sections:
            sections[section].append(line)
    return sections


def parse(manifest_path: Path, repo_root: Path) -> list[ExternalSystemRecord]:
    """Extract runtime requirements and development tools, preserving version ranges."""
    try:
        sections = _sections(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return []
    declared_in = manifest_path.relative_to(repo_root).as_posix()
    records: list[ExternalSystemRecord] = []
    seen: set[str] = set()
    # Runtime dependencies take precedence even if a tool section occurs first.
    for section, is_dev in _SECTIONS:
        for reference in sections[section]:
            match = _REFERENCE.fullmatch(reference)
            if match is None or match["name"] in seen:
                continue
            name = match["name"]
            seen.add(name)
            records.append(ExternalSystemRecord(
                name=name, ecosystem=ecosystem, declared_in=declared_in, version=match["version"],
                display_name=display_name_for(name), category=classify(name),
                io_kind=classify_io_kind(name), is_dev_dep=is_dev,
            ))
    return records
