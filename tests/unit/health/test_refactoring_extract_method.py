"""Unit tests for the Extract Method slicer + detector.

Best-effort: skip when the Python tree-sitter pack is missing.
"""

from __future__ import annotations

import textwrap
from dataclasses import dataclass

import pytest

from repowise.core.analysis.health.complexity.languages import get_language_map
from repowise.core.analysis.health.dataflow import analyze_file, find_extractions
from repowise.core.analysis.health.gain import removal_gain
from repowise.core.analysis.health.refactoring import detect_refactorings
from repowise.core.analysis.health.refactoring.extract_method import (
    ExtractMethodDetector,
    _worth_extracting,
    _writable_spans,
    jsx_plumbing_dominates,
    recovered_share,
)
from repowise.core.analysis.health.refactoring.models import RefactoringContext
from repowise.core.ingestion.parser import _get_language

# A long function whose tail (compute-average loop) is a clean extraction.
_PROCESS = """
def process(records, threshold):
    results = []
    errors = 0
    for r in records:
        if r is None:
            errors += 1
            continue
        results.append(r)
    total = 0
    count = 0
    for v in results:
        if v > threshold:
            total += v
            count += 1
        else:
            total -= v
    average = total / count if count else 0
    return average, errors
"""


@dataclass
class _Finding:
    biomarker_type: str
    function_name: str
    line_start: int
    health_impact: float


def _require_python() -> None:
    try:
        from repowise.core.ingestion.parser import _get_language
    except Exception:
        pytest.skip("tree-sitter language pack missing for python")
    if _get_language("python") is None:
        pytest.skip("tree-sitter language pack missing for python")


def _analyses(src: str):
    _require_python()
    res = analyze_file("m.py", "python", textwrap.dedent(src).encode(), flagged_only=False)
    if res.stats.functions_seen == 0:
        pytest.skip("tree-sitter language pack missing for python")
    return res.functions


def _first(src: str):
    fns = _analyses(src)
    assert fns
    return fns[0]


# -- slicer ---------------------------------------------------------------------


def test_finds_clean_extraction_with_inferred_signature():
    lmap = get_language_map("python")
    extractions = find_extractions(_first(_PROCESS), lmap)
    assert extractions, "expected at least one extraction"
    best = extractions[0]
    # The strongest extraction is the compute-average tail.
    assert "average" in best.returns
    assert "results" in best.params and "threshold" in best.params
    # Single clean return, bounded params.
    assert len(best.returns) <= 1
    assert best.ccn_removed >= 1
    assert best.slice_nloc >= 5


# The same tail as _PROCESS, with a comment opening the else arm. The CFG fix keeps
# the arm's block on the statement's line, so the slice still sees it.
_PROCESS_ELSE_COMMENT = """
def process(records, threshold):
    results = []
    errors = 0
    for r in records:
        if r is None:
            errors += 1
            continue
        results.append(r)
    total = 0
    count = 0
    for v in results:
        if v > threshold:
            total += v
            count += 1
        else:
            # count the misses too
            total -= v
    average = total / count if count else 0
    return average, errors
"""


def test_a_comment_opening_the_else_arm_still_yields_the_same_extraction():
    # The comment must not change which span is offered or the parameters it takes.
    lmap = get_language_map("python")
    extractions = find_extractions(_first(_PROCESS_ELSE_COMMENT), lmap)
    assert extractions, "expected at least one extraction"
    best = extractions[0]
    assert "average" in best.returns
    assert "results" in best.params and "threshold" in best.params
    assert len(best.returns) <= 1
    assert best.ccn_removed >= 1
    assert best.slice_nloc >= 5


_JAVA_SWITCH_RULE_YIELD = """
class A {
    int pick(int[] xs, int k) {
        int total = 0;
        for (int x : xs) {
            total += x;
        }
        int r = switch (k) {
            case 1 -> {
                int t = 0;
                for (int x : xs) {
                    if (x > 0) {
                        t += x;
                    }
                    if (x > 10) {
                        t -= 1;
                    }
                }
                yield t;
            }
            default -> 0;
        };
        return r + total;
    }
}
"""


def test_a_java_switch_rule_yield_refuses_spans_that_hold_it():
    # Lifting a span that contains a switch-rule `yield` into a helper would
    # move the yield out of the switch rule it belongs to, so the plan cannot
    # compile. Spans that stop before the yield stay offered.
    if _get_language("java") is None:
        pytest.skip("tree-sitter language pack missing for java")
    res = analyze_file("m.java", "java", _JAVA_SWITCH_RULE_YIELD.encode(), flagged_only=False)
    if res.stats.functions_seen == 0:
        pytest.skip("tree-sitter language pack missing for java")
    fn = res.functions[0]
    lmap = get_language_map("java")
    extractions = find_extractions(fn, lmap)
    assert extractions, "expected at least one extraction"
    # The yield is on line 19; no offered span may end on it, and the span
    # that stops just before it stays the best one.
    assert all(extraction.end_line != 19 for extraction in extractions)
    best = extractions[0]
    assert (best.start_line, best.end_line) == (10, 18)


def test_no_extraction_when_every_span_has_a_jump():
    # A guard-clause cascade: every span contains a return, so nothing is a
    # single-exit slice -> no candidate.
    lmap = get_language_map("python")
    src = """
        def classify(x):
            if x < 0:
                return "neg"
            if x == 0:
                return "zero"
            if x < 10:
                return "small"
            if x < 100:
                return "medium"
            return "large"
        """
    extractions = find_extractions(_first(src), lmap)
    assert extractions == []


def test_whole_function_body_is_not_extracted():
    lmap = get_language_map("python")
    src = """
        def f(a, b):
            x = a + b
            y = x * 2
            z = y - a
            return z
        """
    # The only span covering the whole body is excluded; the remaining spans
    # carry no decision point, so nothing qualifies.
    assert find_extractions(_first(src), lmap) == []


def test_extractions_are_deterministic():
    lmap = get_language_map("python")
    fn = _first(_PROCESS)

    def serialize():
        return [
            (e.start_line, e.end_line, e.params, e.returns, e.ccn_removed)
            for e in find_extractions(fn, lmap)
        ]

    first = serialize()
    for _ in range(3):
        assert serialize() == first


# -- prefix-sum equivalence -------------------------------------------------------
#
# find_extractions computes span metrics via per-statement prefix sums. This
# reference reimplements the original per-span _span_metrics enumeration; the
# two must produce identical candidate lists on any input.


def _find_extractions_reference(analysis, lmap):
    from repowise.core.analysis.health.dataflow.slice import (
        _MAX_BODY_SHARE,
        _MAX_CANDIDATES,
        _MAX_PARAMS,
        _MAX_RETURNS,
        _MIN_CCN_REMOVED,
        _MIN_SLICE_NLOC,
        _MIN_STMTS,
        Extraction,
        _declared_before_read,
        _exit_macros,
        _function_lines,
        _infer_in_out,
        _loop_carry_free,
        _outs_definitely_assigned,
        _reads_observing,
        _Scan,
        _sorted,
        _span_metrics,
        _stmts_nloc,
        _unwrap_container,
        _var_lines,
        all_blocks,
    )

    fn_node = analysis.fn_node
    if fn_node is None:
        return []
    body = fn_node.child_by_field_name("body")
    if body is None:
        return []
    body_container = _unwrap_container(body, lmap.block_kinds)
    lines = _function_lines(fn_node)
    body_nloc = _stmts_nloc(body_container.named_children, lines)
    def_lines, use_lines = _var_lines(analysis.def_use)
    declared_first = _declared_before_read(analysis.def_use)
    reads = _reads_observing(analysis, def_lines)
    decision_kinds = (
        lmap.branch_kinds
        | lmap.loop_kinds
        | lmap.case_kinds
        | lmap.catch_kinds
        | lmap.boolean_operator_kinds
    )
    jump_kinds = (
        lmap.return_kinds
        | lmap.raise_kinds
        | lmap.break_kinds
        | lmap.continue_kinds
        | lmap.yield_kinds
    )
    scope_kinds = lmap.function_kinds | lmap.lambda_kinds
    tail_stmt_kinds = (
        lmap.statement_wrapper_kinds | lmap.local_decl_kinds
        if lmap.statement_wrapper_kinds
        else None
    )

    out = []
    evaluated = 0
    for block, loop in all_blocks(fn_node, lmap.block_kinds, scope_kinds, lmap.loop_kinds):
        stmts = block.named_children
        n = len(stmts)
        is_body = block.id == body_container.id
        for i in range(n):
            for j in range(i, n):
                evaluated += 1
                if evaluated > _MAX_CANDIDATES:
                    return _sorted(out)
                length = j - i + 1
                if length < _MIN_STMTS:
                    continue
                if is_body and length == n:
                    continue
                if (
                    tail_stmt_kinds is not None
                    and j == n - 1
                    and stmts[j].type not in tail_stmt_kinds
                ):
                    continue
                span = stmts[i : j + 1]
                decisions, has_jump, has_await, *_ = _span_metrics(
                    span,
                    _Scan(
                        decision_kinds,
                        jump_kinds,
                        scope_kinds,
                        _exit_macros(lmap),
                        (lmap.await_kinds, lmap.await_scope_kinds),
                    ),
                )
                if has_jump or decisions < _MIN_CCN_REMOVED:
                    continue
                slice_nloc = _stmts_nloc(span, lines)
                if slice_nloc < _MIN_SLICE_NLOC or slice_nloc >= _MAX_BODY_SHARE * body_nloc:
                    continue
                s = span[0].start_point[0] + 1
                e = span[-1].end_point[0] + 1
                params, returns = _infer_in_out(
                    def_lines, use_lines, s, e, declared_first, reads=reads
                )
                if len(params) > _MAX_PARAMS or len(returns) > _MAX_RETURNS:
                    continue
                if not _outs_definitely_assigned(span, returns, def_lines, lmap):
                    continue
                if loop is not None and not _loop_carry_free(
                    span, loop, s, e, def_lines, use_lines, lmap
                ):
                    continue
                out.append(
                    Extraction(
                        start_line=s,
                        end_line=e,
                        params=params,
                        returns=returns,
                        slice_nloc=slice_nloc,
                        ccn_removed=decisions,
                        needs_async=has_await,
                    )
                )
    return _sorted(out)


