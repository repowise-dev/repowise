"""Grouped-by-file compaction of search results (grep, rg, git grep).

Up to ``_ALL_MATCHES`` matches are all shown, each path printed once. A larger
flood becomes one block per file: match count plus the
first and last matching lines as anchors. Files are ordered by match count;
relevance ranking against the index (PageRank) is the *caller's* job — the
augment hook reorders the same groups when a graph is available, this
filter stays pure and index-free.

Deviation from the error-line invariant: search matches are *matches*, not
diagnostics. A grep for "error" would classify every line as an error line
and defeat compaction entirely, so this filter keeps anchors + counts and
relies on the omission marker for full recovery.
"""

from __future__ import annotations

import re
from collections import OrderedDict
from typing import ClassVar

from repowise.core.distill.filters.base import OutputFilter, is_error_line, spans
from repowise.core.distill.registry import filter_registry

_COMMAND_RE = re.compile(
    r"^(rg\b|grep\b|egrep\b|fgrep\b|git(?:\.exe)? grep\b|findstr\b|select-string\b|sls\b)"
)

# path:line:content — tolerates a Windows drive prefix in the path. A log line
# that starts with a time, or a headed `12:34: text`, is not in a file named "12".
# The dates are ISO, Go's, syslog's, and the bracketed one of an access log.
_MATCH_LINE_RE = re.compile(
    r"^(?!\d+:|\[?(?:\d{4}([-/])\d\d\1\d\d[T ]|[A-Z][a-z]{2} [ \d]\d )?\d\d:\d\d:\d\d"
    r"|[^:\n]*\[\d\d/[A-Z][a-z]{2}/\d{4}:)"
    r"(?P<path>(?:[A-Za-z]:)?[^:\n]+?):(?P<line>\d+)[:-](?P<text>.*)$"
)

# rg "heading" layout: a bare path line followed by `LINE:content` lines.
_HEADED_MATCH_RE = re.compile(r"^(?P<line>\d+)[:-](?P<text>.*)$")
_BARE_PATH_RE = re.compile(r"^(?:[A-Za-z]:)?[\w./\\@~-]+$")

_MAX_FILES = 15
_ANCHORS_PER_FILE = 2
_MAX_TEXT_CHARS = 160

#: Up to this many matches none is dropped: a rename or an audit needs every
#: place, and a sample of them forces a second search.
_ALL_MATCHES = 200
#: Cut for one match line there (minified files); the cut is marked.
_MAX_FULL_TEXT_CHARS = 500


@filter_registry.register
class SearchResultsFilter(OutputFilter):
    name: ClassVar[str] = "search_results"
    priority: ClassVar[int] = 25
    min_lines: ClassVar[int] = 30

    def matches_command(self, command: str) -> bool:
        return bool(_COMMAND_RE.match(command))

    def matches_content(self, output: str) -> bool:
        lines = [ln for ln in output.splitlines() if ln.strip()]
        if len(lines) < self.min_lines:
            return False
        # Compiler errors have the same `path:line:` shape, and must not be sampled.
        if sum(map(is_error_line, lines)) / len(lines) > 0.5:
            return False
        matchish = sum(1 for ln in lines if _MATCH_LINE_RE.match(ln))
        return matchish / len(lines) > 0.7

    def own_runs(self, lines: list[str], *, command: str, alone: bool) -> list[tuple[int, int]]:
        # Two searches in a chain look like one: only a run whose matches all
        # stay visible is safe to claim there.
        return [
            (start, end)
            for start, end in spans(_match_lines(lines))
            if alone or end - start <= _ALL_MATCHES
        ]

    def distill(self, output: str, *, command: str = "", exit_code: int = 0) -> str:
        groups = group_search_matches(output)
        if groups is None:
            raise ValueError("not recognizable search output")
        matches, _ = _parse_matches(output)
        if len(matches) <= _ALL_MATCHES:
            return _render_all_matches(matches, files=len(groups))
        return render_search_digest(groups)


def _match_lines(lines: list[str]) -> list[bool]:
    """Which *lines* are matches, or the file headings and gaps between them."""
    owned = [False] * len(lines)
    heading = False  # inside rg's headed layout
    for i, line in enumerate(lines):
        if _MATCH_LINE_RE.match(line):
            owned[i], heading = True, False
        elif _HEADED_MATCH_RE.match(line):
            # A bare word is a heading only when a match follows it.
            if not heading and i and _is_heading(lines[i - 1]):
                owned[i - 1] = heading = True
            owned[i] = heading
        else:
            owned[i] = heading and not line.strip()
            heading = False
    return owned


