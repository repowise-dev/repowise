"""Findings of files an update did not change but another file moved.

A test added or rewired changes whether an untouched file has a test, an edit to
one side of a clone changes the other side's duplication, and an import or a
commit anywhere moves who is among the most used or most changed files. The pass
works all of it out for the whole repository anyway, so the files whose stored
answer moved get the markers reading it again, and nothing else: they never join
the changed files, whose history and blame this run holds.
"""

from __future__ import annotations

import dataclasses
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import structlog

from ...ingestion.symbol_identity import file_of_symbol
from ..function_test_map import MappedTest
from .asserts.oracle_reach import OracleCalls
from .asserts.predicate import checks_something
from .biomarkers.assertion_free_test import BIOMARKER as ASSERTION_FREE
from .biomarkers.assertion_free_test import SHIPPING_LANGUAGES
from .biomarkers.base import FileContext
from .biomarkers.brain_method import BIOMARKER as BRAIN_METHOD
from .biomarkers.dry_violation import BIOMARKER as DRY_VIOLATION
from .biomarkers.duplicated_assertion_block import BIOMARKER as ASSERTION_BLOCK
from .biomarkers.registry import registered_biomarkers
from .biomarkers.untested_hotspot import BIOMARKER as UNTESTED_HOTSPOT
from .complexity.walker import detect_inline_tests
from .file_evaluator import FileEvaluator, _RunConfig
from .models import HealthFindingData, Usage
from .refactoring import CLONE_PLANS, CYCLE_PLANS, RefactoringSuggestion
from .refactoring.extract_method import REFUSED_DETAIL, STAGE_REFUSED_DETAIL
from .refactoring.graph_reads import GRAPH_PLANS, UNREAD

if TYPE_CHECKING:
    from ..execution_graph import ExecutionGraphIndex
    from .complexity import FileComplexity
    from .engine import HealthAnalyzer

#: Markers whose verdict turns on ``has_test_file``.
TEST_MARKERS: frozenset[str] = frozenset({"untested_hotspot", "untested_complexity"})
#: Markers that read each function's nearest test.
NEAREST_TEST_MARKERS: frozenset[str] = frozenset({"untested_complexity"})
#: Markers that read the file's measured coverage.
COVERAGE_MARKERS: frozenset[str] = frozenset(
    {"coverage_gap", "coverage_gradient", "untested_complexity", "untested_hotspot"}
)
#: Markers whose findings name a test file to extend.
NAMED_TEST_MARKERS: frozenset[str] = frozenset({"coverage_gap", "untested_complexity"})
#: Markers that follow a test's calls into the helpers that assert for it.
ORACLE_MARKERS: frozenset[str] = frozenset({ASSERTION_FREE.name})
#: Markers read off the file's clone pairs.
CLONE_MARKERS: frozenset[str] = frozenset({DRY_VIOLATION.name, ASSERTION_BLOCK.name})
#: Detectors with a ``gate``: the file's place in the repository, which its own text does
#: not say. A new gated marker is one more entry here.
GATED_DETECTORS = (BRAIN_METHOD, UNTESTED_HOTSPOT)
GATED_MARKERS: frozenset[str] = frozenset(d.name for d in GATED_DETECTORS)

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
    #: The details of its open ``GATED_MARKERS`` findings, by marker.
    gated: Mapping[str, tuple[Mapping[str, Any], ...]] = field(default_factory=dict)
    #: It has an open finding that stands only in a hot function (``RANKED_MARKERS``).
    ranked: bool = False
    #: The nearest test each of its functions was judged by, by symbol, and the functions
    #: that were never mapped. One too small for ``NEAREST_TEST_MARKERS`` whatever
    #: tests it is in neither.
    nearest_tests: Mapping[str, MappedTest | None] = field(default_factory=dict)
    unmapped: frozenset[str] = frozenset()
    #: The line and branch percentages it was scored with.
    coverage: tuple[float | None, float | None] = (None, None)
    #: The test file its open ``NAMED_TEST_MARKERS`` findings say to extend, by their lines.
    named_tests: Mapping[tuple[int | None, int | None], str | None] = field(default_factory=dict)
    #: Whether it has a test that was found to assert nothing, whatever became of the finding.
    silent_test: bool = False
    nloc: int = 0
    #: It holds a live plan of the ``GRAPH_PLANS`` kinds, or a finding one can answer.
    graph_planned: bool = False