_NESTED = """
def transform(items, flags):
    out = []
    for it in items:
        if it in flags:
            for k in range(3):
                if k and it:
                    out.append((it, k))
        else:
            while it > 0:
                it -= 1
                out.append(it)
    def helper(v):
        if v:
            return -v
        return v
    total = 0
    for o in out:
        total += helper(o if isinstance(o, int) else o[1])
    if total > 10 or len(out) > 5:
        total = total // 2
    return total
"""

_JUMPY = """
def scan(rows):
    hits = 0
    for r in rows:
        if r is None:
            continue
        if r < 0:
            break
        hits += 1
    try:
        rate = hits / len(rows)
    except ZeroDivisionError:
        rate = 0.0
    if rate > 0.5:
        hits += 1
    return hits, rate
"""


@pytest.mark.parametrize("src", [_PROCESS, _NESTED, _JUMPY])
def test_prefix_sum_matches_per_span_reference(src):
    lmap = get_language_map("python")
    fn = _first(src)
    assert find_extractions(fn, lmap) == _find_extractions_reference(fn, lmap)


def test_prefix_sum_matches_per_span_reference_go():
    try:
        from repowise.core.ingestion.parser import _get_language
    except Exception:
        pytest.skip("tree-sitter language pack missing")
    if _get_language("go") is None:
        pytest.skip("tree-sitter language pack missing for go")
    src = textwrap.dedent(
        """
        package main

        func Transform(items []int, limit int) int {
            total := 0
            count := 0
            for _, it := range items {
                if it > limit {
                    total += it
                    count++
                } else {
                    total -= it
                }
            }
            avg := 0
            if count > 0 {
                avg = total / count
            }
            for i := 0; i < avg; i++ {
                if i%2 == 0 {
                    total += i
                }
            }
            return total
        }
        """
    )
    res = analyze_file("m.go", "go", src.encode(), flagged_only=False)
    if res.stats.functions_seen == 0:
        pytest.skip("go parse unavailable")
    lmap = get_language_map("go")
    for fn in res.functions:
        assert find_extractions(fn, lmap) == _find_extractions_reference(fn, lmap)


# -- detector -------------------------------------------------------------------


def _ctx(src: str, findings):
    return RefactoringContext(
        file_path="m.py",
        language="python",
        nloc=100,
        findings=findings,
        function_analyses=_analyses(src),
    )


def _process_sources() -> dict[str, tuple[str, str]]:
    """``language -> (extension, source)`` for one shape in every language the
    slicer has a dialect for. The source is the same algorithm spelled the way
    each language writes it, so a name difference cannot come from the code."""
    py = textwrap.dedent(_PROCESS)
    java = textwrap.dedent(
        """
        class Demo {
            int process(int[] records, int threshold) {
                int errors = 0;
                java.util.List<Integer> results = new java.util.ArrayList<>();
                for (int r : records) {
                    if (r < 0) {
                        errors++;
                        continue;
                    }
                    results.add(r);
                }
                int total = 0;
                int count = 0;
                for (int v : results) {
                    if (v > threshold) {
                        total += v;
                        count++;
                    } else {
                        total -= v;
                    }
                }
                int average = 0;
                if (count > 0) {
                    average = total / count;
                }
                return average + errors;
            }
        }
        """
    )
    csharp = textwrap.dedent(
        """
        class Demo {
            int Process(int[] records, int threshold) {
                int errors = 0;
                var results = new List<int>();
                foreach (int r in records) {
                    if (r < 0) {
                        errors++;
                        continue;
                    }
                    results.Add(r);
                }
                int total = 0;
                int count = 0;
                foreach (int v in results) {
                    if (v > threshold) {
                        total += v;
                        count++;
                    } else {
                        total -= v;
                    }
                }
                int average = 0;
                if (count > 0) {
                    average = total / count;
                }
                return average + errors;
            }
        }
        """
    )
    ts = textwrap.dedent(
        """
        function process(records: number[], threshold: number): number {
            const results: number[] = [];
            let errors = 0;
            for (const r of records) {
                if (r < 0) {
                    errors += 1;
                    continue;
                }
                results.push(r);
            }
            let total = 0;
            let count = 0;
            for (const v of results) {
                if (v > threshold) {
                    total += v;
                    count += 1;
                } else {
                    total -= v;
                }
            }
            let average = 0;
            if (count > 0) {
                average = total / count;
            }
            return average + errors;
        }
        """
    )
    go = textwrap.dedent(
        """
        package main

        func process(records []int, threshold int) int {
            errors := 0
            results := []int{}
            for _, r := range records {
                if r < 0 {
                    errors++
                    continue
                }
                results = append(results, r)
            }
            total := 0
            count := 0
            for _, v := range results {
                if v > threshold {
                    total += v
                    count++
                } else {
                    total -= v
                }
            }
            average := 0
            if count > 0 {
                average = total / count
            }
            return average + errors
        }
        """
    )
    rust = textwrap.dedent(
        """
        fn process(records: &[i32], threshold: i32) -> i32 {
            let mut errors = 0;
            let mut results: Vec<i32> = Vec::new();
            for r in records {
                if *r < 0 {
                    errors += 1;
                    continue;
                }
                results.push(*r);
            }
            let mut total = 0;
            let mut count = 0;
            for v in &results {
                if *v > threshold {
                    total += v;
                    count += 1;
                } else {
                    total -= v;
                }
            }
            let mut average = 0;
            if count > 0 {
                average = total / count;
            }
            average + errors
        }
        """
    )
    cpp = textwrap.dedent(
        """
        int process(int* records, int n, int threshold) {
            int errors = 0;
            std::vector<int> results;
            for (int i = 0; i < n; i++) {
                if (records[i] < 0) {
                    errors++;
                    continue;
                }
                results.push_back(records[i]);
            }
            int total = 0;
            int count = 0;
            for (int v : results) {
                if (v > threshold) {
                    total += v;
                    count++;
                } else {
                    total -= v;
                }
            }
            int average = 0;
            if (count > 0) {
                average = total / count;
            }
            return average + errors;
        }
        """
    )
    return {
        "python": ("py", py),
        "java": ("java", java),
        "csharp": ("cs", csharp),
        "typescript": ("ts", ts),
        "go": ("go", go),
        "rust": ("rs", rust),
        "cpp": ("cpp", cpp),
    }


def _detect_in(language: str, ext: str, src: str):
    from repowise.core.ingestion.parser import _get_language

    if _get_language(language) is None:
        pytest.skip(f"tree-sitter language pack missing for {language}")
    res = analyze_file(f"m.{ext}", language, src.encode(), flagged_only=False)
    if res.stats.functions_seen == 0:
        pytest.skip(f"tree-sitter language pack missing for {language}")
    fn = res.functions[0]
    ctx = RefactoringContext(
        file_path=f"m.{ext}",
        language=language,
        nloc=100,
        findings=[_Finding("complex_method", fn.name, fn.start_line, 1.5)],
        function_analyses=res.functions,
    )
    plans = [s for s in ExtractMethodDetector().detect(ctx) if s.refactoring_type == "extract_method"]
    assert plans, f"no extract_method plan for {language}"
    return plans[0]


_URI_PARTS_JAVA = """
class UriParts {
  static Map<String, Object> parts(URI uri, Writer log) throws IOException {
    var out = new HashMap<String, Object>();
    String host = uri.getHost();
    String path = uri.getPath();
    String query = uri.getQuery();
    int port = uri.getPort();
    if (host == null) {
      throw new IllegalArgumentException("no host");
    }
    out.put("host", host);
    if (path != null) {
      out.put("path", path);
      int dot = path.lastIndexOf('.');
      if (dot >= 0) {
        out.put("extension", path.substring(dot + 1));
        log.write("extension\\n");
      }
    }
    if (port != -1) {
      out.put("port", port);
      log.write("port\\n");
    }
    if (query != null) {
      out.put("query", query);
      log.write("query\\n");
    }
    return out;
  }
}
"""


def test_issue_3823_uri_parts_plan_has_known_type_and_checked_exception():
    plan = _detect_in("java", "java", _URI_PARTS_JAVA)

    assert plan.plan["new_symbol"]["signature_text"] == (
        "private static void extractedHelper(Writer log, HashMap<String, Object> out, "
        "String path, int port, String query) throws IOException {"
    )


def test_java_extraction_inside_caught_io_exceptions_does_not_add_throws():
    import re

    src = _URI_PARTS_JAVA.replace(" throws IOException", "")
    src = re.sub(
        r'(?m)^(\s*)log\.write\((.*)\);$',
        r'\1try { log.write(\2); } catch (IOException e) { out.put("logError", e); }',
        src,
    )

    plan = _detect_in("java", "java", src)

    assert "throws IOException" not in plan.plan["new_symbol"]["signature_text"]
    assert "HashMap<String, Object> out" in plan.plan["new_symbol"]["signature_text"]
    span = plan.plan["span"]
    lifted = src.splitlines()[span["start"] - 1 : span["end"]]
    assert sum("catch (IOException e)" in line for line in lifted) == 3


