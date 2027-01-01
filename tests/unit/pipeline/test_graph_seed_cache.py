"""The sealed graph seed cache is a validated shortcut; the DB is authoritative."""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import networkx as nx
import pytest
from sqlalchemy import select

from repowise.core.analysis.health.models import Usage
from repowise.core.cache_seal import dump_sealed_pickle
from repowise.core.ingestion import GraphBuilder
from repowise.core.ingestion.external_calls import EXTERNAL_CALL_SITES_VERSION
from repowise.core.ingestion.graph_fingerprint import graph_fingerprint
from repowise.core.persistence import (
    batch_upsert_graph_edges,
    create_engine,
    create_session_factory,
    get_session,
    init_db,
)
from repowise.core.persistence.crud import stamp_external_call_sites, upsert_repository
from repowise.core.persistence.database import resolve_db_url
from repowise.core.persistence.models import GraphNode, Repository
from repowise.core.pipeline.incremental.changes import GraphDelta
from repowise.core.pipeline.incremental.graph import _graph_delta
from repowise.core.pipeline.incremental.graph_seed import (
    confirm_kept_snapshot,
    invalidate_seed_edge_cache,
    load_seed_edges,
    load_seed_edges_for_reconciliation,
    restore_unparsed_graph_rows,
    save_seed_edge_cache,
    stored_unparsed_rows,
)
from repowise.core.pipeline.persist.graph import _graph_is_complete


def _gb() -> SimpleNamespace:
    graph = nx.DiGraph()
    graph.add_edge(
        "a.py",
        "b.py",
        edge_type="imports",
        imported_names=["b"],
        confidence=1.0,
    )
    graph.add_edge(
        "a.py::run",
        "b.py::work",
        edge_type="calls",
        call_lines=[4],
        resolution_origin="imported_name",
        confidence=0.9,
    )
    graph.add_edge("a.py::A", "a.py::A::method", edge_type="has_method")
    graph.add_edge(
        "a.py::A",
        "a.py::A::method",
        edge_type="has_method",
        call_lines=[9],
        resolution_origin="same_file",
        confidence=1.0,
    )
    graph.add_edge(
        "a.py",
        "c.py",
        edge_type="type_use",
        imported_names=["C"],
        type_uses=["C"],
        no_scope_widening=True,
    )
    return SimpleNamespace(graph=lambda: graph)


def _seed_identity(snapshot: dict[str, list]) -> set[tuple]:
    return {
        (
            source,
            target,
            attrs.get("edge_type", "imports"),
            tuple(attrs.get("imported_names", [])),
            tuple(attrs.get("call_lines", [])),
        )
        for source, target, attrs in snapshot["edges"]
    }


