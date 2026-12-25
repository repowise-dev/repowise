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

from .biomarkers.base import FileContext
from .biomarkers.dry_violation import BIOMARKER as DRY_VIOLATION
from .biomarkers.registry import registered_biomarkers
from .complexity.walker import detect_inline_tests
from .file_evaluator import FileEvaluator, _RunConfig
from .models import HealthFindingData

if TYPE_CHECKING:
    from .engine import HealthAnalyzer

#: Markers whose verdict turns on ``has_test_file``.
TEST_MARKERS: frozenset[str] = frozenset({"untested_hotspot", "untested_complexity"})
#: Markers read off the file's clone pairs.
CLONE_MARKERS: frozenset[str] = frozenset({DRY_VIOLATION.name, "duplicated_assertion_block"})


@dataclass(frozen=True)
class StoredFile:
    """What the index says of one file that other files can move."""

    has_test_file: bool
    duplication_pct: float | None = None
    #: The ``dry_violation`` finding's details, ``None`` without one.
    dry_violation: Mapping[str, Any] | None = None
    #: A person triaged that finding, so its row stays when the clone is gone.
    dry_triaged: bool = False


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
    has_test_file: bool
    #: Only an answer when *markers* holds the clone ones.
    duplication_pct: float | None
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
        clones = compared and _weight_known(evaluator, stored, pf, was)
        if not (
            _test_moved(evaluator, pf, was)
            or (clones and _clones_moved(evaluator, stored, pf, was))
        ):
            continue
        markers = readable if clones else TEST_MARKERS
        metric, findings, _ = evaluator.assess(pf, analyzer._walk_file(pf, run.vocab))
        out.append(
            NeighbourFile(
                metric.file_path,
                pf.file_info.language,
                metric.has_test_file,
                metric.duplication_pct,
                markers,
                [f for f in findings if f.biomarker_type in markers],
            )
        )
    return out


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


def _weight_known(
    evaluator: FileEvaluator, stored: StoredSignals, pf: Any, was: StoredFile
) -> bool:
    if stored.co_change_known or not (was.dry_violation or {}).get("worst_clone_co_change"):
        return True
    return not evaluator.clones(pf.file_info.path)[0]


def _clones_moved(
    evaluator: FileEvaluator, stored: StoredSignals, pf: Any, was: StoredFile
) -> bool:
    path = pf.file_info.path
    pairs, pct = evaluator.clones(path)
    if pct != was.duplication_pct:
        return True
    # ``duplicated_assertion_block`` compares the text of both sides, which can
    # part while the clone stays. A partner the index side leaves out changed.
    if pf.file_info.is_test and any(
        side not in stored.files for pair in pairs for side in (pair.file_a, pair.file_b)
    ):
        return True
    stands = was.dry_violation is not None and not was.dry_triaged
    if not pairs or DRY_VIOLATION.name in evaluator.run.file_disabled(path):
        return stands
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
        return stands
    if was.dry_violation is None:
        return True
    # The stored details also carry the finding's anchor.
    return any(was.dry_violation.get(name) != value for name, value in found[0].details.items())