def _uri_parts_in_try(opening: str, handlers: str, throws: str = "") -> str:
    """``_URI_PARTS_JAVA`` with its lines after the guard in ``opening ... handlers``."""
    return (
        _URI_PARTS_JAVA.replace(" throws IOException", throws)
        .replace('    out.put("host", host);', f'    {opening}\n    out.put("host", host);')
        .replace("    return out;\n", f"    {handlers}\n    return out;\n")
    )


@pytest.mark.parametrize(
    ("opening", "handlers", "host", "expected"),
    [
        ("try {", "} catch (IOException e) { log(e); }", "", "throws IOException"),
        ("try {", "} catch (IOException | java.sql.SQLException e) { log(e); }", "",
         "throws IOException, java.sql.SQLException"),
        ("try {", "} catch (SQLException e) { log(e); }", " throws IOException",
         "throws IOException, SQLException"),
        ("try {", "} catch (IOException | /* db */ SQLException e) { log(e); }", "",
         "throws IOException, SQLException"),
        # Nothing passes the inner handler, which catches everything and keeps it.
        ("try { try {", "} catch (Exception e) { log(e); } } catch (SQLException e) { log(e); }",
         " throws IOException", "throws IOException, Exception"),
        # The host's own clause covers what is caught.
        ("try {", "} catch (SQLException e) { log(e); }", " throws Exception", "throws Exception"),
        ("try {", "} catch (SQLException e) { log(e); }", " throws app.Exception",
         "throws app.Exception, SQLException"),
        ("try { try {", "} catch (IOException e) { log(e); } } catch (SQLException e) { log(e); }",
         "", "throws IOException, SQLException"),
        # Re-raised: the host already declares whatever passes.
        ("try {", "} catch (Exception e) { log(e); throw e; }", " throws IOException",
         "throws IOException"),
        ("try {", "} catch (Exception e) {\ntry { log(e); } catch (Oops x) { throw e; }\n}",
         " throws IOException", "throws IOException"),
        # The handler re-raises another exception than its own.
        ("try {", "} catch (IOException e) {\ntry { log(e); } catch (Oops x) { throw x; }\n}", "",
         "throws IOException"),
        ("try {", "} catch (NumberFormatException | java.lang.Error e) { log(e); }", "", None),
        ("try {", "} catch (app.SecurityException e) { log(e); }", "",
         "throws app.SecurityException"),
        ("try {", "} finally { log(out); }", "", None),
    ],
)  # fmt: skip
def test_java_helper_declares_what_a_try_around_its_lines_catches(
    opening: str, handlers: str, host: str, expected: str | None
):
    plan = _detect_in("java", "java", _uri_parts_in_try(opening, handlers, host)).plan
    header = plan["new_symbol"]["signature_text"]

    assert header.partition(") ")[2] == (f"{expected} {{" if expected else "{")
    notes = [n for n in plan["new_symbol"].get("notes", ()) if "catches" in n]
    assert bool(notes) == (expected is not None and expected != host.strip())


def test_issue_3823_try_resource_type_flows_through_detector():
    src = _URI_PARTS_JAVA.replace(
        "static Map<String, Object> parts(URI uri, Writer log) throws IOException {",
        "static Map<String, Object> parts(URI uri) {\n    try (Writer log = open()) {",
    ).replace(
        "var out = new HashMap<String, Object>();",
        "Map<String, Object> out = new HashMap<>();",
    ).replace(
        "    return out;\n  }\n}",
        "    return out;\n    }\n  }\n}",
    )
    plan = _detect_in("java", "java", src)

    assert "Writer log" in plan.plan["new_symbol"]["signature_text"]
    assert "<type>" not in plan.plan["new_symbol"]["signature_text"]


def test_issue_3823_var_call_type_stays_judgment_at_detector_boundary():
    from repowise.core.analysis.health.refactoring.preconditions import classify_step

    src = _URI_PARTS_JAVA.replace(
        "var out = new HashMap<String, Object>();", "var out = createMap();"
    )
    plan = _detect_in("java", "java", src)
    applicability = classify_step(plan)

    assert "<type> out" in plan.plan["new_symbol"]["signature_text"]
    assert applicability.classification == "judgment"
    assert "type_unresolved" in applicability.reasons


def test_detector_emits_suggestion_for_flagged_function():
    findings = [_Finding("complex_method", "process", line_start=2, health_impact=1.5)]
    suggestions = ExtractMethodDetector().detect(_ctx(_PROCESS, findings))
    assert len(suggestions) == 1
    s = suggestions[0]
    assert s.refactoring_type == "extract_method"
    assert s.target_symbol == "process"
    assert s.source_biomarker == "complex_method"
    # Credited the share of the function's decision points the span moves.
    fn = _first(_PROCESS)
    share = s.evidence["ccn_removed"] / fn.ccn
    assert 0 < share < 1
    assert s.evidence["recovered_share"] == round(share, 6)
    assert s.impact_delta == removal_gain(findings, [(findings[0], share)]) > 0
    # Plan shape is the locked schema.
    assert set(s.plan) == {
        "span",
        "params",
        "returns",
        "suggested_name",
        "needs_async",
        "new_symbol",
        "call_site",
        "anchors",
    }
    assert s.plan["needs_async"] is False
    # A module-level function: the helper is a plain function too.
    assert s.plan["new_symbol"] == {
        "kind": "function",
        "async": False,
        "receiver": None,
        "uses_receiver": False,
        "assigns": [],
        "params": s.plan["new_symbol"]["params"],
        "returns": s.plan["new_symbol"]["returns"],
        "signature_text": s.plan["new_symbol"]["signature_text"],
        "return_text": "return average",
    }
    assert s.plan["call_site"]["replace_span"] == s.plan["span"]
    assert set(s.plan["span"]) == {"start", "end"}
    assert set(s.evidence) == {"slice_nloc", "ccn_removed", "recovered_share"}
    # A categorical claim, not a count: extraction is local, so there is nothing
    # to measure. The old ``{"callers_count": 0}`` was a hardcoded literal that
    # no consumer could tell apart from a measured zero.
    assert s.blast_radius == {"scope": "local"}
    assert "callers_count" not in s.blast_radius
    assert s.confidence in ("medium", "high")


def test_plan_names_the_helper_with_a_placeholder():
    """The plan does not assert a name: the agent applying it names the helper
    for what it returns or does. The placeholder is valid code until then."""
    findings = [_Finding("complex_method", "process", line_start=2, health_impact=1.5)]
    s = ExtractMethodDetector().detect(_ctx(_PROCESS, findings))[0]
    assert s.plan["returns"] == ["average"]
    # In Python's private form.
    assert s.plan["suggested_name"] == "_extracted_helper"
    assert s.plan["new_symbol"]["signature_text"].startswith("def _extracted_helper(")


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("python", "_extracted_helper"),
        ("rust", "extracted_helper"),
        ("cpp", "extracted_helper"),
        ("java", "extractedHelper"),
        ("csharp", "ExtractedHelper"),
        ("typescript", "extractedHelper"),
        ("go", "extractedHelper"),
    ],
)
def test_detector_names_the_helper_in_the_files_language(language: str, expected: str):
    ext, src = _process_sources()[language]
    plan = _detect_in(language, ext, src)
    assert plan.plan["returns"] == ["average"], language
    assert plan.plan["suggested_name"] == expected, language


def test_detector_silent_without_matching_finding():
    # The function is analysed but no method biomarker fired -> no suggestion.
    suggestions = ExtractMethodDetector().detect(_ctx(_PROCESS, findings=[]))
    assert suggestions == []


def test_detector_silent_without_analyses():
    ctx = RefactoringContext(
        file_path="m.py",
        language="python",
        nloc=100,
        findings=[_Finding("complex_method", "process", 2, 1.0)],
        function_analyses=[],
    )
    assert ExtractMethodDetector().detect(ctx) == []


def test_detector_registered_in_registry():
    # The detector self-registers, so the generic runner picks it up.
    findings = [_Finding("large_method", "process", line_start=2, health_impact=2.0)]
    suggestions = detect_refactorings(_ctx(_PROCESS, findings))
    assert any(s.refactoring_type == "extract_method" for s in suggestions)


def test_detector_is_deterministic():
    findings = [_Finding("complex_method", "process", 2, 1.5)]

    def run():
        s = ExtractMethodDetector().detect(_ctx(_PROCESS, findings))[0]
        return (s.target_symbol, s.plan["span"], tuple(s.plan["params"]), tuple(s.plan["returns"]))

    first = run()
    for _ in range(3):
        assert run() == first


# -- proportional impact and minimum worth ---------------------------------------


@dataclass
class _Shape:
    ccn: int
    nloc: int


@dataclass
class _Span:
    ccn_removed: int
    slice_nloc: int


def test_share_follows_what_the_biomarker_measures():
    fn, span = _Shape(12, 40), _Span(6, 10)
    assert recovered_share("complex_method", fn, span) == 0.5
    assert recovered_share("large_method", fn, span) == 0.25
    assert recovered_share("brain_method", fn, span) == 0.5
    # Capped: a span cannot recover more than the whole finding.
    assert recovered_share("large_method", _Shape(2, 10), _Span(2, 20)) == 1.0