async def _repo_db(tmp_path: Path, monkeypatch):
    root = tmp_path / "repo"
    (root / ".repowise").mkdir(parents=True)
    (root / ".repowise" / "state.json").write_text(
        json.dumps({"graph_update": {"enabled": True}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
    engine = create_engine(resolve_db_url(root))
    await init_db(engine)
    sf = create_session_factory(engine)
    async with get_session(sf) as session:
        repo = await upsert_repository(
            session,
            name="repo",
            local_path=str(root.resolve()),
            head_commit="a" * 40,
        )
        repo.graph_edges_parser_fingerprint = graph_fingerprint()
        await stamp_external_call_sites(session, repo.id, EXTERNAL_CALL_SITES_VERSION)
        await batch_upsert_graph_edges(
            session,
            repo.id,
            [
                {
                    "source_node_id": "a.py",
                    "target_node_id": "b.py",
                    "edge_type": "imports",
                    "imported_names_json": '["b"]',
                },
                {
                    "source_node_id": "a.py::run",
                    "target_node_id": "b.py::work",
                    "edge_type": "calls",
                    "call_lines_json": "[4]",
                    "resolution_origin": "imported_name",
                    "confidence": 0.9,
                },
                {
                    "source_node_id": "a.py::A",
                    "target_node_id": "a.py::A::method",
                    "edge_type": "has_method",
                    "call_lines_json": "[9]",
                    "resolution_origin": "same_file",
                    "confidence": 1.0,
                },
                {
                    "source_node_id": "a.py",
                    "target_node_id": "c.py",
                    "edge_type": "type_use",
                    "imported_names_json": '["C"]',
                },
            ],
        )
    return root, engine, sf


async def test_seed_cache_round_trips_the_full_graph_snapshot(tmp_path: Path, monkeypatch) -> None:
    root, engine, _sf = await _repo_db(tmp_path, monkeypatch)
    try:
        await save_seed_edge_cache(root, _gb())
        cache = root / ".repowise" / "graph_seed_edges.pkl"
        assert cache.is_file()
        snapshot = await load_seed_edges(root)
        assert snapshot is not None
        assert _seed_identity(snapshot) == {
            ("a.py", "b.py", "imports", ("b",), ()),
            ("a.py::run", "b.py::work", "calls", (), (4,)),
            ("a.py::A", "a.py::A::method", "has_method", (), (9,)),
            ("a.py", "c.py", "type_use", ("C",), ()),
        }
        type_use = next(edge for edge in snapshot["edges"] if edge[2]["edge_type"] == "type_use")
        assert type_use[2]["no_scope_widening"] is True
        assert type_use[2]["type_uses"] == ["C"]
    finally:
        await engine.dispose()


async def test_cache_stamp_mismatch_forces_a_full_rebuild(tmp_path: Path, monkeypatch) -> None:
    root, engine, sf = await _repo_db(tmp_path, monkeypatch)
    try:
        await save_seed_edge_cache(root, _gb())
        async with get_session(sf) as session:
            repo_id = (await session.execute(select(Repository.id))).scalar_one()
            await batch_upsert_graph_edges(
                session,
                repo_id,
                [
                    {
                        "source_node_id": "d.py",
                        "target_node_id": "e.py",
                        "edge_type": "imports",
                        "imported_names_json": "[]",
                    }
                ],
            )

        assert await load_seed_edges(root) is None
    finally:
        await engine.dispose()


async def test_stale_edge_fingerprint_disables_patch_seed(tmp_path: Path, monkeypatch) -> None:
    root, engine, sf = await _repo_db(tmp_path, monkeypatch)
    try:
        await save_seed_edge_cache(root, _gb())
        async with get_session(sf) as session:
            repo = (await session.execute(select(Repository))).scalar_one()
            repo.graph_edges_parser_fingerprint = "old-resolver-fingerprint"
        assert await load_seed_edges(root) is None
    finally:
        await engine.dispose()


@pytest.mark.parametrize("version", [None, EXTERNAL_CALL_SITES_VERSION - 1])
async def test_stale_external_call_sites_disable_patch_seed(
    tmp_path: Path, monkeypatch, version
) -> None:
    # A patch re-resolves only its scope, so a table no full build filled at
    # this version must be refilled by one.
    root, engine, sf = await _repo_db(tmp_path, monkeypatch)
    try:
        await save_seed_edge_cache(root, _gb())
        assert await load_seed_edges(root) is not None
        async with get_session(sf) as session:
            repo = (await session.execute(select(Repository))).scalar_one()
            await stamp_external_call_sites(session, repo.id, version)
        assert await load_seed_edges(root) is None
    finally:
        await engine.dispose()


async def test_stale_fingerprint_snapshot_remains_available_for_reconciliation(
    tmp_path: Path, monkeypatch
) -> None:
    root, engine, sf = await _repo_db(tmp_path, monkeypatch)
    try:
        async with get_session(sf) as session:
            repo = (await session.execute(select(Repository))).scalar_one()
            repo.graph_edges_parser_fingerprint = "previous-parser"
        await save_seed_edge_cache(root, _gb())

        assert await load_seed_edges(root) is None
        snapshot = await load_seed_edges_for_reconciliation(root)

        assert snapshot is not None
        assert len(snapshot["edges"]) == 4
    finally:
        await engine.dispose()


async def test_seed_save_restores_persisted_rows_omitted_from_full_graph(
    tmp_path: Path, monkeypatch
) -> None:
    root, engine, sf = await _repo_db(tmp_path, monkeypatch)
    try:
        async with get_session(sf) as session:
            repo = (await session.execute(select(Repository))).scalar_one()
            repo.graph_edges_parser_fingerprint = "previous-parser"
        await save_seed_edge_cache(root, _gb())
        previous = await load_seed_edges_for_reconciliation(root)
        assert previous is not None

        async with get_session(sf) as session:
            repo = (await session.execute(select(Repository))).scalar_one()
            repo.graph_edges_parser_fingerprint = graph_fingerprint()
        builder = _gb()
        builder.graph().remove_edge("a.py", "b.py")
        builder.previous_seed_edges = previous

        # The update's rebuild compares the finished graph once.
        confirm_kept_snapshot(root, builder)
        await save_seed_edge_cache(root, builder)
        snapshot = await load_seed_edges(root)

        assert snapshot is not None
        assert _seed_identity(snapshot) == _seed_identity(previous)
    finally:
        await engine.dispose()


async def test_seed_from_prior_opt_in_is_ignored_after_feature_is_disabled(
    tmp_path: Path, monkeypatch
) -> None:
    root, engine, _sf = await _repo_db(tmp_path, monkeypatch)
    try:
        await save_seed_edge_cache(root, _gb())
        (root / ".repowise" / "state.json").write_text(
            json.dumps({"graph_update": {"enabled": False, "mode": "full"}}),
            encoding="utf-8",
        )

        assert await load_seed_edges(root) is None
    finally:
        await engine.dispose()


async def _moved_copy(root: Path, tmp_path: Path, monkeypatch) -> Path:
    """Copy *root* with its index to a new path and adopt its row, as an update does."""
    from repowise.core.persistence.crud import adopt_moved_repository_best_effort

    moved = tmp_path / "elsewhere" / "repo"
    shutil.copytree(root, moved)
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    assert await adopt_moved_repository_best_effort(moved) is True
    return moved


async def test_snapshot_survives_moving_the_repo(tmp_path: Path, monkeypatch) -> None:
    root, engine, _sf = await _repo_db(tmp_path, monkeypatch)
    try:
        await save_seed_edge_cache(root, _gb())
    finally:
        await engine.dispose()
    moved = await _moved_copy(root, tmp_path, monkeypatch)

    snapshot = await load_seed_edges(moved)

    assert snapshot is not None
    assert _seed_identity(snapshot) == _seed_identity(
        {"edges": list(_gb().graph().edges(data=True))}
    )


async def test_moved_snapshot_misses_when_the_stored_edges_changed(
    tmp_path: Path, monkeypatch
) -> None:
    root, engine, _sf = await _repo_db(tmp_path, monkeypatch)
    try:
        await save_seed_edge_cache(root, _gb())
    finally:
        await engine.dispose()
    moved = await _moved_copy(root, tmp_path, monkeypatch)
    engine = create_engine(resolve_db_url(moved))
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo_id = (await session.execute(select(Repository.id))).scalar_one()
            await batch_upsert_graph_edges(
                session,
                repo_id,
                [{"source_node_id": "d.py", "target_node_id": "e.py", "edge_type": "imports"}],
            )
    finally:
        await engine.dispose()

    assert await load_seed_edges(moved) is None


async def test_an_unparsed_file_is_judged_by_its_stored_rows_without_a_snapshot(
    tmp_path: Path, monkeypatch
) -> None:
    root, engine, sf = await _repo_db(tmp_path, monkeypatch)
    async with get_session(sf) as session:
        repo_id = (await session.execute(select(Repository.id))).scalar_one()
        for node_id, path in (("a.py", None), ("a.py::run", "a.py"), ("bare.py", None)):
            session.add(GraphNode(repository_id=repo_id, node_id=node_id, file_path=path))
    await engine.dispose()

    async def complete(unparsed: str) -> bool:
        graph = nx.DiGraph()
        graph.add_nodes_from(["a.py", "bare.py", "c.py"])
        rows = await stored_unparsed_rows(root, {unparsed, "c.py"}, {"c.py"})
        builder = SimpleNamespace(
            graph=lambda: graph,
            traversed_file_paths={unparsed, "c.py"},
            stored_unparsed_rows=rows,
        )
        return _graph_is_complete(builder, [SimpleNamespace(file_info=SimpleNamespace(path="c.py"))])

    assert await complete("bare.py")
    assert await complete("never_indexed.py")
    assert not await complete("a.py")
    assert await stored_unparsed_rows(root, {"c.py"}, {"c.py"}) is None


async def _write_snapshot(root: Path, sf, **overrides) -> None:
    async with get_session(sf) as session:
        repo_id = (await session.execute(select(Repository.id))).scalar_one()
    graph = _gb().graph()
    payload = {
        "version": 3,
        "repo_id": repo_id,
        "edge_count": 4,
        "parser_fingerprint": graph_fingerprint(),
        "nodes": [(node, dict(attrs)) for node, attrs in graph.nodes(data=True)],
        "edges": [(s, t, dict(attrs)) for s, t, attrs in graph.edges(data=True)],
        **overrides,
    }
    dump_sealed_pickle(
        root / ".repowise" / "graph_seed_edges.pkl", payload, domain="graph_seed_edges.pkl"
    )


async def test_snapshot_whose_edges_disagree_with_its_count_misses(
    tmp_path: Path, monkeypatch
) -> None:
    root, engine, sf = await _repo_db(tmp_path, monkeypatch)
    try:
        edges = [(s, t, dict(a)) for s, t, a in _gb().graph().edges(data=True)][:3]
        await _write_snapshot(root, sf, edges=edges)

        assert await load_seed_edges(root) is None
    finally:
        await engine.dispose()


async def test_snapshot_written_with_a_checkout_path_still_loads(
    tmp_path: Path, monkeypatch
) -> None:
    root, engine, sf = await _repo_db(tmp_path, monkeypatch)
    try:
        await _write_snapshot(root, sf, repo_path=str(tmp_path / "old-checkout"))

        assert await load_seed_edges(root) is not None
    finally:
        await engine.dispose()


def test_invalidation_removes_snapshot_before_update_write(tmp_path: Path) -> None:
    cache = tmp_path / ".repowise" / "graph_seed_edges.pkl"
    kept = cache.with_name("graph_seed_edges.pkl.kept")
    cache.parent.mkdir()
    cache.write_bytes(b"previous snapshot")
    kept.write_bytes(b"set aside by a run that never saved")

    invalidate_seed_edge_cache(tmp_path)

    assert not cache.exists()
    assert not kept.exists()


def test_kept_snapshot_is_moved_where_no_load_reads_it(tmp_path: Path) -> None:
    cache = tmp_path / ".repowise" / "graph_seed_edges.pkl"
    cache.parent.mkdir()
    cache.write_bytes(b"loaded snapshot")

    assert invalidate_seed_edge_cache(tmp_path, keep=True)

    assert not cache.exists()
    assert cache.with_name("graph_seed_edges.pkl.kept").read_bytes() == b"loaded snapshot"


@pytest.mark.parametrize("keep", [False, True])
def test_a_leftover_that_cannot_be_removed_still_lets_the_snapshot_go(
    tmp_path: Path, keep: bool
) -> None:
    cache = tmp_path / ".repowise" / "graph_seed_edges.pkl"
    cache.parent.mkdir()
    cache.write_bytes(b"pre-commit snapshot")
    # A directory in its place makes the leftover's removal fail.
    cache.with_name("graph_seed_edges.pkl.kept").mkdir()

    assert invalidate_seed_edge_cache(tmp_path, keep=keep) is False

    assert not cache.exists()


async def test_a_failed_set_aside_never_puts_a_stale_file_back(tmp_path: Path, monkeypatch) -> None:
    root, engine, _sf = await _repo_db(tmp_path, monkeypatch)
    try:
        await save_seed_edge_cache(root, _gb())
        cache = root / ".repowise" / "graph_seed_edges.pkl"
        kept = cache.with_name("graph_seed_edges.pkl.kept")
        kept.write_bytes(b"left by a run that crashed before its save")
        snapshot = await load_seed_edges(root)
        assert snapshot is not None

        def locked(_src: object, _dst: object) -> None:
            raise PermissionError("file is in use")

        from repowise.core.pipeline.incremental import graph_seed

        with monkeypatch.context() as patched:
            patched.setattr(graph_seed.os, "replace", locked)
            set_aside = invalidate_seed_edge_cache(root, keep=True)

        assert set_aside is False
        assert not kept.exists()
        builder = GraphBuilder(root)
        builder.seed_graph_snapshot(snapshot)
        builder._built = True
        builder.previous_seed_edges = snapshot
        builder.seed_snapshot_kept = set_aside
        # Even if the stale file came back, a run that did not set it aside never restores it.
        kept.write_bytes(b"left by a run that crashed before its save")

        # The update's rebuild compares the finished graph once.
        confirm_kept_snapshot(root, builder)
        await save_seed_edge_cache(root, builder)

        assert not kept.exists()
        assert await load_seed_edges(root) is not None
    finally:
        await engine.dispose()


async def _seeded_update(root: Path) -> tuple[GraphBuilder, bytes]:
    """An update's builder seeded from the saved snapshot, which is set aside."""
    await save_seed_edge_cache(root, _gb())
    cache = root / ".repowise" / "graph_seed_edges.pkl"
    saved = cache.read_bytes()
    snapshot = await load_seed_edges(root)
    assert snapshot is not None
    builder = GraphBuilder(root)
    builder.seed_graph_snapshot(snapshot)
    builder._built = True  # the patch's re-resolution over an empty scope adds nothing
    builder.previous_seed_edges = snapshot
    builder.seed_snapshot_kept = invalidate_seed_edge_cache(root, keep=True)
    assert builder.seed_snapshot_kept
    return builder, saved


async def test_an_unmoved_graph_is_not_compared_again(tmp_path: Path, monkeypatch) -> None:
    root, engine, _sf = await _repo_db(tmp_path, monkeypatch)
    try:
        builder, _saved = await _seeded_update(root)
        confirm_kept_snapshot(root, builder)

        def compared(*_args: object) -> None:
            raise AssertionError("compared again")

        monkeypatch.setattr("repowise.core.pipeline.incremental.graph.compare_graphs", compared)
        delta = _graph_delta(root, builder, [], seeded=True, retry_prune=False, log=print)

        assert delta == GraphDelta()
    finally:
        await engine.dispose()


async def test_a_list_edited_in_place_shows_in_what_moved(tmp_path: Path, monkeypatch) -> None:
    """The graph shares it with the snapshot in memory, so only the saved file has the old one."""
    root, engine, _sf = await _repo_db(tmp_path, monkeypatch)
    try:
        builder, _saved = await _seeded_update(root)
        builder.graph().edges["a.py::run", "b.py::work"]["call_lines"].append(8)
        confirm_kept_snapshot(root, builder)

        delta = _graph_delta(root, builder, [], seeded=True, retry_prune=False, log=print)

        (edge,) = delta.edges
        assert (edge.before["call_lines"], edge.after["call_lines"]) == ([4], [4, 8])
    finally:
        await engine.dispose()


def _count_writes(monkeypatch) -> list[Path]:
    from repowise.core.pipeline.incremental import graph_seed

    writes: list[Path] = []
    real_dump = graph_seed.dump_sealed_pickle

    def dump(path: Path, payload: object, *, domain: str) -> None:
        writes.append(path)
        real_dump(path, payload, domain=domain)

    monkeypatch.setattr(graph_seed, "dump_sealed_pickle", dump)
    return writes


async def test_unchanged_update_graph_puts_the_loaded_snapshot_back(
    tmp_path: Path, monkeypatch
) -> None:
    root, engine, _sf = await _repo_db(tmp_path, monkeypatch)
    try:
        builder, saved = await _seeded_update(root)
        writes = _count_writes(monkeypatch)

        # The update's rebuild compares the finished graph once.
        confirm_kept_snapshot(root, builder)
        await save_seed_edge_cache(root, builder)

        cache = root / ".repowise" / "graph_seed_edges.pkl"
        assert writes == []
        assert cache.read_bytes() == saved
        assert not cache.with_name("graph_seed_edges.pkl.kept").exists()
        # The next update still seeds from it.
        assert await load_seed_edges(root) is not None
    finally:
        await engine.dispose()


async def test_an_edge_edited_in_place_still_rewrites_the_snapshot(
    tmp_path: Path, monkeypatch
) -> None:
    root, engine, _sf = await _repo_db(tmp_path, monkeypatch)
    try:
        builder, _saved = await _seeded_update(root)
        writes = _count_writes(monkeypatch)
        # A pass appending to a seeded list edits the in-memory snapshot too.
        builder.graph()["a.py::run"]["b.py::work"]["call_lines"].append(7)

        # The update's rebuild compares the finished graph once.
        confirm_kept_snapshot(root, builder)
        await save_seed_edge_cache(root, builder)

        assert len(writes) == 1
        snapshot = await load_seed_edges(root)
        assert snapshot is not None
        assert ("a.py::run", "b.py::work", "calls", (), (4, 7)) in _seed_identity(snapshot)
        assert not (root / ".repowise" / "graph_seed_edges.pkl.kept").exists()
    finally:
        await engine.dispose()


async def test_a_changed_node_still_rewrites_the_snapshot(tmp_path: Path, monkeypatch) -> None:
    root, engine, _sf = await _repo_db(tmp_path, monkeypatch)
    try:
        builder, _saved = await _seeded_update(root)
        writes = _count_writes(monkeypatch)
        builder.graph().nodes["a.py::run"]["end_line"] = 12

        # The update's rebuild compares the finished graph once.
        confirm_kept_snapshot(root, builder)
        await save_seed_edge_cache(root, builder)

        assert len(writes) == 1
        snapshot = await load_seed_edges(root)
        assert snapshot is not None
        assert dict(snapshot["nodes"])["a.py::run"]["end_line"] == 12
    finally:
        await engine.dispose()


async def test_a_node_set_edited_in_place_still_rewrites_the_snapshot(
    tmp_path: Path, monkeypatch
) -> None:
    root, engine, _sf = await _repo_db(tmp_path, monkeypatch)
    try:
        await save_seed_edge_cache(root, _gb_with_type_uses())
        snapshot = await load_seed_edges(root)
        assert snapshot is not None
        builder = GraphBuilder(root)
        builder.seed_graph_snapshot(snapshot)
        builder._built = True
        builder.previous_seed_edges = snapshot
        builder.seed_snapshot_kept = invalidate_seed_edge_cache(root, keep=True)
        writes = _count_writes(monkeypatch)
        # The type-reference pass adds to a file's set in place.
        builder.graph().nodes["a.py"]["local_type_uses"].add("Other")

        # The update's rebuild compares the finished graph once.
        confirm_kept_snapshot(root, builder)
        await save_seed_edge_cache(root, builder)

        assert len(writes) == 1
        snapshot = await load_seed_edges(root)
        assert snapshot is not None
        assert dict(snapshot["nodes"])["a.py"]["local_type_uses"] == {"Local", "Other"}
    finally:
        await engine.dispose()


def _gb_with_type_uses() -> SimpleNamespace:
    builder = _gb()
    builder.graph().nodes["a.py"]["local_type_uses"] = {"Local"}
    return builder


async def test_a_new_parser_fingerprint_rewrites_an_equal_graph(
    tmp_path: Path, monkeypatch
) -> None:
    root, engine, sf = await _repo_db(tmp_path, monkeypatch)
    try:
        builder, _saved = await _seeded_update(root)
        writes = _count_writes(monkeypatch)
        async with get_session(sf) as session:
            repo = (await session.execute(select(Repository))).scalar_one()
            repo.graph_edges_parser_fingerprint = "previous-parser"

        # The update's rebuild compares the finished graph once.
        confirm_kept_snapshot(root, builder)
        await save_seed_edge_cache(root, builder)

        assert len(writes) == 1
    finally:
        await engine.dispose()


async def test_a_full_index_writes_and_clears_a_leftover_kept_snapshot(
    tmp_path: Path, monkeypatch
) -> None:
    root, engine, _sf = await _repo_db(tmp_path, monkeypatch)
    try:
        kept = root / ".repowise" / "graph_seed_edges.pkl.kept"
        kept.write_bytes(b"left by an update that crashed before its save")
        writes = _count_writes(monkeypatch)

        # A full build loads no snapshot, so it has none to compare against.
        await save_seed_edge_cache(root, _gb())

        assert len(writes) == 1
        assert not kept.exists()
        assert await load_seed_edges(root) is not None
    finally:
        await engine.dispose()


async def test_unreadable_database_means_no_seed_not_a_failed_update(tmp_path: Path) -> None:
    # An index directory whose database has no tables yet.
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "wiki.db").write_bytes(b"")
    (tmp_path / ".repowise" / "state.json").write_text(
        json.dumps({"graph_update": {"enabled": True}}), encoding="utf-8"
    )

    assert await load_seed_edges(tmp_path) is None
    assert await load_seed_edges_for_reconciliation(tmp_path) is None


def test_a_seeded_graph_is_the_one_add_edge_builds(tmp_path: Path) -> None:
    rows = [
        ("a.py", "b.py", {"edge_type": "imports", "imported_names": ["x"]}),
        ("a.py", "external:os", {"edge_type": "imports"}),
        ("b.py", "a.py", {"edge_type": "calls", "confidence": 0.9}),
        ("b.py", "external:os", {"edge_type": "imports"}),
        # The same pair again: its attributes join those already there.
        ("a.py", "b.py", {"edge_type": "imports", "type_only": True}),
    ]
    expected = nx.DiGraph()
    for source, target, attrs in rows:
        expected.add_edge(source, target, **attrs)
    before = copy.deepcopy(rows)
    builder = GraphBuilder(tmp_path)
    added = builder.seed_graph_snapshot({"nodes": [("a.py", {}), ("b.py", {})], "edges": rows})
    graph = builder._graph

    assert added == len(rows)
    assert list(graph.edges(data=True)) == list(expected.edges(data=True))
    assert list(graph.in_edges(data=True)) == list(expected.in_edges(data=True))
    assert graph["a.py"]["b.py"] is graph.pred["b.py"]["a.py"]
    graph["b.py"]["a.py"]["confidence"] = 0.5
    assert rows == before


def test_full_build_restores_rows_for_unparsed_files_from_prior_snapshot() -> None:
    previous_graph = nx.DiGraph()
    previous_graph.add_node("a.py::run", file_path="a.py")
    previous_graph.add_node("b.py", file_path="b.py")
    previous_graph.add_edge(
        "a.py::run",
        "b.py",
        edge_type="calls",
        resolution_origin="same_file",
        confidence=1.0,
    )
    current_graph = nx.DiGraph()
    current_graph.add_node("b.py", file_path="b.py")
    builder = SimpleNamespace(
        graph=lambda: current_graph,
        traversed_file_paths={"a.py", "b.py"},
    )

    restore_unparsed_graph_rows(
        builder,
        {
            "nodes": list(previous_graph.nodes(data=True)),
            "edges": [
                (source, target, attrs)
                for source, target, attrs in previous_graph.edges(data=True)
            ],
        },
        {"b.py"},
    )

    assert current_graph.has_edge("a.py::run", "b.py")
    assert current_graph.edges["a.py::run", "b.py"]["resolution_origin"] == "same_file"


async def _update_after_a_memo(root: Path) -> GraphBuilder:
    """The next update's builder, after an update stored its metrics with the snapshot."""
    previous, _saved = await _seeded_update(root)
    await previous.compute_metrics_parallel()
    previous.metrics_on_final_graph = True
    previous.graph_nodes_written = True
    confirm_kept_snapshot(root, previous)
    await save_seed_edge_cache(root, previous)
    snapshot = await load_seed_edges(root)
    assert snapshot is not None
    builder = GraphBuilder(root)
    builder.seed_graph_snapshot(snapshot)
    builder._built = True
    builder.previous_seed_edges = snapshot
    builder.seed_snapshot_kept = invalidate_seed_edge_cache(root, keep=True)
    return builder


def _replay(root: Path, builder: GraphBuilder) -> bool:
    from repowise.core.pipeline.incremental.graph import _replay_graph_metrics

    return _replay_graph_metrics(root, builder, None, lambda _message: None)


async def _fresh_metrics(builder: GraphBuilder) -> dict:
    fresh = GraphBuilder(builder._repo_path)
    fresh._graph = builder.graph().copy()
    fresh._built = True
    await fresh.compute_metrics_parallel()
    return fresh.metric_memo()


async def test_an_unchanged_graph_replays_the_metrics_a_fresh_build_computes(
    tmp_path: Path, monkeypatch
) -> None:
    root, engine, _sf = await _repo_db(tmp_path, monkeypatch)
    try:
        builder = await _update_after_a_memo(root)

        assert _replay(root, builder) is True

        assert builder.graph_metrics_reused is True
        assert builder.metric_memo() == await _fresh_metrics(builder)
        # Replayed metrics leave the store and the snapshot file as they were.
        writes = _count_writes(monkeypatch)
        builder.graph_nodes_written = True
        builder.metrics_on_final_graph = True
        await save_seed_edge_cache(root, builder)
        assert writes == []
        assert (await load_seed_edges(root)) is not None
    finally:
        await engine.dispose()


_USAGE = {
    "dependents": {"a.py": 1},
    "callers": {},
    "graph_reads": {"a.py": "digest"},
    "beside_graph": "digest",
}


@pytest.mark.parametrize(
    ("stored", "now"), [(None, None), (None, _USAGE), (_USAGE, _USAGE), (_USAGE, None)]
)
async def test_an_unchanged_graph_is_written_again_when_its_health_is_not_the_same(
    tmp_path: Path, monkeypatch, stored: dict | None, now: dict | None
) -> None:
    root, engine, _sf = await _repo_db(tmp_path, monkeypatch)
    try:
        builder = await _update_after_a_memo(root)
        builder.previous_seed_edges["health_usage"] = stored
        assert _replay(root, builder) is True
        writes = _count_writes(monkeypatch)
        builder.graph_nodes_written = builder.metrics_on_final_graph = True

        await save_seed_edge_cache(
            root, builder, health_report=SimpleNamespace(usage=now and Usage(**now))
        )

        assert len(writes) == (0 if stored == now else 1)
        if stored != now:
            assert (await load_seed_edges(root))["health_usage"] == now
    finally:
        await engine.dispose()


async def test_a_run_that_judged_no_health_keeps_what_the_stored_one_was_judged_by(
    tmp_path: Path, monkeypatch
) -> None:
    root, engine, _sf = await _repo_db(tmp_path, monkeypatch)
    try:
        builder = await _update_after_a_memo(root)
        builder.previous_seed_edges["health_usage"] = _USAGE
        await save_seed_edge_cache(root, builder, health_kept=True)
        assert (await load_seed_edges(root))["health_usage"] == _USAGE
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    ("unmoved", "was", "kept", "behind"),
    [
        (True, False, True, False),
        (False, False, True, True),
        (True, True, True, True),
        (True, True, False, False),
    ],
    ids=["same-graph", "graph-moved", "moved-before", "health-judged-again"],
)
async def test_the_snapshot_says_when_its_health_is_behind_its_graph(
    tmp_path: Path, monkeypatch, unmoved: bool, was: bool, kept: bool, behind: bool
) -> None:
    root, engine, _sf = await _repo_db(tmp_path, monkeypatch)
    try:
        builder = await _update_after_a_memo(root)
        assert _replay(root, builder) is True
        builder.previous_seed_edges |= {"health_usage": _USAGE, "health_behind": was}
        writes = _count_writes(monkeypatch)
        builder.graph_nodes_written = builder.metrics_on_final_graph = True
        builder.graph_unmoved = unmoved
        report = None if kept else SimpleNamespace(usage=Usage(**_USAGE))
        await save_seed_edge_cache(root, builder, health_report=report, health_kept=kept)
        # A file that says so already is put back.
        assert len(writes) == (was != behind)
        if writes:
            assert (await load_seed_edges(root))["health_behind"] is behind
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    "change",
    ["edge", "test_flag", "language"],
)
async def test_a_graph_or_metric_input_change_computes_afresh(
    tmp_path: Path, monkeypatch, change: str
) -> None:
    root, engine, _sf = await _repo_db(tmp_path, monkeypatch)
    try:
        builder = await _update_after_a_memo(root)
        graph = builder.graph()
        if change == "edge":
            graph.add_edge("c.py", "b.py", edge_type="imports")
        elif change == "test_flag":
            # Same nodes and edges; centrality drops test-to-test edges.
            graph.nodes["a.py"]["is_test"] = True
            graph.nodes["b.py"]["is_test"] = True
        else:
            graph.nodes["a.py"]["language"] = "go"

        assert _replay(root, builder) is False

        assert builder.graph_metrics_reused is False
        assert builder.kept_snapshot_match is False
        assert builder._pagerank_cache is None
    finally:
        await engine.dispose()


