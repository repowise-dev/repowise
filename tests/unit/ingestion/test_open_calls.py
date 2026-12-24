"""Every call ends as an edge, as a call into a package, or as an open call."""

from __future__ import annotations

from pathlib import Path

import networkx as nx
import pytest

from repowise.core.ingestion.call_resolver import CallResolver
from repowise.core.ingestion.open_calls import (
    OPEN_CALLS_ATTR,
    OpenCall,
    OpenCallLog,
    OpenCalls,
    stamp_open_calls,
)
from repowise.core.ingestion.resolution_basis import GUESSED_ORIGINS
from repowise.core.ingestion.resolution_containment import STRICT_ENV
from repowise.core.ingestion.symbol_identity import file_of_symbol
from repowise.core.ingestion.type_engine.engine import TypeEngine
from repowise.core.pipeline.incremental import build_repo_graph
from tests.unit._graph_edits import LANGUAGES
from tests.unit._graph_parity import PatchedRepo, parse_in_process, write_files
from tests.unit._open_calls import open_calls


@pytest.fixture(autouse=True)
def _no_parse_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    parse_in_process(monkeypatch)


def _built(root: Path, files: dict[str, str]):
    write_files(root, files)
    return build_repo_graph(root, [], collect_sources=True)[2]


def _named(graph) -> dict[str, tuple]:
    return {call.name: (call.reason, call.closed) for call in open_calls(graph)}


