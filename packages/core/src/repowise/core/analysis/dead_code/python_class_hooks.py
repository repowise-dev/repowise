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

#: ``unittest`` collects every ``TestCase`` of a module it loads, and
#: ``typing_extensions`` is ``typing`` for older Pythons.
_INERT_PACKAGES = (STDLIB_NAMES - {"unittest"}) | {"typing_extensions"}

_SCAN_RE = re.compile(rb"(\w*)\s*\.\s*__subclasses__")


def withhold_hooked_classes(
    findings: list[DeadCodeFindingData], parsed_files: dict[str, Any], source_map: dict[str, bytes]
) -> list[DeadCodeFindingData]:
    """Clear ``safe_to_delete`` on the unused classes a base may know, and say why.

    Mutates in place and returns the same list.
    """
    scanned: set[str] | None = None
    for finding in findings:
        path = finding.file_path
        if not (
            finding.safe_to_delete
            and finding.kind is DeadCodeKind.UNUSED_EXPORT
            and finding.symbol_kind == "class"
            and path.endswith(".py")
        ):
            continue
        if scanned is None:
            scanned = _scanned_classes(parsed_files, source_map)
        owner = "base class"
        if path in parsed_files and path in source_map:
            owner = _owner(finding.symbol_name or "", parsed_files[path], source_map[path], scanned)
        if owner:
            finding.safe_to_delete = False
            finding.evidence.append(f"Its {owner} may register it or list its subclasses")
    return findings


def _scanned_classes(parsed_files: dict[str, Any], source_map: dict[str, bytes]) -> set[str]:
    """The classes whose ``__subclasses__()`` some file reads; ``""`` for a name that
    is no class of that file or of the one it is imported from, which may be any."""
    scanned: set[str] = set()
    for path, source in source_map.items():
        if not path.endswith(".py") or b"__subclasses__" not in source:
            continue
        for written in {m.group(1).decode() for m in _SCAN_RE.finditer(source)}:
            imports = parsed_files[path].imports if path in parsed_files else ()
            places = [
                (binding.source_file, binding.exported_name)
                for imported in imports
                for binding in imported.bindings
                if binding.local_name == written
            ]
            for place, name in places or [(path, written)]:
                symbols = parsed_files[place].symbols if place in parsed_files else ()
                declared = any(s.name == name and s.kind == "class" for s in symbols)
                scanned.add(name if name and declared else "")
    return scanned


def _owner(name: str, parsed: Any, source: bytes, scanned: set[str]) -> str | None:
    """What may know class *name*: its metaclass, or the first such base of it or of
    its bases in this file."""
    todo, seen = [name], {name}
    while todo:
        child = todo.pop()
        if _has_metaclass(child, parsed, source):
            return "metaclass" if child == name else f"base class `{child}`"
        for base in _bases(child, parsed):
            if not scanned.isdisjoint({"", base.rpartition(".")[2]}):
                return f"base class `{base}`"
            if _is_standard(base, parsed):
                continue
            if b"__init_subclass__" in source or not _is_plain_class(base, parsed):
                return f"base class `{base}`"
            if base not in seen:
                seen.add(base)
                todo.append(base)
    return None


def _bases(name: str, parsed: Any) -> list[str]:
    """The bases of class *name* as written; the parser keeps a comment among them."""
    written = [r.written or r.parent_name for r in parsed.heritage if r.child_name == name]
    return [base for base in written if not base.startswith("#")]


def _has_metaclass(name: str, parsed: Any, source: bytes) -> bool:
    lines = source.splitlines()
    return any(
        b"metaclass" in b"\n".join(lines[s.start_line - 1 : s.end_line])
        for s in parsed.symbols
        if s.name == name and s.parent_name is None
    )


def _sources(base: str, parsed: Any) -> list[str]:
    """What each import that may bind *base* in this file resolves to."""
    names = {base.partition(".")[0], "*"}
    return [
        str(imported.resolved_file or "")
        for imported in parsed.imports
        if not names.isdisjoint(n.partition(".")[0] for n in imported.local_names)
    ]


def _is_plain_class(base: str, parsed: Any) -> bool:
    """Whether *base* can only be a class this file declares at its top level, with
    no decorator that may have given it a hook."""
    found = [s for s in parsed.symbols if s.name == base and s.parent_name is None]
    plain = all(s.kind == "class" and not s.decorators for s in found)
    return bool(found) and plain and not _sources(base, parsed)


def _is_standard(base: str, parsed: Any) -> bool:
    """Whether *base* can only be a built-in or standard library class."""
    if not base.replace(".", "").isidentifier() or any(s.name == base for s in parsed.symbols):
        return False
    sources = _sources(base, parsed)
    if not sources:
        return hasattr(builtins, base)
    # A package of this repository may have a standard name, so the resolver decides.
    return not any("*" in i.local_names for i in parsed.imports) and all(
        s.startswith("external:") and s[len("external:") :].partition(".")[0] in _INERT_PACKAGES
        for s in sources
    )


__all__ = ["withhold_hooked_classes"]
