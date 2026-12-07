"""The exit and copy guard passes share one walk of each statement's decision points.

Both passes ask ``_points`` of every statement in every nested list, and each
answer walks the statement's whole subtree; on a large repository the second
pass was most of the health walk. The memo must change nothing they count.
"""

from __future__ import annotations

import pytest
from tree_sitter import Parser

from repowise.core.analysis.health.complexity import dispatch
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


def test_a_shared_memo_counts_what_fresh_walks_count():
    body, lmap = _body()
    exit_alone = dispatch.exit_guard_repeats(body, lmap)
    copy_alone = dispatch.copy_guard_repeats(body, lmap)
    points: dict[int, int] = {}
    assert dispatch.exit_guard_repeats(body, lmap, points) == exit_alone
    assert dispatch.copy_guard_repeats(body, lmap, points) == copy_alone
    assert exit_alone > 0 and copy_alone > 0


def test_each_statement_is_walked_once_across_both_passes(monkeypatch):
    body, lmap = _body()
    walked: list[int] = []
    real = dispatch._points

    def counting(nodes, lm):
        walked.extend(n.id for n in nodes)
        return real(nodes, lm)

    monkeypatch.setattr(dispatch, "_points", counting)
    points: dict[int, int] = {}
    dispatch.exit_guard_repeats(body, lmap, points)
    first = len(walked)
    walked.clear()
    dispatch.copy_guard_repeats(body, lmap, points)
    # The copy pass re-asks only its own guard checks, never a statement the
    # exit pass already walked for the run break.
    assert first > 0
    assert not set(walked) - {i for i in points}
    assert len(walked) < first
