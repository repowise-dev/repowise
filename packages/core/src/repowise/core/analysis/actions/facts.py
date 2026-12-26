"""The inputs the action rules read, as plain frozen records.

A loader fills these from the stores; rules only read them. Every store is
optional: a store the loader could not read is named in
:attr:`RepoFacts.unavailable` with a reason, and a rule that needs it reports
itself as not evaluated rather than as clear.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from repowise.core.analysis.health.fix_first import FixItem

CoverageStatus = Literal["measured", "stale", "unknown"]


#: ``via`` of a file only tests that replace it with a double reach: zero tests
#: run it, which is not the claim that none reaches it.
MOCKED_ONLY_VIA = "mocked-only"
#: The graph cannot say whether a test reaches the file; ``tests_reaching`` is then ``None``.
CANNOT_TELL_VIA = "cannot-tell"


@dataclass(frozen=True, slots=True)
class LeadFinding:
    """A file's strongest code-shape finding: the thing an edit can fix."""

    biomarker: str
    severity: str
    function: str | None
    line: int | None
    reason: str
    #: Its function is worth breaking up first by the shared rule
    #: (``health.models.lead_and_worth``): only then is "simplify it" the step.
    worth: bool = False


@dataclass(frozen=True, slots=True)
class FileFacts:
    path: str
    is_test: bool
    score: float | None
    max_ccn: int | None
    nloc: int | None
    line_coverage_pct: float | None
    commits_90d: int
    last_commit_at: datetime | None
    bug_magnet: bool
    fix_commits_90d: int
    bus_factor: int | None
    owner_key: str | None
    owner_name: str | None
    owner_pct: float | None
    dependents: int | None
    #: The stored ``code_origin``; ``None`` when the file has no health row.
    origin: str | None = None
    lead: LeadFinding | None = None
    #: Test files the code graph says reach this file; ``None`` when not looked
    #: up (only fragile files with no measured coverage are) or the map failed.
    tests_reaching: int | None = None
    #: Which walk found them (``call-graph`` or ``import-graph``), or
    #: :data:`MOCKED_ONLY_VIA` when every test reaching it replaces it,
    #: :data:`CANNOT_TELL_VIA` when the graph has no answer.
    tests_reaching_via: str | None = None


@dataclass(frozen=True, slots=True)
class RecentFinding:
    """A finding a commit in the recent window introduced or made worse."""

    sha: str
    subject: str
    committed_at: datetime | None
    file_path: str
    symbol: str | None
    biomarker: str
    severity: str
    change_kind: str
    line: int | None
    reason: str = ""
    #: ``performance`` or ``coverage`` for a defect-class
    #: finding; ``shape`` for a code-shape marker (a long or nested method).
    kind: str = "shape"

    @property
    def defect(self) -> bool:
        return self.kind != "shape"


@dataclass(frozen=True, slots=True)
class SecretFacts:
    file_path: str
    kind: str
    line: int | None
    snippet: str


@dataclass(frozen=True, slots=True)
class DriftFacts:
    document: str
    kind: str
    target: str
    #: The link as the document wrote it; ``target`` is normalised against the
    #: document's own path, which turns a site-root `/#install` into a
    #: same-file anchor that was never meant.
    raw: str
    line: int | None
    reason: str
    confidence: float
    #: The target path appears in this repository's own history or tree, so the
    #: document is describing something that was here. See ``rules.docs``.
    target_known: bool


@dataclass(frozen=True, slots=True)
class DeadFacts:
    finding_id: str
    file_path: str
    symbol: str | None
    lines: int


@dataclass(frozen=True, slots=True)
class DecisionFacts:
    id: str
    title: str
    #: The files it governs that changed since, latest first; empty when the
    #: caller did not look them up.
    changed_files: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CoverageState:
    status: CoverageStatus
    ingested_at: datetime | None = None
    files_measured: int = 0
    #: The report's paths did not all map to this repository's files, so a
    #: file without a row may be covered and simply unmatched.
    partial: bool = False


@dataclass(frozen=True, slots=True)
class RuntimeState:
    """The runtime evidence stored (profiles, benchmarks, test timings, query
    counts) and what there is to measure when none is."""

    #: ``measured`` when the newest run is at the index's commit (or either
    #: commit is unknown), ``stale`` at another, ``unknown`` with no run stored.
    status: CoverageStatus
    #: When the newest run was ingested, and the commit it measured.
    ingested_at: datetime | None = None
    commit_sha: str | None = None
    runs: int = 0
    #: Workload classes the index holds something to run for, in
    #: ``evidence setup`` order: ``entry_point``, ``benchmark``, ``unit_test``.
    #: Read when no run is stored, or none that may lead a speed answer.
    targets: tuple[str, ...] = ()
    #: A run that may lead a speed answer is stored (an entry point, a load test
    #: or production, ``evidence.hotness.LEAD_CLASSES``); test and benchmark runs never do.
    leads: bool = False


@dataclass(frozen=True, slots=True)
class RepoFacts:
    """Everything the rules may read about one repository."""

    #: The newest commit the index holds. Windows are measured back from here,
    #: not from the wall clock, so a quiet or archived repository still reads
    #: in terms of its own last week of work.
    anchor: datetime | None
    files: Mapping[str, FileFacts] = field(default_factory=dict)
    #: Distinct bug-fix commit shas in the last 90 days, per file.
    fix_shas_by_file: Mapping[str, frozenset[str]] = field(default_factory=dict)
    fix_commits_90d: int = 0
    recent_findings: tuple[RecentFinding, ...] = ()
    #: The head of the shared Fix-first queue, built by the same core builder.
    fix_first: tuple[FixItem, ...] = ()
    secrets: tuple[SecretFacts, ...] = ()
    drift: tuple[DriftFacts, ...] = ()
    dead: tuple[DeadFacts, ...] = ()
    stale_decisions: tuple[DecisionFacts, ...] = ()
    #: Decisions in force (``count_decisions_by_lane``'s ``in_force``).
    accepted_decisions: int = 0
    #: Last commit per author identity key, for "their main author has gone quiet".
    author_last_commit: Mapping[str, datetime] = field(default_factory=dict)
    active_authors_90d: int = 0
    coverage: CoverageState = CoverageState("unknown")
    runtime: RuntimeState = RuntimeState("unknown")
    #: Commits the index holds; ``None`` when not counted.
    history_commits: int | None = None
    #: Store name -> why it could not be read.
    unavailable: Mapping[str, str] = field(default_factory=dict)
