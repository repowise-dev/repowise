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


@dataclass(frozen=True)
class StoredSignals:
    """The index's side of the files this run did not change, and only of those."""

    files: Mapping[str, StoredFile]
    #: Their git rows, for the hotspot gate and the co-change weight of a clone.
    git_meta: Mapping[str, dict] = field(default_factory=dict)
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
    clones = bool(diagnostics) and not diagnostics.get("timed_out")
    markers = TEST_MARKERS | CLONE_MARKERS if clones else TEST_MARKERS
    others = [b.name for b in registered_biomarkers() if b.name not in markers]
    evaluator = dataclasses.replace(
        evaluator,
        run=dataclasses.replace(run, disabled=[*run.disabled, *others]),
        git_meta=stored.git_meta,
    )
    out = []
    for pf in analyzer._target_files(None):
        was = stored.files.get(pf.file_info.path)
        if was is None or not (
            _test_moved(evaluator, pf, was) or (clones and _clones_moved(evaluator, pf, was))
        ):
            continue
        metric, findings, _ = evaluator.assess(pf, analyzer._walk_file(pf, run.vocab))
        out.append(
            NeighbourFile(
                metric.file_path,
                pf.file_info.language,
                metric.has_test_file,
                metric.duplication_pct,
                markers,
                findings,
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


def _clones_moved(evaluator: FileEvaluator, pf: Any, was: StoredFile) -> bool:
    path = pf.file_info.path
    pairs, pct = evaluator.clones(path)
    if not pairs and was.duplication_pct is None and was.dry_violation is None:
        return False
    weight = (was.dry_violation or {}).get("worst_clone_co_change")
    if weight and "co_change_partners_json" not in evaluator.git_meta.get(path, {}):
        # Its history was not read this run, and without it the clone would lose its weight.
        return False
    if pct != was.duplication_pct:
        return True
    if DRY_VIOLATION.name in evaluator.run.file_disabled(path):
        return was.dry_violation is not None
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
    if not found or was.dry_violation is None:
        return bool(found) != (was.dry_violation is not None)
    # The stored details also carry the finding's anchor.
    return any(was.dry_violation.get(name) != value for name, value in found[0].details.items())
