"""Dead-code, security and repo-stats response models."""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, Field

from repowise.core.analysis.dead_code.deletion_gate import deletion_verdict
from repowise.core.analysis.dead_code.ran_veto import current_words
from repowise.core.analysis.dead_code.risk_factors import (
    path_risk_factors,
)
from repowise.core.analysis.finding_registry import preview_label, verification_label
from repowise.server.schemas._datetime import UTCDateTime

from .preview import PreviewLabelled


class DeadCodeFindingResponse(PreviewLabelled, BaseModel):
    id: str
    kind: str
    file_path: str
    symbol_name: str | None
    symbol_kind: str | None
    confidence: float
    reason: str
    lines: int | None
    start_line: int | None
    end_line: int | None
    # Effective deletion-readiness — re-derived from confidence + path risk
    # factors, not the raw persisted boolean. A config/bootstrap/database/
    # environment/script file is never deletion-ready even when stored safe.
    safe_to_delete: bool
    #: Why it is for review and not safe to delete; None when it is safe. Not
    #: ``reason``, which says why it was flagged.
    review_reason: str | None = None
    # Runtime-load risk of the path (empty for ordinary modules).
    risk_factors: list[str]
    # Human-readable signals behind the finding (in_degree, commit age, risk).
    evidence: list[str]
    primary_owner: str | None
    status: str
    note: str | None
    # When the file was last touched — the staleness signal behind the
    # confidence ladder. Deliberately not ``age_days``: that is measured from
    # the *first* commit, so it answers "how old is this file", not "how long
    # has this been dead", and the two disagree on 75% of findings.
    last_commit_at: UTCDateTime | None
    # Commits to the file in the last 90 days. Top rung of the confidence
    # ladder (0 commits is what earns the high tiers), so surfacing it is what
    # makes a low confidence score legible: the file is still being worked on.
    commit_count_90d: int
    # ``"unverified"`` for a provisional kind a caller asked for by name.
    verification: str | None = None
    #: The measurement note on a language dead code is served as a preview on.
    preview: str | None = None

    @classmethod
    def from_orm(cls, obj: object) -> DeadCodeFindingResponse:
        file_path: str = obj.file_path  # type: ignore[attr-defined]
        confidence: float = obj.confidence  # type: ignore[attr-defined]
        try:
            evidence = json.loads(obj.evidence_json)  # type: ignore[attr-defined]
            if not isinstance(evidence, list):
                evidence = []
        except (AttributeError, TypeError, ValueError):
            evidence = []
        verdict = deletion_verdict(obj)
        return cls(
            id=obj.id,  # type: ignore[attr-defined]
            kind=obj.kind,  # type: ignore[attr-defined]
            file_path=file_path,
            symbol_name=obj.symbol_name,  # type: ignore[attr-defined]
            symbol_kind=obj.symbol_kind,  # type: ignore[attr-defined]
            confidence=confidence,
            reason=obj.reason,  # type: ignore[attr-defined]
            lines=obj.lines,  # type: ignore[attr-defined]
            start_line=obj.start_line,  # type: ignore[attr-defined]
            end_line=obj.end_line,  # type: ignore[attr-defined]
            safe_to_delete=verdict.safe,
            review_reason=None if verdict.safe else verdict.reasons[0],
            risk_factors=list(path_risk_factors(file_path)),
            evidence=[current_words(x) if isinstance(x, str) else x for x in evidence],
            primary_owner=obj.primary_owner,  # type: ignore[attr-defined]
            status=obj.status,  # type: ignore[attr-defined]
            note=obj.note,  # type: ignore[attr-defined]
            last_commit_at=obj.last_commit_at,  # type: ignore[attr-defined]
            commit_count_90d=obj.commit_count_90d,  # type: ignore[attr-defined]
            verification=verification_label(obj.kind),  # type: ignore[attr-defined]
            preview=preview_label("dead_code", file_path, obj.kind),  # type: ignore[attr-defined]
        )


class DeadCodePatchRequest(BaseModel):
    status: str
    note: str | None = None


class DeadCodeSummaryResponse(BaseModel):
    #: The default list; the counts below cover it too.
    total_findings: int
    #: Stored findings the default list leaves out, because something speaks
    #: for a use. ``min_confidence=0.4`` on the list endpoint adds them.
    need_a_look: int = 0
    #: ``{high, medium, low}``: high and medium are the list, low is ``need_a_look``.
    confidence_summary: dict
    deletable_lines: int
    #: Deletion-ready findings, the ones ``deletable_lines`` sums.
    safe_to_delete_count: int | None = None
    total_lines: int
    by_kind: dict
    # When dead-code analysis last ran; None = never ran or unknown (not all-clear).
    analyzed_at: UTCDateTime | None = None
    #: Open findings a language gate held back, ``{language: {count, reason}}``.
    gated: dict = {}
    #: Open findings outside production code, ``{code_origin: count}``.
    outside_production: dict = {}
    #: Production languages the passes judge, most files first. Empty with
    #: production code means nothing was judged: a zero is no all-clear.
    judged_languages: list[str] = []
    #: Production files in languages no pass judges, ``{language: files}``.
    not_judged: dict[str, int] = {}
    #: Which kinds were judged and what no pass judges, in words.
    coverage: str | None = None


class SecurityFindingResponse(BaseModel):
    id: int
    file_path: str
    kind: str
    severity: str
    snippet: str | None
    detected_at: UTCDateTime
    # Where in the file. Checked against the live tree before serving, so a
    # line that drifted is either corrected or withdrawn — see
    # ``services/security_lines.py``. ``None`` means the snippet is gone from
    # the file and no line can honestly be given.
    line_number: int | None
    # False when the line above could not be confirmed against live source
    # (file unreadable, or the snippet recurs). Surfaces must mark it.
    line_verified: bool
    # Present when the finding was sourced from git history (full-history
    # scan). ``None`` for working-tree findings produced during indexing.
    commit_sha: str | None
    commit_at: UTCDateTime | None
    found_in_history: bool
    # Shipped source, tests, or docs (``services/security_classes.py``).
    path_class: Literal["source", "test", "docs"] = "source"


class SecuritySummaryResponse(BaseModel):
    # When the pattern scan last ran; None = never ran or unknown (not all-clear).
    scanned_at: UTCDateTime | None = None
    # Every stored finding, and how many sit in shipped source, tests and docs
    # (``services/security_classes.py``). The page lede reads these rather
    # than counting a capped list.
    total: int = 0
    class_counts: dict[Literal["source", "test", "docs"], int] = Field(default_factory=dict)
    # High-severity findings in shipped source.
    source_high: int = 0


class RepoStatsResponse(BaseModel):
    file_count: int
    symbol_count: int
    entry_point_count: int
    doc_coverage_pct: float
    freshness_score: float
    dead_export_count: int


class DeadCodeAnalyzeResponse(BaseModel):
    """202 launch payload for a re-analysis (an index-only job, no LLM work)."""

    job_id: str
    status: str = "accepted"
    repository_id: str