def test_no_biomarker_credits_more_than_the_decision_point_share():
    # A long flat span (137 code lines, 2 decision points out of 40) moves
    # straight-line code: the size share must not stand in for the split.
    fn, span = _Shape(40, 200), _Span(2, 137)
    assert recovered_share("large_method", fn, span) == pytest.approx(2 / 40)
    assert recovered_share("brain_method", fn, span) == pytest.approx(2 / 40)


def test_two_decision_points_out_of_a_tiny_size_finding_claim_little():
    # 2 decision points out of a CCN 3, 292-line method: the plain maximum of
    # the two shares claimed two thirds of a size finding for 16 lines.
    share = recovered_share("large_method", _Shape(3, 292), _Span(2, 16))
    assert share == pytest.approx(16 / 292)


def test_floor_drops_a_one_point_span_whatever_its_size():
    fn = _Shape(12, 80)
    assert not _worth_extracting(fn, _Span(1, 8), {"complex_method"})
    assert _worth_extracting(fn, _Span(2, 5), {"complex_method"})
    # A 137-line span lifting one decision point out of a large method
    # (registerChannelsCli) is no longer a size lift worth a plan.
    assert not _worth_extracting(_Shape(30, 180), _Span(1, 137), {"large_method"})


def test_a_helper_inheriting_the_finding_undiminished_is_not_worth_it():
    # CCN 13 -> helper CCN 13: the complex method moved, it did not split.
    assert not _worth_extracting(_Shape(13, 36), _Span(12, 30), {"complex_method"})
    # CCN 25 (critical) -> helper CCN 9 (medium): a real partial step.
    assert _worth_extracting(_Shape(25, 117), _Span(8, 40), {"complex_method"})


def test_dispatch_heavy_function_judged_severity_refuses_helper_of_same_severity():
    from repowise.core.analysis.health.models import Severity

    # Repro for #4148:
    # Function with raw CCN 30, but judged severity is MEDIUM due to dispatch.
    # A span removing 12 points yields helper CCN 13 (which rule grades as MEDIUM).
    # Since helper (MEDIUM) is not better than the finding's judged severity (MEDIUM),
    # the extraction must be refused.
    fn = _Shape(30, 80)
    span = _Span(12, 30)

    # When judged severity is MEDIUM (as in dispatch-heavy function):
    assert not _worth_extracting(fn, span, {"complex_method": Severity.MEDIUM})

    # On a plain function where raw CCN 30 yields CRITICAL severity:
    # A helper of MEDIUM is an improvement over CRITICAL, so it is offered.
    assert _worth_extracting(fn, span, {"complex_method": Severity.CRITICAL})
    assert _worth_extracting(fn, span, {"complex_method"})


def test_detector_offers_the_next_best_span_when_the_best_misses_the_floor():
    fn = _first(_PROCESS)
    lmap = get_language_map("python")
    candidates = find_extractions(fn, lmap)
    worth = [c for c in candidates if _worth_extracting(fn, c, {"complex_method"})]
    assert worth
    findings = [_Finding("complex_method", "process", line_start=2, health_impact=1.5)]
    (s,) = ExtractMethodDetector().detect(_ctx(_PROCESS, findings))
    assert s.plan["span"] == {"start": worth[0].start_line, "end": worth[0].end_line}


def test_slice_nloc_counts_code_lines_not_comments():
    src = """
        def tally(items, limit):
            total = 0
            # Comments inside the span are documentation, not code to move.
            # They used to count toward the span's size and its credit.
            for x in items:
                # skip what is over the limit
                if x > limit:
                    total += limit
                else:
                    total += x
            total = min(total, limit * 10)
            total = max(total, 0)
            print(total)
            return total
        """
    fn = _first(src)
    lmap = get_language_map("python")
    # Spans ending with the loop (line 11), the ones holding the comments.
    loop = [
        c for c in find_extractions(fn, lmap) if c.end_line == 11 and c.end_line - c.start_line >= 5
    ]
    assert loop
    assert all(c.slice_nloc <= c.end_line - c.start_line + 1 - 2 for c in loop)


def test_confidence_high_needs_a_real_share():
    findings = [_Finding("complex_method", "process", line_start=2, health_impact=1.5)]
    fn = _first(_PROCESS)
    (s,) = ExtractMethodDetector().detect(_ctx(_PROCESS, findings))
    assert s.confidence == "high"
    # The same span out of a much larger function moves almost nothing.
    fn.ccn = 250
    ctx = RefactoringContext(
        file_path="m.py", language="python", nloc=100, findings=findings, function_analyses=[fn]
    )
    (s,) = ExtractMethodDetector().detect(ctx)
    assert s.confidence == "medium"


def _parse(lang: str, src: str):
    try:
        from tree_sitter import Parser

        from repowise.core.ingestion.parser import _get_language
    except Exception:
        pytest.skip("tree-sitter missing")
    grammar = _get_language(lang)
    if grammar is None:
        pytest.skip(f"tree-sitter language pack missing for {lang}")
    root = Parser(grammar).parse(textwrap.dedent(src).encode()).root_node
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "function_declaration":
            return node
        stack.extend(node.children)
    raise AssertionError("no function")


def test_jsx_prop_plumbing_is_not_offered_an_extraction():
    # TriageTab's shape: the branching is conditional spreads and template
    # ternaries wiring props, not logic a helper would simplify.
    node = _parse(
        "tsx",
        """
        function Tab({ id, scope, counts, lens }) {
          const key = `${id}${scope ? `:${scope}` : ""}`;
          return (
            <View
              k={key}
              {...(scope ? { scope } : {})}
              {...(counts ? { counts } : {})}
              {...(lens ? { lens } : {})}
            />
          );
        }
        """,
    )
    assert jsx_plumbing_dominates(node, get_language_map("tsx"))


def test_component_with_real_logic_is_still_eligible():
    node = _parse(
        "tsx",
        """
        function Lede({ a, b, items }) {
          let n = 0;
          for (const x of items) {
            if (x > a) {
              n += 1;
            } else if (x < b) {
              n -= 1;
            }
          }
          return <p>{n > 0 && <b>{n}</b>}</p>;
        }
        """,
    )
    assert not jsx_plumbing_dominates(node, get_language_map("tsx"))
    # No JSX at all: never gated, whatever the shape.
    plain = _parse("typescript", "function f(a) { return a ? { ...(a && { a }) } : {}; }")
    assert not jsx_plumbing_dominates(plain, get_language_map("typescript"))


def test_spreads_and_conditionals_outside_the_markup_are_logic():
    # The same shapes the gate reads as wiring inside JSX are ordinary logic
    # in the component body: a config object built before the return.
    node = _parse(
        "tsx",
        """
        function Panel({ defaults, a, b, c, d }) {
          const cfg = { ...defaults, x: a && b, y: c ? d : null, z: c || d };
          return <View cfg={cfg} />;
        }
        """,
    )
    assert not jsx_plumbing_dominates(node, get_language_map("tsx"))


def test_a_best_span_below_the_floor_yields_to_the_next_one(monkeypatch):
    from repowise.core.analysis.health.dataflow import Extraction
    from repowise.core.analysis.health.refactoring import extract_method

    trivial = Extraction(10, 17, ("a",), (), slice_nloc=8, ccn_removed=1)
    worth = Extraction(20, 27, ("b",), (), slice_nloc=8, ccn_removed=3)
    monkeypatch.setattr(extract_method, "find_extractions", lambda _a, _l, _r=None, _p=None, _rf=None: [trivial, worth])
    # No parsed source to anchor against: this pins span choice, not anchoring.
    monkeypatch.setattr(extract_method, "anchor_plan", lambda _plan, _fn: True)
    fn = _Shape(12, 40)
    analysis = type(
        "A", (), {"name": "f", "start_line": 1, "end_line": 50, "ccn": 12, "nloc": 40,
                  "fn_node": None}
    )()
    assert not _worth_extracting(fn, trivial, {"complex_method"})
    findings = [_Finding("complex_method", "f", 1, 1.2)]
    ctx = RefactoringContext(
        file_path="m.py",
        language="python",
        nloc=100,
        findings=findings,
        function_analyses=[analysis],
    )
    (s,) = ExtractMethodDetector().detect(ctx)
    assert s.plan["span"] == {"start": 20, "end": 27}
    assert s.impact_delta == removal_gain(findings, [(findings[0], 3 / 12)])


# A plan that names the extracted loop's own counter as a parameter cannot
# compile: the call site has no such variable. Two loops sharing ``i`` used to
# produce exactly that, because the first loop's ``i`` looked like a definition
# before the span and the header's same-line read looked like an input.
_TWO_LOOPS_JAVA = """
class Demo {
    int run(int[] a, int n) {
        int sum = 0;
        for (int i = 0; i < n; i++) {
            sum += a[i];
        }
        int total = 0;
        for (int i = 0; i < n; i++) {
            if (a[i] > 0) {
                total += a[i];
            } else {
                total -= a[i];
            }
        }
        return sum + total;
    }
}
"""


def test_plan_params_leave_out_a_loop_counter_the_span_declares():
    res = analyze_file("Demo.java", "java", _TWO_LOOPS_JAVA.encode(), flagged_only=False)
    if res.stats.functions_seen == 0:
        pytest.skip("tree-sitter language pack missing for java")
    ctx = RefactoringContext(
        file_path="Demo.java",
        language="java",
        nloc=100,
        findings=[_Finding("complex_method", "run", line_start=3, health_impact=1.5)],
        function_analyses=res.functions,
    )

    suggestions = ExtractMethodDetector().detect(ctx)

    assert len(suggestions) == 1
    plan = suggestions[0].plan
    assert plan["params"] == ["a", "n"]
    assert plan["returns"] == ["total"]


