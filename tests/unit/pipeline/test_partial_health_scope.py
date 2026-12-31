"""The update's health pass scopes its work to what it keeps.

The performance closure adds files whose call paths reach a changed sink. Only
their performance findings survive the filter in ``run_partial_analysis``, so
running every other detector on them, and re-splicing their clone windows,
was work whose output was discarded: on a central hugo helper the closure ran
to 249 files and cost two thirds of the health pass.
"""

from __future__ import annotations

import pytest

from repowise.core.analysis.health.biomarkers import registered_biomarkers
from repowise.core.analysis.health.scoring import dimensions_for
from repowise.core.pipeline.incremental import _performance_only_config


def test_closure_files_keep_only_the_performance_detectors() -> None:
    config = _performance_only_config(None, {"pkg/caller.py"})

    disabled = config["per_file_disabled"]["pkg/caller.py"]
    names = {b.name for b in registered_biomarkers()}
    assert disabled == {n for n in names if "performance" not in dimensions_for(n)}
    assert all("performance" in dimensions_for(n) for n in names - disabled)
    assert "io_in_loop" not in disabled
    assert "dry_violation" in disabled


def test_an_empty_closure_leaves_the_config_alone() -> None:
    assert _performance_only_config(None, set()) is None
    cfg = {"disabled_biomarkers": ["dry_violation"]}
    assert _performance_only_config(cfg, set()) is cfg


def test_existing_per_file_rules_are_kept_and_widened() -> None:
    cfg = {"per_file_disabled": {"pkg/caller.py": {"io_in_loop"}, "pkg/other.py": {"god_class"}}}

    out = _performance_only_config(cfg, {"pkg/caller.py"})

    assert "io_in_loop" in out["per_file_disabled"]["pkg/caller.py"]
    assert "dry_violation" in out["per_file_disabled"]["pkg/caller.py"]
    assert out["per_file_disabled"]["pkg/other.py"] == {"god_class"}
    # The caller's dict is not mutated.
    assert cfg["per_file_disabled"]["pkg/caller.py"] == {"io_in_loop"}


def test_duplication_is_narrowed_to_the_changed_files(monkeypatch, tmp_path) -> None:
    """The clone detector sees the changed files, not the closure."""
    import networkx as nx

    from repowise.core.analysis.health import engine as engine_mod
    from repowise.core.analysis.health.duplication import DuplicationReport

    seen: dict = {}

    def fake_detect_clones(parsed_files, git_meta_map, **kwargs):
        seen["changed_files"] = kwargs.get("changed_files")
        return DuplicationReport()

    monkeypatch.setattr(engine_mod, "detect_clones", fake_detect_clones)
    analyzer = engine_mod.HealthAnalyzer(nx.DiGraph(), git_meta_map={}, parsed_files=[])
    analyzer.analyze(None, changed_files={"a.py", "b.py"}, duplication_files={"a.py"})
    assert seen["changed_files"] == {"a.py"}
    analyzer.analyze(None, changed_files={"a.py", "b.py"})
    assert seen["changed_files"] == {"a.py", "b.py"}


def test_empty_splice_set_skips_the_clone_detector(monkeypatch) -> None:
    import networkx as nx

    from repowise.core.analysis.health import engine as engine_mod

    def fail(*_args, **_kwargs):
        raise AssertionError("detect_clones ran with nothing to splice")

    monkeypatch.setattr(engine_mod, "detect_clones", fail)
    analyzer = engine_mod.HealthAnalyzer(nx.DiGraph(), git_meta_map={}, parsed_files=[])
    analyzer.analyze(None, changed_files={"README.md"}, duplication_files=set())


def test_prose_changes_are_not_spliced_and_dead_code_can_be_skipped(monkeypatch) -> None:
    from types import SimpleNamespace

    import networkx as nx

    from repowise.core.analysis.health import engine as engine_mod
    from repowise.core.pipeline.incremental import analysis

    seen: dict = {}

    class FakeAnalyzer:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def analyze(self, config=None, **kwargs):
            seen["duplication_files"] = kwargs.get("duplication_files")
            return engine_mod.HealthReport(repo_id="", analyzed_at=None)

    monkeypatch.setattr("repowise.core.analysis.health.HealthAnalyzer", FakeAnalyzer)
    parsed = [
        SimpleNamespace(file_info=SimpleNamespace(path=p, abs_path=p, language=lang))
        for p, lang in (("a.py", "python"), ("README.md", "markdown"))
    ]
    diffs = [SimpleNamespace(path=p, status="modified") for p in ("a.py", "README.md")]
    builder = SimpleNamespace(graph=lambda: nx.DiGraph(), community_detection=lambda: {})
    monkeypatch.setattr(
        "repowise.core.analysis.communities.file_community_labels", lambda _b: {}
    )

    health, dead = analysis.run_partial_analysis(
        ".", builder, {}, parsed, diffs, dead_code=False
    )

    assert seen["duplication_files"] == {"a.py"}
    assert health is not None
    assert dead is None