@dataclass(frozen=True)
class Standing:
    """What the gates read of every file: who uses it, and its history."""

    dependents: Mapping[str, int]
    dependents_p80: int | None
    git_meta: Mapping[str, dict]

    def gates(self, path: str, language: str) -> dict[str, Mapping[str, Any]]:
        """What each gate that lets the file through says of it, by marker."""
        ctx = FileContext(
            file_path=path,
            language=language,
            nloc=0,
            has_test_file=False,
            module=None,
            git_meta=self.git_meta.get(path) or {},
            dependents_count=self.dependents.get(path, 0),
            repo_dependents_p80=self.dependents_p80,
        )
        found = ((d.name, d.gate(ctx)) for d in GATED_DETECTORS)
        return {name: says for name, says in found if says is not None}


@dataclass(frozen=True)
class OracleMoves:
    """What of the way from a test to an asserting helper the update can have moved."""

    #: Each edge that moved: its ends, and its attributes before and after.
    edges: tuple[tuple[str, str, Any, Any], ...] = ()
    #: The files that were test code before or are now. No other holds an oracle.
    tests: frozenset[str] = frozenset()
    #: Those that are test code on one side only.
    turned: frozenset[str] = frozenset()
    #: Those that are test code now and were edited.
    edited: frozenset[str] = frozenset()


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
    #: Where each file stood when the index was written. ``None`` when that is not known:
    #: every file a gate lets through now is then read.
    standing: Standing | None = None
    #: Files whose stored coverage this run replaced: other lines can cover the same share.
    coverage_moved: frozenset[str] = frozenset()
    #: ``None`` when it is not known: every test file is then read.
    oracle_moves: OracleMoves | None = None
    #: The graph lacks a file or a pass this time. The next update that has it whole judges
    #: every plan that reads it.
    graph_short: bool = False
    #: What the plans of each file read of the graph when they were made; ``None`` when that
    #: is not known, and every file that reads something is then judged.
    graph_reads: Mapping[str, str] | None = None
    #: The graph those read is this run's, but for where things stand in their files, and
    #: the digest of what they read beside it (``Usage.beside_graph``).
    graph_held: bool = False
    beside_graph: str | None = None
    #: Reads the stored ``(name, start, end, commits)`` of each function of some files: an
    #: unchanged file has no blame in this run.
    function_commits: Callable[[list[str]], Mapping[str, list]] | None = None


@dataclass(frozen=True)
class NeighbourFile:
    """One untouched file's signals now, and its findings of *markers*."""

    file_path: str
    language: str
    #: The metric columns this pass has an answer for.
    columns: Mapping[str, Any]
    markers: frozenset[str]
    findings: list[HealthFindingData] = field(default_factory=list)


@dataclass(frozen=True)
class NeighbourPlans:
    """Every plan of one kind in the untouched files of *file_paths*."""

    refactoring_type: str
    file_paths: list[str]
    plans: list[RefactoringSuggestion]


def neighbour_plans(
    analyzer: HealthAnalyzer,
    evaluator: FileEvaluator,
    stored: StoredSignals,
    usage: Usage | None,
    neighbours: list[NeighbourFile],
) -> list[NeighbourPlans]:
    """The plans of the unchanged files that other files can move.

    *usage* is this pass's own, and *neighbours* the files whose findings moved.
    """
    evaluator = dataclasses.replace(
        evaluator, run=_RunConfig.read(stored.config), git_meta=stored.git_meta
    )
    if not evaluator.run.refactoring_enabled:
        return []
    idle = [pf for pf in analyzer._target_files(None) if pf.file_info.path in stored.files]
    # A clone plan quotes the lines, history and source of every file with the block, and a
    # cycle plan the imports of every file in it. Both live in one of those files. Making them
    # all again is cheaper than telling which moved.
    out = []
    if not stored.graph_short:
        out.append(_all_plans(analyzer, idle, CYCLE_PLANS, evaluator.cycle_plans))
    # Without the co-change history the clones of two unchanged files read as dormant.
    if stored.co_change_known and not stored.graph_short and _compared(evaluator):
        out.append(_all_plans(analyzer, idle, CLONE_PLANS, evaluator.clone_plans))

    said = {neighbour.file_path: neighbour.findings for neighbour in neighbours}
    kinds = _kinds_moved(stored, usage, neighbours)
    return out + _judged_again(analyzer, evaluator, stored, idle, kinds, said)