def _add_co_change(builder: SimpleNamespace | GraphBuilder, weight: float) -> None:
    builder.graph().add_edge(
        "b.py", "c.py", edge_type="co_changes", weight=weight, imported_names=[]
    )


async def _update_with_co_change(root: Path, monkeypatch, sf) -> GraphBuilder:
    """:func:`_update_after_a_memo` on a graph that holds one co-change edge."""
    plain = _gb

    def with_pair() -> SimpleNamespace:
        built = plain()
        _add_co_change(built, 0.99)
        return built

    monkeypatch.setitem(globals(), "_gb", with_pair)
    async with get_session(sf) as session:
        repo = (await session.execute(select(Repository))).scalar_one()
        await batch_upsert_graph_edges(
            session,
            repo.id,
            [
                {
                    "source_node_id": "b.py",
                    "target_node_id": "c.py",
                    "edge_type": "co_changes",
                    "imported_names_json": "[]",
                }
            ],
        )
    return await _update_after_a_memo(root)


async def test_aged_co_change_weights_replay_the_metrics_and_are_stored(
    tmp_path: Path, monkeypatch
) -> None:
    root, engine, sf = await _repo_db(tmp_path, monkeypatch)
    try:
        builder = await _update_with_co_change(root, monkeypatch, sf)
        _add_co_change(builder, 0.98)

        assert _replay(root, builder) is True

        assert builder.graph_metrics_reused is True
        assert builder.metric_memo() == await _fresh_metrics(builder)
        writes = _count_writes(monkeypatch)
        builder.graph_nodes_written = True
        builder.metrics_on_final_graph = True
        await save_seed_edge_cache(root, builder)
        assert len(writes) == 1
        snapshot = await load_seed_edges(root)
        assert snapshot is not None
        weights = [a["weight"] for _, _, a in snapshot["edges"] if a["edge_type"] == "co_changes"]
        assert weights == [0.98]

        # The metrics travel with the rewritten snapshot: the next aged graph replays too.
        following = GraphBuilder(root)
        following.seed_graph_snapshot(snapshot)
        following._built = True
        following.previous_seed_edges = snapshot
        following.seed_snapshot_kept = invalidate_seed_edge_cache(root, keep=True)
        _add_co_change(following, 0.97)
        assert _replay(root, following) is True
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    "change", ["appears", "disappears", "other_attribute", "other_edge_weight"]
)
async def test_any_other_co_change_difference_computes_afresh(
    tmp_path: Path, monkeypatch, change: str
) -> None:
    root, engine, sf = await _repo_db(tmp_path, monkeypatch)
    try:
        builder = await _update_with_co_change(root, monkeypatch, sf)
        graph = builder.graph()
        if change == "appears":
            graph.add_edge("a.py::run", "c.py", edge_type="co_changes", weight=1.0)
        elif change == "disappears":
            graph.remove_edge("b.py", "c.py")
        elif change == "other_attribute":
            graph["b.py"]["c.py"]["imported_names"] = ["x"]
        else:
            graph["a.py"]["b.py"]["weight"] = 2.0

        assert _replay(root, builder) is False
        assert builder.graph_metrics_reused is False
    finally:
        await engine.dispose()


