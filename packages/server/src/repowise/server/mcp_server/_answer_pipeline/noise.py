"""Noise demotion: decision records and test file pages sink below real hits."""

from __future__ import annotations

from collections.abc import Mapping

from repowise.core.analysis.doc_drift.constants import HISTORICAL_STEM_RE
from repowise.server.mcp_server._origin_rank import TEST_QUERY_RE as _TEST_QUERY_RE
from repowise.server.mcp_server._origin_rank import (
    asked_languages,
    demoted_origins,
    is_demoted_path,
    is_demoted_row,
    is_off_language_row,
    question_language,
)
from repowise.server.mcp_server._page_paths import DOCUMENT_SECTION

# The share of the question's weight a document section must carry to keep a
# place among code, and never less than the best code row carries.
_SECTION_COVERAGE = 0.45
# A section leads the hits only this far above the best code row, the ratio at
# which one page counts as the clear answer (``_DOMINANCE_RATIO``).
_SECTION_LEAD = 1.2
# The lowest place a kept section takes: a reply without a model quotes three.
_SECTION_PLACE = 2


def _tooling_or_history(path: str) -> bool:
    """A document for a tool or about the past: anything in a dot-directory
    (``.claude/``, ``.github/``), a changelog. Code questions share its words
    and it answers none of them."""
    *folders, name = path.split("/")
    return any(f.startswith(".") for f in folders) or bool(
        HISTORICAL_STEM_RE.match(name.rsplit(".", 1)[0])
    )


def _is_answering_section(hit: dict, floor: float, demoted: frozenset[str]) -> bool:
    """A document section holding at least *floor* of the question, written about the code."""
    path = hit.get("target_path") or ""
    return (
        hit.get("page_type") == DOCUMENT_SECTION
        and (hit.get("_coverage") or 0.0) >= floor
        and not is_demoted_path(path, demoted)
        and not _tooling_or_history(path)
    )


def _section_place(score: float, code_scores: list[float]) -> int:
    """Where a section of *score* stands among the code: by score, within the limits above."""
    at = next((i for i, s in enumerate(code_scores) if s < score), len(code_scores))
    if at == 0 and score < _SECTION_LEAD * max(code_scores, default=0.0):
        at = 1
    return min(at, _SECTION_PLACE)


def _keep_answering_section(real: list[dict], off: list[dict], demoted: frozenset[str]) -> None:
    """Move the best document section that holds what the question asks from *off* to *real*.

    A document is never in the question's language, so the language rule put
    every section below every code file, however well it matched. One per
    question: a second one takes its place from a code file. The kept section
    is marked, so it is not graded as if code had ranked there.
    """
    floor = max([_SECTION_COVERAGE, *(h.get("_coverage") or 0.0 for h in real)])
    hit = next((h for h in off if _is_answering_section(h, floor, demoted)), None)
    if hit is None:
        return
    off.remove(hit)
    hit["_kept_section"] = True
    scores = [h.get("score") or 0.0 for h in real]
    real.insert(_section_place(hit.get("score") or 0.0, scores), hit)


def demote_noise_hits(
    hits: list[dict],
    question: str,
    *,
    is_why: bool,
    origins: Mapping[str, str] | None = None,
    languages: Mapping[str, str] | None = None,
) -> list[dict]:
    """Stable-partition noise below real hits before the top-5 cap; nothing is dropped.

    Decision records are noise unless the question is why-shaped; test,
    generated and vendored files (by ``code_origin``, read from *origins* when
    stored, so mocks and fixtures count as tests) unless the question asks for
    that kind of file. A file that defines a symbol the question names is not
    noise: symbol anchoring placed it, and the question asks about it.

    Between real hits and noise sit files in another language than the
    question's (by stored language in *languages*, see
    :func:`question_language`): a ``.proto`` or shell script under a C++ or
    Go question, unless the question asks for that language or file type.
    Code in another language sinks only under a question naming a symbol. The
    one document section that holds what is asked keeps a place among them.
    """
    if not hits:
        return hits
    demoted = demoted_origins(question)

    def _is_noise(h: dict) -> bool:
        pt = h.get("page_type")
        return (pt == "decision_record" and not is_why) or (
            not h.get("_symbol_anchored") and is_demoted_row(h, demoted, origins)
        )

    language, named = question_language(hits, languages) if languages else (None, False)
    asked = asked_languages(question) if language else frozenset()

    def _is_off(h: dict) -> bool:
        return not h.get("_symbol_anchored") and is_off_language_row(
            h, language, asked, languages or {}, named=named
        )

    noise = [h for h in hits if _is_noise(h)]
    rest = [h for h in hits if not _is_noise(h)]
    real = [h for h in rest if not _is_off(h)]
    off = [h for h in rest if _is_off(h)]
    _keep_answering_section(real, off, demoted)
    return real + off + noise


__all__ = ["_TEST_QUERY_RE", "demote_noise_hits"]
