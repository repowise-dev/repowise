"""What a model wrote on a front page, held against what it was given.

The prompt states every span a front page may cite and every page it may send
the reader to, so both are read from the prompt itself. A citation or a name
that fails is taken out and its sentence stays. No second model call: a page
with one citation less is better than one that points nowhere.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping

import structlog

from ..context.evidence import EvidenceItem
from ..onboarding.grounding import _looks_like_path
from ..page_sources import _SPAN_CITE_RE, Span, _unique_file, ground_flow_citations

log = structlog.get_logger(__name__)

_H2_RE = re.compile(r"(?m)^## ")
_FENCE = re.compile(r"[ \t]*(`{3,}|~{3,})(.*)")
#: A list item that opens with a name in bold, with the lines that continue it.
_NAMED_ITEM = re.compile(
    r"^[ \t]*(?:[-*]|\d+[.)])[ \t]+\*\*([^*\n]+)\*\*.*(?:\n|$)(?:[ \t]+(?![-*]|\d+[.)])\S.*(?:\n|$))*",
    re.MULTILINE,
)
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
    spans = _supplied_spans(prompt, evidence)
    content = "".join(
        part if code else _ground_citations(part, prompt, spans, dropped)
        for part, code in _parts(content)
        if not (code and _is_empty(part, dropped))
    )
    content = _drop_dead_names(content, prompt, titles, dropped)
    if found := {kind: n for kind, n in dropped.items() if n}:
        log.info("front_page.checked", **found)
    return content


def _parts(content: str) -> Iterator[tuple[str, bool]]:
    """*content* cut at its code blocks: each part, and whether it is one."""
    part: list[str] = []
    fence = ""
    for line in content.splitlines(keepends=True):
        mark = _FENCE.match(line)
        if fence:
            part.append(line)
            # Closed by at least as many of the same mark, and nothing after it.
            if _closes(mark, fence):
                yield "".join(part), True
                part, fence = [], ""
            continue
        if mark and "`" not in mark[2]:
            yield "".join(part), False
            part, fence = [], mark[1]
        part.append(line)
    yield "".join(part), bool(fence)


def _code_spans(content: str) -> list[tuple[int, int]]:
    spans, at = [], 0
    for part, code in _parts(content):
        if code:
            spans.append((at, at + len(part)))
        at += len(part)
    return spans


def _closes(mark: re.Match[str] | None, fence: str) -> bool:
    return bool(mark and mark[1].startswith(fence) and not mark[2].strip())


def _is_empty(block: str, dropped: Counter[str]) -> bool:
    lines = block.splitlines()
    opens = _FENCE.match(lines[0]) if len(lines) > 1 else None
    empty = (
        opens is not None
        and not "".join(lines[1:-1]).strip()
        and _closes(_FENCE.match(lines[-1]), opens[1])
    )
    dropped["empty_blocks"] += empty
    return empty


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
#: Nothing but other citations up to the end of the line.
_ENDS_LINE = re.compile(rf"(?:[ \t]*{_SPAN_CITE_RE.pattern})*[ \t]*$", re.MULTILINE)


def _ground_citations(
    content: str, prompt: str, spans: Mapping[str, list[Span]], dropped: Counter[str]
) -> str:
    """Correct or take out each citation of *content* that *spans* do not hold.

    One that follows a finished sentence, or stands in brackets, goes whole. One
    that is part of its sentence keeps the path as plain words.
    """
    whole = {path: _joined(known) for path, known in spans.items()}

    def ground(match: re.Match[str]) -> str:
        cite, path = match["cite"], match[3].removeprefix("./")
        known = _unique_file(path, spans)
        if known is None:
            # `node.js:18` is an address or an image tag. Only a file has a range of lines.
            if not _looks_like_path(path) or ("/" not in path and not match[5]):
                return match[0]
            dropped["citations"] += 1
            if f"`{path}`" in prompt:  # the prompt names the file, not these lines
                return match[0].replace(cite, f"`{path}`")
            before = match.string[: match.start()].rstrip()
            after = _ENDS_LINE.match(match.string, match.end())
            if match["open"] or (after and before.endswith((".", "!", "?", ":", ")", "`"))):
                return ""
            return match[0].replace(cite, path)
        start, end = int(match[4]), int(match[5] or match[4])
        if any(a <= start <= end <= b for a, b in whole[known]):
            return match[0]
        grounded = ground_flow_citations(cite, spans)
        dropped["citations"] += not _SPAN_CITE_RE.fullmatch(grounded)
        return match[0].replace(cite, grounded)

    return _CITATION.sub(ground, content)


def _joined(spans: Iterable[Span]) -> list[tuple[int, int]]:
    """*spans* with those that touch made one: two sections cited together are both supplied."""
    out: list[tuple[int, int]] = []
    for start, end, _ in sorted(spans):
        if out and start <= out[-1][1] + 1:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def _drop_dead_names(
    content: str, prompt: str, titles: Collection[str], dropped: Counter[str]
) -> str:
    def plain(name: str) -> str:
        return name.replace("`", "").strip(" .,:;").casefold()

    live = {plain(title) for title in titles}
    # The prompt names a page in bold or as the heading of what it says of it.
    live |= {plain(a or b) for a, b in _PROMPT_NAME.findall(prompt)}

    code = _code_spans(content)

    def outside(match: re.Match[str]) -> bool:
        """Whether *match* starts outside a code block and holds none in part."""
        return not any(a <= match.start() < b or a < match.end() < b for a, b in code)

    def named(match: re.Match[str]) -> bool:
        return plain(match[1]) in live

    def file(match: re.Match[str]) -> bool:
        name = match[1].strip()
        return bool(_CODE_ONLY.fullmatch(name)) and _looks_like_path(
            name.strip("`").removeprefix("./")
        )

    def keep(match: re.Match[str]) -> str:
        # A file in the list is no page name; its path is checked as every other.
        if named(match) or file(match) or not outside(match):
            return match[0]
        dropped["names"] += 1
        return ""

    content = _WALKTHROUGH.sub(keep, content)
    # Both prompts end with the reading list. Its heading is in the page's language,
    # so it is told from a list of terms or tips by most of its items being pages.
    code = _code_spans(content)
    heads = [m.start() for m in _H2_RE.finditer(content) if outside(m)]
    if not heads:
        return content
    before, last = content[: heads[-1]], content[heads[-1] :]
    code = _code_spans(last)
    items = [m for m in _NAMED_ITEM.finditer(last) if outside(m) and not file(m)]
    if sum(map(named, items)) * 2 <= len(items):
        return content
    return before + _NAMED_ITEM.sub(keep, last)
