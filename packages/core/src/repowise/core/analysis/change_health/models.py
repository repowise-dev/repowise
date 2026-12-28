"""Typed vocabulary for a base-versus-head health comparison."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from .file_scores import FileScoreDelta

DeltaStatus = Literal[
    "available",
    "partial",
    "unavailable",
    "unsupported_range",
    "too_large",
    "timeout",
    "analyzer_mismatch",
    "rules_mismatch",
    "stale_baseline",
]

#: ``moved`` is a finding carried to another file with its code, shape unchanged.
ChangeKind = Literal[
    "introduced", "worsened", "improved", "moved", "unchanged", "resolved", "uncertain"
]

#: How a head-side finding is tied to the change. Ordered most to least direct;
#: ``unknown`` never claims the change caused the finding.
AttributionBasis = Literal[
    "moved",
    "added_lines",
    "changed_symbol",
    "changed_call_edge",
    "new_file",
    "file_change",
    "context_change",
    "unknown",
]

ATTRIBUTION_CONFIDENCE: dict[str, str] = {
    "moved": "high",
    "added_lines": "high",
    "changed_symbol": "high",
    "new_file": "high",
    "changed_call_edge": "medium",
    "file_change": "medium",
    "context_change": "low",
    "unknown": "low",
}

#: Bases that place a finding away from the lines the change wrote.
INCIDENTAL_BASES = frozenset({"file_change", "context_change", "unknown"})

SEVERITY_RANK: dict[str, int] = {"low": 0, "medium": 1, "high": 2, "critical": 3}

#: Documentation or configuration: skipped, but no code went unexamined.
NOT_CODE = "not_code"

#: Tree-sitter queries, text templates and similar data: no detector reads
#: them, yet they can change behaviour, so they are named apart from docs and config.
NOT_ANALYZABLE_DATA = "not_analyzable_data"

#: Skip reasons that leave no code unexamined.
NO_CODE_GAP = frozenset({NOT_CODE, NOT_ANALYZABLE_DATA})

#: Why a changed file produced no comparison. Kept per file so a partial run
#: can never render as a clean one.
SkipReason = Literal[
    "not_code",
    "not_analyzable_data",
    "unsupported_language",
    "generated",
    "vendored",
    "binary",
    "excluded",
    "deleted",
    "unreadable",
    "parse_failed",
    "too_large",
]


#: How a symbol changed: written by the change, edited in place, removed, or
#: carried from another file (``moved_from`` names where).
SymbolChange = Literal["added", "edited", "deleted", "moved"]


@dataclass(frozen=True, slots=True)
class ChangedSymbol:
    """One symbol the diff touches, whether or not any finding sits in it.

    *path* and the line span are on the head side, or on the base side for a
    ``deleted`` symbol. *symbol* is the in-file identity (``Class::method``);
    *moved_from* is ``(path, name)`` with the bare name the move map pairs on,
    *base_path* the file's name before the change when it renamed the file.
    """

    path: str
    symbol: str
    kind: str
    change: SymbolChange
    start_line: int
    end_line: int
    moved_from: tuple[str, str] | None = None
    base_path: str | None = None


@dataclass(frozen=True, slots=True)
class RevisionId:
    """What was actually analysed on one side of the comparison."""

    ref: str
    sha: str
    kind: Literal["commit", "working_tree"]

    def as_dict(self) -> dict[str, Any]:
        return {"ref": self.ref, "sha": self.sha, "kind": self.kind}


@dataclass(frozen=True, slots=True)
class AnalysisFingerprint:
    """Identity both sides must share for a comparison to mean anything."""

    analyzer_version: int
    rules_fingerprint: str
    performance_model_version: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "analyzer_version": self.analyzer_version,
            "rules_fingerprint": self.rules_fingerprint,
            "performance_model_version": self.performance_model_version,
        }


@dataclass(frozen=True, slots=True)
class FindingKey:
    """Tolerant semantic identity for one finding.

    Deliberately free of line numbers and storage ids: a finding that moves
    with its symbol is the same finding. Multiplicity within one key is
    resolved by line proximity at match time, never by identity.
    """

    dimension: str
    biomarker_type: str
    path: str
    symbol: str | None

    def as_tuple(self) -> tuple[str, str, str, str | None]:
        return (self.dimension, self.biomarker_type, self.path, self.symbol)


@dataclass(slots=True)
class ChangeFinding:
    """One finding the change introduced or worsened, and why it is charged here."""

    change_finding_id: str
    change_kind: ChangeKind
    dimension: str
    biomarker_type: str
    severity: str
    path: str
    symbol: str | None
    line_start: int | None
    line_end: int | None
    reason: str
    attribution_basis: AttributionBasis
    attribution_confidence: str
    attribution_detail: str
    suggestion: str
    follow_up: str
    severity_before: str | None = None
    health_impact: float = 0.0
    #: Performance only: the causal opportunity this finding belongs to.
    opportunity_id: str | None = None
    opportunity_rank: int | None = None
    #: Canonical typed reference, only when the head finding exists in storage.
    health_reference: dict[str, Any] | None = None
    #: ``{"path", "symbol"}`` the finding's code was moved from, when it moved.
    moved_from: dict[str, str] | None = None
    evidence: dict[str, Any] = field(default_factory=dict)
    #: The head finding's line-free public id (``finding_public_id``), the same
    #: id the index gives it, so it holds across commits and comparisons.
    finding_id: str = ""


@dataclass(frozen=True, slots=True)
class NewDuplicationPair:
    """One clone pair the change introduces.

    *new_* is the side in a changed file, on lines the change added inside a
    changed function; *existing_* is the file and range it matches elsewhere
    in the repo. *shared_lines* counts the new side's lines that are added
    lines inside a changed function, so it is the duplication the change
    itself wrote rather than the whole clone region.
    """

    new_file: str
    new_start_line: int
    new_end_line: int
    existing_file: str
    existing_start_line: int
    existing_end_line: int
    shared_lines: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "new_file": self.new_file,
            "new_lines": [self.new_start_line, self.new_end_line],
            "existing_file": self.existing_file,
            "existing_lines": [self.existing_start_line, self.existing_end_line],
            "shared_lines": self.shared_lines,
        }


#: How many pairs ``new_duplication`` lists, however many the change creates.
MAX_NEW_DUPLICATION_PAIRS = 5


@dataclass(frozen=True, slots=True)
class NewDuplication:
    """The clones a change introduces, matched against the whole index.

    Separate from the scored findings: it never feeds the score or the
    verdict, so it is ``available`` with no pairs as readily as with some.
    *coverage* is present only when the index's clone state is partial, so a
    reader knows clones with files the index never read are not counted.
    """

    status: Literal["available", "unavailable"]
    pairs: tuple[NewDuplicationPair, ...] = ()
    pairs_total: int = 0
    reason: str = ""
    coverage: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "status": self.status,
            "pairs_total": self.pairs_total,
            "pairs": [pair.as_dict() for pair in self.pairs],
        }
        if self.reason:
            out["reason"] = self.reason
        if self.coverage is not None:
            out["coverage"] = self.coverage
        return out


@dataclass(slots=True)
class ScopeCounts:
    """How much of the change the comparison actually covered."""

    changed: int = 0
    eligible: int = 0
    analyzed: int = 0
    skipped: int = 0
    failed: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "changed": self.changed,
            "eligible": self.eligible,
            "analyzed": self.analyzed,
            "skipped": self.skipped,
            "failed": self.failed,
        }


@dataclass(slots=True)
class ChangeHealthDelta:
    """The full comparison result, before any response-shaping."""

    status: DeltaStatus
    explanation: str
    base: RevisionId | None
    head: RevisionId | None
    comparison_basis: str
    fingerprint: AnalysisFingerprint | None
    scope: ScopeCounts = field(default_factory=ScopeCounts)
    findings: list[ChangeFinding] = field(default_factory=list)
    resolved_total: int = 0
    unchanged_total: int = 0
    uncertain_total: int = 0
    #: Findings paired with a lower-metric peer at the same place or across a move.
    improved_total: int = 0
    #: Findings that moved to another file with their code, whatever their shape did.
    moved_total: int = 0
    #: ``{path: reason}``. Any reason outside ``NO_CODE_GAP`` means the run was partial.
    skipped: dict[str, str] = field(default_factory=dict)
    #: Deleted files compared on the base side, and the files their code moved to.
    moved_to: dict[str, list[str]] = field(default_factory=dict)
    timing_ms: float = 0.0
    cache_hit: bool = False
    limits: list[str] = field(default_factory=list)
    #: Where centrality gates read dependents: ``index_dependents`` or ``changed_files``.
    context: str = "changed_files"
    #: Per-file scores on both sides, largest structure move first.
    files: list[FileScoreDelta] = field(default_factory=list)
    #: Every symbol the diff touches, by path then line; not only those with findings.
    changed_symbols: list[ChangedSymbol] = field(default_factory=list)
    #: Clones the change introduces, matched against the whole index. It is
    #: not a finding: it never feeds the score or the verdict.
    new_duplication: NewDuplication | None = None

    @property
    def introduced_total(self) -> int:
        return sum(1 for f in self.findings if f.change_kind == "introduced")

    @property
    def worsened_total(self) -> int:
        return sum(1 for f in self.findings if f.change_kind == "worsened")

    @property
    def code_skipped(self) -> dict[str, str]:
        """Skipped files that may hold code, so their absence leaves a gap."""
        return {p: r for p, r in self.skipped.items() if r not in NO_CODE_GAP}

    @property
    def is_clean(self) -> bool:
        """True only when a valid comparison surfaced nothing new."""
        return self.status == "available" and not self.findings
