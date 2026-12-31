"""Which files nobody edited are judged again when the most used of the repository change."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import networkx as nx
import pytest

from repowise.core.analysis.health import engine
from repowise.core.analysis.health.engine import HealthAnalyzer
from repowise.core.analysis.health.models import Usage
from repowise.core.analysis.health.neighbours import (
    Standing,
    StoredFile,
    StoredSignals,
    _moved_gates,
)
from repowise.core.analysis.health.perf.ranking import UNREACHABLE_BAR, hot_bar, moved_hot_functions
from repowise.core.analysis.health.refactoring.graph_reads import beside_graph
from repowise.core.pipeline.incremental.analysis import _files_of_moved_hot_functions
from repowise.core.pipeline.incremental.persist_index import HEALTH_OWED_STEP, IncrementalPersist
from repowise.core.pipeline.parse_pool import ParseWorkerCrashError
from repowise.core.pipeline.step_runner import run_steps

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
    assert _files_of_moved_hot_functions(Usage({}, now), now, signals) == set()


def _one_file(tmp_path: Path) -> HealthAnalyzer:
    path = tmp_path / "a.py"
    path.write_text("def f():\n    return 1\n", encoding="utf-8")
    info = SimpleNamespace(path="a.py", abs_path=str(path), language="python", is_test=False)
    graph = nx.MultiDiGraph()
    graph.add_node("a.py", node_type="file")
    graph.add_node("b.py", node_type="file")
    graph.add_edge("b.py", "a.py", edge_type="imports")
    graph.add_edge("b.py::g", "a.py::f", edge_type="calls", resolution_origin="same_file")
    parsed = SimpleNamespace(file_info=info, symbols=[], imports=[])
    return HealthAnalyzer(graph, parsed_files=[parsed])


@pytest.mark.parametrize(
    ("error", "read"),
    [
        (None, True),
        (OSError("in use"), False),
        (ParseWorkerCrashError("killed"), False),
        (RecursionError("too deep"), True),
    ],
    ids=["read", "in-use", "worker-killed", "fails-every-time"],
)
def test_a_pass_owes_the_files_another_run_can_read(tmp_path, monkeypatch, error, read) -> None:
    if error is not None:

        def fails(*_args):
            raise error

        monkeypatch.setattr(engine, "_walk_request", fails)
    report = _one_file(tmp_path).analyze()
    assert report.incomplete == (frozenset() if read else {"a.py"})
    usage = Usage({"a.py": 1}, {"a.py::f": 1}, {}, beside_graph({}, None))
    assert report.usage == (usage if read else None)


def test_a_pass_that_could_not_look_for_clones_is_incomplete(tmp_path, monkeypatch) -> None:
    def fails(*_args, **_kwargs):
        raise MemoryError

    monkeypatch.setattr(engine, "detect_clones", fails)
    assert _one_file(tmp_path).analyze().incomplete == {"clone detection"}


def test_a_file_that_is_gone_when_the_pass_reads_it_is_owed(tmp_path) -> None:
    analyzer = _one_file(tmp_path)
    (tmp_path / "a.py").unlink()
    assert analyzer.analyze().incomplete == {"a.py"}


@pytest.mark.parametrize(
    ("ctx", "owed"),
    [
        ({"partial_health_report": SimpleNamespace(incomplete=frozenset())}, []),
        ({"partial_health_report": None}, []),
        ({"partial_health_report": None, "health_failed": True}, ["Health analysis"]),
        ({"partial_health_report": SimpleNamespace(incomplete={"a.py"})}, ["Health analysis"]),
    ],
    ids=["complete", "not-asked-for", "raised", "a-file-unread"],
)
async def test_an_incomplete_pass_leaves_its_range_to_the_next_update(ctx, owed) -> None:
    run = IncrementalPersist(
        repo_path=".", graph_builder=None, git_meta_map={}, failed_steps=[], degraded=[], **ctx
    )
    await run_steps(run, [HEALTH_OWED_STEP])
    assert run.failed_steps == owed
    assert len(run.degraded) == len(owed)
