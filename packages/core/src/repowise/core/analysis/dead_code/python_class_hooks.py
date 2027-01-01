"""Unused Python classes something can find through their base class.

``class CsvFormat(Exporter)`` is never named again, yet ``Exporter`` may have put
it in a registry when the class statement ran (``__init_subclass__``, a metaclass)
or may list it later (``__subclasses__()``). No reference search sees that. So a
class stays safe to delete only when each base is one the standard library
defines, or a class of the same file of which the same holds. Any other base is
not read, and the finding keeps its confidence but is for review.
"""

from __future__ import annotations

import builtins
import re
from typing import Any

from ...ingestion.languages.python_modules import STDLIB_NAMES
from .models import DeadCodeFindingData, DeadCodeKind

#: ``unittest`` collects every ``TestCase`` of a module it loads.
_INERT_PACKAGES = STDLIB_NAMES - {"unittest"}

_SCAN_RE = re.compile(rb"(\w*)\s*\.\s*__subclasses__")


def withhold_hooked_classes(
    findings: list[DeadCodeFindingData], parsed_files: dict[str, Any], source_map: dict[str, bytes]
) -> list[DeadCodeFindingData]:
    """Clear ``safe_to_delete`` on the unused classes a base may know, and say why.

    Mutates in place and returns the same list.
    """
    scanned: set[str] | None = None
    for finding in findings:
        if not (
            finding.safe_to_delete
            and finding.kind is DeadCodeKind.UNUSED_EXPORT
            and finding.symbol_kind == "class"
            and finding.file_path.endswith(".py")
        ):
            continue
        if scanned is None:
            scanned = _scanned_classes(source_map)
        parsed = parsed_files.get(finding.file_path)
        source = source_map.get(finding.file_path)
        if parsed is None or source is None:
            base = "base class"
        else:
            base = _unknown_base(finding.symbol_name or "", parsed, source, scanned, set())
        if base is not None:
            finding.safe_to_delete = False
            finding.evidence.append(f"Its {base} may register it or list its subclasses")
    return findings


def _scanned_classes(source_map: dict[str, bytes]) -> set[str]:
    """The classes whose ``__subclasses__()`` some file reads; ``""`` for one held
    in a variable, which may be any."""
    names = {
        m.group(1).decode()
        for path, source in source_map.items()
        if path.endswith(".py")
        for m in _SCAN_RE.finditer(source)
    }
    return {name if name[:1].isupper() else "" for name in names}


def _unknown_base(
    name: str, parsed: Any, source: bytes, scanned: set[str], seen: set[str]
) -> str | None:
    """The first base of class *name*, or of its bases in this file, that may know
    its subclasses; None when there is none."""
    seen.add(name)
    header = rb"\bclass\s+" + re.escape(name.encode()) + rb"\b[^:]*\bmetaclass\s*="
    if re.search(header, source):
        return "metaclass"
    for relation in parsed.heritage:
        if relation.child_name != name or relation.parent_name in seen | {"object"}:
            continue
        base = relation.written or relation.parent_name
        same_file = [s for s in parsed.symbols if s.name == base]
        if "" in scanned or relation.parent_name in scanned:
            return f"base class `{base}`"
        if same_file:
            if b"__init_subclass__" in source or any(s.kind != "class" for s in same_file):
                return f"base class `{base}`"
            if found := _unknown_base(base, parsed, source, scanned, seen):
                return found
        elif not _is_standard(base, parsed):
            return f"base class `{base}`"
    return None


def _is_standard(base: str, parsed: Any) -> bool:
    """Whether *base*, as this file writes it, comes from the standard library."""
    first = base.partition(".")[0]
    sources = [
        str(imported.resolved_file or "")
        for imported in parsed.imports
        if not {first, "*"}.isdisjoint(imported.local_names)
    ]
    if not sources:  # a name the file binds no other way is the built-in one
        return hasattr(builtins, base)
    # A package of this repository may have a standard name, so the resolver decides.
    return all(
        s.startswith("external:") and s[len("external:") :].partition(".")[0] in _INERT_PACKAGES
        for s in sources
    )


__all__ = ["withhold_hooked_classes"]
