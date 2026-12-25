"""Per-candidate scoring functions.

Each scorer takes a candidate plus the precomputed graph metrics and
returns a float in roughly ``[0, 2]``. Higher = more important.

Scoring is intentionally simple and explainable. The previous bypass
rules in ``_is_significant_file`` (test files, ``__init__.py``,
``betweenness > 0``, ``entry_point``) are folded in here as **bonuses**,
not hard overrides — high-value files still compete against each other
for the bucket's slot count.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from repowise.core.ingestion.symbol_use import SymbolUse
from repowise.core.test_paths import is_test_support_path

from ..public_api import is_public_api

# -- File score --------------------------------------------------------

# Bonuses applied additively on top of normalized PageRank+betweenness.
# Tuned so a file with even one strong signal scores above a generic
# mid-PageRank file with no other characteristics.
_BONUS_ENTRY_POINT = 0.40
_BONUS_HOTSPOT = 0.20
_BONUS_INIT_PY_RE_EXPORTER = 0.15
_BONUS_BETWEENNESS_BRIDGE = 0.10  # any bridge file (bet > 0)
_BONUS_TOUR_FILE = 0.30
_BONUS_EDGE_CONNECTOR = 0.15

# Penalties — applied multiplicatively at the end. Keeps tests/trivial
# files in the pool but ranks them below substantive code unless they
# have countervailing signals.
_PENALTY_TEST = 0.60
_PENALTY_TRIVIAL_SIZE_BYTES = 4000
_PENALTY_TRIVIAL_SYMBOL_CAP = 4
_PENALTY_TRIVIAL = 0.40


def is_test_spec(fi: Any) -> bool:
    """A test proper: ``FileInfo.is_test`` less the support files around tests.

    ``is_test`` covers both, but ``conftest.py``, ``tests/helpers/`` and
    ``e2e/fixtures.ts`` carry the harness conventions a reader asks about, so
    page selection treats them as code (#1497).
    """
    return fi.is_test and not is_test_support_path(fi.path, fi.language)


def _normalize(value: float, max_value: float) -> float:
    """Return ``value / max_value`` clamped to ``[0, 1]``; safe on 0."""
    if max_value <= 0:
        return 0.0
    return max(0.0, min(value / max_value, 1.0))


def score_file(
    parsed: Any,
    *,
    pagerank: float,
    betweenness: float,
    max_pagerank: float,
    max_betweenness: float,
    is_hotspot: bool,
    kg_bonus: float = 0.0,
) -> float:
    """Score a code file for ``file_page`` candidacy.

    ``parsed`` is a :class:`ParsedFile`. Files with zero symbols and no
    entry/hotspot signal return 0.0 — they will never be selected.
    """
    fi = parsed.file_info
    n_symbols = len(parsed.symbols)

    # Files with no symbols and no architectural signal are noise.
    if n_symbols == 0 and not fi.is_entry_point and not is_hotspot:
        return 0.0

    # Tiny per-symbol floor — a file with content but zero PageRank
    # (lowest in a tiny graph, leaf module on huge graph) is still
    # documentable, and the global budget will gate it if there's no
    # slot. Without this floor, ranked sort drops the file before the
    # bucket gets a chance to consider it.
    base = 0.01 * min(n_symbols, 5)
    base += _normalize(pagerank, max_pagerank) + _normalize(betweenness, max_betweenness) * 0.5

    if fi.is_entry_point:
        base += _BONUS_ENTRY_POINT
    if is_hotspot:
        base += _BONUS_HOTSPOT
    if betweenness > 0 and not fi.is_entry_point:
        base += _BONUS_BETWEENNESS_BRIDGE
    if fi.path.endswith("__init__.py") and n_symbols >= 2:
        base += _BONUS_INIT_PY_RE_EXPORTER

    base += kg_bonus

    # Penalties.
    if is_test_spec(fi):
        base *= _PENALTY_TEST
    if (
        n_symbols <= _PENALTY_TRIVIAL_SYMBOL_CAP
        and fi.size_bytes < _PENALTY_TRIVIAL_SIZE_BYTES
        and not fi.is_entry_point
    ):
        base *= _PENALTY_TRIVIAL

    return base


# -- Symbol score ------------------------------------------------------

# Kind weights — bias symbol spotlights toward functions/classes over
# variables/constants.
_KIND_WEIGHT = {
    "function": 1.0,
    "method": 0.9,
    "class": 1.0,
    "interface": 0.9,
    "struct": 0.8,
    "enum": 0.7,
    "type_alias": 0.5,
    "variable": 0.3,
    "constant": 0.4,
}

# Kinds that hold a value rather than behaviour. Their file page already
# prints the declaration whole, so a page of their own has to be earned by use.
_VALUE_KINDS = frozenset({"variable", "constant", "type_alias", "module"})

# Production callers that earn a spotlight for a symbol the floors would
# otherwise drop: a value, or a body of a few lines. Below it the file page's
# one-line declaration is everything a spotlight would say.
_HEAVY_USE_CALLERS = 5
_TRIVIAL_BODY_LINES = 3

# Weights of the per-symbol signals. Callers from other files lead: "many
# other files depend on it" separates a concept from a busy local helper.
# Size and complexity rank among symbols nobody resolved a call to (types,
# framework-invoked handlers). The file's PageRank only breaks ties.
_W_CROSS_FILE = 1.0
_W_SAME_FILE = 0.3
_W_SIZE = 0.5
_W_COMPLEXITY = 0.3
_W_FILE_PAGERANK = 0.3
_SIZE_SATURATION_LINES = 200
_COMPLEXITY_SATURATION = 20


def _symbol_fields(symbol: Any) -> dict[str, Any]:
    """The fields :func:`is_public_api` reads, off a parsed ``Symbol``."""
    return {
        "name": symbol.name,
        "kind": str(symbol.kind),
        "language": symbol.language,
        "parent_name": symbol.parent_name,
    }


def _body_lines(symbol: Any) -> int:
    """Lines the declaration spans; 0 when the parser recorded no range."""
    if not symbol.start_line or not symbol.end_line:
        return 0
    return max(0, symbol.end_line - symbol.start_line + 1)


def _docstring_beyond_summary(symbol: Any) -> bool:
    """Whether the docstring says more than the line the file page prints."""
    # Deferred: the page generator imports this module.
    from ..page_generator.file_facts import opening
    from ..page_generator.structural import as_markdown

    # Parameters count as more: the spotlight prints them, the file page does not.
    doc = (symbol.docstring or "").strip()
    return bool(doc) and " ".join(doc.split()) != opening(as_markdown(doc)).rstrip("…")


def spotlight_eligible(symbol: Any, use: SymbolUse) -> bool:
    """Whether *symbol* could say anything its file page does not.

    Public API only (no dunders, ``__all__`` or module state). The file page
    already prints each symbol's signature and the first sentence of its
    docstring, so a spotlight has to add callers or the rest of the docstring.
    A value, or a body of a few lines, is printed whole there too, so it needs
    :data:`_HEAVY_USE_CALLERS` production callers.
    """
    if symbol.visibility != "public" or not is_public_api(_symbol_fields(symbol)):
        return False
    trivial = str(symbol.kind) in _VALUE_KINDS or _body_lines(symbol) <= _TRIVIAL_BODY_LINES
    if trivial:
        return use.callers >= _HEAVY_USE_CALLERS
    return use.callers > 0 or _docstring_beyond_summary(symbol)


def score_symbol(
    symbol: Any,
    use: SymbolUse,
    file_pagerank: float,
    max_pagerank: float,
) -> float:
    """Score a public symbol for ``symbol_spotlight`` candidacy; 0.0 = never.

    Ranks the symbol, not the file it lives in. Scoring by the file's PageRank
    made every symbol of a hub file tie, so the cut took whole files (105
    spotlights on one types module) and missed the load-bearing symbols of
    files that matter for their logic rather than their importers.
    """
    if not spotlight_eligible(symbol, use):
        return 0.0
    same_file = use.callers - use.cross_file
    signal = (
        _W_CROSS_FILE * math.log1p(use.cross_file)
        + _W_SAME_FILE * math.log1p(same_file)
        + _W_SIZE * min(math.log1p(_body_lines(symbol)) / math.log1p(_SIZE_SATURATION_LINES), 1.0)
        + _W_COMPLEXITY * _normalize(symbol.complexity_estimate or 0, _COMPLEXITY_SATURATION)
        + _W_FILE_PAGERANK * _normalize(file_pagerank, max_pagerank)
    )
    return signal * _KIND_WEIGHT.get(str(symbol.kind), 0.5)


# -- SCC score ---------------------------------------------------------


def score_scc(*, cycle_size: int) -> float:
    """Score a strongly-connected component for ``scc_page`` candidacy.

    Two-file cycles are easy refactors and score low; large cycles
    score high because they are the most architecturally interesting.
    """
    if cycle_size <= 1:
        return 0.0
    return float(cycle_size)


# -- API contract score ------------------------------------------------


def score_api_contract(parsed: Any) -> float:
    """Score an API contract file. Bigger surface = higher score."""
    # Approximate: number of public symbols + a small file-size factor.
    n_public = sum(1 for s in parsed.symbols if s.visibility == "public")
    size_kb = max(1, parsed.file_info.size_bytes // 1024)
    return float(n_public) + min(size_kb / 10.0, 5.0)


# -- Infra score -------------------------------------------------------


def score_infra(parsed: Any) -> float:
    """Score an infrastructure file.

    Larger / more-referenced files (Dockerfile vs a one-line .env)
    score higher.
    """
    size_kb = max(1, parsed.file_info.size_bytes // 1024)
    name = Path(parsed.file_info.path).name
    # Boost canonical roots: a project's main Dockerfile/Makefile
    # should always rank above sibling override files.
    boost = 0.5 if name in {"Dockerfile", "Makefile", "GNUmakefile"} else 0.0
    return min(size_kb / 5.0, 5.0) + boost
