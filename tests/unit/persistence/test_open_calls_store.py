"""The calls nothing decided, stored: the same answers as the graph, full or updated."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select, update

from repowise.cli.commands.update_cmd.full_persist import FULL_UPDATE_STEPS
from repowise.core.ingestion.open_calls import OPEN_CALLS_ATTR, OpenCalls
from repowise.core.persistence.crud import (
    batch_upsert_graph_edges,
    load_open_calls,
)
from repowise.core.persistence.models import GraphNode, OpenCallsRow
from repowise.core.pipeline.incremental import build_repo_graph
from repowise.core.pipeline.incremental.persist_index import INCREMENTAL_STEPS, OPEN_CALLS_STEP
from repowise.core.pipeline.persist import (
    persist_graph_nodes,
    persist_ingestion,
    persist_open_calls,
)
from repowise.core.pipeline.persist.graph import _edge_row
from tests.unit._graph_parity import parse_in_process, snapshot, write_files
from tests.unit.persistence.helpers import insert_repo

FILES = {
    "base.py": (
        "class Base:\n    def save(self):\n        pass\n\n"
        "class Child(Base):\n    def save(self):\n        pass\n"
    ),
    "app.py": "import requests\n\ndef go(box):\n    box.save()\n    box.load()\n",
    "gone.py": "def old(box):\n    box.save()\n",
    "Shop.cs": (
        "public class Shop {\n  public virtual void Run(int n) { }\n"
        "  public virtual void Run(string s) { }\n"
        "  public void Go() { Run(Vendor.Value()); }\n}\n"
        "public class Small : Shop {\n  public override void Run(int n) { }\n}\n"
    ),
    "notes.md": "# save\n",
}


@pytest.fixture(autouse=True)
def _no_parse_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    parse_in_process(monkeypatch)


def _built(root: Path, **update: Any) -> Any:
    return build_repo_graph(root, [], collect_sources=True, cache_resolutions=True, **update)[2]


async def _records(session: Any, repo_id: str) -> dict[str, tuple[int, bytes]]:
    rows = await session.scalars(select(OpenCallsRow).where(OpenCallsRow.repository_id == repo_id))
    return {row.file_path: (row.version, row.packed) for row in rows}


async def test_the_stored_calls_answer_as_the_graph_does(async_session, tmp_path: Path) -> None:
    write_files(tmp_path, FILES)
    builder = _built(tmp_path)
    repo = await insert_repo(async_session)
    await persist_graph_nodes(async_session, repo.id, builder)
    edges = [_edge_row(*edge) for edge in builder.graph().edges(data=True)]
    await batch_upsert_graph_edges(async_session, repo.id, edges)
    await persist_open_calls(async_session, repo.id, builder)

    reader, stored = (
        OpenCalls(builder.graph()),
        await load_open_calls(async_session, repo.id),
    )
    nodes = await async_session.scalars(
        select(GraphNode).where(GraphNode.repository_id == repo.id, GraphNode.node_type == "symbol")
    )
    answers = {node.node_id: stored.reaching(node) for node in nodes}
    assert answers == {symbol: reader.reaching(symbol) for symbol in answers}
    # An override is reached through the base method a call names.
    assert [c.caller for c in answers["Shop.cs::Small::Run"]] == ["Shop.cs::Shop::Go"]
    assert {c.caller for c in answers["base.py::Child::save"]} == {"app.py::go", "gone.py::old"}
    assert stored.unread_files == frozenset()


async def test_an_index_without_the_record_was_not_read(async_session, tmp_path: Path) -> None:
    write_files(tmp_path, FILES)
    builder = _built(tmp_path)
    repo = await insert_repo(async_session)
    await persist_graph_nodes(async_session, repo.id, builder)
    code = {path for path in FILES if path != "notes.md"}
    empty = await load_open_calls(async_session, repo.id)
    assert (empty.recorded, empty.unread_files) == (False, code)

    await persist_open_calls(async_session, repo.id, builder)
    await async_session.execute(
        update(OpenCallsRow).where(OpenCallsRow.file_path == "app.py").values(version=0)
    )
    # Another version of the record, or a file read in part, says nothing either.
    await async_session.execute(
        update(GraphNode).where(GraphNode.node_id == "gone.py").values(has_error=True)
    )
    stored = await load_open_calls(async_session, repo.id)
    assert (stored.recorded, stored.unread_files) == (True, {"app.py", "gone.py"})


async def _full_index(session: Any, repo_id: str, builder: Any) -> None:
    result = SimpleNamespace(
        parsed_files=list(builder._parsed_files.values()),
        graph_builder=builder,
        external_systems=[],
        execution_flow_report=None,
        source_map={},
    )
    await persist_ingestion(result, session, repo_id)


async def test_an_update_stores_what_a_full_index_stores(async_session, tmp_path: Path) -> None:
    patched, full = tmp_path / "patched", tmp_path / "full"
    write_files(patched, FILES)
    first = _built(patched)
    repo = await insert_repo(async_session)
    await _full_index(async_session, repo.id, first)
    before = await _records(async_session, repo.id)

    # The last open call of one file goes, another file is new, a third is deleted.
    edits = {"app.py": "def go(box):\n    pass\n", "new.py": "def add(box):\n    box.save()\n"}
    write_files(patched, {**edits, "gone.py": None})
    updated = _built(
        patched,
        seed_edges=snapshot(first),
        patch_requested=True,
        changed_paths={*edits, "gone.py"},
        presence_changed={"new.py", "gone.py"},
    )
    assert updated.patch_plan.eligible
    # The one step of both update writers.
    assert OPEN_CALLS_STEP in INCREMENTAL_STEPS and OPEN_CALLS_STEP in FULL_UPDATE_STEPS
    await OPEN_CALLS_STEP.run(
        SimpleNamespace(session=async_session, repo_id=repo.id, graph_builder=updated, timings=None)
    )
    write_files(full, {**{p: t for p, t in FILES.items() if p != "gone.py"}, **edits})
    other = await insert_repo(async_session, local_path=str(full))
    await _full_index(async_session, other.id, _built(full))

    after = await _records(async_session, repo.id)
    assert after == await _records(async_session, other.id)
    assert after["app.py"] != before["app.py"] and after["base.py"] == before["base.py"]


async def test_a_builder_with_no_build_leaves_the_records(async_session, tmp_path: Path) -> None:
    write_files(tmp_path, FILES)
    builder = _built(tmp_path)
    repo = await insert_repo(async_session)
    await persist_open_calls(async_session, repo.id, builder)
    before = await _records(async_session, repo.id)
    graph = builder.graph()
    for path in FILES:
        graph.nodes[path].pop(OPEN_CALLS_ATTR, None)
    read_back = SimpleNamespace(external_call_sites=None, graph=lambda: graph)
    await persist_open_calls(async_session, repo.id, read_back)
    assert await _records(async_session, repo.id) == before


async def test_a_failed_write_leaves_the_calls_unread(async_session, tmp_path: Path) -> None:
    write_files(tmp_path, FILES)
    builder = _built(tmp_path)
    repo = await insert_repo(async_session)
    await persist_open_calls(async_session, repo.id, builder)
    builder.graph().nodes["app.py"][OPEN_CALLS_ATTR] = (1, object())
    with pytest.raises(Exception, match="object"):
        await persist_open_calls(async_session, repo.id, builder)
    assert await _records(async_session, repo.id) == {}