def _kinds_moved(
    stored: StoredSignals, usage: Usage | None, neighbours: list[NeighbourFile]
) -> dict[str, set[str]]:
    """The kinds of plan to judge again in each unchanged file, from a walk of it."""
    kinds: dict[str, set[str]] = defaultdict(set)
    if not stored.graph_short and usage is not None and usage.graph_reads is not None:
        was = stored.graph_reads
        if was is None:  # also the files with a plan that read nothing now
            was = {path: "" for path, file in stored.files.items() if file.graph_planned}
        for path in was.keys() | usage.graph_reads.keys():
            if (now := usage.graph_reads.get(path)) == UNREAD or was.get(path) != now:
                kinds[path].update(GRAPH_PLANS)
    for neighbour in neighbours:
        if BRAIN_METHOD.name in neighbour.markers:
            kinds[neighbour.file_path].add("extract_method")
    return kinds


def _all_plans(
    analyzer: HealthAnalyzer, files: list[Any], kind: str, make: Callable[[Any], list | None]
) -> NeighbourPlans:
    """Every plan of *kind* in *files*. One that cannot be judged keeps its stored plans."""
    paths, plans = [], []
    for pf in files:
        try:
            found = make(pf)
        except Exception as exc:
            log.warning("neighbour_plans_failed", path=pf.file_info.path, error=repr(exc))
            analyzer.note_failed(pf, exc)
            continue
        if found is not None:
            paths.append(pf.file_info.path)
            plans += found
    return NeighbourPlans(kind, paths, plans)


def _judged_again(
    analyzer: HealthAnalyzer,
    evaluator: FileEvaluator,
    stored: StoredSignals,
    idle: list[Any],
    kinds: Mapping[str, set[str]],
    said: Mapping[str, list[HealthFindingData]],
) -> list[NeighbourPlans]:
    """The plans of the *kinds* named for each file, from a walk of it. A finding of *said*
    gets the reason its function has no plan."""
    files = [pf for pf in idle if pf.file_info.path in kinds]
    if not files:
        return []
    paths = [pf.file_info.path for pf in files]
    try:
        shas = stored.function_commits(paths) if stored.function_commits is not None else {}
    except Exception as exc:  # the stored plans stay, and the next update judges the files
        log.warning("function_commits_unreadable", error=repr(exc))
        analyzer.incomplete.update(paths)
        return []
    evaluator = dataclasses.replace(
        evaluator,
        git_meta={
            path: {**(stored.git_meta.get(path) or {}), "function_commit_shas": shas.get(path)}
            for path in paths
        },
    )

    walks = {
        pf.file_info.path: walk for pf, walk in analyzer._walk_more(files, evaluator.run.vocab)
    }

    def make(pf: Any) -> list[RefactoringSuggestion] | None:
        path = pf.file_info.path
        walk = walks[path]
        if path in analyzer.incomplete:  # an empty walk answers nothing
            return None
        try:
            _, findings, assessed = evaluator.assess(pf, walk)
            plans = evaluator.suggest(pf, walk, findings, assessed, only=kinds[path])
        finally:
            evaluator.dataflow_cache.release(pf.file_info.abs_path)
        if path in analyzer.unjudged:
            return None
        judged = {_place(finding): finding.details for finding in findings}
        for finding in said.get(path, ()):
            details = judged.get(_place(finding), {})
            for reason in (REFUSED_DETAIL, STAGE_REFUSED_DETAIL):
                if reason in details:
                    finding.details[reason] = details[reason]
        return plans

    made = _all_plans(analyzer, files, "", make)
    return [
        NeighbourPlans(
            kind,
            [path for path in made.file_paths if kind in kinds[path]],
            [plan for plan in made.plans if plan.refactoring_type == kind],
        )
        for kind in sorted(set().union(*kinds.values()))
    ]


def _place(finding: HealthFindingData) -> tuple[str, str | None, int | None]:
    return finding.biomarker_type, finding.function_name, finding.line_start


