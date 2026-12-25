"""The exit and copy guard passes share one walk of each statement's decision points.

Both passes ask ``_points`` of every statement in every nested list, and each
answer walks the statement's whole subtree; on a large repository the second
pass was most of the health walk. The memo must change nothing they count.
"""

from __future__ import annotations

import sys
from collections import Counter

import pytest
from tree_sitter import Parser

from repowise.core.analysis.health.complexity import dispatch, walk_file, walker
from repowise.core.analysis.health.complexity.languages import get_language_map
from repowise.core.ingestion.parser import _get_language

_JAVA = b"""
class Sample {
    Settings load(List<Rule> rules, Settings s) {
        for (Rule rule : rules) {
            if (rule == null) {
                throw new IllegalArgumentException("rule");
            }
            if (rule.name == null) {
                throw new IllegalArgumentException("name");
            }
            if (rule.level == null) {
                throw new IllegalArgumentException("level");
            }
            if (rule.enabled != null) s.enabled = rule.enabled;
            if (rule.level != null) s.level = rule.level;
            if (rule.owner != null) s.owner = rule.owner;
            switch (rule.kind) {
                case 1: use(rule); break;
                case 2: skip(rule); break;
            }
        }
        return s;
    }
}
"""


def _body():
    grammar = _get_language("java")
    if grammar is None:
        pytest.skip("java grammar unavailable")
    root = Parser(grammar).parse(_JAVA).root_node
    cls = root.named_children[0].child_by_field_name("body")
    fn = next(n for n in cls.named_children if n.type == "method_declaration")
    return fn.child_by_field_name("body"), get_language_map("java")


def test_a_shared_memo_counts_what_the_unshared_passes_counted():
    body, lmap = _body()
    # 2 and 2: the counts the passes gave before they shared a memo.
    assert dispatch.exit_guard_repeats(body, lmap) == 2
    assert dispatch.copy_guard_repeats(body, lmap) == 2
    points: dict[int, int] = {}
    assert dispatch.exit_guard_repeats(body, lmap, points) == 2
    assert dispatch.copy_guard_repeats(body, lmap, points) == 2


def test_no_statement_is_walked_twice_for_a_run_break(monkeypatch):
    body, lmap = _body()
    walked: Counter[int] = Counter()
    real = dispatch._points

    def counting(nodes, lm):
        # Only the run-break walks go through the memo; a guard predicate's
        # own check of its node is not counted here.
        if sys._getframe(1).f_code.co_name == "_child_points":
            walked.update(n.id for n in nodes)
        return real(nodes, lm)

    monkeypatch.setattr(dispatch, "_points", counting)
    points: dict[int, int] = {}
    dispatch.exit_guard_repeats(body, lmap, points)
    dispatch.copy_guard_repeats(body, lmap, points)
    assert walked
    assert max(walked.values()) == 1


def test_walk_file_hands_both_passes_one_memo(monkeypatch):
    memos: list[dict[int, int] | None] = []

    def keep(real):
        def run(body, lmap, points=None, branches=None):
            memos.append(points)
            return real(body, lmap, points, branches)

        return run

    monkeypatch.setattr(walker, "exit_guard_repeats", keep(dispatch.exit_guard_repeats))
    monkeypatch.setattr(walker, "copy_guard_repeats", keep(dispatch.copy_guard_repeats))
    fcx = walk_file("/tmp/Sample.java", "java", _JAVA)
    if not fcx.functions:
        pytest.skip("java grammar unavailable")
    assert [fc.exit_guards for fc in fcx.functions] == [2]
    assert [fc.copy_guards for fc in fcx.functions] == [2]
    exit_memo, copy_memo = memos
    assert exit_memo is copy_memo and exit_memo


def test_a_statement_outside_a_run_is_not_walked():
    # Nothing can end a run that never opened, so its branches are not counted.
    grammar = _get_language("java")
    if grammar is None:
        pytest.skip("java grammar unavailable")
    source = b"class S { void f(int a) { while (a > 0) { a--; } for (;;) { g(); } } }"
    cls = Parser(grammar).parse(source).root_node.named_children[0]
    fn = cls.child_by_field_name("body").named_children[0]
    points: dict[int, int] = {}
    lmap = get_language_map("java")
    assert dispatch.copy_guard_repeats(fn.child_by_field_name("body"), lmap, points) == 0
    assert points == {}
