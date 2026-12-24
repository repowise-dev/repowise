"""What a model wrote on a front page, held against what it was given.

The prompt states every span a front page may cite and every page it may send
the reader to, so both are read from the prompt itself. A citation or a name
that fails is taken out and its sentence stays. No second model call: a page
with one citation less is better than one that points nowhere.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Iterable, Mapping

import structlog

from ..context.evidence import EvidenceItem
from ..page_sources import _SPAN_CITE_RE, Span, _unique_file, ground_flow_citations

log = structlog.get_logger(__name__)

_H2_RE = re.compile(r"(?m)^## ")
_EMPTY_BLOCK = re.compile(r"^[ \t]*```[\w-]*[ \t]*\n\s*```[ \t]*\n?", re.MULTILINE)
#: A list item that opens with a name in bold.
_NAMED_ITEM = re.compile(r"[ \t]*(?:[-*]|\d+[.)])[ \t]+\*\*([^*\n]+)\*\*.*(?:\n|$)")
_WALKTHROUGH = re.compile(r"[ \t]*(?:Full walkthrough|Walkthrough): \*\*([^*\n]+)\*\*\.?")


def check_written(
    content: str, prompt: str, evidence: Iterable[EvidenceItem], titles: Collection[str]
) -> str:
    """*content* without the citations, page names and code blocks that hold nothing.

    A cited span must be one *prompt* states or part of an *evidence* excerpt.
    A page named as the next one to read must be named in *prompt* or be the
    title of a stored page (*titles*).
    """
    dropped: Counter[str] = Counter()
    content, dropped["empty_blocks"] = _EMPTY_BLOCK.subn("", content)
    content = _ground_citations(content, prompt, _supplied_spans(prompt, evidence), dropped)
    content = _drop_dead_names(content, prompt, titles, dropped)
    if found := {kind: n for kind, n in dropped.items() if n}:
        log.info("front_page.checked", **found)
    return content


def _supplied_spans(prompt: str, evidence: Iterable[EvidenceItem]) -> dict[str, list[Span]]:
    spans: dict[str, list[Span]] = {}
    for path, start, end in _SPAN_CITE_RE.findall(prompt):
        spans.setdefault(path, []).append((int(start), int(end or start), ""))
    for item in evidence:
        first = item.start_line or 1
        last = item.end_line or first + item.text.count("\n")
        spans.setdefault(item.path, []).append((first, last, item.symbol or ""))
    return spans


#: A span citation with the blank before it and the brackets around it.
_CITATION = re.compile(
    r"[ \t]*(?P<open>\()?(?P<cite>`(?P<path>[^`\s]*[/.][^`\s]*?):(?P<lines>\d+(?:-\d+)?)`)(?(open)\))"
)
#: An address with its port has the shape of a citation.
_HOST = re.compile(r"[\d.]+|(?:[\w-]+\.)+(?:com|dev|io|local|net|org)")


def _ground_citations(
    content: str, prompt: str, spans: Mapping[str, list[Span]], dropped: Counter[str]
) -> str:
    def ground(match: re.Match[str]) -> str:
        cite, path, lines = match["cite"], match["path"].removeprefix("./"), match["lines"]
        if _HOST.fullmatch(path):
            return match[0]
        if _unique_file(path, spans) is None:
            # The prompt may name the file, only not any lines of it.
            grounded = f"`{path}`" if f"`{path}`" in prompt else ""
        else:
            grounded = ground_flow_citations(cite, spans)
            if grounded.endswith(f":{lines}-{lines}`"):
                return match[0]  # one line, written as one
        if not grounded or not _SPAN_CITE_RE.fullmatch(grounded):
            dropped["citations"] += 1
        return match[0].replace(cite, grounded) if grounded else ""

    return _CITATION.sub(ground, content)


def _drop_dead_names(
    content: str, prompt: str, titles: Collection[str], dropped: Counter[str]
) -> str:
    plain = {title.replace("`", "") for title in titles}
    given = prompt.replace("`", "")

    def keep(match: re.Match[str]) -> str:
        written = match[1].strip()
        name = written.replace("`", "")
        # A file in the list is no page name; its path is checked as every other.
        if name in given or name in plain or written == f"`{name}`":
            return match[0]
        dropped["names"] += 1
        return ""

    content = _WALKTHROUGH.sub(keep, content)
    # The reading list is the last section of both prompts, whatever its language.
    heads = [m.start() for m in _H2_RE.finditer(content)]
    if len(heads) < 2:
        return content
    reading = _NAMED_ITEM.sub(keep, content[heads[-1] :])
    if not reading.partition("\n")[2].strip():
        reading = ""
    return content[: heads[-1]] + reading
