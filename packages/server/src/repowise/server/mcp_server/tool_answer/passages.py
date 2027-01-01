"""The passage of a document section a get_answer reply quotes.

A section is up to 3,000 characters and a reply has room for a few hundred, so
the part served is the one holding the most of the question's words. Its lines
come from the live file, never from the index: text the file no longer holds,
and a document read through an extractor (PDF, Office), is quoted without them.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from repowise.server.mcp_server._helpers import read_repo_file_text
from repowise.server.mcp_server.tool_answer.hydration import _stem_hit, _text_stems

#: Characters of a section a reply quotes: about what the function list, the
#: reason and the comment it replaces take.
REPLY_PASSAGE_CHARS = 450

# Where a passage may start: a line, or a sentence of a paragraph on one line.
_START_RE = re.compile(r"^[ \t]*(?=\S)|(?<=[.!?])[ \t]+(?=\S)", re.M)

_HEADING_RE = re.compile(r"\A#{1,6}[ \t]+[^\n]*\n")


def _cut(text: str, limit: int) -> str:
    """*text* up to *limit*, ended at a line, else a sentence, else a word."""
    if len(text) <= limit:
        return text.rstrip()
    head = text[:limit]
    for end in (head.rfind("\n"), head.rfind(". ") + 1, head.rfind(" ")):
        if end > limit // 2:
            return head[:end].rstrip()
    return head.rstrip()


def best_passage(content: str, question: str, limit: int) -> str:
    """The run of *content*, at most *limit* characters, that holds the most
    question words; the earliest of equals. Verbatim, so it can be located."""
    content = content.strip()
    if len(content) <= limit:
        return content
    terms = _text_stems(question)
    best, most = _cut(content, limit), -1
    for start in _START_RE.finditer(content):
        passage = _cut(content[start.end() :], limit)
        stems = _text_stems(passage)
        held = sum(_stem_hit(t, stems) for t in terms)
        if held > most:
            best, most = passage, held
    return best


def _live_lines(root: Path | None, path: str, passage: str) -> list[int] | None:
    """Where *passage* stands in the live file, or None when it does not."""
    text = read_repo_file_text(root, path, allow_extracted=False)
    if not text or not passage:
        return None
    text = text.replace("\r\n", "\n")
    at = text.find(passage)
    if at < 0:
        return None
    first = text.count("\n", 0, at) + 1
    return [first, first + passage.count("\n")]


def quote_section(hit: dict[str, Any], content: str, question: str, root: Path | None) -> None:
    """Set ``_passage`` on a section *hit*: heading trail, live lines, text."""
    # The trail names the heading, so the text starts under it.
    text = best_passage(_HEADING_RE.sub("", content.strip()), question, REPLY_PASSAGE_CHARS)
    if not text:
        return
    lines = _live_lines(root, hit.get("target_path") or "", text)
    trail = hit.get("heading_trail") or []
    hit["_passage"] = {
        **({"section": " > ".join(trail)} if trail else {}),
        **({"lines": lines} if lines else {}),
        "text": text,
    }
