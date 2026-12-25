"""Findings of files an update did not change but another file moved.

A test added or rewired changes whether an untouched file has a test, and an
edit to one side of a clone changes the other side's duplication. The pass works
both out for the whole repository anyway, so the files whose stored answer moved
get the markers reading it again, and nothing else: they never join the changed
files, whose history and blame this run holds.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import structlog

from .biomarkers.base import FileContext
from .biomarkers.dry_violation import BIOMARKER as DRY_VIOLATION
from .biomarkers.duplicated_assertion_block import BIOMARKER as ASSERTION_BLOCK
from .biomarkers.registry import registered_biomarkers
from .complexity.walker import detect_inline_tests
from .file_evaluator import FileEvaluator, _RunConfig
from .models import HealthFindingData

if TYPE_CHECKING:
    from .engine import HealthAnalyzer

#: Markers whose verdict turns on ``has_test_file``.
TEST_MARKERS: frozenset[str] = frozenset({"untested_hotspot", "untested_complexity"})
#: Markers read off the file's clone pairs.
CLONE_MARKERS: frozenset[str] = frozenset({DRY_VIOLATION.name, ASSERTION_BLOCK.name})

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class StoredFile:
    """What the index says of one file that other files can move."""

    has_test_file: bool
    duplication_pct: float | None = None
    #: The ``dry_violation`` finding's details and lines, ``None`` without one.
    dry_violation: Mapping[str, Any] | None = None
    #: A person triaged that finding, so its row stays when the clone is gone.
    dry_triaged: bool = False
    #: The files its ``duplicated_assertion_block`` findings name.
    assertion_partners: frozenset[str] = frozenset()


@dataclass(frozen=True)
class StoredSignals:
    """The index's side of the files this run did not change, and only of those."""

    files: Mapping[str, StoredFile]
    #: Their git rows, for the hotspot gate and the co-change weight of a clone.
    git_meta: Mapping[str, dict] = field(default_factory=dict)
    #: Whether *git_meta* holds this run's co-change history. Without it a clone
    #: between two unchanged files would lose the weight a full index gives it.
    co_change_known: bool = False
    #: The repository's config: the pass's own also switches off markers on the
    #: files it only re-reads for performance.
    config: dict | None = None


@dataclass(frozen=True)
class NeighbourFile:
    """One untouched file's signals now, and its findings of *markers*."""

    file_path: str
    language: str
    #: The metric columns this pass has an answer for.
    columns: Mapping[str, Any]
    markers: frozenset[str]
    findings: list[HealthFindingData] = field(default_factory=list)


def evaluate_neighbours(
    analyzer: HealthAnalyzer, evaluator: FileEvaluator, stored: StoredSignals
) -> list[NeighbourFile]:
    """The unchanged files whose *stored* signals another file moved, evaluated again."""
    run = _RunConfig.read(stored.config)
    # A pass that found no clones says so in its diagnostics; one that did not
    # look, failed or ran out of time has no answer to compare.
    diagnostics = evaluator.dup_report.diagnostics
    compared = bool(diagnostics) and not diagnostics.get("timed_out")
    readable = TEST_MARKERS | CLONE_MARKERS
    others = [b.name for b in registered_biomarkers() if b.name not in readable]
    evaluator = dataclasses.replace(
        evaluator,
        run=dataclasses.replace(run, disabled=[*run.disabled, *others]),
        git_meta=stored.git_meta,
    )
    out = []
    for pf in analyzer._target_files(None):
        was = stored.files.get(pf.file_info.path)
        if was is None:
            continue
        try:
            markers = _moved_markers(evaluator, stored, pf, was, compared)
            if not markers:
                continue
            metric, findings, _ = evaluator.assess(pf, analyzer._walk_file(pf, run.vocab))
        except Exception as exc:  # it keeps its stored rows, the others go on
            log.warning("health_neighbour_failed", path=pf.file_info.path, error=repr(exc))
            continue
        columns: dict[str, Any] = {"has_test_file": metric.has_test_file}
        if compared:
            columns["duplication_pct"] = metric.duplication_pct
        out.append(
            NeighbourFile(
                metric.file_path,
                pf.file_info.language,
                columns,
                markers,
                [f for f in findings if f.biomarker_type in markers],
            )
        )
    return out


def _moved_markers(
    evaluator: FileEvaluator, stored: StoredSignals, pf: Any, was: StoredFile, compared: bool
) -> frozenset[str]:
    """The markers of one file to read again; empty when nothing moved."""
    moved = TEST_MARKERS if _test_moved(evaluator, pf, was) else frozenset()
    if not compared:
        return moved
    pairs, pct = evaluator.clones(pf.file_info.path)
    if pct != was.duplication_pct or _assertions_moved(stored, pf, was, pairs):
        moved |= {ASSERTION_BLOCK.name}
    weighted = (was.dry_violation or {}).get("worst_clone_co_change")
    if (stored.co_change_known or not weighted or not pairs) and _dry_moved(
        evaluator, pf, was, pairs, pct
    ):
        moved |= {DRY_VIOLATION.name}
    return moved


def _test_moved(evaluator: FileEvaluator, pf: Any, was: StoredFile) -> bool:
    info = pf.file_info
    now = (
        info.is_test
        or info.path in evaluator.paired_tests
        or info.path in evaluator.analyzer.test_index.reached_files()
    )
    if was.has_test_file == now:
        return False
    # Tests inside the file itself: nothing another file does takes them away.
    source = evaluator.analyzer.read_source(info.abs_path) if info.language == "rust" else None
    return now or not detect_inline_tests(source or b"", info.language)


def _assertions_moved(stored: StoredSignals, pf: Any, was: StoredFile, pairs: list) -> bool:
    """Whether a file its assertion blocks were or are compared with changed.

    The marker compares the text of both sides, which can part while the clone
    stays, or while another one covers the same lines. A partner the index side
    leaves out is one that changed.
    """
    if not pf.file_info.is_test:
        return False
    sides = {side for pair in pairs for side in (pair.file_a, pair.file_b)}
    return any(side not in stored.files for side in sides | was.assertion_partners)


def _dry_moved(
    evaluator: FileEvaluator, pf: Any, was: StoredFile, pairs: list, pct: float | None
) -> bool:
    path = pf.file_info.path
    found = []
    if pairs and DRY_VIOLATION.name not in evaluator.run.file_disabled(path):
        found = DRY_VIOLATION.detect(
            FileContext(
                file_path=path,
                language=pf.file_info.language,
                nloc=0,
                has_test_file=False,
                module=None,
                clones=pairs,
                duplication_pct=pct,
            )
        )
    if not found:
        return was.dry_violation is not None and not was.dry_triaged
    if was.dry_violation is None:
        return True
    now = {**found[0].details, "line_start": found[0].line_start, "line_end": found[0].line_end}
    # The stored details also carry the finding's anchor.
    return any(was.dry_violation.get(name) != value for name, value in now.items())
