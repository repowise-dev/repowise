"""Public dataclasses + enum for dead-code findings."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

from .risk_factors import DOUBT_CONFIDENCE, LIST_FLOOR, SAFE_CONFIDENCE_THRESHOLD, Doubt

# Evidence line for a finding whose ``lines`` is ``None``: the count is
# omitted rather than estimated.
_LINES_UNKNOWN = "Line count unavailable: source was not read"


class DeadCodeKind(StrEnum):
    UNREACHABLE_FILE = "unreachable_file"
    UNUSED_EXPORT = "unused_export"
    UNUSED_INTERNAL = "unused_internal"
    ZOMBIE_PACKAGE = "zombie_package"
    UNUSED_METHOD = "unused_method"


@dataclass
class DeadCodeFindingData:
    kind: DeadCodeKind
    file_path: str
    symbol_name: str | None
    symbol_kind: str | None
    confidence: float
    reason: str
    last_commit_at: datetime | None
    commit_count_90d: int
    # Physical lines the finding covers; ``None`` when it could not be
    # counted (the evidence says why) — never an estimate.
    lines: int | None
    # The first line says why it was flagged, each later one what speaks against it.
    # ``deletion_gate.deletion_verdict`` reads an export's and a file's that way.
    evidence: list[str]
    safe_to_delete: bool
    primary_owner: str | None
    age_days: int | None
    # Runtime-load risk factors (config / bootstrap / database / environment /
    # script). Non-empty means the finding is a review candidate, never
    # deletion-ready, regardless of confidence. See :mod:`risk_factors`.
    risk_factors: list[str] = field(default_factory=list)
    # Symbol span in the defining file, when known (symbol-kind findings
    # only; file/package-kind findings leave both None).
    start_line: int | None = None
    end_line: int | None = None
    # An unused export its own file uses: only the ``export`` is unneeded, so
    # no line of it is deletable. Capped below the stored floor, so only a live
    # run (the CLI below ``--min-confidence 0.4``) ever shows one.
    export_only: bool = False
    # An export whose declaration runs a call (``x = register(...)``): deleting
    # it also deletes what the call did at import time. See :mod:`load_time_calls`.
    runs_at_load: bool = False

    def doubt(self, doubt: Doubt, line: str | None = None) -> None:
        """Record what speaks against this finding: the lowest doubt sets the
        confidence, any doubt clears ``safe_to_delete``, and *line* says why.

        Doubts may come in any order. *line* is None only for a doubt whose
        pass words it elsewhere (the reason, the first evidence line).
        """
        self.confidence = min(self.confidence, DOUBT_CONFIDENCE[doubt])
        self.safe_to_delete = False
        if line is not None:
            self.evidence.append(line)

    @property
    def is_spanned_symbol(self) -> bool:
        """A named symbol finding whose declaration lines are known."""
        return (
            self.kind
            in (DeadCodeKind.UNUSED_EXPORT, DeadCodeKind.UNUSED_INTERNAL, DeadCodeKind.UNUSED_METHOD)
            and bool(self.symbol_name)
            and self.start_line is not None
            and self.end_line is not None
        )


def drop_used(
    findings: list[DeadCodeFindingData],
    candidates: list[DeadCodeFindingData],
    is_used: Callable[[DeadCodeFindingData], bool],
) -> list[DeadCodeFindingData]:
    """*findings* without the *candidates* that *is_used* holds for. Returns a new list."""
    dropped = {id(f) for f in candidates if is_used(f)}
    return [f for f in findings if id(f) not in dropped]


@dataclass
class DeadCodeReport:
    repo_id: str
    analyzed_at: datetime
    total_findings: int
    findings: list[DeadCodeFindingData]
    deletable_lines: int
    confidence_summary: dict  # {"high": N, "medium": N, "low": N}
    #: Number of findings produced by the analyzers but dropped because their
    #: confidence is below ``min_confidence``.  Exposed so the CLI can print a
    #: "N findings hidden; pass --min-confidence 0.0 to see them" footer
    #: without changing what the buckets mean or what the report returns.
    hidden_below_threshold: int = 0
    #: The file paths this report is allowed to speak for, or ``None`` for
    #: "all of them". A row carries its file's owner and commit dates. An
    #: update that could not read the stored ones knows them for some files
    #: only, so it sets this to those, and persistence leaves every other
    #: file's stored row alone rather than blanking them.
    #: A full run has metadata for everything and leaves this ``None``.
    authoritative_paths: frozenset[str] | None = None

    @classmethod
    def from_findings(
        cls, findings: list[DeadCodeFindingData], *, hidden_below_threshold: int = 0
    ) -> DeadCodeReport:
        """The report over *findings*, already cut at the confidence floor."""
        high = sum(1 for f in findings if f.confidence >= SAFE_CONFIDENCE_THRESHOLD)
        low = sum(1 for f in findings if f.confidence < LIST_FLOOR)
        return cls(
            repo_id="",
            analyzed_at=datetime.now(UTC),
            total_findings=len(findings),
            findings=findings,
            # Sum of the known counts: a lower bound when any count is unknown.
            deletable_lines=sum(f.lines or 0 for f in findings if f.safe_to_delete),
            confidence_summary={"high": high, "medium": len(findings) - high - low, "low": low},
            hidden_below_threshold=hidden_below_threshold,
        )