def _compared(evaluator: FileEvaluator) -> bool:
    """Whether this pass has an answer on clones. One that found none says so in its
    diagnostics; one that did not look, failed or ran out of time has nothing to compare."""
    diagnostics = evaluator.dup_report.diagnostics
    return bool(diagnostics) and not diagnostics.get("timed_out")


def evaluate_neighbours(
    analyzer: HealthAnalyzer, evaluator: FileEvaluator, stored: StoredSignals
) -> list[NeighbourFile]:
    """The unchanged files whose *stored* signals another file moved, evaluated again."""
    run = _RunConfig.read(stored.config)
    compared = _compared(evaluator)
    readable = TEST_MARKERS | CLONE_MARKERS | GATED_MARKERS | COVERAGE_MARKERS | ORACLE_MARKERS
    others = [b.name for b in registered_biomarkers() if b.name not in readable]
    evaluator = dataclasses.replace(
        evaluator,
        run=dataclasses.replace(run, disabled=[*run.disabled, *others]),
        git_meta=stored.git_meta,
    )
    standing = Standing(analyzer.file_dependents(), evaluator.dependents_p80, stored.git_meta)
    nearest = _nearest_by_file(evaluator)
    delegating = _walk_with_oracles(analyzer, run, stored)
    out = []
    for pf in analyzer._target_files(None):
        was = stored.files.get(pf.file_info.path)
        if was is None:
            continue
        try:
            markers = _moved_markers(evaluator, stored, pf, was, compared)
            markers |= _moved_gates(standing, stored, pf, was)
            if nearest is not None and _nearest_moved(nearest.get(pf.file_info.path, {}), was):
                markers |= NEAREST_TEST_MARKERS
            if _named_test_moved(evaluator, pf, was, (nearest or {}).get(pf.file_info.path, {})):
                markers |= NAMED_TEST_MARKERS
            if _coverage_moved(analyzer.coverage_map, stored, pf.file_info.path, was):
                markers |= COVERAGE_MARKERS
            walk = delegating.get(pf.file_info.path)
            # A file that is no test any more has no such finding.
            if walk is not None or (was.silent_test and not pf.file_info.is_test):
                markers |= ORACLE_MARKERS
            if not markers:
                continue
            walk = walk or analyzer._walk_file(pf, run.vocab)
            if pf.file_info.path in analyzer.incomplete:  # an empty walk answers nothing
                continue
            metric, findings, _ = evaluator.assess(pf, walk)
        except Exception as exc:  # it keeps its stored rows, the others go on
            log.warning("health_neighbour_failed", path=pf.file_info.path, error=repr(exc))
            analyzer.note_failed(pf, exc)
            continue
        columns: dict[str, Any] = {
            "has_test_file": metric.has_test_file,
            "line_coverage_pct": metric.line_coverage_pct,
            "branch_coverage_pct": metric.branch_coverage_pct,
        }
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


def _walk_with_oracles(
    analyzer: HealthAnalyzer, run: _RunConfig, stored: StoredSignals
) -> dict[str, FileComplexity]:
    """The walks of the test files whose way to an asserting helper moved, with the oracles
    they reach now. The helpers are walked for that, edited or not."""
    index = analyzer._execution_graph()
    if index is None:
        return {}
    tests = {pf.file_info.path: pf for pf in analyzer._target_files(None) if pf.file_info.is_test}
    asked = {
        path
        for path in tests.keys() & stored.files.keys()
        if tests[path].file_info.language in SHIPPING_LANGUAGES
    }
    if stored.oracle_moves is not None and asked:
        silent = {path for path in asked if stored.files[path].silent_test}
        asked &= _files_of_moved_oracles(analyzer, run, index, tests, stored.oracle_moves, silent)
    if not asked:
        return {}
    calls = OracleCalls(analyzer.graph)
    helpers = {
        path: calls.files_reached(index.declares.get(path, ())) & tests.keys() for path in asked
    }
    walked = {
        path: analyzer._walk_file(tests[path], run.vocab)
        for path in sorted(asked.union(*helpers.values()))
    }
    analyzer._apply_cross_file_oracles([(tests[path], walk) for path, walk in walked.items()])
    # A helper that could not be read may assert: the test keeps its rows.
    return {
        path: walked[path] for path in asked if analyzer.incomplete.isdisjoint({path, *helpers[path]})
    }