def test_a_span_holding_nearly_the_whole_body_is_not_a_split():
    # Everything but the closing return: lifting it would leave a function that
    # only calls the helper, the smell moved under a new name.
    lmap = get_language_map("python")
    src = """
        def tally(items, limit):
            total = 0
            seen = 0
            for x in items:
                if x > limit:
                    total += limit
                else:
                    total += x
                seen += 1
            return total
        """
    assert find_extractions(_first(src), lmap) == []


def test_a_span_leaving_real_work_behind_is_still_offered():
    lmap = get_language_map("python")
    fn = _first(_PROCESS)
    (best, *_) = find_extractions(fn, lmap)
    assert "average" in best.returns
    assert best.end_line < fn.end_line


# -- offer gates (span share, size, docstring start) ---------------------------------


def _fn_lines(start: int, end: int):
    return type("A", (), {"start_line": start, "end_line": end, "fn_node": None})()


def _offer(fn_span: tuple[int, int], span: tuple[int, int], nloc: int, ccn: int = 9) -> bool:
    from repowise.core.analysis.health.dataflow import Extraction
    from repowise.core.analysis.health.refactoring.extract_method import _offerable

    return _offerable(_fn_lines(*fn_span), Extraction(*span, (), (), nloc, ccn))


@pytest.mark.parametrize(
    ("fn_span", "span", "nloc"),
    [
        ((31, 313), (108, 311), 183),  # parseLineDirectives, share 0.72
        ((1601, 1827), (1665, 1826), 151),  # cmd_migrate, share 0.71
        ((18, 63), (29, 57), 23),  # buildConformanceOverlay, share 0.63
    ],
)
def test_a_span_over_three_fifths_of_the_function_is_not_offered(fn_span, span, nloc):
    assert not _offer(fn_span, span, nloc)


def test_a_six_line_span_is_not_offered():
    # bulk_update: 6 code lines out of a 132-line function.
    assert not _offer((1304, 1435), (1349, 1354), 6, ccn=3)
    assert _offer((1304, 1435), (1349, 1356), 8, ccn=3)


@pytest.mark.parametrize(
    ("fn_span", "span", "nloc"),
    [
        ((171, 210), (186, 209), 24),  # extract_include_dirs, share exactly 0.600
        ((1699, 2208), (1769, 1786), 12),  # compute_order_by_sql
        ((273, 367), (326, 366), 37),  # _start_multiplex
        ((170, 216), (183, 204), 21),  # parallel provider search
        ((20, 78), (38, 59), 22),  # qwen-oauth prepare_messages
    ],
)
def test_calibration_shapes_are_still_offered(fn_span, span, nloc):
    assert _offer(fn_span, span, nloc)


# uninstall_gui: the slicer's best span ties with the one a line lower and wins
# on the earlier start, so it opens on the docstring.
_DOCSTRING_FIRST = """
def uninstall(home, packaged, keep):
    \"\"\"Remove the built artifacts and the packaged app.

    Never touches user data. Returns the paths removed.
    \"\"\"
    removed = []
    for path in home:
        if path.exists() and path.is_dir():
            removed.append(path)
    for path in packaged:
        if path.exists() or path.is_symlink():
            removed.append(path)
    print(len(removed))
    if not removed:
        print("nothing to remove")
        return []
    if keep:
        print("kept user data")
        return removed
    print("removed user data")
    print("done")
    print("bye")
    return removed
"""


def test_a_span_opening_on_the_docstring_is_not_offered():
    fn = _first(_DOCSTRING_FIRST)
    (best, *_) = find_extractions(fn, get_language_map("python"))
    assert best.start_line == fn.start_line + 1  # the docstring line
    findings = [_Finding("complex_method", "uninstall", fn.start_line, 1.5)]
    assert ExtractMethodDetector().detect(_ctx(_DOCSTRING_FIRST, findings)) == []


def test_a_leading_comment_is_not_a_docstring():
    from repowise.core.analysis.health.refactoring.extract_method import _starts_on_docstring

    node = _parse(
        "typescript",
        """
        function f(a: number[]) {
          /** Totals the positive values. */
          let total = 0;
          return total;
        }
        """,
    )
    assert not _starts_on_docstring(node, node.start_point[0] + 2)
    assert not _starts_on_docstring(node, node.start_point[0] + 3)
    strict = _parse("typescript", 'function g() {\n  "use strict";\n  let x = 1;\n  return x;\n}\n')
    assert _starts_on_docstring(strict, strict.start_point[0] + 2)


def test_a_comment_before_the_docstring_does_not_hide_it():
    src = _DOCSTRING_FIRST.replace(
        "def uninstall(home, packaged, keep):\n",
        "def uninstall(home, packaged, keep):\n    # kept in sync with the installer\n",
    )
    fn = _first(src)
    (best, *_) = find_extractions(fn, get_language_map("python"))
    assert best.start_line == fn.start_line + 2  # the docstring, under the comment
    findings = [_Finding("complex_method", "uninstall", fn.start_line, 1.5)]
    assert ExtractMethodDetector().detect(_ctx(src, findings)) == []


def test_a_refused_span_yields_only_to_a_disjoint_one(monkeypatch):
    from repowise.core.analysis.health.dataflow import Extraction
    from repowise.core.analysis.health.refactoring import extract_method

    whole = Extraction(2, 80, ("a",), (), slice_nloc=60, ccn_removed=9)  # share 0.79
    shrunk = Extraction(2, 55, ("a",), (), slice_nloc=40, ccn_removed=8)  # overlaps it
    disjoint = Extraction(85, 95, ("b",), (), slice_nloc=10, ccn_removed=3)
    monkeypatch.setattr(
        extract_method, "find_extractions", lambda _a, _l, _r=None, _p=None, _rf=None: [whole, shrunk, disjoint]
    )
    monkeypatch.setattr(extract_method, "anchor_plan", lambda _plan, _fn: True)
    analysis = type(
        "A", (), {"name": "f", "start_line": 1, "end_line": 100, "ccn": 30, "nloc": 90,
                  "fn_node": None}
    )()
    ctx = RefactoringContext(
        file_path="m.py",
        language="python",
        nloc=100,
        findings=[_Finding("complex_method", "f", 1, 1.2)],
        function_analyses=[analysis],
    )
    (s,) = ExtractMethodDetector().detect(ctx)
    assert s.plan["span"] == {"start": 85, "end": 95}


def _span_in_out(src: str, s: int, e: int):
    from repowise.core.analysis.health.dataflow import slice as slicer

    fn = _first(src)
    def_lines, use_lines = slicer._var_lines(fn.def_use)
    declared_first = slicer._declared_before_read(fn.def_use)
    reads = slicer._reads_observing(fn, def_lines)
    return slicer._infer_in_out(def_lines, use_lines, s, e, declared_first, reads=reads)


def test_a_comprehension_binder_is_not_a_parameter():
    # Seen on get_health_findings: an earlier comprehension's ``v`` made the
    # span's own ``v`` an input, and the call passed a name the caller lacks.
    src = """
    def f(severity, order, t):
        exact = [v.strip() for v in severity if v]
        b = len(exact)
        allowed = [k for k, v in order.items() if v >= t]
        return allowed, b
    """
    assert _span_in_out(src, 4, 5) == (("exact", "order", "t"), ("allowed", "b"))


def test_an_import_path_naming_a_parameter_is_not_a_read():
    # Seen on _lifespan: ``from repowise.server...`` read its ``server`` parameter.
    src = """
    def f(server, root):
        a = root / "x"
        from repowise.server.enrich import Enricher
        e = Enricher(a)
        return e
    """
    assert _span_in_out(src, 4, 5) == (("a",), ("e",))


def test_a_span_holding_an_import_read_after_it_is_refused():
    # The import would leave with the helper; an imported name is never made
    # an input or output (the helper re-imports it).
    src = """
    def f(a, c):
        from pkg.mod import Thing
        if c:
            a += 1
        t = Thing(a)
        return t
    """
    with pytest.MonkeyPatch.context() as mp:
        from repowise.core.analysis.health.dataflow import slice as slicer

        mp.setattr(slicer, "_MAX_BODY_SHARE", float("inf"))
        mp.setattr(slicer, "_MIN_SLICE_NLOC", 1)
        spans = find_extractions(_first(src), get_language_map("python"))
    found = {(x.start_line, x.end_line): (x.params, x.returns) for x in spans}
    assert (3, 5) not in found
    assert (4, 6) not in found
    assert found[(3, 6)] == (("a", "c"), ("t",))


# A helper whose only output is a constant says nothing: the call site reads
# ``boolean allEscape = extractedHelper(...)`` for what was ``= false``. The
# span one statement shorter (same decision points, a void helper) is the plan.
_LOOP_CONSTANT_TAIL = """
class Loop {
  void visitLoop(Node cond, Node body, Writer w, Scope scope, Label start, Label end) {
    if (cond != null && !cond.isConstant()) {
      w.mark(start);
    }
    if (cond != null && cond.isContinuous() == false) {
      w.visit(cond, scope);
      w.jumpIfZero(end);
    }
    Variable loop = scope.lookup("loop");
    if (loop != null) {
      w.writeCounter(loop.slot());
    }
    if (scope.isDebug() || scope.isTracing()) {
      w.trace("loop");
    }
    %s
    if (body != null) {
      allEscape = body.allEscape();
      if (allEscape && scope.isDebug()) {
        return;
      }
      w.visit(body, scope);
    }
    if (!allEscape) {
      w.jump(start);
    }
    w.mark(end);
  }
}
"""


