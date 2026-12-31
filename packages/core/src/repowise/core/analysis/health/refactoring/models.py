"""Structured refactoring suggestions — the spine of the refactoring layer.

A ``RefactoringSuggestion`` is the deterministic, structured output of a
``RefactoringDetector`` (see ``registry.py``). It replaces the old static
suggestion *string* with a record carrying the concrete plan, the evidence
behind it, and the blast radius of applying it. Human-readable text is
rendered from this structure at the edges (CLI / MCP / web); the structure
is the source of truth, never a string.

The schema is shared across refactoring types: ``plan`` / ``evidence`` /
``blast_radius`` are open dicts whose shape is type-specific (documented per
detector), so later phases (Extract Helper, Move Method, Break Cycle) add a
type without touching this module. For Extract Class:

- ``plan`` = ``{"groups": [{"name": None, "methods": [...], "fields": [...]}]}``
  — one group per cohesive cluster the class should split into.
- ``evidence`` = ``{"lcom4": int, "method_count": int, "field_count": int,
  "wmc": int}`` — the cohesion/size signals that justify the split.
- ``blast_radius`` = ``{"dependents_count": int}`` — files importing the
  class's file that may need to follow the split.

For Extract Helper:

- ``plan`` = ``{"occurrences": [{"file": str, "line_start": int,
  "line_end": int}, ...], "suggested_site": {"directory": str | None},
  "duplicated_lines": int, "snippet": str | None,
  "snippet_start_line": int | None, "snippet_truncated": bool,
  "suggested_name": None}`` lists every site of the duplicated block,
  where the shared helper should live, and the block itself: the anchor site's
  source
  text (identical across sites by definition, so stored once and capped at
  ``_MAX_SNIPPET_LINES``), the 1-indexed line it starts on, whether the cap
  clipped it, and a deterministic starting name for the helper. ``snippet`` is
  ``None`` when the source could not be read (the plan still stands on its line
  ranges). ``suggested_site`` is one namespace, the filesystem: it used to also
  carry a graph community label under ``module``, which named a directory the
  occurrences did not live in on every measured row. Plans stored before that
  removal still carry the key; read ``directory``, which was correct on those
  rows too. When one site already is a function the others can call, the plan
  adds ``"reuse": {"existing_symbol", "file", "span", "reason", "sites": [{"file",
  "span", "action": "replace_with_call" | "delete", "new_text", "replaces"}]}``
  (``reuse.py``); plan detail serves it, list rows drop it.
- ``evidence`` = ``{"occurrence_count": int, "duplicated_lines": int,
  "token_count": int, "co_change_count": int, "is_intra_file": bool}`` — the
  size + activity signals that justify extracting a helper.
- ``blast_radius`` = ``{"files": [...], "file_count": int,
  "co_change_count": int}`` — the other files that must change in lockstep.

For Extract Method:

- ``plan`` = ``{"span": {"start": int, "end": int}, "params": [str, ...],
  "returns": [str, ...], "suggested_name": str | None, "needs_async": bool}``
  — the lines to lift, the inferred signature, a placeholder name the agent
  applying the plan renames (``extracted_helper``, numbered when taken in the
  helper's scope), and whether the span awaits, so the helper is async and its
  call awaited. An
  awaiting plan adds ``"async_host": bool``, False when the enclosing function
  is not async. ``new_symbol`` and ``call_site`` carry the helper's typed
  parameters, its header and its call, written out (``extract_method``).
- ``evidence`` = ``{"slice_nloc": int, "ccn_removed": int}`` — the size and
  complexity (code lines, decision points) the residual method sheds.
- ``blast_radius`` = ``{"scope": "local"}`` — the one type whose blast radius is
  categorical rather than counted: extraction adds a private helper and changes
  no signature, so nothing outside the file moves. It replaced a hardcoded
  ``{"callers_count": 0}`` that no consumer could tell apart from a measured
  zero.

For Move Method:

- ``plan`` = ``{"method": str, "from_class": str, "to_class": str,
  "to_file": str | None}`` — the feature-envy method and where it belongs.
- ``evidence`` = ``{"foreign_calls": int, "own_calls": int,
  "own_distance": float, "target_distance": float}`` — the Jaccard distances
  and call counts that prove the method is closer to ``to_class`` than its own.
- ``blast_radius`` = ``{"callers": int, "files": [...]}`` — who calls the
  method (they keep working, but the move touches both classes' files).

For Break Cycle:

- ``plan`` = ``{"cycle": [str, ...], "cut_edges": [{"from": str, "to": str},
  ...]}`` — the files in the import cycle and the minimal set of import edges
  to invert/abstract to break it (greedy MFAS). An edge that imports at most
  three names carries them as ``"names"``, one with more their ``"name_count"``.
  Optional: ``"equal_cuts"``, up to three other single edges as light as the one
  named, and ``"inside_folder": True`` (also in
  ``evidence``) when no two files sit in folders apart from each other.
- ``evidence`` = ``{"cycle_size": int, "edge_count": int,
  "cut_count": int}`` — the SCC size, total intra-cycle edges, and cut size.
- ``blast_radius`` = ``{"files": [...], "file_count": int}`` — every file in
  the cycle (breaking it is a multi-file change).

For Split File:

- ``plan`` = ``{"groups": [{"name": str | None, "symbols": [str, ...],
  "suggested_file": str | None}], "residual": {"symbols": [...]} | None,
  "shim_required": bool}`` — the cohesive groups the file should split into
  (each with a suggested filename), the shared-utility ``core`` left behind,
  and whether a back-compat re-export shim is needed (false for same-package
  Go, true for Python/TS).
- ``evidence`` = ``{"file_nloc": int, "symbol_count": int, "group_count": int,
  "modularity": float, "intra_edges": int, "cut_edges": int}`` — the size and
  decomposability signals that justify (and gate) the split. Two optional keys
  are added only when the richer cohesion signals fired:
  ``"cochange_edges": int`` (symbol pairs joined by a git co-change edge) and
  ``"import_edges": int`` (pairs joined by a shared imported-name surface).
- ``blast_radius`` = ``{"dependent_files": [str, ...], "dependent_count": int,
  "import_rewrites": int}`` — the external files referencing the split
  symbols and how many import edits the split implies.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

# Confidence buckets, ordered low -> high; the surface layers filter on a
# ``min_confidence`` config (default: medium).
#
# ``low`` is a floor value, not an emitted label. Censused over this repo's own
# plan set: 835 high, 1,175 medium, **0 low** - no detector has ever produced
# one, because a detector that cannot justify ``medium`` suppresses the plan
# instead ("no suggestion, never a wrong one"). Both obvious fixes were
# rejected on that evidence: emitting a real ``low`` tier would resurrect
# exactly the spans the R1 gates suppress, and deleting the level would break
# ``min_confidence: low``, which is the documented way to ask for no filtering
# at all. So the level stays, and it means "no floor" rather than "a weak
# plan". Read a detector's confidence as medium-or-high.
CONFIDENCE_LEVELS = ("low", "medium", "high")

#: The evidence key for the share of its source finding a plan removes (1.0:
#: the whole finding), so a set of plans is priced by one rescore.
RECOVERED_SHARE = "recovered_share"


def shown_evidence(evidence: dict[str, Any]) -> dict[str, Any]:
    """*evidence* as a response shows it: the share is stored finer than anyone reads."""
    share = evidence.get(RECOVERED_SHARE)
    return {**evidence, RECOVERED_SHARE: round(share, 3)} if isinstance(share, float) else evidence


@dataclass
class RefactoringContext:
    """Per-file inputs a ``RefactoringDetector`` reads.

    Assembled by the health engine from data it has already computed (no
    re-parse): the file's class models (carrying LCOM4 ``components``), the
    file's biomarker findings (so a detector can read the ``health_impact``
    its refactoring would recover), the file's NLOC (for the effort bucket),
    and the file-level dependents count (the blast-radius seed). Detectors
    degrade to "no suggestion" on any missing signal — never a wrong one.
    """

    file_path: str
    language: str
    nloc: int
    # ``ClassComplexity`` records for the file (typed ``Any`` to avoid a
    # circular import with the complexity walker package).
    classes: list[Any] = field(default_factory=list)
    # The file's ``HealthFindingData`` findings (typed ``Any`` for the same
    # reason); a detector keys off these for the recovered impact.
    findings: list[Any] = field(default_factory=list)
    # Files importing this file (graph in-degree) — the blast-radius seed.
    dependents_count: int = 0
    # The file's clone pairs (``duplication.ClonePair`` records, typed ``Any``
    # for the same circular-import reason) — every pair touches this file.
    # Consumed by the Extract Helper detector. Empty when duplication is
    # disabled or the file has no clones.
    clones: list[Any] = field(default_factory=list)
    # Repo-wide file -> graph community label map (a shared reference, not a
    # per-file copy). Read by Split File alone, as an *affinity* proxy: two
    # symbols calling into the same foreign cluster belong together, and a
    # semantic cluster is the right unit for that question. It is not a path,
    # so it must never name a location — Extract Helper used to site a new
    # helper at the community centroid and thereby proposed directories the
    # code was not in.
    #
    # Populated only by the full-index path; the incremental, re-score and
    # ``repowise health`` paths leave it empty. Split File degrades to the
    # callee's file path, so the signal weakens rather than changing namespace.
    community_label_map: dict[str, str] = field(default_factory=dict)
    # The repo's symbol/file graph (a ``networkx.DiGraph``, typed ``Any`` to
    # avoid importing networkx into the model layer). A shared read-only
    # reference — the graph-native detectors (Move Method, Break Cycle) read
    # call / has_method / imports edges off it. ``None`` when the health pass
    # ran without a graph; those detectors then degrade to "no suggestion".
    graph: Any = None
    # This file's strongly-connected component (sorted member file paths) when
    # it sits in a real import cycle (``size >= 2``); ``None`` otherwise. The
    # engine precomputes the repo's SCC index once and threads the per-file
    # slice in, so Break Cycle never recomputes SCCs per file.
    file_scc: tuple[str, ...] | None = None
    # Symbol ids of the methods defined in this file, sliced from the repo-wide
    # index the engine precomputes once (``graph_signals.build_methods_by_file``),
    # so Move Method never scans the whole graph per file. ``None`` means the
    # index was not provided (direct detector use) — the detector then derives
    # the list from the graph itself, exactly as before.
    file_methods: tuple[str, ...] | None = None
    # Per-flagged-function dataflow analyses (``dataflow.FunctionAnalysis``
    # records, typed ``Any`` to avoid importing the dataflow layer into the
    # model). The engine builds these only for files carrying a method-level
    # smell (``large_method`` / ``brain_method`` / ``complex_method``), so the
    # Extract Method detector reads CFG + def/use + reaching definitions without
    # a re-parse of its own. Empty for files with no such finding -- the
    # detector then yields nothing.
    function_analyses: list[Any] = field(default_factory=list)
    # Each modified function's ``(start_line, end_line, commit shas)``, from the
    # live blame index on a full index and from ``git_function_blame`` on a
    # re-score, through the same projection so both see the same sets. Split
    # File unions the spans inside each top-level symbol for its co-change
    # edge. Empty is the "no signal" outcome: the detector falls back to its
    # call/import signals only.
    commit_spans: list[tuple[int, int, frozenset[str]]] = field(default_factory=list)
    # This file's source as 1-indexed lines (``source_lines[0]`` is line 1). The
    # engine reads it only for files that carry clone pairs, so the cost stays
    # proportional to clone-bearing files rather than the whole repo. The Extract
    # Helper detector slices the anchor block out of it for the plan's snippet;
    # every other detector ignores it. ``None`` when the file was not read (no
    # clones) or the read failed; the detector then omits the snippet.
    source_lines: list[str] | None = None
    # A clone partner's lines by repo path (None: unreadable), for Extract
    # Helper's reuse check. ``None``: not provided, no plan reuses a function.
    read_lines: Callable[[str], list[str] | None] | None = None
    # The detectors that raised on this file, whose plans are then not known.
    failed: set[str] = field(default_factory=set)


@dataclass
class RefactoringSuggestion:
    """One deterministic refactoring opportunity. Persisted as a
    ``RefactoringSuggestion`` ORM row; rendered to text only at the edges.
    """

    refactoring_type: str  # "extract_class", "extract_helper", "move_method", ...
    file_path: str
    target_symbol: str  # the class / method / site the refactoring acts on
    line_start: int | None
    line_end: int | None
    # The concrete plan — shape is ``refactoring_type``-specific (see module
    # docstring). Always structured data, never prose.
    plan: dict[str, Any]
    # The signals that justify the suggestion (LCOM4, WMC, clone ranges, ...).
    evidence: dict[str, Any]
    # Health score the refactoring would recover if applied: the file rescored
    # with the part of the source finding it removes taken out
    # (``health.gain.removal_gain``), so caps, history release and the floor
    # all count. >= 0.
    impact_delta: float
    # Effort estimate — "S" | "M" | "L" | "XL" (from the target's size).
    effort_bucket: str
    # What else must change: callers, co-change partners, importing files.
    blast_radius: dict[str, Any]
    # "low" | "medium" | "high" — drives the ``min_confidence`` surface gate.
    confidence: str
    # The biomarker finding this suggestion answers (e.g. "low_cohesion").
    source_biomarker: str = ""
    # Read-side validation plan. Detectors leave it empty; the canonical
    # recommendation service attaches measured/inferred tests in one batch.
    validation: dict[str, Any] = field(default_factory=dict)
