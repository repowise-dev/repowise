"""Clause grouping for languages that write one function as several clauses.

An Elixir ``name/arity`` is a set of ``def`` clauses selected by pattern, so
the walker produces one row per clause. Downstream consumers key a file's rows
by name and keep the last one, and a reader asking "how complex is ``f/2``"
means all of it, so the clauses are merged here into one unit.

A clause belongs to a group by its enclosing module, name and arity: two
modules in one file (a ``defimpl`` per type is the common case) each own an
``init/1`` that has nothing to do with the other.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from .dispatch import dispatch_share
from .languages import is_class_def

if TYPE_CHECKING:
    from tree_sitter import Node

    from .languages import LanguageNodeMap
    from .models import FunctionComplexity

#: ``(module scope, name, arity)``: the identity of one multi-clause function.
ClauseKey = tuple[int, str, int]


def clause_key(fn_node: Node, name: str, arity: int, lmap: LanguageNodeMap) -> ClauseKey:
    """The group a function node's clause joins.

    The scope is the nearest enclosing module's node id, or ``-1`` at the top
    of the file.
    """
    scope = fn_node.parent
    while scope is not None and not is_class_def(scope, lmap):
        scope = scope.parent
    return (scope.id if scope is not None else -1, name, arity)


def merge_clause_units(
    functions: list[FunctionComplexity],
    keys: list[ClauseKey],
    fc_by_node_id: dict[int, FunctionComplexity],
) -> tuple[list[FunctionComplexity], dict[int, FunctionComplexity]]:
    """Merge the rows the clauses of one function produced into one unit.

    *keys* runs parallel to *functions*. Each clause is a pattern-selected path
    through the function, so the group's CCN and cognitive scores are the sum
    and nesting is the deepest clause's; the spans are disjoint, so NLOC and
    the counted facts sum too. The merged row runs from the first clause's
    start to the last clause's end (its body digest is restamped over that
    span afterwards). Every clause's node id maps to the merged row, so a
    lookup by any clause finds the unit. The dispatch share is recomputed from
    the heaviest clause's dispatch points over the group's decision points: a
    group dominated by one dispatch is still that, and one clause's dispatch
    among many plain ones is not.
    """
    groups: dict[ClauseKey, list[FunctionComplexity]] = {}
    for fc, key in zip(functions, keys, strict=True):
        groups.setdefault(key, []).append(fc)
    if len(groups) == len(functions):
        return functions, fc_by_node_id

    merged: list[FunctionComplexity] = []
    row_of: dict[int, FunctionComplexity] = {}
    for parts in groups.values():
        # The collector walks the tree with a stack, so rows arrive in reverse
        # source order; a group reads first clause to last.
        parts = sorted(parts, key=lambda p: p.start_line)
        row = _merge(parts) if len(parts) > 1 else parts[0]
        merged.append(row)
        for part in parts:
            row_of[id(part)] = row
    remapped = {nid: row_of.get(id(fc), fc) for nid, fc in fc_by_node_id.items()}
    return merged, remapped


def _merge(parts: list[FunctionComplexity]) -> FunctionComplexity:
    deepest = max(parts, key=lambda p: p.max_nesting)
    ccn = sum(p.ccn for p in parts)
    dispatch_points = max(round(p.dispatch_share * (p.ccn - 1)) for p in parts)
    return replace(
        parts[0],
        end_line=parts[-1].end_line,
        ccn=ccn,
        cognitive=sum(p.cognitive for p in parts),
        max_nesting=deepest.max_nesting,
        bumps=sum(p.bumps for p in parts),
        nloc=sum(p.nloc for p in parts),
        markup_nloc=sum(p.markup_nloc for p in parts),
        complex_conditions=[c for p in parts for c in p.complex_conditions],
        assertion_blocks=[b for p in parts for b in p.assertion_blocks],
        assertion_count=sum(p.assertion_count for p in parts),
        verification_count=sum(p.verification_count for p in parts),
        raise_count=sum(p.raise_count for p in parts),
        mock_setup_count=sum(p.mock_setup_count for p in parts),
        is_test_case=any(p.is_test_case for p in parts),
        called_names=frozenset().union(*(p.called_names for p in parts)),
        bare_called_names=frozenset().union(*(p.bare_called_names for p in parts)),
        dispatch_share=dispatch_share(dispatch_points, ccn),
        dispatch_arm=max(p.dispatch_arm for p in parts),
        exit_guards=sum(p.exit_guards for p in parts),
        copy_guards=sum(p.copy_guards for p in parts),
        terminal_share=max(p.terminal_share for p in parts),
        deprecated=any(p.deprecated for p in parts),
        gated_off=all(p.gated_off for p in parts),
        test_code=any(p.test_code for p in parts),
        deepest_block=deepest.deepest_block,
        facts=next((p.facts for p in parts if p.facts is not None), None),
        # The clauses' digests describe parts of the group; the merged span is
        # restamped by ``_stamp_bodies``.
        body_digest=None,
        body_tokens=None,
    )
