"""Base-versus-head code-health comparison.

Answers "what did this change newly make worse", for a commit, a range, or the
uncommitted tree. Both sides are analysed from their own content through a
:class:`RevisionSource`, so nothing here assumes a local checkout and a hosted
adapter can be added without touching matching or attribution.

The pipeline, in order::

    RevisionSource -> RevisionHealthAnalyzer -> FindingMatcher
                   -> FindingAttributor -> ChangeHealthDeltaService
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .sources import (
    FileChange,
    GitRevisionSource,
    MappingRevisionSource,
    RevisionPair,
    RevisionSource,
    filter_changes,
)

if TYPE_CHECKING:
    from .analyzer import RevisionAnalysis, RevisionHealthAnalyzer
    from .attribution import Attribution, FindingAttributor
    from .identity import change_finding_id, finding_key
    from .matcher import FindingMatcher, MatchedFinding, MatchResult
    from .models import (
        AnalysisFingerprint,
        AttributionBasis,
        ChangeFinding,
        ChangeHealthDelta,
        ChangeKind,
        DeltaStatus,
        FindingKey,
        NewDuplication,
        NewDuplicationPair,
        RevisionId,
        ScopeCounts,
    )
    from .moves import MoveMap, SymbolBody, build_move_map, symbol_bodies
    from .new_duplication import find_new_duplication
    from .perf_delta import PerfOpportunityView, opportunities_for
    from .service import ChangeHealthDeltaService, DeltaRequest

# Bound on first access: the analyzer loads the whole health engine (~0.6s),
# which a caller wanting only the diff shape in ``sources`` should not pay.
_LAZY_EXPORTS: dict[str, str] = {
    "RevisionAnalysis": "analyzer",
    "RevisionHealthAnalyzer": "analyzer",
    "Attribution": "attribution",
    "FindingAttributor": "attribution",
    "change_finding_id": "identity",
    "finding_key": "identity",
    "FindingMatcher": "matcher",
    "MatchedFinding": "matcher",
    "MatchResult": "matcher",
    "AnalysisFingerprint": "models",
    "AttributionBasis": "models",
    "ChangeFinding": "models",
    "ChangeHealthDelta": "models",
    "ChangeKind": "models",
    "DeltaStatus": "models",
    "FindingKey": "models",
    "RevisionId": "models",
    "ScopeCounts": "models",
    "MoveMap": "moves",
    "SymbolBody": "moves",
    "build_move_map": "moves",
    "symbol_bodies": "moves",
    "NewDuplication": "models",
    "NewDuplicationPair": "models",
    "find_new_duplication": "new_duplication",
    "PerfOpportunityView": "perf_delta",
    "opportunities_for": "perf_delta",
    "ChangeHealthDeltaService": "service",
    "DeltaRequest": "service",
}

__all__ = [
    "AnalysisFingerprint",
    "Attribution",
    "AttributionBasis",
    "ChangeFinding",
    "ChangeHealthDelta",
    "ChangeHealthDeltaService",
    "ChangeKind",
    "DeltaRequest",
    "DeltaStatus",
    "FileChange",
    "FindingAttributor",
    "FindingKey",
    "FindingMatcher",
    "GitRevisionSource",
    "MappingRevisionSource",
    "MatchResult",
    "MatchedFinding",
    "MoveMap",
    "NewDuplication",
    "NewDuplicationPair",
    "PerfOpportunityView",
    "RevisionAnalysis",
    "RevisionHealthAnalyzer",
    "RevisionId",
    "RevisionPair",
    "RevisionSource",
    "ScopeCounts",
    "SymbolBody",
    "build_move_map",
    "change_finding_id",
    "filter_changes",
    "find_new_duplication",
    "finding_key",
    "opportunities_for",
    "symbol_bodies",
]


def __getattr__(name: str) -> Any:
    if (module := _LAZY_EXPORTS.get(name)) is not None:
        from importlib import import_module

        return getattr(import_module(f"{__name__}.{module}"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