@pytest.mark.parametrize("short", [False, True])
def test_a_short_graph_counts_no_users(monkeypatch, short) -> None:
    from types import SimpleNamespace

    import networkx as nx

    from repowise.core.analysis.health.engine import HealthReport
    from repowise.core.analysis.health.models import Usage
    from repowise.core.pipeline.incremental import analysis
    from repowise.core.pipeline.incremental.changes import SHORT_GRAPH, GraphDelta, Unknown

    usage = Usage({"b.py": 1}, {})

    class FakeAnalyzer:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def analyze(self, config=None, **kwargs):
            return HealthReport(repo_id="", analyzed_at=None, usage=usage)

    monkeypatch.setattr("repowise.core.analysis.health.HealthAnalyzer", FakeAnalyzer)
    info = SimpleNamespace(path="a.py", abs_path="a.py", language="python", is_test=False)
    builder = SimpleNamespace(
        graph=lambda: nx.DiGraph(),
        community_detection=lambda: {},
        graph_delta=Unknown(SHORT_GRAPH) if short else GraphDelta(),
    )
    monkeypatch.setattr("repowise.core.analysis.communities.file_community_labels", lambda _b: {})

    health, _ = analysis.run_partial_analysis(
        ".", builder, {}, [SimpleNamespace(file_info=info)],
        [SimpleNamespace(path="a.py", status="modified")], dead_code=False,
    )  # fmt: skip

    assert health.usage == (None if short else usage)


def test_a_report_that_could_not_be_prepared_is_no_report(monkeypatch) -> None:
    """Its caller takes a report for a pass that finished."""
    from types import SimpleNamespace

    import networkx as nx

    from repowise.core.pipeline.incremental import analysis

    class FakeAnalyzer:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def analyze(self, config=None, **kwargs):
            return SimpleNamespace(metrics=None)

    monkeypatch.setattr("repowise.core.analysis.health.HealthAnalyzer", FakeAnalyzer)
    parsed = [SimpleNamespace(file_info=SimpleNamespace(path="a.py", language="python"))]
    diffs = [SimpleNamespace(path="a.py", status="modified")]
    builder = SimpleNamespace(graph=lambda: nx.DiGraph(), community_detection=lambda: {})
    monkeypatch.setattr("repowise.core.analysis.communities.file_community_labels", lambda _b: {})

    health, _ = analysis.run_partial_analysis(".", builder, {}, parsed, diffs, dead_code=False)

    assert health is None


def test_the_walk_reaches_the_sinks_of_every_rescored_loop_owner(monkeypatch) -> None:
    """A rescored loop owner keeps a cross-function finding whose sink is off the closure.

    django: an edit pulled ``BaseDatabaseIntrospection.sequence_list`` into the
    closure through one callee, while the sink its loop reaches sat behind
    another (``get_sequences`` dispatching to the Oracle backend). The pass did
    not walk the sink file, so the owner's stored finding was replaced by none
    and the update kept 37 performance plans where a full index keeps 38.
    """
    from types import SimpleNamespace

    import networkx as nx

    from repowise.core.analysis.health import engine as engine_mod
    from repowise.core.analysis.health.models import HealthFindingData, Severity
    from repowise.core.pipeline.incremental import analysis

    graph = nx.DiGraph()
    for path, name in (
        ("changed.py", "helper"),
        ("owner.py", "loop"),
        ("mid.py", "fetch"),
        ("sink.py", "query"),
    ):
        sid = f"{path}::{name}"
        graph.add_node(
            sid, node_type="symbol", file_path=path, name=name, start_line=1, end_line=10
        )
        graph.add_edge(path, sid, edge_type="defines")
    # The owner reaches the edit through one call and its sink through another.
    graph.add_edge("owner.py::loop", "changed.py::helper", edge_type="calls", confidence=0.9)
    graph.add_edge("owner.py::loop", "mid.py::fetch", edge_type="calls", confidence=0.9)
    graph.add_edge("mid.py::fetch", "sink.py::query", edge_type="calls", confidence=0.9)

    def finding(path: str) -> HealthFindingData:
        return HealthFindingData(
            biomarker_type="io_in_loop",
            severity=Severity.MEDIUM,
            file_path=path,
            function_name="f",
            line_start=1,
            line_end=1,
            details={},
            health_impact=0.0,
            dimension="performance",
        )

    seen: dict = {}

    class FakeAnalyzer:
        def __init__(self, *_args, execution_graph, **_kwargs) -> None:
            seen["index"] = execution_graph

        def analyze(self, config=None, **kwargs):
            seen["walked"] = set(kwargs["changed_files"])
            seen["config"] = config
            return engine_mod.HealthReport(
                repo_id="",
                analyzed_at=None,
                findings=[finding("owner.py"), finding("sink.py")],
                function_facts=[{"symbol_id": f"{p}::f"} for p in paths],
            )

    monkeypatch.setattr("repowise.core.analysis.health.HealthAnalyzer", FakeAnalyzer)
    monkeypatch.setattr("repowise.core.analysis.communities.file_community_labels", lambda _b: {})
    paths = ("changed.py", "owner.py", "mid.py", "sink.py")
    parsed = [
        SimpleNamespace(file_info=SimpleNamespace(path=p, abs_path=p, language="python"))
        for p in paths
    ]
    builder = SimpleNamespace(graph=lambda: graph, community_detection=lambda: {})

    health, _dead = analysis.run_partial_analysis(
        ".",
        builder,
        {},
        parsed,
        [SimpleNamespace(path="changed.py", status="modified")],
        stored_model_reads={},
        dead_code=False,
    )

    assert seen["walked"] == set(paths)
    # The analyzer gets the index the closure was walked over instead of building its own.
    assert seen["index"].forward["owner.py::loop"] == ("changed.py::helper", "mid.py::fetch")
    # Owner and sink files run only the performance detectors.
    assert {"owner.py", "mid.py", "sink.py"} <= set(seen["config"]["per_file_disabled"])
    # Only the closure is re-scored: the sink file is read, its rows are kept.
    assert health.performance_authoritative_paths == {"changed.py", "owner.py"}
    assert [f.file_path for f in health.findings] == ["owner.py"]
    # Facts only for the re-scored files: the writer replaces no others.
    assert [r["symbol_id"] for r in health.function_facts] == ["changed.py::f", "owner.py::f"]
