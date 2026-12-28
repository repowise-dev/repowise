"""Rust Extract Method inputs and borrows, and Rust inline tests in Fix first.

A Rust helper takes every outer name its lines read, including one a format
string captures (``"{name}"``) and the outer one a shadowing ``let`` reads in
its own initializer. A span whose helper would take a value and a live mutable
borrow into it is not offered. A ``#[test]`` / ``#[cfg(test)]`` function in a
production file is test code to Fix first.
"""

from __future__ import annotations

import textwrap

import pytest

from repowise.core.analysis.health.complexity import walk_file
from repowise.core.analysis.health.complexity.languages import get_language_map
from repowise.core.analysis.health.dataflow import analyze_file, find_extractions
from repowise.core.analysis.health.dataflow.dialects.rust import mut_borrow_roots
from repowise.core.analysis.health.dataflow.slice_liveness import _reads_observing, _var_lines
from repowise.core.analysis.health.engine import _mark_function_facts
from repowise.core.analysis.health.fix_first import build_fix_first
from repowise.core.analysis.health.refactoring.extract_method import (
    BORROW_CONFLICT,
    _writable_spans,
)
from tests.unit.health.fix_first_rows import FINDINGS, METRICS, REFACTORING


def _functions(src: str, language: str = "rust", path: str = "m.rs"):
    res = analyze_file(path, language, textwrap.dedent(src).encode(), flagged_only=False)
    if res.stats.functions_seen == 0:
        pytest.skip(f"tree-sitter grammar unavailable for {language}")
    return res.functions


def _spans(src: str) -> list[tuple[int, int, tuple[str, ...]]]:
    lmap = get_language_map("rust")
    return [
        (x.start_line, x.end_line, x.params)
        for fa in _functions(src)
        for x in find_extractions(fa, lmap)
    ]


# --- inputs ----------------------------------------------------------------------

_CAPTURE = """
fn module(context: &Context, name: &str) -> Option<String> {
    let config = load(context);
    let out = render(&config);
    let mut count = 0;
    if out.is_empty() {
        log::warn!("Error in module `custom.{name}`: {out:>width$}");
        count += 1;
    }
    if count > 0 {
        log::warn!("{count} errors");
    }
    record(count);
    record(config);
    record(out.len());
    record(context);
    Some(out)
}
"""


def test_a_name_read_only_by_an_inline_format_capture_is_an_input() -> None:
    spans = _spans(_CAPTURE)
    covering = [params for start, end, params in spans if start <= 7 <= end]
    assert covering
    assert all("name" in params for params in covering)


def test_format_captures_are_reads_at_their_line() -> None:
    fa = _functions(_CAPTURE)[0]
    _, uses = _var_lines(fa.def_use)
    assert uses["name"] == [7] and 7 in uses["out"] and uses["width"] == [7]


_SHADOW = """
fn module(context: &Context) -> Option<String> {
    let config = load(context);
    let host = hostname().ok()?;
    let mut host = if !config.trim_at.is_empty()
        && let Some(index) = host.find(config.trim_at)
    {
        host.split_at(index).0
    } else {
        host.as_ref()
    };
    if let Some(&alias) = config.aliases.get(host) {
        host = alias;
    }
    record(host);
    record(config);
    record(context);
    record(1);
    record(2);
    record(3);
    Some(host.to_string())
}
"""


def test_a_shadowing_let_reads_the_outer_name_in_its_own_initializer() -> None:
    fa = _functions(_SHADOW)[0]
    def_lines, _ = _var_lines(fa.def_use)
    reads = dict(_reads_observing(fa, def_lines)["host"])
    # The initializer's reads (lines 6, 8, 10) see the outer ``host`` (line 4).
    assert reads[6] == frozenset({4}) and reads[8] == frozenset({4})
    spans = _spans(_SHADOW)
    assert spans and all("host" in params for start, _, params in spans if start == 5)


def test_a_python_assignment_over_several_lines_reads_the_value_before_it() -> None:
    fa = _functions(
        """
        def f(a):
            x = a + 1
            x = g(
                x,
            )
            return x
        """,
        "python",
        "m.py",
    )[0]
    def_lines, _ = _var_lines(fa.def_use)
    reads = dict(_reads_observing(fa, def_lines)["x"])
    assert reads[5] == frozenset({3}) and reads[7] == frozenset({4})


# --- borrows ---------------------------------------------------------------------

_THEME = """
fn new(theme_dir: &Path) -> Theme {
    let mut theme = Theme::default();
    let files = vec![
        (theme_dir.join("index.hbs"), &mut theme.index),
        (theme_dir.join("head.hbs"), &mut theme.head),
    ];
    let mut loaded = 0;
    if theme.title.is_empty() {
        loaded += 1;
    }
    for (filename, dest) in files {
        if !filename.exists() {
            loaded += 1;
        }
        load(&filename, dest);
    }
    record(loaded);
    record(theme_dir);
    record(1);
    record(2);
    record(3);
    record(4);
    record(5);
    theme
}
"""