def _java_constant_tail_ctx(src: str):
    res = analyze_file("Loop.java", "java", textwrap.dedent(src).encode(), flagged_only=False)
    if res.stats.functions_seen == 0:
        pytest.skip("tree-sitter language pack missing for java")
    fn = next(f for f in res.functions if f.name == "visitLoop")
    ctx = RefactoringContext(
        file_path="Loop.java",
        language="java",
        nloc=500,
        findings=[_Finding("complex_method", fn.name, fn.start_line, 1.5)],
        function_analyses=res.functions,
    )
    return res, fn, ctx


def test_a_trailing_constant_declaration_is_left_in_the_host():
    src = _LOOP_CONSTANT_TAIL % "boolean allEscape = false;"
    _res, _fn, ctx = _java_constant_tail_ctx(src)
    (s,) = [x for x in ExtractMethodDetector().detect(ctx) if x.refactoring_type == "extract_method"]
    assert s.plan["returns"] == []
    decl = next(i for i, line in enumerate(textwrap.dedent(src).splitlines(), 1) if "allEscape = false" in line)
    assert s.plan["span"]["end"] == decl - 1
    assert "void" in s.plan["new_symbol"]["signature_text"]
    assert s.plan["new_symbol"].get("return_text") is None


def test_no_candidate_returns_a_trailing_constant():
    src = _LOOP_CONSTANT_TAIL % "boolean allEscape = false;"
    res, _fn, _ctx = _java_constant_tail_ctx(src)
    decl = next(i for i, line in enumerate(textwrap.dedent(src).splitlines(), 1) if "allEscape = false" in line)
    lmap = get_language_map("java")
    for fn in res.functions:
        for c in find_extractions(fn, lmap):
            assert not (c.returns == ("allEscape",) and c.end_line == decl)


def test_a_computed_rhs_still_returns_the_output():
    # ``cond`` is already an input, so the declaration adds no parameter: the
    # span ending on it is offered, returning what the span computes.
    src = _LOOP_CONSTANT_TAIL % "boolean allEscape = cond == null;"
    _res, _fn, ctx = _java_constant_tail_ctx(src)
    (s,) = [x for x in ExtractMethodDetector().detect(ctx) if x.refactoring_type == "extract_method"]
    assert s.plan["returns"] == ["allEscape"]
    decl = next(i for i, line in enumerate(textwrap.dedent(src).splitlines(), 1) if "allEscape = cond" in line)
    assert s.plan["span"]["end"] == decl


def test_a_literal_followed_by_reassignment_still_returns():
    # The constant is not the span's only definition of the name: the
    # conditional rewrite inside the span is what the read after observes.
    src = """
    class Loop {
      void visitLoop(Node cond, Writer w, Scope scope, Label start, Label end) {
        if (cond != null && !cond.isConstant()) {
          w.mark(start);
        }
        if (cond != null && cond.isContinuous() == false) {
          w.visit(cond, scope);
          w.jumpIfZero(end);
        }
        Variable loop = scope.lookup("loop");
        if (loop != null) {
          w.writeCounter(loop.slot());
        }
        if (scope.isDebug() || scope.isTracing()) {
          w.trace("loop");
        }
        boolean allEscape = false;
        if (cond != null) {
          allEscape = true;
        }
        if (!allEscape) {
          w.jump(start);
        }
        w.mark(end);
      }
    }
    """
    res = analyze_file("Loop.java", "java", textwrap.dedent(src).encode(), flagged_only=False)
    if res.stats.functions_seen == 0:
        pytest.skip("tree-sitter language pack missing for java")
    fn = next(f for f in res.functions if f.name == "visitLoop")
    found = [c for c in find_extractions(fn, get_language_map("java")) if c.returns == ("allEscape",)]
    assert found, "a literal rewritten inside the span is still returned"


def test_a_trailing_constant_is_dropped_in_python_and_go():
    py = textwrap.dedent(
        """
        def visit_loop(cond, body, w, scope, start, end):
            if cond is not None and not cond.is_constant():
                w.mark(start)
            if cond is not None and cond.is_continuous() == False:
                w.visit(cond, scope)
                w.jump_if_zero(end)
            loop = scope.lookup("loop")
            if loop is not None:
                w.write_counter(loop.slot())
            if scope.is_debug() or scope.is_tracing():
                w.trace("loop")
            allEscape = False
            if body is not None:
                allEscape = body.all_escape()
                w.visit(body, scope)
            if not allEscape:
                w.jump(start)
            w.mark(end)
            return allEscape
        """
    )
    res = analyze_file("m.py", "python", py.encode(), flagged_only=False)
    fn = res.functions[0]
    decl = next(i for i, line in enumerate(py.splitlines(), 1) if "allEscape = False" in line)
    assert not [
        c
        for c in find_extractions(fn, get_language_map("python"))
        if c.returns == ("allEscape",) and c.end_line == decl
    ]
    go = textwrap.dedent(
        """
        package main
        func visitLoop(cond Node, body Node, w Writer, scope Scope, start Label, end Label) bool {
            if cond != nil {
                w.Mark(start)
            }
            if cond != nil {
                w.Visit(cond, scope)
                w.JumpIfZero(end)
            }
            loop := scope.Lookup("loop")
            if loop != nil {
                w.WriteCounter(loop.Slot())
            }
            if scope.IsDebug() {
                w.Trace("loop")
            }
            allEscape := false
            if body != nil {
                allEscape = body.AllEscape()
                w.Visit(body, scope)
            }
            if !allEscape {
                w.Jump(start)
            }
            w.Mark(end)
            return allEscape
        }
        """
    )
    res = analyze_file("m.go", "go", go.encode(), flagged_only=False)
    if res.stats.functions_seen == 0:
        pytest.skip("go parse unavailable")
    fn = res.functions[0]
    decl = next(i for i, line in enumerate(go.splitlines(), 1) if "allEscape := false" in line)
    assert not [
        c
        for c in find_extractions(fn, get_language_map("go"))
        if c.returns == ("allEscape",) and c.end_line == decl
    ]


# Dialects whose grammars spell scalars outside the original four-language
# kind set (and C#, whose initializer sits one declarator below the writer).
# Scala / Kotlin have no def/use dialect yet, so they are covered by the
# literal-kind probe below rather than find_extractions.
_LOOP_CONSTANT_TAIL_DIALECTS = (
    (
        "csharp",
        "cs",
        "allEscape = false",
        "allEscape",
        """
        class Loop {
          void VisitLoop(Node cond, Node body, Writer w, Scope scope, Label start, Label end) {
            if (cond != null && !cond.IsConstant()) {
              w.Mark(start);
            }
            if (cond != null && cond.IsContinuous() == false) {
              w.Visit(cond, scope);
              w.JumpIfZero(end);
            }
            Variable loop = scope.Lookup("loop");
            if (loop != null) {
              w.WriteCounter(loop.Slot());
            }
            if (scope.IsDebug() || scope.IsTracing()) {
              w.Trace("loop");
            }
            bool allEscape = false;
            if (body != null) {
              allEscape = body.AllEscape();
              if (allEscape && scope.IsDebug()) {
                return;
              }
              w.Visit(body, scope);
            }
            if (!allEscape) {
              w.Jump(start);
            }
            w.Mark(end);
          }
        }
        """,
    ),
    (
        "rust",
        "rs",
        "all_escape = false",
        "all_escape",
        """
        fn visit_loop(cond: Cond, body: Body, w: W, scope: Scope, start: L, end: L) {
            if cond.is_some() {
                w.mark(start);
            }
            if cond.is_continuous() == false {
                w.visit(&cond, &scope);
                w.jump_if_zero(end);
            }
            let loop_var = scope.lookup("loop");
            if loop_var.is_some() {
                w.write_counter(loop_var.slot());
            }
            if scope.is_debug() || scope.is_tracing() {
                w.trace("loop");
            }
            let mut all_escape = false;
            if body.is_some() {
                all_escape = body.all_escape();
                w.visit(&body, &scope);
            }
            if !all_escape {
                w.jump(start);
            }
            w.mark(end);
        }
        """,
    ),
    (
        "cpp",
        "cpp",
        "allEscape = 0",
        "allEscape",
        """
        void visitLoop(Node* cond, Node* body, Writer* w, Scope* scope, Label start, Label end) {
            if (cond != nullptr && !cond->isConstant()) {
              w->mark(start);
            }
            if (cond != nullptr && cond->isContinuous() == false) {
              w->visit(cond, scope);
              w->jumpIfZero(end);
            }
            Variable* loop = scope->lookup("loop");
            if (loop != nullptr) {
              w->writeCounter(loop->slot());
            }
            if (scope->isDebug() || scope->isTracing()) {
              w->trace("loop");
            }
            int allEscape = 0;
            if (body != nullptr) {
              allEscape = body->allEscape();
              w->visit(body, scope);
            }
            if (!allEscape) {
              w->jump(start);
            }
            w->mark(end);
        }
        """,
    ),
)