async def test_a_full_rescore_computes_afresh_on_an_unchanged_graph(
    tmp_path: Path, monkeypatch
) -> None:
    root, engine, _sf = await _repo_db(tmp_path, monkeypatch)
    try:
        builder = await _update_after_a_memo(root)
        builder.fresh_communities = True

        assert _replay(root, builder) is False
        assert builder.kept_snapshot_match is True
        assert builder._pagerank_cache is None
    finally:
        await engine.dispose()


async def test_a_memo_from_other_code_is_not_replayed(tmp_path: Path, monkeypatch) -> None:
    root, engine, _sf = await _repo_db(tmp_path, monkeypatch)
    try:
        builder = await _update_after_a_memo(root)
        from repowise.core.pipeline.incremental import graph_seed

        monkeypatch.setattr(graph_seed, "_metric_memo_code", lambda: "an upgraded release")

        assert _replay(root, builder) is False
        assert builder.kept_snapshot_match is True
    finally:
        await engine.dispose()


@pytest.mark.parametrize("missing", ["graph_nodes_written", "metrics_on_final_graph"])
async def test_no_memo_is_stored_unless_the_rows_follow_from_the_final_graph(
    tmp_path: Path, monkeypatch, missing: str
) -> None:
    """A run whose node rows did not all come from its metrics (a failed write,
    explicit entry-point scores), or whose metrics predate its final graph
    (init), stores no memo, so the next update computes and writes."""
    root, engine, _sf = await _repo_db(tmp_path, monkeypatch)
    try:
        previous, _saved = await _seeded_update(root)
        await previous.compute_metrics_parallel()
        previous.metrics_on_final_graph = True
        previous.graph_nodes_written = True
        setattr(previous, missing, False)
        confirm_kept_snapshot(root, previous)
        await save_seed_edge_cache(root, previous)
        snapshot = await load_seed_edges(root)
        assert snapshot is not None
        builder = GraphBuilder(root)
        builder.seed_graph_snapshot(snapshot)
        builder._built = True
        builder.previous_seed_edges = snapshot
        builder.seed_snapshot_kept = invalidate_seed_edge_cache(root, keep=True)

        assert _replay(root, builder) is False
        assert builder.kept_snapshot_match is True
    finally:
        await engine.dispose()


