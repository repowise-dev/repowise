"""The shared symbol-to-file projection and its guards."""

from __future__ import annotations

from repowise.server.mcp_server._graph_files import (
    file_ext,
    is_symbol_node,
    keep_projected_edge,
)


def test_is_symbol_node():
    assert is_symbol_node("a/b.py::X") and not is_symbol_node("a/b.py")


def test_file_ext():
    assert file_ext("a/b/retrieval.py") == "py"
    assert file_ext("a/b/Makefile") == ""


def test_guards():
    assert keep_projected_edge("a.py", "b.py", "calls", 0.9, "same_file")
    # Below the floor, same file, and across a language boundary.
    assert not keep_projected_edge("a.py", "b.py", "calls", 0.2, "same_file")
    assert not keep_projected_edge("a.py", "a.py", "calls", 0.9, "same_file")
    assert not keep_projected_edge("a.py", "b.ts", "calls", 0.9, "same_file")
    # The floor is scoped to ``calls``; nothing else carries a confidence tail.
    assert keep_projected_edge("a.py", "b.py", "extends", 0.2, None)


def test_a_call_that_cannot_carry_a_claim_joins_no_files():
    assert not keep_projected_edge("a.tsx", "b.tsx", "calls", 0.5, "global_unique")
    assert keep_projected_edge("a.rb", "b.rb", "calls", 0.5, "global_unique")
