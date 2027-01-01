"""Biomarker contract: Protocol + ``BiomarkerResult`` + ``FileContext``."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from ....ingestion.git_indexer.function_blame import BlameIndex
from ....ingestion.languages.registry import REGISTRY
from ....test_paths import is_test_related_path
from ..complexity import ClassComplexity, ErrorHandlingHit, FunctionComplexity, PerfHit
from ..duplication import ClonePair
from ..models import Severity

if TYPE_CHECKING:
    from ...graph_view import HasEdge
    from .function_hotspot import HotspotCandidate


@dataclass
class FileContext:
    """All inputs a biomarker may need to evaluate a file.

    Populated by ``engine.py`` once per file. Biomarkers are pure
    functions over this context — they don't open files or talk to the
    DB themselves.
    """

    file_path: str
    language: str
    nloc: int
    has_test_file: bool
    module: str | None
    # The ``is_test`` flag ingestion stamped (path, language and pytest config).
    # ``None`` for a context built without it, which falls back to the path
    # rules; read it through :attr:`is_test_material`.
    is_test: bool | None = None
    # ``code_origin.code_origin`` for the file; ``None`` when not computed.
    code_origin: str | None = None
    # Every walked function in this file, in document order. Not keyed by
    # name: a name key drops all but one of a file's anonymous ``it``
    # callbacks, and every same-named method on a second class beside it.
    # This replaced the name-keyed ``function_metrics`` map every marker used
    # to read. Empty for SQL, whose routine metrics are text-counted and
    # defect-uncalibrated.
    all_functions: tuple[FunctionComplexity, ...] = ()
    # Per-class aggregate metrics (LCOM4, method count, size). Empty for
    # languages whose walker map doesn't opt into class-level analysis
    # (see ``complexity.languages``). Consumed by ``low_cohesion`` /
    # ``god_class``.
    class_metrics: list[ClassComplexity] = field(default_factory=list)
    # Per-file git metadata (may be empty when git indexing skipped).
    git_meta: dict[str, Any] = field(default_factory=dict)
    # Graph-derived signals.
    # True when a test file can execute into this one along the call graph,
    # within ``test_reachability.DEFAULT_CALL_DEPTH`` hops. Distinct from
    # ``has_test_file``, which is test *pairing* (a test importing the file, or
    # named for it): this is an execution edge, and it
    # over-claims, since control reaching a file is not a run exercising it.
    # Sound as a floor ("something tests this"), never as a coverage quantity.
    # ``False`` when no graph was available - the documented "no signal"
    # outcome.
    reached_by_tests: bool = False
    dependents_count: int = 0
    # Repo-wide 80th percentile of file-level in-degree (dependents),
    # computed by the engine across files that have ≥1 dependent. ``None``
    # when no graph is available. ``brain_method`` uses it as a
    # language-agnostic centrality floor so its gate adapts to
    # sparse-graph languages instead of assuming Python's import density.
    repo_dependents_p80: int | None = None
    pagerank_score: float = 0.0
    # Coverage signals (populated when --coverage was ingested). When no
    # coverage is available these stay ``None`` and coverage-aware
    # biomarkers return no findings.
    line_coverage_pct: float | None = None
    branch_coverage_pct: float | None = None
    covered_lines: set[int] = field(default_factory=set)
    total_coverable_lines: int = 0
    # The lines the report calls executable, hit or not. Empty when the report
    # did not say, which leaves per-function coverage unmeasured.
    coverable_lines: set[int] = field(default_factory=set)
    # Only a docstring, imports and export lists: no code for coverage to measure.
    reexport_only: bool = False
    # Declares only types (``test_reach.is_type_only``): nothing for a test to run.
    # Read only for a hotspot, the one file a missing test is claimed for.
    type_only: bool = False
    # Duplication signals (populated when the engine ran the
    # duplication detector for this analyze() call). ``clones`` is the
    # list of clone pairs this file participates in; ``duplication_pct``
    # is the percent of NLOC covered by clones.
    clones: list[ClonePair] = field(default_factory=list)
    duplication_pct: float | None = None
    # Source lines of this file and its clone partners, by repo path. Filled
    # only for a test file with clones; a missing path means "not read".
    clone_sources: dict[str, list[str]] = field(default_factory=dict)
    # Thin graph view exposing only ``has_edge``. ``None`` on test fixtures
    # that never construct a graph.
    graph_view: HasEdge | None = None
    # Names of this file's ``partial`` types that have parts in other files.
    split_partial_types: frozenset[str] = frozenset()
    # Per-line blame index produced by the FULL git tier (see
    # ``ingestion.git_indexer.function_blame``). ``None`` on ESSENTIAL
    # tier until the FULL-tier backfill (``backfill_full_tier()``) runs;
    # function-level biomarkers
    # must treat ``None`` (and an empty index) as the documented
    # "no signal" outcome and emit zero findings.
    blame_index: BlameIndex | None = None
    # The file's functions changed often enough for some bar to make them a
    # hotspot (``function_churn``). Empty without blame.
    hotspot_candidates: Sequence[HotspotCandidate] = ()
    # Repo-wide p80 of per-function modification counts (``function_churn``).
    # ``None`` when blame is unavailable or no functions exist.
    # ``function_hotspot`` uses this as the churn threshold for its
    # top-quintile gate.
    repo_function_mod_p80: int | None = None
    # Distinct non-bot contributors active in the repo's trailing 90-day
    # window, computed once by the engine from ``top_authors_json``
    # timestamps. ``None`` = unknown (git skipped, or the index predates
    # per-author timestamps) — ownership biomarkers must treat ``None``
    # as "no team-size signal" and keep their historical behaviour. On
    # small teams (≤ SMALL_TEAM_MAX_CONTRIBUTORS) concentration-only
    # ownership findings are downgraded to informational severity unless
    # corroborated (issue #361).
    repo_active_contributors_90d: int | None = None
    # Error-handling anti-pattern occurrences (swallowed catch, bare
    # except, unsafe unwrap, discarded Go error) collected by the
    # complexity walker's whole-tree pass. Empty when the language is
    # unsupported or parsing failed — the documented "no signal" outcome.
    # Consumed by the ``error_handling`` biomarker.
    error_handling_hits: list[ErrorHandlingHit] = field(default_factory=list)
    # Performance-risk occurrences (io-in-loop, string-concat-in-loop,
    # blocking-sync-in-async) collected by the complexity walker's whole-tree
    # perf pass. Empty when the language opts out of the perf pass or parsing
    # failed — the documented "no signal" outcome. Consumed by the perf
    # biomarkers (``io_in_loop`` / ``string_concat_in_loop`` /
    # ``blocking_sync_in_async``).
    perf_hits: list[PerfHit] = field(default_factory=list)
    # Names imported from an I/O-typed library in this file (the import
    # bridge). Empty when none / language opts out. Carried for PR4's
    # cross-function reachability; the same-function perf biomarkers read the
    # already-resolved ``perf_hits`` instead.
    io_boundary_names: set[str] = field(default_factory=set)
    # Start lines of the test cases in this file that hand their oracle to an
    # asserting function in ANOTHER file, resolved on a call edge by
    # ``asserts.oracle_reach``. Lines rather than names: a name would collapse
    # a file's same-named functions, which is the collision #2408 removed.
    # Empty without a call graph, which leaves the marker as it was.
    cross_file_oracle_lines: frozenset[int] = frozenset()
    # Start line of each function a test reaches on the call graph, to the call
    # hops of the nearest such test (1: a test calls it). Empty without a graph.
    function_test_hops: dict[int, int] = field(default_factory=dict)
    # The same functions' nearest test file, and the file's own: the nearest
    # test any of its functions has, else a test file named for it. ``None``
    # when nothing names one.
    function_test_files: dict[int, str] = field(default_factory=dict)
    file_test: str | None = None

    @property
    def is_test_material(self) -> bool:
        """The stored ``is_test`` flag, or the path rules when none was given."""
        if self.is_test is not None:
            return self.is_test
        return is_test_related_path(self.file_path, self.language)

    @property
    def outside_coverage_scope(self) -> bool:
        """Test material, or code that does not ship (tooling, build, vendored,
        generated, docs examples, migrations): no test is owed for its coverage
        (:func:`~repowise.core.code_origin.owes_a_test`; no origin computed reads
        as production)."""
        from ....code_origin import owes_a_test

        return self.is_test_material or not owes_a_test(
            self.file_path, self.code_origin or "production"
        )


# A repo whose trailing-90-day window has at most this many active human
# contributors is a "small team": concentrated ownership there is the normal
# operating model, not a silo warning. Used by ``ownership_risk`` /
# ``knowledge_loss`` (and the server's risk classifier) to cap severity of
# concentration-only findings at LOW unless corroborated by a hotspot signal.
SMALL_TEAM_MAX_CONTRIBUTORS: int = 3


@dataclass
class BiomarkerResult:
    """One biomarker hit before scoring deductions are applied."""

    biomarker_type: str
    severity: Severity
    function_name: str | None
    line_start: int | None
    line_end: int | None
    details: dict[str, Any]
    reason: str = ""
    # Optional continuous deduction override (health points, pre-weight,
    # pre-category-cap). When set, the scorer uses this magnitude instead of
    # the discrete ``severity`` → deduction table — letting a biomarker carry a
    # signal whose strength varies continuously per finding (e.g. a coverage
    # deduction that scales with the uncovered fraction). ``severity`` is still
    # carried for display/filtering. Stays fully per-finding attributable, so
    # the linear ``health_impact`` contract holds.
    deduction: float | None = None


def users_details(ctx: FileContext) -> dict[str, Any]:
    """How many files use the file, and ``dependents_of`` where the count is its
    package's or module's because an import there names that and not the file."""
    unit = REGISTRY.import_unit(ctx.file_path)
    return {"dependents_count": ctx.dependents_count, **({"dependents_of": unit} if unit else {})}


def users_text(ctx: FileContext) -> str:
    """``13 dependents``, or ``13 dependents of its package``."""
    unit = REGISTRY.import_unit(ctx.file_path)
    return f"{ctx.dependents_count} dependents{f' of its {unit}' if unit else ''}"


def shape_details(fn: FunctionComplexity) -> dict[str, Any]:
    """The shape facts every function-size marker stores beside its numbers:
    the nesting, cognitive complexity and dispatch share always, the terminal
    share only when there is one. Nesting and cognitive let the worth rule
    (``worth._flat``) tell a flat function from a nested one whichever marker
    measured it."""
    out: dict[str, Any] = {
        "max_nesting": fn.max_nesting,
        "cognitive": fn.cognitive,
        "dispatch_share": fn.dispatch_share,
    }
    if fn.terminal_share:
        out["terminal_share"] = fn.terminal_share
    return out


class Biomarker(Protocol):
    """Detector contract. Each concrete biomarker is a stateless object."""

    name: str
    category: str  # one of the scoring categories in ``scoring.CATEGORY_CAPS``.

    def detect(self, ctx: FileContext) -> list[BiomarkerResult]: ...
