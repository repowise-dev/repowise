"""Leiden runs on graspologic's native core without importing graspologic.

The full ``graspologic`` package costs tens of seconds to import (umap,
pynndescent, sklearn), and every update that detects communities paid it.
These tests pin the partition to what the graspologic wrapper returns and keep
the heavy package out of the CLI and community-detection import paths.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import networkx as nx
import pytest

from repowise.core.analysis._leiden import _native_edges, leiden_partition

_HAS_NATIVE = importlib.util.find_spec("graspologic_native") is not None

needs_native = pytest.mark.skipif(not _HAS_NATIVE, reason="graph-extra not installed")

_SRC_DIRS = [
    str(Path(__file__).resolve().parents[3] / "packages" / pkg / "src")
    for pkg in ("cli", "core", "server")
]


def _graphs() -> list[nx.Graph]:
    clustered = nx.connected_caveman_graph(6, 7)
    named = nx.relabel_nodes(clustered, {n: f"pkg{n % 4}/mod_{n}.py" for n in clustered})
    weighted = nx.les_miserables_graph()
    partly_weighted = nx.karate_club_graph()
    for i, (u, v) in enumerate(partly_weighted.edges()):
        if i % 3:
            partly_weighted[u][v]["weight"] = 0.5 + i % 4
        else:
            partly_weighted[u][v].pop("weight", None)
    with_self_loop = nx.Graph(named)
    with_self_loop.add_edge("pkg0/mod_0.py", "pkg0/mod_0.py")
    view = named.subgraph([n for n in named if not n.startswith("pkg3/")])
    return [named, weighted, partly_weighted, with_self_loop, view]


@needs_native
@pytest.mark.parametrize("graph", _graphs())
def test_partition_matches_the_graspologic_wrapper(graph: nx.Graph) -> None:
    partition_module = pytest.importorskip("graspologic.partition")
    expected = partition_module.leiden(graph, random_seed=42)
    assert leiden_partition(graph, seed=42) == expected


def test_directed_graphs_are_rejected() -> None:
    with pytest.raises(ValueError):
        leiden_partition(nx.DiGraph([("a", "b")]), seed=42)


def test_edges_are_encoded_as_strings_with_a_default_weight() -> None:
    graph = nx.Graph()
    graph.add_edge(1, 2, weight=3)
    graph.add_edge(2, (3, 4))
    edges, originals = _native_edges(graph)
    assert sorted(edges) == [("1", "2", 3.0), ("2", "(3, 4)", 1.0)]
    assert originals == {"1": 1, "2": 2, "(3, 4)": (3, 4)}


def test_nodes_with_the_same_str_are_rejected() -> None:
    with pytest.raises(ValueError, match="collision"):
        _native_edges(nx.Graph([(1, "1")]))


@needs_native
def test_colliding_node_names_are_rejected() -> None:
    with pytest.raises(ValueError):
        leiden_partition(nx.Graph([(1, "1"), ("1", "x")]), seed=42)


def test_cli_and_community_detection_do_not_import_graspologic() -> None:
    """A fresh interpreter, since ``sys.modules`` is shared across the test session."""
    probe = (
        "import sys, networkx as nx; "
        "import repowise.cli.main, repowise.cli.commands.update_cmd.command; "
        "from repowise.core.analysis.communities import _partition; "
        "algo = _partition(nx.connected_caveman_graph(3, 4))[1]; "
        f"assert algo == ('leiden' if {_HAS_NATIVE} else 'louvain'), algo; "
        "print(sorted({m.split('.')[0] for m in sys.modules} "
        "& {'graspologic', 'umap', 'pynndescent', 'sklearn'}))"
    )
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(_SRC_DIRS)}
    out = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True, env=env
    )
    assert out.stdout.strip().splitlines()[-1] == "[]"


def test_graph_extra_and_local_embed_have_no_python_313_marker() -> None:
    import tomllib

    pyproject_path = Path(__file__).resolve().parents[3] / "pyproject.toml"
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    extras = data["project"]["optional-dependencies"]
    assert extras["graph-extra"] == ["graspologic-native>=1.2.5,<2"]
    assert extras["local-embed"] == ["fastembed>=0.7,<1"]


def test_leiden_partition_calls_native_and_decodes_node_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    captured: dict[str, object] = {}

    def fake_leiden(*, edges: list[tuple[str, str, float]], seed: int) -> tuple[float, dict[str, int]]:
        captured["edges"] = edges
        captured["seed"] = seed
        return 0.75, {"1": 0, "(2, 3)": 1}

    monkeypatch.setitem(sys.modules, "graspologic_native", SimpleNamespace(leiden=fake_leiden))

    graph = nx.Graph()
    graph.add_edge(1, (2, 3), weight=2.5)
    result = leiden_partition(graph, seed=42)

    assert captured["seed"] == 42
    assert sorted(captured["edges"]) == [("1", "(2, 3)", 2.5)]
    assert result == {1: 0, (2, 3): 1}


def test_fastembed_missing_package_uses_local_embed_extra_on_all_pythons() -> None:
    from repowise.core.providers.embedding.registry import _MISSING_PACKAGE

    assert _MISSING_PACKAGE["fastembed"] == "repowise[local-embed]"