async def test_a_kernel_that_fell_back_is_not_stored_as_a_memo(tmp_path: Path, monkeypatch) -> None:
    builder = GraphBuilder(tmp_path)
    builder._graph = _gb().graph().copy()
    builder._built = True

    def fail(*_args: object) -> object:
        raise RuntimeError("detector crashed")

    monkeypatch.setattr("repowise.core.analysis.communities.detect_symbol_communities", fail)
    await builder.compute_metrics_parallel()

    assert builder._symbol_community_cache == {}
    assert builder.metric_memo() is None


async def test_a_failed_snapshot_check_only_costs_the_shortcut(
    tmp_path: Path, monkeypatch
) -> None:
    root, engine, _sf = await _repo_db(tmp_path, monkeypatch)
    try:
        builder = await _update_after_a_memo(root)

        def broken(*_args: object) -> object:
            raise OSError("snapshot unreadable")

        monkeypatch.setattr(
            "repowise.core.pipeline.incremental.graph_seed.confirm_kept_snapshot", broken
        )

        assert _replay(root, builder) is False
        assert builder.graph_metrics_reused is False
        assert builder.kept_snapshot_match is False
    finally:
        await engine.dispose()


async def test_replayed_metrics_still_write_node_rows_the_store_lost(
    tmp_path: Path, monkeypatch
) -> None:
    from repowise.core.pipeline.persist import persist_graph_nodes

    root, engine, sf = await _repo_db(tmp_path, monkeypatch)
    try:
        builder = await _update_after_a_memo(root)
        assert _replay(root, builder) is True
        async with get_session(sf) as session:
            repo = (await session.execute(select(Repository))).scalar_one()
            # The store holds no node rows: the replay must not skip the write.
            await persist_graph_nodes(session, repo.id, builder)
        conn_count = await _node_count(sf)
        assert conn_count == builder.graph().number_of_nodes()
        assert builder.graph_nodes_written is True

        # With the rows in place, the next replayed write is skipped.
        writes: list[object] = []
        from repowise.core.persistence.crud import graph as crud_graph

        real = crud_graph.batch_upsert_graph_nodes
        monkeypatch.setattr(
            "repowise.core.persistence.batch_upsert_graph_nodes",
            lambda *a, **k: writes.append(a) or real(*a, **k),
        )
        async with get_session(sf) as session:
            await persist_graph_nodes(session, repo.id, builder)
        assert writes == []
    finally:
        await engine.dispose()


