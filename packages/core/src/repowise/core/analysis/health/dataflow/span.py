"""Where an Extract Method span sits in its function's tree: its statements,
the comments that head them, and whether a statement is an exiting guard.

The tree is the one the slicer already holds (``FunctionAnalysis.fn_node``);
nothing is re-parsed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..complexity.ast_utils import is_comment
from .slice import all_blocks

if TYPE_CHECKING:
    from tree_sitter import Node

    from ..complexity.languages import LanguageNodeMap


class FunctionSpans:
    """The statements any line span of one function covers.

    A long function has a thousand candidate spans, each read several times,
    so its blocks are walked once here and kept by the line a statement starts on.
    """

    def __init__(self, fn_node: Node | None, lmap: LanguageNodeMap) -> None:
        self.fn_node = fn_node
        self.lmap = lmap
        #: Line -> per block, its statements and the first one starting there.
        self._starts: dict[int, list[tuple[list[Node], int]]] = {}
        if fn_node is None:
            return
        scope_kinds = lmap.function_kinds | lmap.lambda_kinds
        for block, _loop in all_blocks(fn_node, lmap.block_kinds, scope_kinds, lmap.loop_kinds):
            stmts = block.named_children
            line = 0
            for i, stmt in enumerate(stmts):
                if stmt.start_point[0] + 1 != line:
                    line = stmt.start_point[0] + 1
                    self._starts.setdefault(line, []).append((stmts, i))

    def statements(self, start: int, end: int) -> list[Node]:
        """The block statements spanning lines *start*..*end*, or ``[]`` when no
        block cuts there (the span the slicer produced always does)."""
        for stmts, first in self._starts.get(start, ()):
            for last in range(first, len(stmts)):
                if stmts[last].end_point[0] + 1 == end:
                    return stmts[first : last + 1]
        return []


def section_heads(stmts: list[Node]) -> list[tuple[Node, list[str]]]:
    """Each code statement of the span with the comment lines directly above it.

    The first one's comment run may open the span or sit just before it; either
    way a run must touch its statement (no blank line between), since a comment
    separated by a gap heads something else.
    """
    return [(s, _comment_above(s)) for s in stmts if not is_comment(s)]


def _comment_above(anchor: Node) -> list[str]:
    run: list[Node] = []
    node, top = anchor.prev_named_sibling, anchor.start_point[0]
    while node is not None and is_comment(node) and node.end_point[0] + 1 == top:
        before = node.prev_sibling
        if before is not None and before.end_point[0] == node.start_point[0]:
            break  # a trailing comment on the line above annotates that line
        run.append(node)
        node, top = node.prev_named_sibling, node.start_point[0]
    lines: list[str] = []
    for comment in reversed(run):
        lines.extend((comment.text or b"").decode("utf-8", "replace").splitlines())
    return lines


def exiting_guard(st: Node, lmap: LanguageNodeMap, exits: frozenset[str]) -> Node | None:
    """The condition of *st* when it is a guard: an ``if`` with no ``else`` /
    ``elif`` arm whose last statement is one of *exits* (the consequence
    itself when it is one, TS / JS ``if (!x) throw e;``); None otherwise."""
    if st.type not in lmap.if_kinds or st.child_by_field_name("alternative") is not None:
        return None
    if any(c.type in ("else_clause", "elif_clause") for c in st.children):
        return None
    body = st.child_by_field_name("consequence")
    if body is None:
        return None
    stmts = [c for c in body.named_children if not is_comment(c)]
    last = body if body.type in exits or not stmts else stmts[-1]
    return st.child_by_field_name("condition") if last.type in exits else None
