"""Which files nobody edited are judged again when the most used of the repository change."""

from __future__ import annotations

from types import SimpleNamespace

import networkx as nx
import pytest

from repowise.core.analysis.health.engine import HealthAnalyzer, repo_dependents_p80
from repowise.core.analysis.health.neighbours import (
    Standing,
    StoredFile,
    StoredSignals,
    _moved_gates,
)
from repowise.core.analysis.health.perf.ranking import UNREACHABLE_BAR, hot_bar, moved_hot_functions
from repowise.core.ingestion.cohesion import SAME_PACKAGE_HINT
from repowise.core.pipeline.incremental.analysis import _files_of_moved_hot_functions
from repowise.core.pipeline.incremental.stored_usage import StoredUsage

_PATH = "src/a.py"
_BRAIN = {"dependents_count": 5, "centrality_floor": 4, "ccn": 20}


def _standing(users: int, p80: int | None, **git) -> Standing:
    return Standing({_PATH: users}, p80, {_PATH: git})


def _moved(now: Standing, was: Standing | None, **gated) -> set[str]:
    file = SimpleNamespace(file_info=SimpleNamespace(path=_PATH, language="python"))
    stored = StoredFile(True, gated={marker: (details,) for marker, details in gated.items()})
    return set(_moved_gates(now, StoredSignals({_PATH: stored}, standing=was), file, stored))


@pytest.mark.parametrize(
    ("now", "moved"),
    [
        pytest.param((5, 4), False, id="as stored"),
        pytest.param((5, 6), True, id="the bar passed it"),
        pytest.param((3, 4), True, id="it fell under the bar"),
        pytest.param((5, 5), True, id="above another bar"),
        pytest.param((6, 4), True, id="above the bar with one user more"),
    ],
)
def test_a_stored_finding_is_judged_by_what_it_says(now: tuple[int, int], moved: bool) -> None:
    assert _moved(_standing(*now), _standing(*now), brain_method=_BRAIN) == (
        {"brain_method"} if moved else set()
    )


@pytest.mark.parametrize(
    ("was", "moved"),
    [
        pytest.param(_standing(5, 4), False, id="the gate was open and the file had nothing to say"),
        pytest.param(_standing(5, 6), True, id="the bar came down to it"),
        pytest.param(_standing(3, 4), True, id="it rose to the bar"),
        pytest.param(None, True, id="where it stood is not known"),
    ],
)
def test_a_file_without_a_finding_is_judged_when_its_gate_opens(
    was: Standing | None, moved: bool
) -> None:
    assert _moved(_standing(5, 4), was) == ({"brain_method"} if moved else set())


def test_an_untested_hotspot_is_judged_by_its_rank_and_its_recent_commits() -> None:
    said = {"dependents_count": 5, "commit_count_90d": 7}
    hot = _standing(5, 6, is_hotspot=True, commit_count_90d=7)
    cold = _standing(5, 6, is_hotspot=False, commit_count_90d=7)
    aged = _standing(5, 6, is_hotspot=True, commit_count_90d=6)
    assert _moved(hot, hot, untested_hotspot=said) == set()
    assert _moved(cold, hot, untested_hotspot=said) == {"untested_hotspot"}
    assert _moved(aged, hot, untested_hotspot=said) == {"untested_hotspot"}
    assert _moved(hot, cold) == {"untested_hotspot"}


def test_the_hot_functions_that_moved() -> None:
    was = {"a.py::f": 3, "b.py::g": 2, "c.py::h": 1, **{f"d.py::{i}": 1 for i in range(6)}}
    assert hot_bar(was) == 2
    assert hot_bar({}) == UNREACHABLE_BAR
    assert moved_hot_functions(was, was) == set()
    # One caller more takes h over the bar. One less of a function under it says nothing.
    assert moved_hot_functions(was, {**was, "c.py::h": 2, "d.py::0": 0}) == {"c.py::h"}
    # Five new hot functions raise the bar past g, which nobody edited.
    new = {f"n.py::{i}": 3 for i in range(5)}
    assert hot_bar({**was, **new}) == 3
    assert moved_hot_functions(was, {**was, **new}) == {*new, "b.py::g"}


def test_without_the_stored_graph_every_hot_function_and_every_finding_is_judged() -> None:
    signals = {"old.py": StoredFile(True, ranked=True), "other.py": StoredFile(True)}
    now = {"a.py::f": 3, "b.py::g": 1, "c.py::h": 1, "d.py::i": 1, "e.py::j": 1}
    assert _files_of_moved_hot_functions(None, now, signals) == {"a.py", "old.py"}
    assert _files_of_moved_hot_functions(StoredUsage({}, now), now, signals) == set()


def test_the_stored_usage_is_counted_as_the_analysis_counts_it() -> None:
    """Same graph on both sides, so any difference would judge files again on every update."""
    edges = [
        ("a.py", "b.py", {"edge_type": "imports"}),
        ("a.py", "b.py", {"edge_type": "type_use"}),
        ("c.py", "b.py", {"edge_type": "imports"}),
        ("c.py", "unparsed.py", {"edge_type": "imports"}),
        ("a.py", "c.py", {"edge_type": "co_changes"}),
        ("a.py", "external:os", {"edge_type": "imports"}),
        ("x.go", "y.go", {"edge_type": "imports", "hint_source": SAME_PACKAGE_HINT}),
        ("a.py::f", "b.py::g", {"edge_type": "calls", "resolution_origin": "same_file"}),
        ("a.py::f", "b.py::g", {"edge_type": "calls", "resolution_origin": "same_file"}),
        ("c.py::h", "b.py::g", {"edge_type": "calls", "resolution_origin": "global_unique"}),
        ("b.py::g", "b.py::g", {"edge_type": "calls"}),
    ]
    graph = nx.MultiDiGraph()
    for path in ("a.py", "b.py", "c.py", "unparsed.py", "x.go", "y.go"):
        graph.add_node(path, node_type="file")
    graph.add_node("external:os", node_type="external", language="external")
    graph.add_edges_from((u, v, dict(attrs)) for u, v, attrs in edges)
    files = [
        SimpleNamespace(file_info=SimpleNamespace(path=path, abs_path=path))
        for path in ("a.py", "b.py", "c.py", "x.go", "y.go")
    ]
    builder = SimpleNamespace(graph=lambda: graph, previous_seed_edges={"edges": edges})

    usage = StoredUsage.of(builder, {pf.file_info.path for pf in files})
    analyzer = HealthAnalyzer(graph, parsed_files=files)

    now = {path: n for path, n in analyzer.file_dependents().items() if n}
    assert dict(usage.dependents) == now == {"b.py": 2}
    assert repo_dependents_p80(usage.dependents) == 2
    assert dict(usage.callers) == analyzer._execution_graph().in_degree == {"b.py::g": 1}
    assert StoredUsage.of(SimpleNamespace(previous_seed_edges=None), set()) is None
