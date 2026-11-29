"""Tree-sitter walker → CCN, max nesting, cognitive complexity.

One AST pass per file. For each function/method discovered at the top
level (or nested directly inside a class body / impl block) we recurse
through its body, accumulating:

- **CCN** — McCabe cyclomatic complexity. Start at 1; +1 per branch /
  loop / case / catch / boolean operator.
- **max_nesting** — deepest stack of nesting-contributing nodes within
  the function body.
- **cognitive** — a weighted nesting score: each nesting node
  adds ``1 + current_depth`` (so deeper nesting hurts more); boolean
  operators add a flat +1; jumps (``return``/``break``/``continue``)
  do not contribute (kept simple in v1).

Anonymous functions (lambdas, arrow functions, closures) recurse for
their containing function's metrics when they are nested in a named
function. Module-level lambdas, such as route callbacks, produce their
own ``FunctionComplexity`` row, and so does a JS/TS arrow function bound
to a name wherever it sits, whatever its body. A function's NLOC leaves out
the rows only the units nested in it cover.

This module is the orchestrator: ``walk_file`` parses the source once and
drives the individual passes, each of which lives in its own sibling module.
The whole-file passes share one descent of the tree (``file_scan``):

- ``models``:         the output dataclasses
- ``file_scan``:      the shared descent: NLOC index, error handling, classes
- ``ast_utils``:      name/text helpers, function-node collection, params
- ``nloc``:           non-blank / non-comment line counting
- ``cyclomatic``:     the CCN / cognitive / nesting engine
- ``assertions``:     assertion blocks + per-function assertion totals
- ``test_case``:      whether a walked function is a test case
- ``dispatch``:       how much of the CCN is one dispatch on one value
- ``terminal``:       how much of the function prints or prompts
- ``deprecation``:    whether a function is marked deprecated
- ``gating``:         whether a constant-false flag switches a function off
- ``mock_walk``:      per-function mock-setup counting (test-quality)
- ``error_handling``: error-handling anti-patterns
- ``perf_walk``:      the performance-risk pass
- ``class_analysis``: class-level LCOM4 / god-class metrics
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import structlog

from ...symbol_body import body_digest, body_parts, body_rows, rows_between
from ..asserts.lexicon import assert_dialect as _assert_dialect
from ..mocks.lexicon import mock_dialect as _mock_dialect
from ..perf.eager_defaults import eager_defaults
from .assertions import _collect_assertion_facts
from .ast_utils import (
    _collect_function_nodes,
    _count_parameters,
    _find_function_entry_name,
    _nested_function_nodes,
    _parameter_list,
    function_start_line,
    unit_extent,
)
from .class_analysis import _collect_classes
from .cobol import walk_cobol
from .cyclomatic import _walk_function_body
from .deprecation import is_deprecated
from .dispatch import (
    copy_guard_repeats,
    dispatch_points,
    dispatch_share,
    exit_guard_repeats,
)
from .file_scan import scan_file
from .gating import is_gated_off, module_false_constants
from .languages import get_language_map
from .markup import markup_rows, rows_in_ranges, rows_within
from .mock_walk import _count_mock_setup, file_may_contain_mocks

# Re-exported so the package façade (``__init__``) and downstream consumers
# keep importing the output schema from ``complexity.walker`` unchanged.
from .models import (
    ClassComplexity,
    CohesionGroup,
    ConditionComplexity,
    ErrorHandlingHit,
    FileComplexity,
    FunctionComplexity,
    PerfFnFacts,
    PerfHit,
)

# ``_count_file_nloc`` is re-exported for ``tests/unit/health/test_file_nloc.py``,
# which imports it directly from this module.
from .nloc import CodeLineIndex, _count_file_nloc
from .perf_walk import _collect_perf_hits, perf_pass_runs
from .signature import (
    bound_param_count,
    defaulted_param_count,
    is_constructor,
    is_signature_fixed,
    keyword_only_param_count,
    typed_param_counts,
)
from .test_case import is_test_case

if TYPE_CHECKING:
    from tree_sitter import Node

    from ..dataflow.slice import FunctionFacts
    from .body_facts import BodyTally

__all__ = [
    "ClassComplexity",
    "CohesionGroup",
    "ConditionComplexity",
    "ErrorHandlingHit",
    "FileComplexity",
    "FunctionComplexity",
    "PerfFnFacts",
    "PerfHit",
    "walk_file",
    "walk_file_complexity",
]

log = structlog.get_logger(__name__)


def walk_file(
    abs_path: str,
    language: str,
    source: bytes,
    extra_assert_names: frozenset[str] = frozenset(),
) -> FileComplexity:
    """Walk one file's AST once → per-function and per-class metrics.

    Returns an empty ``FileComplexity`` when:
      - the language is unsupported (no entry in ``LANGUAGE_MAPS``)
      - the tree-sitter language package isn't installed
      - parsing fails

    Class-level metrics are populated only when the language's
    ``LanguageNodeMap`` opts in via ``class_kinds`` (see ``languages.py``).

    *extra_assert_names* is the repository's configured assertion vocabulary.
    It reaches the broad tier only, so the result stays a pure function of the
    bytes, the language and the walker's version for every repository that
    configures none — which is what the walk cache keys on.
    """
    lmap = get_language_map(language)
    if lmap is None:
        return FileComplexity(functions=[], classes=[], file_nloc=_count_file_nloc(source))

    try:
        from tree_sitter import Parser

        # Reuse the ingestion parser's language registry. Importing
        # lazily avoids pulling tree-sitter at module load time when
        # health is run from a context where it isn't installed.
        from repowise.core.ingestion.parser import _get_language, grammar_tag_for
    except Exception as exc:
        log.debug("complexity_walker_import_failed", error=str(exc))
        return FileComplexity(functions=[], classes=[], file_nloc=_count_file_nloc(source))

    # The grammar follows the path, the language tag does not: everything
    # below still selects its dialects by ``language``. ``engine.py`` keys the
    # walk cache on this same tag, so the two must not drift.
    grammar_tag = grammar_tag_for(language, abs_path)
    grammar = _get_language(grammar_tag)
    if grammar is None:
        return FileComplexity(functions=[], classes=[], file_nloc=_count_file_nloc(source))

    try:
        from repowise.core.ingestion.sfc_source import prepare_source

        parser = Parser(grammar)
        # SFCs reach the TS grammar as a markup-blanked buffer at
        # byte-identical offsets, so every offset below (including the NLOC
        # slices, which read the ORIGINAL bytes) stays valid. Pascal gets its
        # project-file sanitizer the same way. No-op elsewhere.
        prepared = prepare_source(language, source, path=abs_path)
        tree = parser.parse(prepared)
    except Exception as exc:
        log.debug("complexity_walker_parse_failed", path=abs_path, error=str(exc))
        return FileComplexity(functions=[], classes=[], file_nloc=_count_file_nloc(source))

    if language == "cobol":
        return walk_cobol(tree.root_node, source)

    functions: list[FunctionComplexity] = []
    fc_by_node_id: dict[int, FunctionComplexity] = {}
    # Dialect first: it is a dict hit that rules out most languages before the
    # byte scan. Keyed on the language and the bytes, never the path: above,
    # the path settles the grammar and nothing else.
    dialect = _mock_dialect(language)
    mock_dialect = dialect if dialect is not None and file_may_contain_mocks(source) else None
    # Broad-tier assertion vocabulary. ``None`` for a language with no row,
    # which leaves the narrow tier alone and is what every language counted
    # before this existed.
    asserts = _assert_dialect(language, extra_assert_names)
    run_perf = perf_pass_runs(language, lmap)
    scan = scan_file(tree.root_node, language, lmap, source, io_names=run_perf)
    markup = markup_rows(tree.root_node, grammar_tag, source, scan.literals, scan.arms, scan.chains)
    flags = module_false_constants(tree.root_node, source, language)
    facts_of = _facts_reader(abs_path, language, lmap)
    fn_nodes = _collect_function_nodes(tree.root_node, lmap)
    # Nested functions go first, and the rows there have always been follow in
    # the order they had. Symbol complexity, the stored blame row and the
    # commit spans key a file's rows by name and keep the last one, so a
    # nested function must not come after a function of the file's own level
    # that shares its name.
    nested = _nested_function_nodes(fn_nodes, scan.function_nodes, lmap)
    first_top_level = len(nested)
    units_in = _direct_units(nested + fn_nodes, nested)
    for index, fn_node in enumerate(nested + fn_nodes):
        body = fn_node.child_by_field_name("body") or fn_node
        # The rows only the units nested in this body cover are theirs: they
        # leave its NLOC as their branches leave its CCN.
        unit_rows = _unit_rows(scan.lines, body, units_in.get(fn_node.id))
        deepest: list[int] = []
        start_facts, finish_facts = facts_of(fn_node)
        ccn, max_nest, cognitive, bumps, conditions = _walk_function_body(
            body, lmap, deepest, start_facts
        )
        (
            assertion_blocks,
            assertion_count,
            verifications,
            raises,
            called,
            bare_called,
            terminal,
        ) = _collect_assertion_facts(body, lmap, asserts)
        name = _find_function_entry_name(fn_node, lmap)
        params = _parameter_list(fn_node)
        typed, scalar = typed_param_counts(params, lmap)
        dispatch = dispatch_points(body, lmap)
        # One memo of each statement's decision points for both guard passes.
        guard_points: dict[int, int] = {}
        fc = FunctionComplexity(
            name=name,
            start_line=function_start_line(fn_node),
            end_line=(
                scan.lines.last_code_line(fn_node) or fn_node.end_point[0] + 1
                if language == "fsharp"
                else fn_node.end_point[0] + 1
            ),
            ccn=ccn,
            max_nesting=max_nest,
            cognitive=cognitive,
            nloc=scan.lines.count(body, source) - scan.lines.code_rows_in(unit_rows),
            markup_nloc=(
                rows_within(markup, body) - rows_in_ranges(markup, unit_rows) if markup else 0
            ),
            bumps=bumps,
            param_count=_count_parameters(fn_node),
            typed_param_count=typed,
            primitive_param_count=scalar,
            bound_param_count=bound_param_count(params, lmap),
            keyword_only_param_count=keyword_only_param_count(params, lmap),
            defaulted_param_count=defaulted_param_count(params, lmap),
            is_constructor=is_constructor(fn_node, name, lmap),
            signature_fixed=is_signature_fixed(fn_node, lmap),
            complex_conditions=conditions,
            assertion_blocks=assertion_blocks,
            assertion_count=assertion_count,
            verification_count=verifications,
            raise_count=raises,
            mock_setup_count=_count_mock_setup(fn_node, body, lmap, mock_dialect, asserts),
            # No runner collects a function defined inside another one.
            is_test_case=index >= first_top_level and is_test_case(fn_node, name, language),
            called_names=called,
            bare_called_names=bare_called,
            dispatch_share=dispatch_share(dispatch.points, ccn),
            dispatch_arm=dispatch.arm,
            exit_guards=exit_guard_repeats(body, lmap, guard_points),
            copy_guards=copy_guard_repeats(body, lmap, guard_points),
            terminal_share=terminal,
            deprecated=is_deprecated(fn_node, body, name, lmap, source),
            gated_off=body is not fn_node and is_gated_off(body, flags),
            test_code=any(
                start <= fn_node.start_point[0] + 1 <= end
                for start, end in scan.rust_test_line_ranges
            ),
            deepest_block=(deepest[0], deepest[1]) if deepest else None,
            facts=finish_facts(),
        )
        functions.append(fc)
        fc_by_node_id[fn_node.id] = fc
    if lmap.group_clauses_by_name and len(functions) > 1:
        # Elixir: a ``name/arity`` written as several clauses is one unit,
        # and the rows keyed by name downstream keep the last one, so the
        # merge has to happen here or all clauses but one are lost.
        functions, fc_by_node_id = _merge_clause_units(functions, fc_by_node_id)
    _stamp_bodies(functions, tree.root_node, prepared, source)
    if language == "python":
        for node_id, found in eager_defaults(tree.root_node, source, fc_by_node_id).items():
            fc_by_node_id[node_id].eager_defaults = found

    classes = _collect_classes(
        scan.class_nodes,
        lmap,
        source,
        fc_by_node_id,
        scan.lines,
        language,
        fn_nodes=fn_nodes,
        root_node=tree.root_node,
    )
    perf_hits, io_boundary_names, perf_fn_facts = _collect_perf_hits(
        tree.root_node, language, lmap, scan.io_names
    )
    if language == "apex":
        from ..apex_markers import apex_marker_hits

        perf_hits = [*perf_hits, *apex_marker_hits(tree.root_node)]
    return FileComplexity(
        functions=functions,
        classes=classes,
        file_nloc=scan.lines.file_nloc,
        error_handling_hits=scan.error_handling_hits,
        perf_hits=perf_hits,
        io_boundary_names=io_boundary_names,
        perf_fn_facts=perf_fn_facts,
        has_inline_tests=_detect_inline_tests(source, language),
        rust_test_line_ranges=scan.rust_test_line_ranges,
    )


def _merge_clause_units(
    functions: list[FunctionComplexity], fc_by_node_id: dict[int, FunctionComplexity]
) -> tuple[list[FunctionComplexity], dict[int, FunctionComplexity]]:
    """Merge the rows clauses of one ``name/arity`` produced into one unit.

    Each clause is a pattern-selected path, so the group's CCN is the sum;
    nesting is a max, the spans are disjoint so NLOC and the counted facts
    sum, and the merged row runs from the first clause's start to the last
    clause's end (its digest is restamped over that span afterwards).
    Every clause's node id maps to the merged row, so a lookup by any clause
    finds the unit. Shares (``dispatch``, ``terminal``) take the max: a group
    dominated by one dispatch is still that.
    """
    groups: dict[tuple[str, int], list[FunctionComplexity]] = {}
    order: list[tuple[str, int]] = []
    for fc in functions:
        key = (fc.name, fc.param_count)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(fc)
    if len(order) == len(functions):
        return functions, fc_by_node_id

    merged: list[FunctionComplexity] = []
    source_to_merged: dict[int, FunctionComplexity] = {}
    for key in order:
        parts = groups[key]
        # The collector walks the tree with a stack, so the rows arrive in
        # reverse source order; the merged span runs first-to-last clause.
        parts = sorted(parts, key=lambda p: p.start_line)
        row = parts[0]
        if len(parts) > 1:
            deepest = max(parts, key=lambda p: p.max_nesting)
            row = replace(
                parts[0],
                end_line=parts[-1].end_line,
                # Each clause is a pattern-selected path: the group's CCN is
                # the sum (``one path per clause``), nesting a max.
                ccn=sum(p.ccn for p in parts),
                cognitive=sum(p.cognitive for p in parts),
                max_nesting=deepest.max_nesting,
                nloc=sum(p.nloc for p in parts),
                markup_nloc=sum(p.markup_nloc for p in parts),
                bumps=sum(p.bumps for p in parts),
                complex_conditions=[c for p in parts for c in p.complex_conditions],
                assertion_blocks=[b for p in parts for b in p.assertion_blocks],
                assertion_count=sum(p.assertion_count for p in parts),
                verification_count=sum(p.verification_count for p in parts),
                raise_count=sum(p.raise_count for p in parts),
                mock_setup_count=sum(p.mock_setup_count for p in parts),
                called_names=frozenset().union(*(p.called_names for p in parts)),
                bare_called_names=frozenset().union(*(p.bare_called_names for p in parts)),
                dispatch_share=max(p.dispatch_share for p in parts),
                dispatch_arm=max(p.dispatch_arm for p in parts),
                exit_guards=sum(p.exit_guards for p in parts),
                copy_guards=sum(p.copy_guards for p in parts),
                terminal_share=max(p.terminal_share for p in parts),
                is_test_case=any(p.is_test_case for p in parts),
                deprecated=any(p.deprecated for p in parts),
                gated_off=any(p.gated_off for p in parts),
                deepest_block=deepest.deepest_block,
                facts=next((p.facts for p in parts if p.facts is not None), None),
                body_digest=None,
                body_tokens=None,
            )
        merged.append(row)
        for part in parts:
            source_to_merged[id(part)] = row
    remapped = {nid: source_to_merged.get(id(fc), fc) for nid, fc in fc_by_node_id.items()}
    return merged, remapped


def _stamp_bodies(
    functions: list[FunctionComplexity], root: Node, prepared: bytes, source: bytes
) -> None:
    """Give each function its normalized body digest and token count (``analysis.symbol_body``).

    One pass over the tree already parsed, sliced per function by lines.
    """
    if not functions:
        return
    rows = body_rows(root, prepared)
    starts = [row[0] for row in rows]
    for fc in functions:
        span = rows_between(rows, starts, fc.start_line, fc.end_line)
        if span:
            parts = body_parts(span, source, fc.name)
            fc.body_digest = body_digest(parts)
            fc.body_tokens = len(parts)


def _direct_units(measured: list[Node], units: list[Node]) -> dict[int, list[Node]]:
    """``node id -> units nested directly in it``, each list in source order.

    *measured* is every node the walk gives an entry, *units* the nested ones
    among them. A unit's holder is the innermost measured node around it, so a
    unit inside another unit belongs to that one. Measured nodes nest or are
    disjoint, so one sweep in source order with a stack of open nodes finds
    every holder without climbing the tree.
    """
    if not units:
        return {}
    unit_ids = {unit.id for unit in units}
    holders: dict[int, list[Node]] = {}
    open_nodes: list[Node] = []
    for node in sorted(measured, key=lambda n: (n.start_byte, -n.end_byte)):
        while open_nodes and open_nodes[-1].end_byte <= node.start_byte:
            open_nodes.pop()
        if open_nodes and node.id in unit_ids:
            holders.setdefault(open_nodes[-1].id, []).append(node)
        open_nodes.append(node)
    return holders


def _unit_rows(lines: CodeLineIndex, body: Node, units: list[Node] | None) -> list[tuple[int, int]]:
    """The rows of *body* only its nested *units* cover; ``[]`` without any.

    A unit covers its binding too (:func:`unit_extent`): the ``const f =`` and
    ``;`` around an arrow are its own line ends, not the enclosing code's. A
    unit outside the body (a callback in a parameter's default) never counted
    toward it, so it takes nothing away.
    """
    if not units:
        return []
    extents = [unit_extent(unit) for unit in units]
    inside = [
        extent
        for extent in extents
        if body.start_byte <= extent.start_byte and extent.end_byte <= body.end_byte
    ]
    return lines.unit_rows(body, inside) if inside else []


FactsStart = Callable[["Node"], tuple["BodyTally | None", Callable[[], "FunctionFacts | None"]]]
"""``fn_node -> (tally, finish)``; see :func:`_facts_reader`."""


def _facts_reader(abs_path: str, language: str, lmap: Any) -> FactsStart:
    """``fn_node -> (tally, finish)``: an empty tally the CCN walk fills, and
    the call that reads :class:`FunctionFacts` off it once it is filled.

    A failure leaves the function's facts ``None`` (not computed) and is
    logged with the file, since a stored row then says nothing about it.
    Deferred import: the dataflow package imports this one.
    """
    from ..dataflow import body_tally, function_facts, get_defuse_dialect

    dialect = get_defuse_dialect(language)

    def failed(exc: Exception) -> None:
        log.warning("function_facts_failed", path=abs_path, error=str(exc))

    def start(fn_node: Node) -> tuple[BodyTally | None, Callable[[], FunctionFacts | None]]:
        try:
            receiver = dialect.receiver(fn_node, lmap) if dialect is not None else None
            tally = body_tally(fn_node, lmap, receiver)
        except Exception as exc:
            failed(exc)
            return None, lambda: None

        def finish() -> FunctionFacts | None:
            try:
                return function_facts(fn_node, lmap, receiver, tally)
            except Exception as exc:
                failed(exc)
                return None

        return tally, finish

    return start


def walk_file_complexity(
    abs_path: str,
    language: str,
    source: bytes,
) -> list[FunctionComplexity]:
    """Backward-compatible wrapper: returns only per-function metrics.

    Prefer ``walk_file`` when class-level metrics are also needed.
    """
    return walk_file(abs_path, language, source).functions


# Idiomatic Rust unit tests live in a ``#[cfg(test)] mod tests`` block inside
# the source file itself, so there is no separate test file to pair against.
# A cheap substring scan over the file head is enough to recognize them —
# ``#[cfg(test)]`` gates the test module; ``#[test]`` marks each test fn.
_RUST_INLINE_TEST_MARKERS = (b"#[cfg(test)]", b"#[test]")


def _detect_inline_tests(source: bytes, language: str) -> bool:
    """True when *source* carries co-located tests the filename can't reveal.

    Currently Rust-only. Pure substring scan (no extra parse); returns False
    for every other language, so it can only ever clear a false ``untested``
    flag, never create a finding.
    """
    if language != "rust":
        return False
    return any(marker in source for marker in _RUST_INLINE_TEST_MARKERS)
