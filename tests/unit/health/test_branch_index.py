"""The dispatch and guard passes skip a subtree that holds no branch.

A skipped subtree must hold nothing the passes would have counted, so the kinds
the index records have to cover every kind a predicate accepts, in every language.
"""

from __future__ import annotations

import pytest
from tree_sitter import Parser

from repowise.core.analysis.health.complexity import dispatch
from repowise.core.analysis.health.complexity.dispatch import BranchIndex, branch_kinds
from repowise.core.analysis.health.complexity.languages import get_language_map
from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.core.ingestion.parser import _get_language

_PREDICATES = (
    dispatch._is_chain_head,
    dispatch._is_lone_if,
    dispatch._is_shell_exit,
    lambda node: dispatch._node_dispatch(node, node.lmap),
    lambda node: dispatch._is_exit_if(node, node.lmap),
    lambda node: dispatch._is_plain_guard(node, node.lmap),
    lambda node: dispatch._is_copy_guard(node, node.lmap),
)


class _Accepted(Exception):
    pass


class _KindOnly:
    """A node that knows only its kind; a predicate that reads more has accepted it."""

    def __init__(self, kind, lmap):
        self.type = kind
        self.lmap = lmap

    def __getattr__(self, name):
        raise _Accepted(name)


def _accepts(predicate, kind, lmap) -> bool:
    try:
        return bool(predicate(_KindOnly(kind, lmap)))
    except _Accepted:
        return True


@pytest.mark.parametrize(
    "language", sorted(s.tag for s in REGISTRY.all_specs() if get_language_map(s.tag) is not None)
)
def test_the_index_records_every_kind_a_predicate_accepts(language):
    grammar = _get_language(language)
    if grammar is None:
        pytest.skip(f"{language} grammar unavailable")
    lmap = get_language_map(language)
    kinds = {grammar.node_kind_for_id(i) for i in range(grammar.node_kind_count)}
    accepted = {k for k in kinds if any(_accepts(p, k, lmap) for p in _PREDICATES)}
    # The copy guard looks for an ``if`` inside this one, which is indexed itself.
    assert accepted - {"expression_statement"} <= branch_kinds(lmap)


def test_a_subtree_holds_a_branch_only_when_one_starts_inside_it():
    grammar = _get_language("python")
    if grammar is None:
        pytest.skip("python grammar unavailable")
    root = Parser(grammar).parse(b"a = 1\nif a:\n    b = 2\nc = 3\n").root_node
    before, branch, after = root.named_children
    index = BranchIndex([branch])
    assert index.within(root) and index.within(branch)
    assert not index.within(before) and not index.within(after)
