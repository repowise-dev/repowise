"""Small finding and graph-node helpers shared by the dead-code passes."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from .file_reachability import CSHARP_SUFFIX
from .models import DeadCodeFindingData, DeadCodeKind
from .risk_factors import Doubt


def _is_synthetic_node(node: str) -> bool:
    """True for ``external:`` (third-party) and ``framework:`` (convention-loading) anchors.

    Neither is ever judged dead itself. The zombie-package pass still counts a
    ``framework:`` predecessor as a cross-package importer, never an ``external:`` one.
    """
    return node.startswith("external:") or node.startswith("framework:")


# Evidence line for a finding whose ``lines`` is ``None``: the count is
# omitted rather than estimated.
_LINES_UNKNOWN = "Line count unavailable: source was not read"


def no_importers(name: str) -> str:
    """The reason an unused export starts with, until a step finds a better one."""
    return f"Public symbol '{name}' has no importers"


def doubt_files(
    findings: Iterable[DeadCodeFindingData], doubt: Doubt, lines: Mapping[str, str]
) -> None:
    """Raise *doubt* on each unreachable file *lines* has a line for, and on what it exports.

    What may use the file may use its exports too.
    """
    for finding in findings:
        line = lines.get(finding.file_path)
        if line is None:
            continue
        if finding.kind is DeadCodeKind.UNREACHABLE_FILE:
            finding.doubt(doubt, line)
        elif finding.kind is DeadCodeKind.UNUSED_EXPORT:
            finding.doubt(Doubt.FILE_IN_DOUBT, f"Its file may be in use. {line}")


def _csharp_exports(findings: list[DeadCodeFindingData]) -> list[DeadCodeFindingData]:
    """The unused-export findings in ``.cs`` files."""
    return [
        f
        for f in findings
        if f.kind is DeadCodeKind.UNUSED_EXPORT and f.file_path.endswith(CSHARP_SUFFIX)
    ]


def _names_by_file(findings: list[DeadCodeFindingData]) -> dict[str, set[str]]:
    """File -> the symbol names *findings* report there."""
    out: dict[str, set[str]] = {}
    for f in findings:
        out.setdefault(f.file_path, set()).add(f.symbol_name or "")
    return out


def _one_per_place(findings: list[DeadCodeFindingData], floor: float) -> list[DeadCodeFindingData]:
    """One finding per kind, file, name and span, the most careful of those at *floor* or above.

    Overloads on one line are several symbols, but a reader, and the public id,
    cannot tell their findings apart. Without a span they may stand anywhere: all stay.
    """

    def rank(f: DeadCodeFindingData) -> tuple[bool, bool, float]:
        return f.confidence < floor, f.safe_to_delete, f.confidence

    out: dict[tuple, DeadCodeFindingData] = {}
    for at, f in enumerate(findings):
        span = (f.start_line, f.end_line) if f.start_line else (None, at)
        place = (f.kind, f.file_path, f.symbol_name, *span)
        if place not in out or rank(f) < rank(out[place]):
            out[place] = f
    return list(out.values())


def _symbol_span(data: dict) -> dict[str, int | None]:
    """``lines``/``start_line``/``end_line`` for a symbol finding.

    Both-or-neither: a half-known span is worse than none. Spans are
    inclusive, so a one-line symbol is 1 line; an unknown span is ``None``.
    """
    start, end = data.get("start_line") or None, data.get("end_line") or None
    if start is None or end is None or end < start:
        return {"lines": None, "start_line": None, "end_line": None}
    return {"lines": end - start + 1, "start_line": start, "end_line": end}