@pytest.mark.parametrize(
    ("language", "ext", "needle", "var", "src"),
    _LOOP_CONSTANT_TAIL_DIALECTS,
    ids=[row[0] for row in _LOOP_CONSTANT_TAIL_DIALECTS],
)
def test_no_candidate_returns_a_trailing_constant_across_dialects(language, ext, needle, var, src):
    if _get_language(language) is None:
        pytest.skip(f"tree-sitter language pack missing for {language}")
    body = textwrap.dedent(src)
    res = analyze_file(f"Loop.{ext}", language, body.encode(), flagged_only=False)
    if res.stats.functions_seen == 0 or not res.functions:
        pytest.skip(f"parse unavailable for {language}")
    fn = res.functions[0]
    decl = next(i for i, line in enumerate(body.splitlines(), 1) if needle in line)
    lmap = get_language_map(language)
    assert not [
        c for c in find_extractions(fn, lmap) if c.returns == (var,) and c.end_line == decl
    ]


@pytest.mark.parametrize(
    ("language", "ext", "src", "literal", "kind"),
    [
        ("csharp", "cs", "class C { void M() { bool x = false; } }", "false", "boolean_literal"),
        ("rust", "rs", "fn m() { let x = false; }", "false", "boolean_literal"),
        ("scala", "scala", "object O { def m(): Unit = { val x = false } }", "false", "boolean_literal"),
        ("cpp", "cpp", "void m() { int x = 0; }", "0", "number_literal"),
        ("kotlin", "kt", "fun m() { val x = false }", "false", "identifier"),
    ],
    ids=["csharp", "rust", "scala", "cpp", "kotlin"],
)
def test_trailing_constant_literal_kinds_match_vendored_grammars(language, ext, src, literal, kind):
    # Kind / text gate the constant-tail drop uses: CI must see the spellings
    # find_extractions cannot exercise for dialects without a def/use map.
    from repowise.core.analysis.health.dataflow.parsing import parse_source
    from repowise.core.analysis.health.dataflow.slice_writes import _is_literal_value

    if _get_language(language) is None:
        pytest.skip(f"tree-sitter language pack missing for {language}")
    parsed = parse_source(f"m.{ext}", language, src.encode())
    if parsed is None:
        pytest.skip(f"parse unavailable for {language}")
    root, _lmap = parsed
    needle = literal.encode()
    stack = [root]
    lit = None
    while stack:
        node = stack.pop()
        if node.is_named and node.type == kind and (node.text or b"") == needle:
            lit = node
            break
        stack.extend(node.named_children)
    assert lit is not None, f"{language}: expected {kind} spelling of {literal!r}"
    assert _is_literal_value(lit)
    if kind == "identifier":
        # Accepting every identifier would drop helpers that return a name.
        stack = [root]
        name = None
        while stack:
            node = stack.pop()
            if node.is_named and node.type == "identifier" and (node.text or b"") == b"x":
                name = node
                break
            stack.extend(node.named_children)
        assert name is not None and not _is_literal_value(name)


@pytest.mark.parametrize(
    ("prefix", "inside", "floor", "offered"),
    [("import json\n", "", 0, True), ("", "    import json\n", 2, False)],
)
def test_import_scope_controls_extractability(prefix, inside, floor, offered):
    src = f"""{prefix}def f(v):
{inside}    n = 0
    dump = lambda x: json.dumps(x)
    if v: n += len(dump(v))
    if n: n += len(dump(n))
    return n
"""
    with pytest.MonkeyPatch.context() as mp:
        from repowise.core.analysis.health.dataflow import slice as slicer

        mp.setattr(slicer, "_MAX_BODY_SHARE", float("inf"))
        mp.setattr(slicer, "_MIN_SLICE_NLOC", 1)
        spans = find_extractions(_first(src), get_language_map("python"))
    assert any(floor < x.start_line <= 4 <= x.end_line for x in spans) is offered


def _spans_of(language: str, ext: str, src: str):
    if _get_language(language) is None:
        pytest.skip(f"tree-sitter language pack missing for {language}")
    res = analyze_file(f"m.{ext}", language, textwrap.dedent(src).encode(), flagged_only=False)
    if res.stats.functions_seen == 0:
        pytest.skip(f"tree-sitter language pack missing for {language}")
    return find_extractions(res.functions[0], get_language_map(language))


# Each loop sits inside a statement the flow graph does not split (C# ``using``
# / ``lock``, Java ``synchronized``) or behind a label; every span below the
# loop header reads its variable ``item``.
_ENCLOSED_LOOPS = {
    "csharp-using": ("csharp", "cs", """
        class C {
            void M(List<string> items, string dir) {
                using (var z = Open()) {
                    foreach (var item in items) {
                        var a = item.Trim();
                        if (a == "x") { Log(a); }
                        else { Log(dir); }
                        if (item.Length > 2) { Log(item); }
                        Log(a + dir);
                        Log(a);
                    }
                }
            }
        }
        """),
    "java-synchronized": ("java", "java", """
        class C {
            void m(List<String> items, String dir) {
                synchronized (this) {
                    for (String item : items) {
                        String a = item.trim();
                        if (a.equals("x")) { log(a); }
                        else { log(dir); }
                        if (item.length() > 2) { log(item); }
                        log(a + dir);
                        log(a);
                    }
                }
            }
        }
        """),
    "go-labelled": ("go", "go", """
        package m

        func m(items []string, dir string) {
        outer:
            for _, item := range items {
                a := strings.TrimSpace(item)
                if a == "x" {
                    log(a)
                } else {
                    log(dir)
                }
                if len(item) > 2 {
                    log(item)
                }
                log(a + dir)
                log(a)
            }
        }
        """),
    "ts-labelled": ("typescript", "ts", """
        function m(items: string[], dir: string) {
            outer: for (const item of items) {
                const a = item.trim();
                if (a === "x") { log(a); }
                else { log(dir); }
                if (item.length > 2) { log(item); }
                log(a + dir);
                log(a);
            }
        }
        """),
    "cpp-labelled": ("cpp", "cpp", """
        void m(std::vector<std::string> items, std::string dir) {
        outer:
            for (auto& item : items) {
                auto a = trim(item);
                if (a == "x") { log(a); }
                else { log(dir); }
                if (item.size() > 2) { log(item); }
                log(a + dir);
                log(a);
            }
        }
        """),
}


@pytest.mark.parametrize("case", sorted(_ENCLOSED_LOOPS))
def test_a_loop_variable_read_in_the_span_is_a_parameter(case):
    # The loop's header lies outside every span in its body, so the helper
    # must take the variable. Inside a statement the flow graph walks whole
    # or behind a label, the header was read as a use and the plan dropped it.
    language, ext, src = _ENCLOSED_LOOPS[case]
    spans = _spans_of(language, ext, src)
    assert spans
    assert all("item" in x.params for x in spans), [(x.start_line, x.params) for x in spans]


_GOTO = {
    "csharp": ("cs", """
        class C {
            void M(int[] xs, bool cancel) {
                Log("start");
                if (cancel) { goto done; }
                foreach (var x in xs) {
                    if (x > 2) { Log(x); }
                    else { Log(-x); }
                    if (x == 4) { Log(4); }
                }
                if (xs.Length > 1) { Log(xs.Length); }
                Log("tail");
                done:
                Log("end");
            }
        }
        """),
    "c": ("c", """
        void m(int *xs, int n, int cancel) {
            log("start");
            if (cancel) { goto done; }
            for (int i = 0; i < n; i++) {
                if (xs[i] > 2) { log(xs[i]); }
                else { log(-xs[i]); }
                if (xs[i] == 4) { log(4); }
            }
            if (n > 1) { log(n); }
            log("tail");
        done:
            log("end");
        }
        """),
    "cpp": ("cpp", """
        void m(std::vector<int> xs, bool cancel) {
            log("start");
            if (cancel) { goto done; }
            for (auto x : xs) {
                if (x > 2) { log(x); }
                else { log(-x); }
                if (x == 4) { log(4); }
            }
            if (xs.size() > 1) { log(xs.size()); }
            log("tail");
        done:
            log("end");
        }
        """),
    "php": ("php", """
        <?php
        function m($xs, $cancel) {
            log_it("start");
            if ($cancel) { goto done; }
            foreach ($xs as $x) {
                if ($x > 2) { log_it($x); }
                else { log_it(-$x); }
                if ($x == 4) { log_it(4); }
            }
            if (count($xs) > 1) { log_it(count($xs)); }
            log_it("tail");
            done:
            log_it("end");
        }
        """),
    "go": ("go", """
        package m

        func m(xs []int, cancel bool) {
            log("start")
            if cancel {
                goto done
            }
            for _, x := range xs {
                if x > 2 {
                    log(x)
                } else {
                    log(-x)
                }
            }
            if len(xs) > 1 {
                log(len(xs))
            }
            log("tail")
        done:
            log("end")
        }
        """),
}


@pytest.mark.parametrize("language", sorted(_GOTO))
def test_a_span_holding_a_goto_or_its_label_is_refused(language):
    # A helper cannot jump to a label left in its caller, nor be jumped into,
    # so a span holding either is refused like one holding a ``break``. Spans
    # between them stay offered.
    ext, src = _GOTO[language]
    lines = textwrap.dedent(src).splitlines()
    goto_at = next(i for i, ln in enumerate(lines, 1) if "goto done" in ln)
    label_at = next(i for i, ln in enumerate(lines, 1) if ln.strip() == "done:")
    spans = _spans_of(language, ext, src)
    assert spans
    assert not [x for x in spans if x.start_line <= goto_at <= x.end_line]
    assert not [x for x in spans if x.start_line <= label_at <= x.end_line]


_GENERIC_JAVA = """
class Selector {
  public <T extends Method> List<T> matching(List<T> methods, Context context) {
    if (context.skip()) {
      return methods;
    }
    List<T> create = new ArrayList<>();
    List<T> update = new ArrayList<>();
    for (T method : methods) {
      boolean isCreate = method.target() == null;
      if (isCreate) {
        create.add(method);
      } else {
        update.add(method);
      }
    }
    if (context.preferUpdate() && !update.isEmpty()) {
      return update;
    }
    return create;
  }
}
"""