@pytest.mark.parametrize("name", LANGUAGES)
def test_no_call_is_lost(name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Read by line off the finished graph, so an edge dropped after it was resolved counts."""
    noted, add = set(), OpenCallLog.add

    def noting(self, name, caller, line, why):
        noted.add((name, caller, line))
        add(self, name, caller, line, why)

    monkeypatch.setattr(OpenCallLog, "add", noting)
    # An engine may know that a call leaves the repo, and not which package it runs.
    gone, undecided = set(), TypeEngine.undecided

    def asking(self, path, call):
        why = undecided(self, path, call)
        if why is None and not self._answer(path, call).symbols:
            gone.add((path, call.line))
        return why

    monkeypatch.setattr(TypeEngine, "undecided", asking)
    builder = _built(tmp_path, dict(LANGUAGES[name].files))
    graph = builder.graph()
    proven, guessed = set(), set()
    for caller, _, data in graph.edges(data=True):
        lines = guessed if data.get("resolution_origin") in GUESSED_ORIGINS else proven
        lines |= {(file_of_symbol(caller), line) for line in data.get("call_lines", ())}
    outside = {
        (path, site.line) for path, sites in builder.external_call_sites.items() for site in sites
    }
    kept = {(c.name, c.caller) for c in open_calls(graph)}
    left = {(file_of_symbol(at), line) for name, at, line in noted if (name, at) in kept}
    written = {
        (path, call.line) for path, parsed in builder._parsed_files.items() for call in parsed.calls
    }
    assert written
    assert written - proven - outside - left - gone == set()
    assert guessed <= left


def test_a_refused_overload_runs_one_of_its_members_and_nothing_else(tmp_path: Path) -> None:
    text = (
        "public class {0} {{\n  public void Run(int n) {{ }}\n  public void Run(string s) {{ }}\n"
        "  public void {1}() {{ Run(Vendor.Value()); }}\n}}\n"
    )
    files = {
        "A.cs": text.format("A", "Go"),
        # An unread base may have a third Run.
        "B.cs": text.format("B : Vendor.Base", "Go"),
        # So may one of the library, whose name alone says nothing.
        "C.cs": text.format("C : IList<int>", "Go"),
    }
    graph = _built(tmp_path, files).graph()
    calls = {file_of_symbol(c.caller): c for c in open_calls(graph) if c.name == "Run"}
    assert calls["A.cs"].closed and len(calls["A.cs"].candidates) == 2
    assert not calls["B.cs"].closed and not calls["C.cs"].closed


def test_a_guess_is_open_where_a_proven_call_shares_its_edge(tmp_path: Path) -> None:
    files = {
        "util.js": "export function onlyHere() {}\n",
        "app.js": (
            'import { onlyHere } from "./util.js";\n'
            "export function go(box) {\n  onlyHere();\n  box.onlyHere();\n}\n"
        ),
    }
    graph = _built(tmp_path, files).graph()
    edge = graph["app.js::go"]["util.js::onlyHere"]
    assert edge["resolution_origin"] not in GUESSED_ORIGINS
    assert [(c.name, c.line) for c in open_calls(graph)] == [("onlyHere", 4)]


def test_a_renamed_import_is_open_under_the_name_of_its_declaration(tmp_path: Path) -> None:
    files = {
        "app.ts": 'import { save as store } from "./gone";\nexport function go() {\n  store();\n}\n',
        "util.ts": "export function save() {}\n",
    }
    graph = _built(tmp_path, files).graph()
    assert [call.name for call in open_calls(graph)] == ["save"]


def test_only_a_caller_that_ignores_case_reaches_a_name_in_another_case() -> None:
    graph = nx.DiGraph()
    graph.add_node("Page.vb", node_type="file", language="vbnet")
    graph.add_node("Page.cs", node_type="file", language="csharp")
    graph.add_node("Store.cs::Store::Save", language="csharp", name="Save")
    for path in ("Page.vb", "Page.cs"):
        call = OpenCall("save", f"{path}::Load", 3, "receiver")
        stamp_open_calls(graph, path, [call])
    found = OpenCalls(graph).reaching("Store.cs::Store::Save")
    assert [call.caller for call in found] == ["Page.vb::Load"]


@pytest.mark.parametrize("caller", ["swift", "objectivec"])
def test_a_call_into_a_kotlin_framework_reaches_it_and_never_the_reverse(caller: str) -> None:
    graph = nx.DiGraph()
    for path, language in (("App", caller), ("Clock", "kotlin")):
        graph.add_node(path, node_type="file", language=language)
        graph.add_node(f"{path}::tick", language=language, name="tick")
        stamp_open_calls(graph, path, [OpenCall("tick", f"{path}::run", 3, "receiver")])
    calls = OpenCalls(graph)
    assert [call.caller for call in calls.reaching("Clock::tick")] == ["App::run", "Clock::run"]
    assert [call.caller for call in calls.reaching("App::tick")] == ["App::run"]


def test_an_override_is_reached_by_a_call_that_names_its_base(tmp_path: Path) -> None:
    files = {
        "A.cs": (
            "public class Base {\n  public virtual void Run(int n) { }\n"
            "  public virtual void Run(string s) { }\n"
            "  public void Go() { Run(Vendor.Value()); }\n}\n"
            "public class Child : Base {\n  public override void Run(int n) { }\n}\n"
            "public class Other {\n  public void Run(int n) { }\n}\n"
        )
    }
    graph = _built(tmp_path, files).graph()
    reader = OpenCalls(graph)
    assert [c.caller for c in reader.reaching("A.cs::Child::Run")] == ["A.cs::Base::Go"]
    assert reader.reaching("A.cs::Other::Run") == ()


def test_a_file_whose_calls_could_not_be_resolved_is_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(STRICT_ENV, raising=False)
    resolve = CallResolver.resolve_file

    def failing(self, path, *args, **kwargs):
        if path == "bad.py":
            raise RuntimeError("boom")
        return resolve(self, path, *args, **kwargs)

    monkeypatch.setattr(CallResolver, "resolve_file", failing)
    files = {
        "bad.py": "def a():\n    b()\n",
        "good.py": "def c():\n    pass\n",
        "notes.md": "# x\n",
    }
    graph = _built(tmp_path, files).graph()
    # A file without calls was read, and one of prose has none.
    assert OpenCalls(graph).unread_files == {"bad.py"}


def test_the_exported_graph_leaves_the_record_out(tmp_path: Path) -> None:
    builder = _built(tmp_path, {"a.py": "def a(x):\n    x.b()\n\ndef b():\n    pass\n"})
    assert open_calls(builder.graph())
    assert not any(OPEN_CALLS_ATTR in node for node in builder.to_json()["nodes"])
    assert open_calls(builder.graph()), "the graph itself keeps it"


_REPO = {
    "app.py": "def go(box):\n    box.load()\n    box.other()\n\ndef stay(box):\n    box.stay()\n",
    "a.py": "class A:\n    def load(self):\n        return 1\n\n    def stay(self):\n        return 2\n",
    "z.py": "def nothing():\n    return 0\n",
}


@pytest.mark.parametrize(
    "edit",
    [
        {"app.py": "def go(box):\n    return box\n"},
        {"b.py": "class B:\n    def load(self):\n        return 3\n"},
        {"a.py": "class A:\n    def stay(self):\n        return 2\n"},
        {"a.py": None},
        {"app.py": None},
    ],
    ids=["last call removed", "name added", "name removed", "target deleted", "caller deleted"],
)
def test_an_update_leaves_the_record_of_a_full_build(
    tmp_path: Path, edit: dict[str, str | None]
) -> None:
    repo = PatchedRepo(tmp_path, _REPO)
    # ``PatchedRepo`` compares every attribute of every node.
    _, wrong, _ = repo.update({p: t for p, t in {**_REPO, **edit}.items() if t is not None})
    assert not wrong, "\n".join(wrong)
