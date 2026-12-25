"""What a README says the project is, quoted by the overview that no model wrote."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping

from ..flow_entries import _RST_UNDERLINE, DocSection
from ..prose import rest_document, unwrap_markdown_links
from .docs import is_readme

#: Headings that open the how-to part of a README.
_AFTER_INTRO = re.compile(
    r"\W*(?:install(?:ation|ing)?|set ?up|getting started|get started|quick ?start|usage"
    r"|contribut(?:e|ing|ors?)|develop(?:ment|ing)?|build(?:ing)?(?! status)|licen[cs]e"
    r"|change ?log|requirements|prerequisites)\b",
    re.IGNORECASE,
)
#: Sections before the introduction that say nothing of the project.
_ASIDE = re.compile(
    r"\W*(?:(?:table of )?contents|sponsors?|backers|supporters|news|announcements?)\b",
    re.IGNORECASE,
)
_HTML = r"a|b|br|center|div|em|h[1-6]|hr|i|img|p|picture|source|span|strong|sub|sup|table|tbody|td|tr"
_TAG = re.compile(rf"</?(?:{_HTML})\b[^<>]*>", re.IGNORECASE)
_TARGET = r"(?:\([^()]*\)|\[[^\[\]]*\])"
_IMAGE = rf"!\[[^\[\]]*\]{_TARGET}?"
#: Badges, images and HTML tags: how a README looks, not what it says.
_MARKUP = re.compile(rf"\[{_IMAGE}\]{_TARGET}|{_IMAGE}|{_TAG.pattern}", re.IGNORECASE)
#: The headings and menu links of an HTML block. A link inside a sentence stays.
_HTML_MENU = re.compile(
    r"^[ \t]*<(a|h[1-6])\b[^<>]*>(.*?)</\1>", re.DOTALL | re.IGNORECASE | re.MULTILINE
)
#: A word, or two letters of a script that may put no space between words.
_PLAIN_WORD = re.compile(r"(?<![\w:/.])[A-Za-z][a-z'-]+(?![\w:/])|[^\W\d_A-Za-z]{2}")
_NOT_PROSE = re.compile(r"[>|]|[-*+] |\d+[.)] |\.\. |\[[^\]]+\]:")
_DETAILS = re.compile(r"^[ \t]*<details\b|(</details>)(?!`)", re.MULTILINE | re.IGNORECASE)
_SENTENCE_END = re.compile(r"[.!?](?=\s)|。")
_LIST = re.compile(r"[-*+] |\d+[.)] ")
_MENU = re.compile(r" [|·•] ")
#: What a first paragraph has at least, and one that follows it.
_MIN_WORDS, _MORE_WORDS = 6, 3
_MAX_CHARS = 800
#: Prose that starts further down is no introduction.
_BY_LINE, _BY_HEADING = 40, 3


def introduction(docs: Mapping[str, bytes]) -> DocSection | None:
    """What the README says the project is: its first paragraph of prose and those right after.

    Badges, images, tags and headings are left out. ``None`` when the README goes
    straight to how to install or use the project.
    """
    path = next((p for p in sorted(docs) if is_readme(p)), None)
    if path is None:
        return None
    said: list[str] = []
    start = end = 0
    lines = _visible_lines(docs[path].decode("utf-8-sig", errors="replace"))
    for first, block in _before_usage(lines, said, rst=path.lower().endswith(".rst")):
        kept = _plain(block) if block else []
        if block and not kept:
            continue
        if not said and first > _BY_LINE:
            break
        if not _follows(said, block, kept):
            if said:
                break
            continue
        kept = _fitting(said, kept)
        if not kept:
            break
        start, end = start or first + kept[0][0], first + kept[-1][0]
        said.append(_text(kept))
    if not said:
        return None
    text = "\n\n".join(said)
    if path.lower().endswith(".rst"):
        text = rest_document(text)
    return DocSection(path, "", start, end, unwrap_markdown_links(text), ())


def _visible_lines(readme: str) -> list[str]:
    """The start of *readme* less front matter, comments, folded blocks and the breaks in tags."""
    # The patterns below go over a line more than once, so its length is bounded too.
    lines = [line[: 5 * _MAX_CHARS] for line in readme.splitlines()[: 3 * _BY_LINE]]
    if lines and lines[0].strip() == "---" and "---" in lines[1:]:
        matter = lines.index("---", 1) + 1
        lines[:matter] = [""] * matter
    text = _without_details(_without_comments("\n".join(lines)))
    # A tag over several lines goes on its last one, for the line by line reading below.
    return _TAG.sub(lambda m: _blank(m) + m[0].replace("\n", " "), text).splitlines()


def _before_usage(
    lines: list[str], said: list[str], *, rst: bool
) -> Iterator[tuple[int, list[str]]]:
    """``(first line, lines)`` of each block up to the how-to part; a heading has no lines.

    *said* is what the caller has taken so far.
    """
    headings = 0
    aside = False
    for first, block in _paragraphs(lines, rst=rst):
        heading = _heading_of(block, rst=rst)
        if not heading:
            # In reStructuredText an indented block belongs to the directive above it.
            indented = rst and block[0][:1].isspace()
            if indented and said:
                return
            if not (aside or indented):
                yield first, block
            continue
        # The document's title is the project's name, whatever word it starts with.
        named = not (headings or block[0].startswith("##") or _AFTER_INTRO.fullmatch(heading))
        aside = not named and _ASIDE.match(heading) is not None
        headings += not aside
        if headings > _BY_HEADING or (not named and _AFTER_INTRO.match(heading)):
            return
        yield first, []


def _text(kept: list[tuple[int, str]]) -> str:
    return "\n".join(line for _, line in kept)


def _follows(said: list[str], block: list[str], kept: list[tuple[int, str]]) -> bool:
    """Whether *block* opens the introduction or goes on with what is *said*."""
    plain = _text(kept)
    listed = bool(said) and said[-1].endswith(":") and _LIST.match(plain) is not None
    return bool(block) and (listed or _is_prose(block, plain, _MORE_WORDS if said else _MIN_WORDS))


def _fitting(said: list[str], kept: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """*kept* when there is room for it; a first paragraph is cut at the end of a sentence."""
    plain = _text(kept)
    if sum(map(len, said)) + len(plain) <= _MAX_CHARS:
        return kept
    ends = [] if said else [m.end() for m in _SENTENCE_END.finditer(plain, 0, _MAX_CHARS)]
    lines = plain[: ends[-1]].split("\n") if ends else []
    return [(place, line) for (place, _), line in zip(kept, lines, strict=False)]


def _without_details(text: str) -> str:
    """*text* less its folded blocks, line numbers kept; one that never closes takes the rest."""
    kept, at, depth = [], 0, 0
    for mark in _DETAILS.finditer(text):
        if not depth:
            kept.append(text[at : mark.start()])
            at = mark.start()
        depth = max(depth + (-1 if mark[1] else 1), 0)
        if not depth:
            kept.append("\n" * text.count("\n", at, mark.end()))
            at = mark.end()
    return "".join([*kept, "" if depth else text[at:]])


def _without_comments(text: str) -> str:
    """*text* less its HTML comments, line numbers kept; one that never closes takes the rest."""
    first, *parts = text.split("<!--")
    kept = [first]
    for part in parts:
        comment, _, after = part.partition("-->")
        kept.append("\n" * comment.count("\n") + after)
    return "".join(kept)


def _blank(match: re.Match[str]) -> str:
    """The line breaks of what is taken out, so every other line keeps its number."""
    return "\n" * match[0].count("\n")


def _is_prose(block: list[str], plain: str, words: int) -> bool:
    code = block[0].lstrip().startswith(("```", "~~~", "<table")) or block[0].startswith(("    ", "\t"))
    return (
        not (code or _NOT_PROSE.match(plain))
        and len(_MENU.findall(plain)) < 2
        and len(_PLAIN_WORD.findall(plain)) >= words
    )


def _plain(block: list[str]) -> list[tuple[int, str]]:
    """The lines of *block* that say something, each with its place in the block."""
    if _TAG.match(block[0].lstrip()):
        text = _HTML_MENU.sub(
            lambda m: m[0] if len(_PLAIN_WORD.findall(m[2])) >= _MIN_WORDS else _blank(m),
            "\n".join(block),
        )
        block = [line.strip() for line in text.split("\n")]
    lines = ((place, _MARKUP.sub("", line).rstrip()) for place, line in enumerate(block))
    return [(place, line) for place, line in lines if re.search(r"\w", line)]


def _code_blocks(lines: list[str], *, rst: bool) -> Iterator[int]:
    """The number of the fenced block each line belongs to, 0 outside of one."""
    number, fenced = 0, False
    for line in lines:
        fence = line.lstrip().startswith("```" if rst else ("```", "~~~"))
        number += fence and not fenced
        yield number if fence or fenced else 0
        fenced ^= fence


def _paragraphs(lines: list[str], *, rst: bool) -> Iterator[tuple[int, list[str]]]:
    """``(first line, lines)`` of each block between blank lines; a fence or heading is its own."""
    block: list[str] = []
    before = 0
    for number, (line, code) in enumerate(zip(lines, _code_blocks(lines, rst=rst), strict=True), 1):
        ends = code != before or (not code and (not line.strip() or line.startswith("#")))
        if block and ends:
            yield number - len(block), block
            block = []
        before = code
        if code or line.strip():
            block.append(line)
        if block and not code and _heading_of(block, rst=rst):
            yield number - len(block) + 1, block
            block = []
    # A fence that never closes is no paragraph.
    if block and not before:
        yield len(lines) - len(block) + 1, block


def _heading_of(block: list[str], *, rst: bool) -> str:
    if block[0].startswith("#"):
        return block[0].lstrip("# ")
    if len(block) != 2 or not _RST_UNDERLINE.fullmatch(block[1].rstrip()):
        return ""
    # In Markdown a line of `***` is a rule.
    return block[0].strip() if rst or block[1][0] in "=-" else ""