def _is_heading(line: str) -> bool:
    stripped = line.strip()
    return bool(_BARE_PATH_RE.match(stripped)) and any(ch in stripped for ch in "/\\.")


def _render_all_matches(matches: list[tuple[str, int, str]], *, files: int) -> str:
    """Every match in its order, with the path above each run of one file's lines.

    The path is printed again when the line numbers start over: a second search
    in another folder can name the same file.
    """
    out = [f"{len(matches)} matches in {files} files:"]
    last_path, last_line = "", 0
    for path, line_no, text in matches:
        if path != last_path or line_no <= last_line:
            out.append(f"  {path}")
        last_path, last_line = path, line_no
        hidden = len(text) - _MAX_FULL_TEXT_CHARS
        cut = f" ... ({hidden} more characters)" if hidden > 0 else ""
        out.append(f"    L{line_no}: {text[:_MAX_FULL_TEXT_CHARS].rstrip()}{cut}")
    return "\n".join(out)


def group_search_matches(output: str) -> OrderedDict[str, list[tuple[int, str]]] | None:
    """Group ``path:line:content`` search output by file, preserving order.

    Handles both the flat ``path:line:content`` layout (rg/grep piped, the
    Claude Code Grep tool) and rg's headed layout (bare path line, then
    ``line:content`` rows). Returns None when fewer than 70% of non-empty
    lines parse as matches — the caller should fall back to raw output.
    """
    matches, understood = _parse_matches(output)
    if not matches or not understood:
        return None
    groups: OrderedDict[str, list[tuple[int, str]]] = OrderedDict()
    for path, line_no, text in matches:
        groups.setdefault(path, []).append((line_no, text))
    return groups


def _parse_matches(output: str) -> tuple[list[tuple[str, int, str]], bool]:
    """``(path, line, text)`` in order, and whether over 70% of the lines parsed."""
    matches: list[tuple[str, int, str]] = []
    lines = [ln for ln in output.splitlines() if ln.strip()]
    current_head: str | None = None
    parsed = 0
    for ln in lines:
        flat = _MATCH_LINE_RE.match(ln)
        if flat:
            current_head = None
            matches.append((flat.group("path"), int(flat.group("line")), flat.group("text")))
            parsed += 1
            continue
        headed = _HEADED_MATCH_RE.match(ln)
        if headed and current_head is not None:
            matches.append((current_head, int(headed.group("line")), headed.group("text")))
            parsed += 1
            continue
        if _is_heading(ln):
            current_head = ln.strip()
            parsed += 1
            continue
        current_head = None

    return matches, bool(lines) and parsed / len(lines) > 0.7


def render_search_digest(
    groups: OrderedDict[str, list[tuple[int, str]]],
    *,
    file_order: list[str] | None = None,
    max_files: int = _MAX_FILES,
) -> str:
    """Render grouped matches as a compact per-file digest.

    *file_order* lets an index-aware caller put high-centrality files first;
    default order is by match count (descending), input order on ties.
    """
    total = sum(len(v) for v in groups.values())
    if file_order is None:
        ordered = sorted(groups, key=lambda p: -len(groups[p]))
    else:
        known = [p for p in file_order if p in groups]
        ordered = known + [p for p in groups if p not in set(known)]

    out = [f"{total} matches in {len(groups)} files:"]
    for path in ordered[:max_files]:
        matches = groups[path]
        anchors = matches[:1] + (matches[-1:] if len(matches) > 1 else [])
        out.append(f"  {path}  ({len(matches)} matches)")
        for line_no, text in anchors[:_ANCHORS_PER_FILE]:
            snippet = text.strip()[:_MAX_TEXT_CHARS]
            out.append(f"    L{line_no}: {snippet}")
    if len(groups) > max_files:
        hidden_files = len(groups) - max_files
        hidden_matches = sum(len(groups[p]) for p in ordered[max_files:])
        out.append(f"  ... ({hidden_files} more files, {hidden_matches} matches)")
    return "\n".join(out)
