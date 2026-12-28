"""Dispatch edges read ``modifiers``, which no graph row holds: an update takes them from the parse."""

from __future__ import annotations

import pickle
from pathlib import Path

import pytest

from repowise.core.ingestion import GraphBuilder
from repowise.core.ingestion.dispatch_edges import overridden_members
from repowise.core.pipeline.incremental import build_repo_graph
from tests.unit._graph_parity import PatchedRepo, parse_in_process, write_files

_FILES = {
    "csharp": {
        "Base.cs": (
            "class Base {\n  public virtual int Get() { return 1; }\n"
            "  public int Plain() { return 1; }\n}\n"
        ),
        "Sub.cs": (
            "class Sub : Base {\n  public override int Get() { return 2; }\n"
            "  public int Plain() { return 2; }\n}\n"
        ),
        "Main.cs": "class Host {\n  int Go(Base b) { return b.Get(); }\n}\n",
    },
    "java": {
        "Base.java": (
            "class Base {\n  int get() { return 1; }\n  final int plain() { return 1; }\n"
            "  static int shared() { return 1; }\n}\n"
        ),
        "Sub.java": (
            "class Sub extends Base {\n  @Override int get() { return 2; }\n"
            "  static int shared() { return 2; }\n}\n"
        ),
        "Main.java": "class Host {\n  int go(Base b) { return b.get(); }\n}\n",
    },
}
_LANGUAGES = pytest.mark.parametrize("language", _FILES)


@pytest.fixture(autouse=True)
def _no_parse_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    parse_in_process(monkeypatch)


def _dispatch(repo: PatchedRepo) -> set[tuple[str, str]]:
    return {
        (key[0].partition("::")[2], key[1].partition("::")[2])
        for key, attrs in repo.full[1].items()
        if dict(attrs)["edge_type"] == "dispatches_to"
    }


def _file(files: dict[str, str], stem: str) -> str:
    return next(path for path in files if path.startswith(stem))


@_LANGUAGES
@pytest.mark.parametrize("stem", ["Sub", "Main"], ids=["the subtype's file", "a third file"])
@pytest.mark.parametrize("stored", [False, True], ids=["seed as built", "seed as stored"])
def test_an_update_keeps_the_dispatch_of_a_full_build(
    tmp_path: Path, language: str, stem: str, stored: bool
) -> None:
    files = _FILES[language]
    path = _file(files, stem)
    repo = PatchedRepo(tmp_path, files)
    before = _dispatch(repo)
    assert {(a.lower(), b.lower()) for a, b in before} == {("base::get", "sub::get")}
    if stored:
        seed = pickle.loads(repo._seed)
        for _node, attrs in seed["nodes"]:
            attrs.pop("modifiers", None)
        repo._seed = pickle.dumps(seed)
    edited = files[path].replace("return ", "return 0 + ")
    plan, wrong, _moved = repo.update({**files, path: edited})
    assert plan.eligible
    assert not wrong
    assert _dispatch(repo) == before


def test_an_override_that_becomes_new_loses_its_edge(tmp_path: Path) -> None:
    files = _FILES["csharp"]
    repo = PatchedRepo(tmp_path, files)
    hidden = files["Sub.cs"].replace("override int Get", "new int Get")
    _plan, wrong, _moved = repo.update({**files, "Sub.cs": hidden})
    assert not wrong
    assert not _dispatch(repo)
    _plan, wrong, _moved = repo.update(files)
    assert not wrong
    assert _dispatch(repo) == {("Base::Get", "Sub::Get")}


@_LANGUAGES
def test_a_graph_read_from_its_rows_finds_the_same_base_methods(
    tmp_path: Path, language: str
) -> None:
    write_files(tmp_path, _FILES[language])
    built = build_repo_graph(tmp_path, [], collect_sources=True)[2]
    graph = built.graph()
    nodes = [
        {"node_id": node, **{k: v for k, v in attrs.items() if k != "modifiers"}}
        for node, attrs in graph.nodes(data=True)
    ]
    edges = [
        {"source_node_id": u, "target_node_id": v, **attrs}
        for u, v, attrs in graph.edges(data=True)
    ]
    read = GraphBuilder.from_persisted(nodes, edges, repo_path=tmp_path)
    read.restore_parse_only_attrs(built._parsed_files.values())
    members = [node for node, attrs in graph.nodes(data=True) if attrs.get("kind") == "method"]
    assert {m: overridden_members(read.graph(), m) for m in members} == {
        m: overridden_members(graph, m) for m in members
    }
    assert any(overridden_members(graph, m) for m in members)


def test_a_subtype_that_lists_the_interface_again_answers_for_it(tmp_path: Path) -> None:
    files = {
        "IGet.cs": "interface IGet {\n  int Get();\n}\n",
        "Base.cs": "class Base : IGet {\n  public int Get() { return 1; }\n}\n",
        "Sub.cs": "class Sub : Base {\n  public new int Get() { return 2; }\n}\n",
    }
    repo = PatchedRepo(tmp_path, files)
    runs = ("IGet::Get", "Base::Get")
    assert _dispatch(repo) == {runs}
    listed = {**files, "Sub.cs": files["Sub.cs"].replace(": Base", ": Base, IGet")}
    for version, expected in ((listed, {runs, ("IGet::Get", "Sub::Get")}), (files, {runs})):
        _plan, wrong, _moved = repo.update(version)
        assert not wrong
        assert _dispatch(repo) == expected


def test_an_update_past_the_implementation_limit_keeps_the_edges_of_a_full_build(
    tmp_path: Path,
) -> None:
    subs = [f"Sub{n}" for n in range(50)]
    text = "class {0} extends Base {{\n  @Override int get() {{ return 2; }}\n}}\n"
    files = {
        "Base.java": "class Base {\n  int get() { return 1; }\n}\n",
        "Subs.java": "".join(text.format(sub) for sub in subs),
    }
    repo = PatchedRepo(tmp_path, files)
    every = {("Base::get", f"{sub}::get") for sub in subs}
    assert _dispatch(repo) == every
    # One more, and the base is too broad: none of its edges stay, old ones included.
    for version, expected in (({**files, "More.java": text.format("More")}, set()), (files, every)):
        _plan, wrong, _moved = repo.update(version)
        assert not wrong
        assert _dispatch(repo) == expected