def _files_of_moved_oracles(
    analyzer: HealthAnalyzer,
    run: _RunConfig,
    index: ExecutionGraphIndex,
    tests: Mapping[str, Any],
    moves: OracleMoves,
    silent: set[str],
) -> set[str]:
    """The files with a test whose way to an asserting helper can have moved.

    What an edited helper was is not stored. One that asserts now can only end a finding,
    so of its callers those with one, *silent*, are read; any other can only start one.
    """
    asserts: set[str] = set()
    not_now: set[str] = set()
    for path in moves.edited | moves.turned:
        declared = set(index.declares.get(path, ()))
        if path in tests:
            for fn in analyzer._walk_file(tests[path], run.vocab).functions:
                if checks_something(fn):
                    symbol = index.resolve_function(path, fn.start_line, func_end=fn.end_line)
                    asserts |= {symbol} & declared
        not_now |= declared
    not_now -= asserts
    calls = OracleCalls(analyzer.graph, moves.edges)
    holds = moves.tests.__contains__
    return (
        calls.files_of_moved_reach(not_now, holds)
        | (calls.files_of_moved_reach(asserts, holds) & silent)
        | moves.turned
    )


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


def _moved_gates(
    standing: Standing, stored: StoredSignals, pf: Any, was: StoredFile
) -> frozenset[str]:
    """The gated markers whose gate opened, shut, or says something else of the file."""
    path, language = pf.file_info.path, pf.file_info.language
    now = standing.gates(path, language)
    moved = {
        marker
        for marker, findings in was.gated.items()
        if marker not in now
        or any(finding.get(key) != value for finding in findings for key, value in now[marker].items())
    }
    # No finding is stored for a shut gate, nor for a file with nothing to say behind an open one.
    silent = now.keys() - was.gated.keys()
    if silent and stored.standing is not None:
        silent -= stored.standing.gates(path, language).keys()
    return frozenset(moved | silent)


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


def _nearest_by_file(evaluator: FileEvaluator) -> dict[str, dict[str, MappedTest | None]] | None:
    """Each mapped function's nearest test now, by file. ``None`` without a call graph."""
    if evaluator.function_tests is None:
        return None
    out: dict[str, dict[str, MappedTest | None]] = defaultdict(dict)
    for symbol, tests in evaluator.function_tests.items():
        out[file_of_symbol(symbol)][symbol] = tests[0] if tests else None
    return out


def _nearest_moved(now: Mapping[str, MappedTest | None], was: StoredFile) -> bool:
    """Whether a function that can carry the finding has another nearest test, or is mapped
    now and was not before."""

    def judged(test: MappedTest | None) -> tuple[int, str] | None:
        # Another test of the same file, as near, reads the same.
        return None if test is None else (test.hops, file_of_symbol(test.selector))

    return not was.unmapped.isdisjoint(now) or any(
        judged(now.get(symbol)) != judged(test) for symbol, test in was.nearest_tests.items()
    )


def _named_test_moved(
    evaluator: FileEvaluator, pf: Any, was: StoredFile, nearest: Mapping[str, MappedTest | None]
) -> bool:
    """Whether a finding would name another test file: the one of its function, or else the
    file's own (``FileEvaluator._nearest_tests``)."""
    if not was.named_tests or pf.file_info.is_test:
        return False
    path, index = pf.file_info.path, evaluator.analyzer._execution_graph()
    of_file = evaluator.file_test(path)
    for (start, end), named in was.named_tests.items():
        symbol = None
        if index is not None and start is not None:
            symbol = index.resolve_function(path, start, func_end=end)
        test = nearest.get(symbol) if symbol is not None else None
        if named != (file_of_symbol(test.selector) if test is not None else of_file):
            return True
    return False


def _coverage_moved(
    coverage: Mapping[str, Mapping[str, Any]], stored: StoredSignals, path: str, was: StoredFile
) -> bool:
    now = coverage.get(path) or {}
    return path in stored.coverage_moved or was.coverage != (
        now.get("line_coverage_pct"),
        now.get("branch_coverage_pct"),
    )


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