@pytest.mark.parametrize(
    ("param", "before", "after", "slot"),
    [
        (", URI... uri", "", "", "URI[] uri"),
        (", final @Ann java.net.URI... /* in */ uri", "", "", "java.net.URI[] uri"),
        ("", "try { run(); } catch (UriException uri) {", "}", "UriException uri"),
        # No one type names both.
        ("", "try { run(); } catch (A | B uri) {", "}", "<type> uri"),
        ("", "try { run(); } catch (C uri) { run(); } catch (A | B uri) {", "}", "<type> uri"),
        # A static field: the helper reads it by name.
        ("", "uri = load();", "", None),
        ("", "URI uri = load();", "", "URI uri"),
    ],
)
def test_java_helper_parameters_are_typed_and_leave_out_fields(
    param: str, before: str, after: str, slot: str | None
):
    src = (
        _URI_PARTS_JAVA.replace("URI uri, Writer log", "Writer log" + param)
        .replace("    var out =", f"    {before}\n    var out =")
        .replace("    return out;\n", f"    return out;\n    {after}\n")
        .replace("  static Map", ("" if slot else "  static URI uri;\n") + "  static Map")
        .replace('log.write("port', 'log.write(uri + "port')
    )
    symbol = _detect_in("java", "java", src).plan["new_symbol"]
    header = symbol["signature_text"]
    inside = header[header.index("(") + 1 : header.index(")")]

    assert [p for p in inside.split(", ") if p.endswith(" uri")] == ([slot] if slot else [])
    assert ("uri" in {p["name"] for p in symbol["params"]}) == (slot is not None)


@pytest.mark.parametrize(
    ("member", "test", "offered"),
    [
        ("static int uri;", "log instanceof Parts uri", False),
        ("static int uri;", "log instanceof Pair(Parts uri, var b)", False),
        # An inherited field is not in the file.
        ("", "log instanceof Parts uri", False),
        ("static int uri;", "log instanceof Parts other", True),
    ],
)
def test_a_java_helper_does_not_take_a_name_a_pattern_declares(
    member: str, test: str, offered: bool
):
    src = (
        _URI_PARTS_JAVA.replace("URI uri, ", "")
        .replace("    var out =", f"    if ({test}) {{ run(); }}\n    var out =")
        .replace("  static Map", f"  {member}\n  static Map")
        .replace('log.write("port', 'log.write(uri + "port')
    )
    fn = analyze_file("m.java", "java", src.encode(), flagged_only=False).functions[0]
    spans = find_extractions(fn, get_language_map("java"))
    refused: set[str] = set()
    kept = _writable_spans(fn, spans, "java", refused)

    assert ("pattern_variable" in refused) == (not offered)
    assert kept or not offered
    assert not any("uri" in x.params for x in kept)


@pytest.mark.parametrize("caught", ["UriException", "A | B"])
def test_a_java_field_takes_no_type_from_a_handler_that_ended(caught: str):
    src = (
        _URI_PARTS_JAVA.replace("URI uri, ", "")
        .replace(
            "    var out =",
            f"    try {{ run(); }} catch ({caught} uri) {{ report(uri); }}\n    var out =",
        )
        .replace("  static Map", "  static URI uri;\n  static Map")
        .replace('log.write("port', 'log.write(uri + "port')
    )
    symbol = _detect_in("java", "java", src).plan["new_symbol"]
    assert "Exception uri" not in symbol["signature_text"]
    assert all(p.get("type") is None for p in symbol["params"] if p["name"] == "uri")


def test_a_java_case_pattern_inside_the_lifted_lines_is_no_parameter():
    src = _URI_PARTS_JAVA.replace(
        '      log.write("port',
        """      switch (path) { case String s -> log.write(s); default -> log.write(""); }
      log.write("port""",
    )
    params = _detect_in("java", "java", src).plan["new_symbol"]["params"]
    assert "log" in {p["name"] for p in params}
    assert "s" not in {p["name"] for p in params}


def test_a_helper_lifted_from_a_generic_java_method_declares_its_type_parameters():
    # The helper's parameters are typed ``List<T>``: without the host's
    # ``<T extends Method>`` the header does not compile.
    plan = _detect_in("java", "java", _GENERIC_JAVA)
    assert plan.plan["new_symbol"]["signature_text"].startswith(
        "private <T extends Method> List<T> extractedHelper("
    )


def test_a_generic_java_method_named_only_by_its_throws_clause_keeps_it():
    # The helper repeats ``throws E``, so it needs ``<E extends Exception>`` too.
    src = (
        _GENERIC_JAVA.replace("List<T>", "List<Method>")
        .replace("(T method", "(Method method")
        .replace("<T extends Method>", "<E extends Exception>")
        .replace("Context context) {", "Context context) throws E {")
    )
    plan = _detect_in("java", "java", src)
    sig = plan.plan["new_symbol"]["signature_text"]
    assert sig.startswith("private <E extends Exception> ") and sig.endswith("throws E {")


def test_a_helper_from_a_generic_java_method_without_its_type_parameters_stays_plain():
    src = _GENERIC_JAVA.replace("List<T>", "List<Method>").replace("(T method", "(Method method")
    plan = _detect_in("java", "java", src)
    assert plan.plan["new_symbol"]["signature_text"].startswith("private List<Method> ")


_SIZEOF_C = """
void report(struct parms *p) {
    char buf[80];
    if (p->port) {
        sprintf(buf, "port %d", p->port);
        trace(buf);
    }
    if (strlen(p->user)) {
        snprintf(buf, sizeof(buf), "user %s", p->user);
        trace(buf);
    }
    if (strlen(p->ring)) {
        snprintf(buf, sizeof buf, "ring %s", p->ring);
        trace(buf);
    }
    if (p->verbose) {
        trace("verbose");
    }
}
"""


def test_a_c_span_taking_sizeof_of_a_local_array_it_would_pass_is_refused():
    # Passed to the helper, ``buf`` is a pointer and ``sizeof(buf)`` its size.
    from repowise.core.analysis.health.refactoring.extract_method import (
        ARRAY_DECAYS,
        STAGE_REFUSED_DETAIL,
    )

    if _get_language("c") is None:
        pytest.skip("tree-sitter language pack missing for c")
    res = analyze_file("m.c", "c", _SIZEOF_C.encode(), flagged_only=False)
    fn = res.functions[0]
    finding = _Finding("complex_method", fn.name, fn.start_line, 1.5)
    finding.details = {}
    ctx = RefactoringContext(
        file_path="m.c", language="c", nloc=100, findings=[finding], function_analyses=res.functions
    )
    plans = [p for p in ExtractMethodDetector().detect(ctx) if p.refactoring_type == "extract_method"]
    sized = {9, 13}
    for p in plans:
        span = p.plan["span"]
        assert not ("buf" in p.plan["params"] and any(span["start"] <= s <= span["end"] for s in sized))
    assert ARRAY_DECAYS in finding.details.get(STAGE_REFUSED_DETAIL, [])


def _loose_spans(language: str, ext: str, src: str):
    """Every span, whatever its size: these cases are about flow, not worth."""
    with pytest.MonkeyPatch.context() as mp:
        from repowise.core.analysis.health.dataflow import slice as slicer

        mp.setattr(slicer, "_MAX_BODY_SHARE", float("inf"))
        mp.setattr(slicer, "_MIN_SLICE_NLOC", 1)
        return _spans_of(language, ext, src)


def test_a_break_naming_a_labelled_block_lands_past_it():
    # ``break blk`` skips ``x = 0``, so the value the span writes can reach
    # ``log(x)``: the helper must return it.
    src = """
        function m(items: number[], flag: boolean): number {
            let x = 0;
            blk: if (flag) {
                const v = items[0];
                if (v > 2) {
                    x = v;
                } else {
                    x = -v;
                }
                log(v);
                if (x > 10) { break blk; }
                x = 0;
            }
            log(x);
            return x;
        }
        """
    spans = _loose_spans("typescript", "ts", src)
    assert spans
    assert all(x.returns == ("x",) for x in spans if x.end_line == 10)


def test_a_goto_past_an_overwrite_keeps_the_value_live():
    # ``goto done`` skips ``x = 0``, so the loop's ``x`` can reach ``return x``.
    src = """
        int m(int *xs, int n, int cancel) {
            int x = 0;
            for (int i = 0; i < n; i++) {
                if (xs[i] > 2) { x += xs[i]; }
                else { x -= xs[i]; }
                if (xs[i] == 4) { x *= 2; }
            }
            if (cancel) {
                goto done;
            }
            x = 0;
        done:
            return x;
        }
        """
    spans = [x for x in _loose_spans("c", "c", src) if x.end_line == 8]
    assert spans
    assert all(x.returns == ("x",) for x in spans)


def test_sizeof_through_a_comment_still_reads_the_array():
    from repowise.core.analysis.health.dataflow.dialects.cpp import sizeof_arrays

    if _get_language("cpp") is None:
        pytest.skip("tree-sitter language pack missing for cpp")
    src = b"void f(char *p) { char buf[8]; int a = sizeof(/* all */ buf) + sizeof(p); }"
    res = analyze_file("m.cpp", "cpp", src, flagged_only=False)
    assert [name for _, name in sizeof_arrays(res.functions[0].fn_node)] == ["buf"]
