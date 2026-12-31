"""The three displayed lists that are cut to a fixed length are ranked first.

Every assertion here is over a population **larger than the cap**, because
that is the only regime where the defect exists: below the cap a list is
complete whatever order it is in, and a test built on three items would pass
against the unranked code it was written to outlaw. The fixtures are
deliberately built so the item that must survive is the one the old
iteration-order cut would have dropped — inserted last, so a first-N-encountered
cut cannot keep it by accident.

The architectural half — "nobody adds a fourth unranked slice" — is
``tests/unit/test_no_unranked_truncation.py``.
"""

from __future__ import annotations

import networkx as nx

from repowise.core.generation.context.graph_intelligence import (
    MAX_HERITAGE_ENTRIES,
    build_symbol_index,
    extract_heritage,
)


def _graph_with_heritage(n: int, *, target_file: str = "src/base.py") -> nx.DiGraph:
    """*n* guessed subclasses of one base, plus one resolved subclass, last."""
    graph = nx.DiGraph()
    graph.add_node(
        f"{target_file}::Base",
        node_type="symbol",
        file_path=target_file,
        name="Base",
        kind="class",
    )
    for i in range(n):
        child = f"src/guess{i:03d}.py::Guess{i:03d}"
        graph.add_node(
            child,
            node_type="symbol",
            file_path=f"src/guess{i:03d}.py",
            name=f"Guess{i:03d}",
            kind="class",
        )
        graph.add_edge(child, f"{target_file}::Base", edge_type="extends", confidence=0.5)
    graph.add_node(
        "src/real.py::ResolvedChild",
        node_type="symbol",
        file_path="src/real.py",
        name="ResolvedChild",
        kind="class",
    )
    graph.add_edge(
        "src/real.py::ResolvedChild",
        f"{target_file}::Base",
        edge_type="extends",
        confidence=0.95,
    )
    return graph


def test_the_resolved_subclass_survives_the_heritage_cut() -> None:
    graph = _graph_with_heritage(MAX_HERITAGE_ENTRIES + 10)

    entries = extract_heritage("src/base.py", graph)

    assert len(entries) == MAX_HERITAGE_ENTRIES
    # First, not merely present: the score is not on the entry to assert on,
    # so position is what says the ranking ran. Every other edge in the
    # fixture is a 0.5 guess, and this one is the 0.95 resolution.
    assert entries[0]["child"] == "ResolvedChild"


def test_an_in_file_parent_and_child_report_their_edge_once() -> None:
    """Issue #6026: a same-file edge was listed from both of its ends.

    The child's out-edge and the parent's in-edge are one relationship. The
    out-edge copy is the one kept, since it carries the parent's file. Edges
    that cross into another file are still listed from this file's end.
    """
    graph = nx.DiGraph()
    for node, name, path in (
        ("app/models.py::_Contract", "_Contract", "app/models.py"),
        ("app/models.py::AssessmentReport", "AssessmentReport", "app/models.py"),
        ("app/other.py::Draft", "Draft", "app/other.py"),
        ("app/base.py::Base", "Base", "app/base.py"),
    ):
        graph.add_node(node, node_type="symbol", file_path=path, name=name, kind="class")
    graph.add_edge(
        "app/models.py::AssessmentReport",
        "app/models.py::_Contract",
        edge_type="extends",
        confidence=0.95,
    )
    graph.add_edge(
        "app/other.py::Draft", "app/models.py::_Contract", edge_type="extends", confidence=0.95
    )
    graph.add_edge(
        "app/models.py::_Contract", "app/base.py::Base", edge_type="extends", confidence=0.95
    )

    for index in (None, build_symbol_index(graph)):
        entries = extract_heritage("app/models.py", graph, index)
        assert sorted(entries, key=lambda e: (e["child"], e["parent"])) == [
            {
                "child": "AssessmentReport",
                "parent": "_Contract",
                "kind": "extends",
                "parent_file": "app/models.py",
            },
            {
                "child": "Draft",
                "parent": "_Contract",
                "kind": "extends",
                "child_file": "app/other.py",
            },
            {
                "child": "_Contract",
                "parent": "Base",
                "kind": "extends",
                "parent_file": "app/base.py",
            },
        ]


def test_heritage_entries_do_not_carry_the_score_they_were_ranked_on() -> None:
    """The rank is internal, and the entry shape is unchanged by this phase.

    A first cut put ``confidence`` on the returned dicts and justified it as
    "the caller re-ranks these" — the caller (``assemble_module_page``) ranks
    by the *file's* PageRank and never reads it, and nothing else in
    ``packages/`` does either. Pinned so the speculative key does not return.
    """
    graph = _graph_with_heritage(2)

    entries = extract_heritage("src/base.py", graph)
    assert entries
    for entry in entries:
        assert set(entry) <= {"child", "parent", "kind", "parent_file", "child_file"}


def test_equal_confidence_is_broken_deterministically_not_by_graph_order() -> None:
    """Same edges, opposite insertion order, same answer.

    ``tests/integration/test_generation_determinism.py`` builds a repo twice
    with the graph reversed for this reason; below the page level it is this
    tiebreak that has to hold.
    """
    pairs = [(f"src/m{i}.py::C{i}", f"C{i}") for i in range(MAX_HERITAGE_ENTRIES + 5)]

    def build(order: list[tuple[str, str]]) -> list[dict]:
        graph = nx.DiGraph()
        graph.add_node(
            "src/base.py::Base",
            node_type="symbol",
            file_path="src/base.py",
            name="Base",
            kind="class",
        )
        for node_id, name in order:
            graph.add_node(
                node_id,
                node_type="symbol",
                file_path=node_id.split("::")[0],
                name=name,
                kind="class",
            )
            graph.add_edge(node_id, "src/base.py::Base", edge_type="extends", confidence=0.9)
        return extract_heritage("src/base.py", graph)

    assert build(pairs) == build(list(reversed(pairs)))


def test_a_file_with_no_symbols_is_still_empty() -> None:
    assert extract_heritage("src/nothing.py", nx.DiGraph()) == []
