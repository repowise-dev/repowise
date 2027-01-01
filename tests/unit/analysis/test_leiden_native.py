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
import tomllib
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


def test_graph_and_embedding_extras_on_all_supported_pythons() -> None:
    with (Path(__file__).resolve().parents[3] / "pyproject.toml").open("rb") as project:
        extras = tomllib.load(project)["project"]["optional-dependencies"]
    assert extras["graph-extra"] == ["graspologic-native>=1.3.1,<2"]
    assert extras["local-embed"] == ["fastembed>=0.7,<1"]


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


def _communities(partition: dict) -> list[list]:
    groups: dict[int, list] = {}
    for node, community in partition.items():
        groups.setdefault(community, []).append(node)
    return sorted(sorted(nodes) for nodes in groups.values())


@needs_native
def test_les_miserables_partition() -> None:
    partition = leiden_partition(_graphs()[1], seed=42)
    assert _communities(partition) == [
        [
            "Anzelma",
            "Babet",
            "Boulatruelle",
            "Brujon",
            "Claquesous",
            "Eponine",
            "Gueulemer",
            "MmeThenardier",
            "Montparnasse",
            "Thenardier",
        ],
        [
            "Bahorel",
            "Bossuet",
            "Child1",
            "Child2",
            "Combeferre",
            "Courfeyrac",
            "Enjolras",
            "Feuilly",
            "Gavroche",
            "Grantaire",
            "Joly",
            "Jondrette",
            "Mabeuf",
            "MmeBurgon",
            "MmeHucheloup",
            "MotherPlutarch",
            "Prouvaire",
        ],
        [
            "Bamatabois",
            "Brevet",
            "Champmathieu",
            "Chenildieu",
            "Cochepaille",
            "Judge",
        ],
        [
            "BaronessT",
            "Cosette",
            "Fauchelevent",
            "Gervais",
            "Gillenormand",
            "Gribier",
            "Isabeau",
            "Javert",
            "Labarre",
            "LtGillenormand",
            "Magnon",
            "Marius",
            "MlleGillenormand",
            "MlleVaubois",
            "MmeDeR",
            "MmePontmercy",
            "MotherInnocent",
            "Pontmercy",
            "Scaufflaire",
            "Toussaint",
            "Valjean",
            "Woman1",
            "Woman2",
        ],
        [
            "Blacheville",
            "Dahlia",
            "Fameuil",
            "Fantine",
            "Favourite",
            "Listolier",
            "Marguerite",
            "Perpetue",
            "Simplice",
            "Tholomyes",
            "Zephine",
        ],
        [
            "Champtercier",
            "Count",
            "CountessDeLo",
            "Cravatte",
            "Geborand",
            "MlleBaptistine",
            "MmeMagloire",
            "Myriel",
            "Napoleon",
            "OldMan",
        ],
    ]


@needs_native
def test_partly_weighted_karate_partition() -> None:
    partition = leiden_partition(_graphs()[2], seed=42)
    assert _communities(partition) == [
        [
            0,
            1,
            2,
            3,
            7,
            8,
            9,
            11,
            12,
            13,
            17,
            19,
            21,
            30,
        ],
        [
            4,
            5,
            6,
            10,
            16,
        ],
        [
            14,
            15,
            18,
            20,
            22,
            23,
            26,
            27,
            28,
            29,
            32,
            33,
        ],
        [
            24,
            25,
            31,
        ],
    ]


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