_TREE = """
impl Html {
    fn update(&mut self, code_id: NodeId, editable: bool) {
        let mut node = self.tree.get_mut(code_id).unwrap();
        let mut seen = 0;
        if editable {
            if let Some(child) = node.first_child() {
                wrap(child);
            }
            seen += 1;
        }
        if self.options.editable {
            seen += 2;
        }
        record(seen);
        record(code_id);
        record(1);
        record(2);
        record(3);
        record(4);
    }
}
"""


def test_mutable_borrows_are_traced_to_their_owner() -> None:
    theme = _functions(_THEME)[0]
    assert mut_borrow_roots(theme.fn_node)["files"] == frozenset({"theme"})
    tree = _functions(_TREE)[0]
    assert mut_borrow_roots(tree.fn_node)["node"] == frozenset({"self"})
    chained = _functions(
        """
        impl Html {
            fn f(&mut self, id: NodeId) {
                let mut node = self.tree.get_mut(id).unwrap();
                let code_el = node.value().as_element_mut().unwrap();
                let name = code_el.name();
            }
        }
        """
    )[0]
    roots = mut_borrow_roots(chained.fn_node)
    assert roots["code_el"] == frozenset({"node", "self"}) and "name" not in roots


@pytest.mark.parametrize("src", [_THEME, _TREE], ids=["vec_of_mut_fields", "get_mut_on_self"])
def test_a_span_taking_a_borrower_and_its_owner_is_refused(src: str) -> None:
    lmap = get_language_map("rust")
    fa = _functions(src)[0]
    from repowise.core.analysis.health.dataflow import get_defuse_dialect

    receiver = get_defuse_dialect("rust").receiver(fa.fn_node, lmap)
    spans = find_extractions(fa, lmap, receiver)
    conflicted = [
        x
        for x in spans
        if any(
            mut_borrow_roots(fa.fn_node).get(p, frozenset())
            & (set(x.params) | ({"self"} if x.uses_receiver else set()))
            for p in x.params
        )
    ]
    assert conflicted, "the fixture should offer a span that takes both"
    refused: set[str] = set()
    kept = _writable_spans(fa, spans, "rust", refused)
    assert not any(x in kept for x in conflicted)
    assert refused >= {BORROW_CONFLICT}


def test_a_borrower_alone_is_still_offered() -> None:
    fa = _functions(_THEME)[0]
    spans = find_extractions(fa, get_language_map("rust"))
    alone = [x for x in spans if "files" in x.params and "theme" not in x.params]
    assert alone
    assert _writable_spans(fa, alone, "rust", set()) == alone


# --- inline tests ----------------------------------------------------------------

_INLINE = b"""
pub fn copy(a: i32) -> i32 {
    a + 1
}

#[test]
fn bare_test() {
    assert_eq!(copy(1), 2);
}

#[cfg(test)]
mod tests {
    use super::*;

    fn helper() -> i32 { 3 }

    #[test]
    fn copy_files_except_ext_test() {
        assert_eq!(copy(helper()), 4);
    }
}
"""


def test_rust_inline_test_functions_are_test_code() -> None:
    fcx = walk_file("src/fs.rs", "rust", _INLINE)
    if not fcx.functions:
        pytest.skip("rust grammar unavailable")
    flags = {fc.name: fc.test_code for fc in fcx.functions}
    assert flags == {
        "copy": False,
        "bare_test": True,
        "helper": True,
        "copy_files_except_ext_test": True,
    }


def test_findings_in_inline_tests_carry_test_code() -> None:
    from repowise.core.analysis.health.models import HealthFindingData, Severity

    fcx = walk_file("src/fs.rs", "rust", _INLINE)
    if not fcx.functions:
        pytest.skip("rust grammar unavailable")
    test_fn = next(fc for fc in fcx.functions if fc.name == "copy_files_except_ext_test")

    def finding(name: str, line: int) -> HealthFindingData:
        return HealthFindingData(
            biomarker_type="complex_method",
            severity=Severity.HIGH,
            file_path="src/fs.rs",
            function_name=name,
            line_start=line,
            line_end=line + 2,
            details={},
            health_impact=1.0,
        )

    inside, outside = finding(test_fn.name, test_fn.start_line), finding("copy", 2)
    _mark_function_facts([inside, outside], fcx.functions)
    assert inside.details["test_code"] is True and "test_code" not in outside.details


def _fix_finding(**details) -> dict:
    complex_run = FINDINGS[1]
    return {**complex_run, "details": {**complex_run["details"], **details}}


def test_fix_first_counts_an_inline_test_as_test_and_keeps_it_under_scope_all() -> None:
    queue = build_fix_first(metrics=METRICS[:1], findings=[_fix_finding(test_code=True)])
    assert queue.items == () and queue.totals.excluded["test"] == 1
    kept = build_fix_first(
        metrics=METRICS[:1], findings=[_fix_finding(test_code=True)], scope="all"
    )
    assert len(kept.items) == 1


def test_a_plan_on_an_inline_test_leaves_fix_first() -> None:
    judged: dict = {}
    build_fix_first(
        metrics=METRICS[:1],
        findings=[_fix_finding(test_code=True)],
        refactoring=REFACTORING[:1],
        judged=judged,
    )
    assert judged["refop2_core"].reason == "test"