async def _node_count(sf) -> int:
    from sqlalchemy import func

    from repowise.core.persistence.models import GraphNode

    async with get_session(sf) as session:
        return int(await session.scalar(select(func.count()).select_from(GraphNode)))


async def test_a_rescore_that_rewrites_node_rows_drops_the_memo(
    tmp_path: Path, monkeypatch
) -> None:
    from repowise.core.pipeline.incremental.graph_seed import discard_snapshot_metrics

    root, engine, _sf = await _repo_db(tmp_path, monkeypatch)
    try:
        builder = await _update_after_a_memo(root)
        # Undo the set-aside so the stored snapshot is where a re-score finds it.
        kept = root / ".repowise" / "graph_seed_edges.pkl.kept"
        kept.replace(root / ".repowise" / "graph_seed_edges.pkl")

        discard_snapshot_metrics(root)

        snapshot = await load_seed_edges(root)
        assert snapshot is not None, "the graph snapshot itself survives"
        assert snapshot["health_usage"] is None
        builder = GraphBuilder(root)
        builder.seed_graph_snapshot(snapshot)
        builder._built = True
        builder.previous_seed_edges = snapshot
        builder.seed_snapshot_kept = invalidate_seed_edge_cache(root, keep=True)
        assert _replay(root, builder) is False
        assert builder.kept_snapshot_match is True
    finally:
        await engine.dispose()
