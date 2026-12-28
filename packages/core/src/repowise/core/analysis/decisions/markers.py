"""Inline decision markers (``# WHY:``, ``# DECISION:`` ...) in source text."""

from __future__ import annotations

import re
from pathlib import Path

from repowise.core.ingestion.markdown_fence import fence_after

# A comment prefix, including Sphinx's ``#:`` for documented attributes.
_COMMENT_PREFIX = r"^\s*(?:#:?|//|--|/\*|\*)\s*"
_COMMENT_PREFIX_RE = re.compile(_COMMENT_PREFIX)

# Case-sensitive on purpose: markers are caps conventions like TODO:, and a
# lowercase match turns ordinary prose ("# decision: ...") into a decision.
MARKER_RE = re.compile(
    _COMMENT_PREFIX
    + r"(?P<keyword>WHY|DECISION|TRADEOFF|ADR|RATIONALE|REJECTED)"
    + r"\s*:\s*(?P<text>.+)",
)


def strip_code_blocks(text: str) -> str:
    """Remove fenced code blocks from markdown to avoid parsing examples."""
    lines = text.splitlines()
    out: list[str] = []
    fence = ""
    for line in lines:
        was_in_fence = bool(fence)
        fence = fence_after(line, fence)
        if was_in_fence or fence:
            continue
        out.append(line)
    return "\n".join(out)


def _fence_after_markdown(suffix: str, line: str, fence: str) -> str:
    """The fence open after *line* in a Markdown-family file.

    reST also uses ``~~~`` as a heading underline, so it keeps the line
    toggle instead of CommonMark fence rules.
    """
    if suffix == ".rst":
        if line.lstrip().startswith(("```", "~~~")):
            return "" if fence else "rst"
        return fence
    return fence_after(line, fence)


def find_markers(rel_path: str, text: str) -> list[dict]:
    """Every decision marker in one file, with its continuation and context.

    Markers inside fenced code blocks of a markdown file are examples, not
    decisions, and are skipped.
    """
    lines = text.splitlines()
    # Track whether we're inside a fenced code block in markdown
    # files so we don't treat example markers as real decisions.
    suffix = Path(rel_path).suffix.lower()
    is_markdown = suffix in (".md", ".mdx", ".rst")
    fence = ""
    found: list[dict] = []
    for line_num, line in enumerate(lines, start=1):
        if is_markdown:
            was_in_fence = bool(fence)
            fence = _fence_after_markdown(suffix, line, fence)
            if was_in_fence or fence:
                continue
        m = MARKER_RE.match(line)
        if not m:
            continue
        # Context window: ±20 lines
        ctx_start = max(0, line_num - 21)
        ctx_end = min(len(lines), line_num + 20)
        found.append(
            {
                "keyword": m.group("keyword"),
                "text": _with_continuation(m.group("text").strip(), lines[line_num : line_num + 5]),
                "line": line_num,
                "context": "\n".join(lines[ctx_start:ctx_end]),
            }
        )
    return found


def _with_continuation(marker_text: str, following: list[str]) -> str:
    """Append continuation lines (same comment prefix, no keyword) to a marker."""
    for cont_line in following:
        cont = cont_line.strip()
        # The colon of a ``#:`` prefix is part of the prefix, not a new label.
        probe = cont[2:] if cont.startswith("#:") else cont
        if not (cont.startswith(("#", "//", "--", "*")) and ":" not in probe[:20]):
            break
        # Strip comment prefix
        cleaned = _COMMENT_PREFIX_RE.sub("", cont)
        if cleaned:
            marker_text += " " + cleaned
    return marker_text
