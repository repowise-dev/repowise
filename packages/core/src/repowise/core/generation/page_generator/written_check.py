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
from ..onboarding.grounding import _looks_like_path
from ..page_sources import _SPAN_CITE_RE, Span, _unique_file, ground_flow_citations

log = structlog.get_logger(__name__)

_H2_RE = re.compile(r"(?m)^## ")
_FENCE = re.compile(r"[ \t]*```")
#: A list item that opens with a name in bold.
_NAMED_ITEM = re.compile(r"[ \t]*(?:[-*]|\d+[.)])[ \t]+\*\*([^*\n]+)\*\*.*(?:\n|$)")
_PROMPT_NAME = re.compile(r"\*\*([^*\n]+)\*\*|^#### (.+)$", re.MULTILINE)
_CODE_ONLY = re.compile(r"`[^`]+`")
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
    content = _drop_empty_blocks(content, dropped)
    content = _ground_citations(content, prompt, _supplied_spans(prompt, evidence), dropped)
    content = _drop_dead_names(content, prompt, titles, dropped)
    if found := {kind: n for kind, n in dropped.items() if n}:
        log.info("front_page.checked", **found)
    return content


def _drop_empty_blocks(content: str, dropped: Counter[str]) -> str:
    kept: list[str] = []
    opened: int | None = None  # where the open block starts in *kept*
    for line in content.splitlines(keepends=True):
        kept.append(line)
        if not _FENCE.match(line):
            continue
        if opened is None:
            opened = len(kept) - 1
            continue
        if not "".join(kept[opened + 1 : -1]).strip():
            dropped["empty_blocks"] += 1
            del kept[opened:]
        opened = None
    return "".join(kept)


def _supplied_spans(prompt: str, evidence: Iterable[EvidenceItem]) -> dict[str, list[Span]]:
    spans: dict[str, list[Span]] = {}
    for path, start, end in _SPAN_CITE_RE.findall(prompt):
        spans.setdefault(path, []).append((int(start), int(end or start), ""))
    for item in evidence:
        first = item.start_line or 1
        last = item.end_line or first + len(item.text.splitlines()) - 1
        spans.setdefault(item.path, []).append((first, last, item.symbol or ""))
    return spans


#: A span citation with the blank before it and the brackets around it.
_CITATION = re.compile(rf"[ \t]*(?P<open>\()?(?P<cite>{_SPAN_CITE_RE.pattern})(?(open)\))")
#: What several citations in one pair of brackets leave behind.
_LEFTOVERS = (
    (r"[ \t]*\((?:\s*[,;])+\s*\)", ""),
    (r"\((?:\s*[,;])+\s*", "("),
    (r"(?:\s*[,;])+\s*\)", ")"),
)


def _ground_citations(
    content: str, prompt: str, spans: Mapping[str, list[Span]], dropped: Counter[str]
) -> str:
    def ground(match: re.Match[str]) -> str:
        cite, path = match["cite"], match[3].removeprefix("./")
        if _unique_file(path, spans) is None:
            if not _looks_like_path(path):
                return match[0]  # an address with its port has the same shape
            # The prompt may name the file, only not any lines of it.
            grounded = f"`{path}`" if f"`{path}`" in prompt else ""
        else:
            grounded = ground_flow_citations(cite, spans)
            if not match[5] and grounded.endswith(f":{match[4]}-{match[4]}`"):
                return match[0]  # one line, written as one
        if not grounded or not _SPAN_CITE_RE.fullmatch(grounded):
            dropped["citations"] += 1
        return match[0].replace(cite, grounded) if grounded else ""

    grounded = _CITATION.sub(ground, content)
    if grounded != content:
        for pattern, left in _LEFTOVERS:
            grounded = re.sub(pattern, left, grounded)
    return grounded


def _drop_dead_names(
    content: str, prompt: str, titles: Collection[str], dropped: Counter[str]
) -> str:
    live = {title.replace("`", "") for title in titles}
    # The prompt names a page in bold or as the heading of what it says of it.
    live |= {(a or b).strip().replace("`", "") for a, b in _PROMPT_NAME.findall(prompt)}

    def named(match: re.Match[str]) -> bool:
        return match[1].strip().replace("`", "") in live

    def keep(match: re.Match[str]) -> str:
        # A file in the list is no page name; its path is checked as every other.
        if named(match) or _CODE_ONLY.fullmatch(match[1].strip()):
            return match[0]
        dropped["names"] += 1
        return ""

    content = _WALKTHROUGH.sub(keep, content)
    # Both prompts end with the reading list. Its heading is in the page's language,
    # so it is told from a list of terms by the pages it names.
    heads = [m.start() for m in _H2_RE.finditer(content)]
    if not heads or not any(map(named, _NAMED_ITEM.finditer(content, heads[-1]))):
        return content
    return content[: heads[-1]] + _NAMED_ITEM.sub(keep, content[heads[-1] :])
