"""An update of a wiki built from code renders the pages of the files a change links or unlinks."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import networkx as nx
import pytest

from repowise.cli.commands.update_cmd import stale_targets
from repowise.cli.commands.update_cmd.stale_targets import pages_of_moved_links
from repowise.core.ingestion.change_detector import AffectedPages
from repowise.core.persistence import create_engine, create_session_factory, get_session
from repowise.core.persistence.crud import (
    batch_upsert_graph_edges,
    batch_upsert_graph_nodes,
    upsert_repository,
)
from repowise.core.persistence.database import init_db, resolve_db_url
from repowise.core.pipeline.incremental.changes import (
    NO_SNAPSHOT,
    SHORT_GRAPH,
    Unknown,
    compare_graphs,
)

FILES = ("app.py", "lib.py", "other.py", "user.py")


def _graph(*links: tuple[str, str]) -> nx.DiGraph:
    graph = nx.DiGraph()
    for path in FILES:
        graph.add_node(path, node_type="file")
        graph.add_node(f"{path}::f", node_type="symbol", file_path=path)
        graph.add_edge(path, f"{path}::f", edge_type="defines")
    for source, target in links:
        graph.add_edge(source, target, edge_type="imports")
    # ``user.py`` imports the file every test edits.
    graph.add_edge("user.py", "app.py", edge_type="imports")
    graph.add_edge("other.py", "app.py", edge_type="co_changes")
    return graph


def _delta(before: nx.DiGraph, after: nx.DiGraph):
    return compare_graphs(
        after,
        {
            "nodes": [(n, dict(d)) for n, d in before.nodes(data=True)],
            "edges": [(u, v, dict(d)) for u, v, d in before.edges(data=True)],
        },
    )


def _plan(
    before,
    after,
    *,
    repo=Path("."),
    delta=None,
    budget=None,
    docs_mode="deterministic",
    defer=False,
    reparsed=(),
    working_tree=False,
):
    run = SimpleNamespace(
        index_only=True,
        state={"docs_mode": docs_mode},
        repo_path=repo,
        working_tree_only=working_tree,
        graph_builder=SimpleNamespace(
            graph=lambda: after,
            graph_delta=delta or _delta(before, after),
            macro_reparsed_paths=frozenset(reparsed),
        ),
        parsed_files=[SimpleNamespace(file_info=SimpleNamespace(path=p)) for p in FILES],
    )
    opts = SimpleNamespace(defer_docs=defer, cascade_budget=budget)
    diffs = [SimpleNamespace(path="app.py", new_parsed=None)]
    return pages_of_moved_links(run, opts, diffs)


def test_an_edit_that_moves_no_link_plans_only_its_own_page() -> None:
    plan = _plan(_graph(("app.py", "lib.py")), _graph(("app.py", "lib.py")))
    assert (plan.regenerate, plan.decay_only) == (["app.py"], [])


def test_an_added_import_plans_the_page_of_the_imported_file() -> None:
    plan = _plan(_graph(), _graph(("app.py", "lib.py")))
    assert (plan.regenerate, plan.decay_only) == (["app.py", "lib.py"], [])


def test_a_removed_import_plans_the_page_of_the_file_it_named() -> None:
    plan = _plan(_graph(("app.py", "lib.py")), _graph())
    assert (plan.regenerate, plan.decay_only) == (["app.py", "lib.py"], [])


def test_an_import_removed_between_files_that_change_together_plans_both() -> None:
    # The pair keeps one edge, which now only says that they change together.
    after = _graph()
    after.add_edge("app.py", "lib.py", edge_type="co_changes")
    before = _graph(("app.py", "lib.py"))
    assert _plan(before, after).regenerate == ["app.py", "lib.py"]
    assert _plan(after, before).regenerate == ["app.py", "lib.py"]


def test_a_call_added_between_linked_files_plans_the_called_file() -> None:
    # The page lists the functions other files call first.
    after = _graph(("app.py", "lib.py"))
    after.add_edge("app.py::f", "lib.py::f", edge_type="calls", call_lines=[3])
    before = _graph(("app.py", "lib.py"))
    assert _plan(before, after).regenerate == ["app.py", "lib.py"]

    moved_line = after.copy()
    moved_line.edges["app.py::f", "lib.py::f"]["call_lines"] = [4]
    assert _plan(after, moved_line).regenerate == ["app.py"]


def test_a_file_read_again_for_new_macros_is_planned() -> None:
    # A header it includes defines another branch of it: no link moves, its symbols do.
    assert _plan(_graph(), _graph(), reparsed={"other.py"}).regenerate == ["app.py", "other.py"]


def test_a_run_that_defers_its_pages_owes_the_same_ones() -> None:
    plan = _plan(_graph(), _graph(("app.py", "lib.py")), defer=True)
    assert plan.regenerate == ["app.py", "lib.py"]


def test_an_explicit_budget_leaves_the_rest_stale() -> None:
    plan = _plan(_graph(), _graph(("app.py", "lib.py")), budget=1)
    assert plan.regenerate == ["app.py"]
    assert (plan.decay_only, plan.stale_due_to_budget) == (["lib.py"], 1)


def test_uncommitted_links_leave_the_other_page_stale() -> None:
    # The run keeps the knowledge graph, so that page would lose its layer.
    plan = _plan(_graph(), _graph(("app.py", "lib.py")), working_tree=True)
    assert (plan.regenerate, plan.decay_only) == (["app.py"], ["lib.py"])


def test_a_file_that_becomes_an_entry_point_is_planned() -> None:
    # A manifest can name it without a change to the file or to a link.
    after = _graph()
    after.nodes["lib.py"]["is_entry_point"] = True
    assert _plan(_graph(), after).regenerate == ["app.py", "lib.py"]


def test_a_document_that_names_a_file_does_not_plan_it() -> None:
    after = _graph()
    after.add_edge("app.py", "lib.py", edge_type="documents")
    assert _plan(_graph(), after).regenerate == ["app.py"]


def test_a_wiki_a_model_writes_keeps_the_cascade() -> None:
    assert _plan(_graph(), _graph(("app.py", "lib.py")), docs_mode="llm") is None


def _store_edges(repo: Path, graph: nx.DiGraph) -> None:
    async def go() -> None:
        engine = create_engine(resolve_db_url(repo))
        try:
            await init_db(engine)
            async with get_session(create_session_factory(engine)) as session:
                row = await upsert_repository(session, name="r", local_path=str(repo))
                edges = [
                    {"source_node_id": u, "target_node_id": v, "edge_type": kind}
                    for u, v, kind in graph.edges(data="edge_type")
                ]
                await batch_upsert_graph_edges(session, row.id, edges)
                nodes = [{"node_id": node, "node_type": "file"} for node in graph]
                await batch_upsert_graph_nodes(session, row.id, nodes)
        finally:
            await engine.dispose()

    (repo / ".repowise").mkdir()
    asyncio.run(go())


@pytest.mark.parametrize("added", [True, False], ids=["added", "removed"])
def test_an_unknown_delta_compares_with_the_stored_links(tmp_path: Path, added: bool) -> None:
    linked, unlinked = _graph(("app.py", "lib.py")), _graph()
    before, after = (unlinked, linked) if added else (linked, unlinked)
    _store_edges(tmp_path, before)

    plan = _plan(before, after, repo=tmp_path, delta=Unknown(NO_SNAPSHOT))

    assert plan.regenerate == ["app.py", "lib.py"]


def test_the_first_link_of_a_repository_is_seen_without_a_delta(tmp_path: Path) -> None:
    before, after = nx.DiGraph(), nx.DiGraph([("app.py", "lib.py", {"edge_type": "imports"})])
    before.add_nodes_from(after)
    _store_edges(tmp_path, before)
    plan = _plan(before, after, repo=tmp_path, delta=Unknown(NO_SNAPSHOT))
    assert plan.regenerate == ["app.py", "lib.py"]


def test_without_a_delta_or_stored_links_the_importers_are_planned(tmp_path: Path) -> None:
    assert _plan(_graph(), _graph(), repo=tmp_path, delta=Unknown(NO_SNAPSHOT)) is None


def test_a_store_that_cannot_be_opened_plans_the_importers(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("REPOWISE_DB_URL", "no-such-database://x")
    assert _plan(_graph(), _graph(), repo=tmp_path, delta=Unknown(NO_SNAPSHOT)) is None



def test_a_graph_short_of_a_file_is_not_compared(tmp_path: Path) -> None:
    linked = _graph(("app.py", "lib.py"))
    _store_edges(tmp_path, linked)
    assert _plan(linked, _graph(), repo=tmp_path, delta=Unknown(SHORT_GRAPH)) is None


@pytest.mark.parametrize("known", [True, False], ids=["delta", "stored"])
@pytest.mark.parametrize("index_lost", [False, True], ids=["", "index_lost"])
def test_a_model_run_marks_the_moved_links_it_does_not_render(
    monkeypatch, tmp_path: Path, known: bool, index_lost: bool
) -> None:
    before, after = _graph(("app.py", "lib.py")), _graph()
    _store_edges(tmp_path, before)
    marked: list[set[str]] = []

    async def mark(_session, _repo_id, paths):
        marked.append(set(paths))

    monkeypatch.setattr("repowise.core.pipeline.persist.mark_stale_pages", mark)
    affected = AffectedPages(regenerate=["app.py"], rename_patch=[], decay_only=[])
    stale_targets.leave_moved_links_stale(
        SimpleNamespace(
            repo_path=tmp_path,
            index_only=False,
            index_lost=index_lost,
            affected=affected,
            graph_builder=SimpleNamespace(
                graph=lambda: after,
                graph_delta=_delta(before, after) if known else Unknown(NO_SNAPSHOT),
            ),
            parsed_files=[SimpleNamespace(file_info=SimpleNamespace(path=p)) for p in FILES],
        )
    )
    assert marked == ([] if index_lost else [{"lib.py"}])
    # The pages a model writes above the file, and what the run renders, are as before.
    assert (affected.regenerate, affected.decay_only) == (["app.py"], [])
