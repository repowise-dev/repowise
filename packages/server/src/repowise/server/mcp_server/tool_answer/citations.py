"""The files a synthesized answer rests on, read from the answer itself.

Synthesis also sees the structured prelude and caller graph, which name files
no hit carries, and an answer can dismiss a hit ("X does not compute it").
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from repowise.server.mcp_server.tool_answer.confidence import question_hits

_PATH_RE = re.compile(r"(?<![\w./-])((?:[\w.-]+/)*[\w.-]*\w\.[A-Za-z0-9]{1,6}(?:#[\w.-]+)?)(?![\w/])")

# A dismissal next to a path ("not in X", "X is not where ..."); a negated
# description ("X has no backoff") explains a cause and rules nothing out.
# Ceiling: "X does not handle it" still reads as a dismissal.
_NEG_BEFORE_RE = re.compile(
    r"(?:\bnot\s+(?:in|from|by|inside)|\brather\s+than|\binstead\s+of|\boutside(?:\s+of)?|"
    r"\bother\s+than)\s+(?:the\s+)?(?:file\s+)?[`'\"(]*$",
    re.IGNORECASE,
)
_NEG_AFTER_RE = re.compile(
    r"^[`'\")]*\s*(?:\([^)]{0,40}\)\s*)?(?:itself\s+|also\s+|only\s+)?"
    r"(?:does\s+not|doesn't|is\s+not|isn't|never)\s+(?:\w+\s+){0,3}?"
    r"(?:it|this|that|them|where|responsible|involved)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class AnswerFiles:
    """``citations``: the files the answer rests on, in the order it names them.
    ``ruled_out``: files the answer says are not the answer. ``named``: whether
    the answer named any file, rather than the citations being the fallback."""

    citations: list[str]
    ruled_out: frozenset[str]
    named: bool

    def drops_top_hit(self, hits: list[dict], answer_text: str) -> str | None:
        """The file the answer names first when it rules out or never names the top hit.

        Dominance was measured on the top hit, so its grade does not vouch for
        an answer resting elsewhere. Any mention of its file name counts, and a
        top symbol page (``path::name``) counts as its file.
        """
        target = hits[0].get("target_path") if hits else None
        top = target.split("::", 1)[0] if target else None
        if not (self.named and top) or target in self.citations or top in self.citations:
            return None
        if top not in self.ruled_out and re.search(
            rf"(?<![\w.-]){re.escape(top.rsplit('/', 1)[-1])}(?!\w)", answer_text
        ):
            return None
        return self.citations[0]


def _is_ruled_out(text: str, start: int, end: int) -> bool:
    before = text[max(0, start - 40) : start]
    after = text[end : end + 60]
    return bool(_NEG_BEFORE_RE.search(before) or _NEG_AFTER_RE.search(after))


def _targets(rows: list[dict]) -> list[str]:
    return [h["target_path"] for h in rows if h.get("target_path")]


def _only_ending(named: str, *tiers: list[str]) -> str | None:
    """The one path that ends in ``named``, from the first tier that has any."""
    for tier in tiers:
        if found := {p for p in tier if f"/{p}".endswith(f"/{named}")}:
            return found.pop() if len(found) == 1 else None
    return None


def _resolve(
    named: str, own: list[str], served: list[str], known: list[str], repo_root: Path | None
) -> str | None:
    """``named`` as an indexed path: exact, a unique suffix of one, or a live file.
    A bare file name resolves only to the one hit that carries it, and a file
    the caller's names placed never makes another hit's name ambiguous. A document
    section (``docs/guide.md#install``) resolves to its file: citations are
    file paths, which grading compares with the hits and an agent can Read."""
    named = named.removeprefix("./").split("#", 1)[0]
    if ".." in named.split("/"):
        return None
    if "/" not in named:
        return _only_ending(named, own, served)
    if named in known or named in served:
        return named
    if suffixed := _only_ending(named, known, served):
        return suffixed
    if repo_root is not None:
        try:
            if (repo_root / named).is_file():
                return named
        except OSError:
            return None
    return None


def answer_files(
    answer_text: str,
    hits: list[dict],
    pool: list[dict],
    fallback_targets: list[str],
    repo_root: Path | None,
) -> AnswerFiles:
    """The files ``answer_text`` names, minus the ones it rules out.

    A path resolves against the hits, the ranked pool, then the checkout, so an
    invented path is never cited. A file named positively anywhere stays cited.
    With nothing named, the top two fallback targets not ruled out are cited.
    """
    own, served = _targets(question_hits(hits)), _targets(hits)
    # The pool lists placed files too: they stay in the last tier.
    placed = set(served) - set(own)
    known = own + [p for p in _targets(pool) if p not in placed]
    mentions = [
        (path, _is_ruled_out(answer_text, m.start(1), m.end(1)))
        for m in _PATH_RE.finditer(answer_text or "")
        if (path := _resolve(m.group(1), own, served, known, repo_root))
    ]
    named = [p for p, _ in mentions] + [p for p in own + served if p in answer_text]
    ruled = {p for p, neg in mentions if neg} - {p for p, neg in mentions if not neg}
    citations = [p for p in dict.fromkeys(named) if p not in ruled]
    if citations:
        return AnswerFiles(citations, frozenset(ruled), named=True)
    fallback = [p for p in fallback_targets if p not in ruled][:2] or fallback_targets[:2]
    return AnswerFiles(fallback, frozenset(ruled), named=False)
