"""The reach walks over the stored graph: one query per level, the same walks as in memory.

Each reader here answers the :class:`~.maps.Need` a walk yields with SQL over
``graph_edges`` / ``graph_nodes`` and drives the generators of :mod:`.walk`, so
a walk over the database and one over a graph held in memory return the same
rows.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
from collections import Counter
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, field
from io import BytesIO, TextIOWrapper
from pathlib import Path, PurePosixPath
from typing import Any, TypeVar

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.dead_code.file_reachability import BARREL_FILENAMES
from repowise.core.analysis.execution_graph import ExecutionGraphIndex
from repowise.core.ingestion.cohesion import ReferenceKind, reference_kind
from repowise.core.ingestion.models import EXECUTION_EDGE_TYPES, FILE_DEPENDENCY_EDGE_TYPES
from repowise.core.ingestion.symbol_identity import file_of_symbol
from repowise.core.persistence.index_cache import IndexStampCache, index_stamp
from repowise.core.persistence.models import GraphNode, HealthFileMetric, Repository
from repowise.core.persistence.read_snapshots import (
    build_and_store,
    read_snapshot,
    refresh_snapshot,
    snapshot_key,
)
from repowise.core.repo_config import get_repowise_dir
from repowise.core.test_paths import is_test_support_module

from .forward import CallGraphView, files_reached_by_tests
from .hubs import call_hub_files
from .maps import LEGACY_CONFTEST_HINT, NEVER_RUN_SUFFIXES, ImportGraph, Need, Walk
from .mock_facts import MockFacts
from .mocks import MASKABLE_SUFFIXES, replaced_files
from .model import (
    DEFAULT_CALL_DEPTH,
    DEFAULT_MAX_DEPTH,
    UNRELIABLE_CALL_ORIGINS,
    ReachDistance,
    ReachedBy,
    ReachRow,
    ReachState,
    tests_named_for,
)
from .walk import call_walk, helper_walk, states_walk, tier_walk

_T = TypeVar("_T")
_log = logging.getLogger(__name__)


async def drive(
    walk: Walk[_T],
    session: AsyncSession,
    repo_id: str,
    *,
    import_graph: ImportGraph | None = None,
) -> _T:
    """Drive *walk* to its answer from the stored graph, one query per :class:`Need`.

    With *import_graph* (:func:`load_import_graph`) the import levels are read
    from it instead, for a walk that goes deep or runs more than once.
    """
    try:
        need = next(walk)
        while True:
            need = walk.send(await _answer(need, session, repo_id, import_graph))
    except StopIteration as done:
        return done.value


async def _answer(
    need: Need, session: AsyncSession, repo_id: str, import_graph: ImportGraph | None
) -> Any:
    keys = list(need.keys)
    if need.kind == "declared":
        return await _edges_from(session, repo_id, keys, ["defines"])
    if need.kind == "callers":
        held = session.info.get(_HELD_CALLERS)
        if held is not None and (graph := await held.graph(session, repo_id, len(keys))):
            return graph.edges_into(keys)
        return await _edges_into(
            session, repo_id, keys, sorted(EXECUTION_EDGE_TYPES), UNRELIABLE_CALL_ORIGINS
        )
    if need.kind == "importers":
        if import_graph is not None:
            return import_graph.edges_into(keys)
        return await _edges_into(
            session, repo_id, keys, sorted(FILE_DEPENDENCY_EDGE_TYPES), frozenset()
        )
    if need.kind == "chained":
        return (await _cached_chained_files(session, repo_id)).intersection(keys)
    return await _known_files(session, repo_id, keys)


#: ``session.info`` entry :func:`callers_held` keeps the :class:`_HeldCallers` under.
_HELD_CALLERS = "test_reach_callers"

#: Statements the call walks may spend on one repository before every call edge is
#: read at once. A handful is cheaper than the whole table; hundreds are not.
_LEVEL_READS = 20


class _HeldCallers:
    """The callers of every symbol, once the walks have asked for many of them."""

    def __init__(self) -> None:
        self._spent: Counter[str] = Counter()
        self._graphs: dict[str, ImportGraph] = {}

    async def graph(self, session: AsyncSession, repo_id: str, wanted: int) -> ImportGraph | None:
        if repo_id not in self._graphs:
            self._spent[repo_id] += -(-wanted // _IN_BATCH)
            if self._spent[repo_id] <= _LEVEL_READS:
                return None
            self._graphs[repo_id] = await _load_callers(session, repo_id)
        return self._graphs[repo_id]


@contextlib.contextmanager
def callers_held(session: AsyncSession) -> Iterator[None]:
    """Within the block, call walks that read much of the graph read every caller at
    once, and the walks after them answer from that. It must not write the graph."""
    session.info[_HELD_CALLERS] = _HeldCallers()
    try:
        yield
    finally:
        session.info.pop(_HELD_CALLERS, None)


_ROWS_AT_ONCE = 20_000


async def _load_callers(session: AsyncSession, repo_id: str) -> ImportGraph:
    """Every edge a ``callers`` need reads (:func:`_edges_into`), in one statement."""
    params: dict[str, Any] = {"repo_id": repo_id}
    ets = _in_clause("e", sorted(EXECUTION_EDGE_TYPES), params)
    edges = _reliable_filter(UNRELIABLE_CALL_ORIGINS, params) + _runs_filter(params)
    # Streamed: the driver would otherwise hold every row beside the map built from them.
    rows = await session.stream(
        text(
            "SELECT DISTINCT source_node_id, target_node_id FROM graph_edges "
            f"WHERE repository_id = :repo_id AND edge_type IN ({ets}){edges}"
            f"{_LEGACY_CONFTEST_FILTER}"
        ),
        params,
    )
    callers: dict[str, list[str]] = {}
    ids: dict[str, str] = {}
    async for chunk in rows.partitions(_ROWS_AT_ONCE):
        for source, target in chunk:
            # One string per symbol, not one per edge.
            callers.setdefault(target, []).append(ids.setdefault(source, source))
    return ImportGraph({t: tuple(s) for t, s in callers.items()})


async def call_graph_from_db(session: AsyncSession, repo_id: str) -> CallGraphView:
    """The same view as :func:`call_graph_from_graph`, read from ``graph_edges``.

    The health engine holds the parsed graph in memory; a request handler holds
    a session. Both need the identical view, so this is a loader and not a
    second walk - :func:`files_reached_by_tests` still does the walking, and
    the two callers therefore cannot disagree about which files a test reaches.

    One bulk read rather than the reverse walk's per-level ``IN`` queries. That
    walk is seeded with a change's files; this question is seeded with the
    repository, and a per-level ``IN`` list over every file is the shape it was
    explicitly not built for.

    The view carries no call-site lines: reachability reads only ``declares``
    and the forward/reverse adjacency, and ``call_lines_json`` was most of the
    read's cost (measured on this repository, 189k edges: 8.4 s cold with the
    column, under 2 s without it).
    """
    wanted = ["defines", *sorted(EXECUTION_EDGE_TYPES)]
    params: dict[str, Any] = {"repo_id": repo_id}
    ets = _in_clause("e", wanted, params)
    rows = await session.execute(
        text(
            "SELECT source_node_id, target_node_id, edge_type, resolution_origin "
            "FROM graph_edges WHERE repository_id = :repo_id "
            f"AND edge_type IN ({ets}) "
            "ORDER BY source_node_id, target_node_id, edge_type"
        ),
        params,
    )
    # No call or spawn lines here: test reachability reads only forward/reverse,
    # never first-hop sites, ``spawn_only`` or roles, and a spawned callee is
    # still reached.
    return ExecutionGraphIndex(
        edge_rows=((src, dst, edge_type, origin, None) for src, dst, edge_type, origin in rows)
    )


async def load_test_files(session: AsyncSession, repo_id: str) -> set[str]:
    """Paths of every file node ingestion classified as a test, test-tree support modules aside."""
    res = await session.execute(
        select(GraphNode.node_id).where(
            GraphNode.repository_id == repo_id,
            GraphNode.is_test == True,  # noqa: E712
        )
    )
    return {row[0] for row in res.all() if not is_test_support_module(row[0])}


# Answers kept in process per (database, repository, index stamp), so one
# request reads the test files once whoever asks. Ceiling: a per-file reach is
# still walked once per index; persisting it at index time (the engine's
# ``RepoTestIndex.reached_files`` set, stored as a per-file bool) is the upgrade path.
_cache = IndexStampCache(32)


def clear_test_map_cache() -> None:
    _cache.clear()


async def cached_test_files(session: AsyncSession, repo_id: str) -> frozenset[str]:
    """:func:`load_test_files`, read once per index state; frozen because it is shared."""
    key = await _cache.key(session, repo_id, "test_files")
    if key in _cache:
        return _cache.get(key)
    return _cache.remember(key, frozenset(await load_test_files(session, repo_id)))


async def cached_file_paths(session: AsyncSession, repo_id: str) -> frozenset[str]:
    """Every indexed file path, read once per index state."""
    key = await _cache.key(session, repo_id, "file_paths")
    if key in _cache:
        return _cache.get(key)
    res = await session.execute(
        select(GraphNode.node_id).where(
            GraphNode.repository_id == repo_id, GraphNode.node_type == "file"
        )
    )
    return _cache.remember(key, frozenset(row[0] for row in res.all()))


async def _cached_chained_files(session: AsyncSession, repo_id: str) -> frozenset[str]:
    """Every file a chain of imports leads to from a test, read once per index state."""
    key = await _cache.key(session, repo_id, "chained_files")
    if key in _cache:
        return _cache.get(key)
    graph, _wide = await cached_import_graphs(session, repo_id)
    return _cache.remember(key, graph.loaded_by(await cached_test_files(session, repo_id)))


async def warm_test_reach(session: AsyncSession, repo_id: str) -> None:
    """Read what every :func:`any_tests_reaching` shares, before several run on *session* at once.

    The first read of the masks opens a savepoint, which a second task using
    the same session at that moment breaks. Never raises: a read that fails
    here fails again where it is needed, and is answered there.
    """
    try:
        await cached_test_masks(session, repo_id)
        await _cached_chained_files(session, repo_id)
    except Exception:
        _log.debug("warming the test reach of %s failed", repo_id, exc_info=True)


async def cached_hub_files(session: AsyncSession, repo_id: str) -> frozenset[str]:
    """:func:`~.hubs.call_hub_files` by the stored call edges, read once per index state."""
    key = await _cache.key(session, repo_id, "hubs")
    if key in _cache:
        return _cache.get(key)
    params: dict[str, Any] = {"repo_id": repo_id}
    ets = _in_clause("e", sorted(EXECUTION_EDGE_TYPES), params)
    bad = _in_clause("o", sorted(UNRELIABLE_CALL_ORIGINS), params)
    rows = await session.execute(
        text(
            "SELECT target_node_id, COUNT(DISTINCT source_node_id) FROM graph_edges "
            f"WHERE repository_id = :repo_id AND edge_type IN ({ets}) "
            f"AND (resolution_origin IS NULL OR resolution_origin NOT IN ({bad})) "
            "GROUP BY target_node_id"
        ),
        params,
    )
    test_files = await cached_test_files(session, repo_id)
    return _cache.remember(key, call_hub_files(dict(rows.all()), test_files))


async def cached_files_reached_by_tests(session: AsyncSession, repo_id: str) -> frozenset[str]:
    """:func:`files_reached_by_tests` over the stored graph, walked once per index state.

    The answer moves only when an index run rewrites the graph, so the bulk
    edge read is paid once per index.
    """
    key = await _cache.key(session, repo_id, "files_reached")
    if key in _cache:
        return _cache.get(key)
    test_files = set(await cached_test_files(session, repo_id))
    view = await call_graph_from_db(session, repo_id)
    return _cache.remember(key, frozenset(files_reached_by_tests(view, test_files)))


#: The ``read_snapshots`` kind that keeps :func:`cached_test_masks` across
#: processes; listed in ``read_snapshots.SELF_KEYED_KINDS``.
MASKS_SNAPSHOT_KIND = "test_masks"


def _masks_snapshot_key(stamp: tuple[Any, ...]) -> str:
    return snapshot_key(MASKS_SNAPSHOT_KIND, stamp)


async def cached_test_masks(
    session: AsyncSession,
    repo_id: str,
    *,
    store: bool = True,
    held: Mapping[str, bytes | None] | None = None,
) -> dict[str, frozenset[str]]:
    """:func:`~.mocks.replaced_files` for the stored test files, read from the checkout.

    Read once per index state, like the graph it pairs with: from this
    process's cache, else the stored copy (:func:`write_test_masks_snapshot`
    at index time), else built here and stored for the next process
    (:func:`~repowise.core.persistence.read_snapshots.build_and_store`), so a
    store whose copy predates this version pays the build once, not on every
    server start. Building reads and parses every test file, which is most of
    a first call's cost on a large repository. A test edited since the index
    is read as indexed, like the import edges the masks are applied to; the
    next update reads the edit. No checkout on disk means no masks, so every
    test keeps its reach.

    Not stored: a build with no checkout to read (a later reader may have
    one), and a build
    for a writer: ``store=False``, or a session inside a savepoint, which is
    an index run writing its own views (a second connection committing under
    its open read would fail its later flush).

    *held* is what an index run still holds of the checkout (``None`` for a file
    it does not), read in place of the disk.
    """
    key = await _cache.key(session, repo_id, "masks")
    if key in _cache:
        return _cache.get(key)
    snap_key = _masks_snapshot_key(key[2])
    stored = await read_snapshot(session, repo_id, MASKS_SNAPSHOT_KIND, snap_key)
    if isinstance(stored, dict):
        return _cache.remember(key, _masks_from_json(stored))
    if not store or session.in_nested_transaction():
        masks, _complete = await _build_test_masks(session, repo_id, held)
        return _cache.remember(key, masks)

    built: list[dict[str, frozenset[str]]] = []

    async def build(on: AsyncSession) -> dict[str, list[str]] | None:
        masks, complete = await _build_test_masks(on, repo_id, held)
        built.append(masks)
        # A null payload reads as a miss, so the next reader builds again.
        return _masks_to_json(masks) if complete else None

    await build_and_store(session, repo_id, MASKS_SNAPSHOT_KIND, snap_key, build)
    return _cache.remember(key, built[-1])


def _masks_to_json(masks: Mapping[str, frozenset[str]]) -> dict[str, list[str]]:
    return {test: sorted(hits) for test, hits in sorted(masks.items())}


def _masks_from_json(stored: Mapping[str, list[str]]) -> dict[str, frozenset[str]]:
    return {test: frozenset(hits) for test, hits in stored.items()}


async def write_test_masks_snapshot(session: AsyncSession, repo_id: str) -> bool:
    """Store :func:`cached_test_masks` under the index state it was built from."""

    async def build() -> dict[str, list[str]]:
        return _masks_to_json(await cached_test_masks(session, repo_id, store=False))

    key = _masks_snapshot_key(await index_stamp(session, repo_id))
    return await refresh_snapshot(session, repo_id, MASKS_SNAPSHOT_KIND, key, build)


async def _build_test_masks(
    session: AsyncSession, repo_id: str, held: Mapping[str, bytes | None] | None = None
) -> tuple[dict[str, frozenset[str]], bool]:
    """The masks, and whether the checkout they are read from was there.

    A test file missing from a checkout that is there was deleted since the
    index, so a build without it is final. A checkout that is not there (a
    drive not mounted, a moved clone) may be back for the next reader, and so
    may one that reads none of the test files it should hold (an empty mount
    point, a clone being made again).
    """
    root = (
        await session.execute(select(Repository.local_path).where(Repository.id == repo_id))
    ).scalar_one_or_none()
    tests = [t for t in await cached_test_files(session, repo_id) if t.endswith(MASKABLE_SUFFIXES)]
    texts = await asyncio.to_thread(_read_texts, root, tests, held or {}) if root else None
    if texts is None or (tests and not texts):
        return {}, False
    # No test at all goes on: the last one's reading leaves the store.
    files = await _file_paths(session, repo_id)
    # The first build parses every test file, seconds of CPU on a large repository:
    # off the event loop, so a server keeps answering other requests meanwhile.
    return await asyncio.to_thread(_masks_from_texts, get_repowise_dir(root), texts, files), True


def _masks_from_texts(
    cache_dir: Path, texts: dict[str, str], files: set[str]
) -> dict[str, frozenset[str]]:
    facts = MockFacts(cache_dir)
    masks = replaced_files(texts, files, facts)
    facts.save()
    return masks


def _read_texts(
    root: str, paths: list[str], held: Mapping[str, bytes | None]
) -> dict[str, str] | None:
    """``{path: text}`` for the files under *root* that read; ``None`` when *root* is gone.

    A file in *held* is not opened: thousands of small reads take seconds on Windows.
    """
    base = Path(root)
    if not base.is_dir():
        return None
    out: dict[str, str] = {}
    for path in paths:
        try:
            body = held.get(path)
            file = (base / path).open("rb") if body is None else BytesIO(body)
            # One decoder, so a held file and a read one give the same text.
            with TextIOWrapper(file, encoding="utf-8", errors="replace") as text:
                out[path] = text.read()
        except OSError:
            continue
    return out


async def _file_paths(session: AsyncSession, repo_id: str) -> set[str]:
    res = await session.execute(
        select(GraphNode.node_id).where(
            GraphNode.repository_id == repo_id, GraphNode.node_type == "file"
        )
    )
    return {row[0] for row in res.all()}


#: The states of a path some test leads to, by whatever route.
_KNOWN_STATES = frozenset({"reached", "cannot_tell", "mocked_only"})


async def any_tests_reaching(
    session: AsyncSession,
    repo_id: str,
    targets: Collection[str],
    *,
    rank: bool = True,
) -> dict[str, ReachRow]:
    """What is known about each target's tests; a target left out is ``unreached``.

    The one rule every surface reads: the ``reached``, ``cannot_tell`` and
    ``mocked_only`` rows of :func:`reach_states_from_db`,
    masked by :func:`cached_test_masks`: the call and import tiers
    :func:`tests_reaching_by_tier` runs at its defaults (so the two never
    disagree about a file it answers), the helper and barrel hop, and a test
    named for the file. The whole import closure then only says ``cannot_tell``,
    so absence is a claim.
    Cached per index state.
    """
    seeds = tuple(sorted(set(targets)))
    cache_tag = "any_reach" if rank else "any_reach_rankfree"
    key = await _cache.key(session, repo_id, cache_tag, seeds)
    if key in _cache:
        return _cache.get(key)
    test_files = set(await cached_test_files(session, repo_id))
    masks = await cached_test_masks(session, repo_id)
    files = await cached_file_paths(session, repo_id)

    def named(left: list[str]) -> dict[str, ReachedBy]:
        return tests_named_for(left, test_files, files)

    rows = await drive(
        states_walk(list(seeds), test_files, masks=masks, rank=rank, named=named), session, repo_id
    )
    found = {path: row for path, row in rows.items() if row.state in _KNOWN_STATES}
    return _cache.remember(key, found)


async def any_reached(
    session: AsyncSession, repo_id: str, targets: Collection[str]
) -> dict[str, ReachRow]:
    """:func:`any_tests_reaching` without the ranking, for views that only need the states."""
    return await any_tests_reaching(session, repo_id, targets, rank=False)


#: The ``read_snapshots`` kind that keeps :func:`stored_reach_states` across
#: processes. Not self-keyed: any write to a store it may read (graph edges
#: among them, which the index stamp does not count) drops the row, and the
#: key's index stamp is checked as well.
REACH_STATES_SNAPSHOT_KIND = "test_reach_states"


async def stored_reach_states(
    session: AsyncSession, repo_id: str, targets: Collection[str]
) -> dict[str, ReachState]:
    """The state of each target :func:`any_tests_reaching` answers, kept across processes.

    For a question seeded with most of the repository, as the Tests page asks:
    the walk runs one query per level over the whole edge table, seconds on a
    large graph, and this process's cache alone made every new process pay it.
    The first reader stores the answer for the next
    (:func:`~repowise.core.persistence.read_snapshots.build_and_store`), keyed
    by the index state and the seeds asked about, under the same guards as
    :func:`cached_test_masks`: nothing is stored without a checkout (the walk
    then runs without masks) or from a session inside a writer's savepoint.
    One row per repository: another seed set replaces it.
    """
    seeds = tuple(sorted(set(targets)))
    key = await _cache.key(session, repo_id, "reach_states", seeds)
    if key in _cache:
        return dict(_cache.get(key))
    digest = hashlib.sha256(json.dumps(seeds).encode("utf-8")).hexdigest()
    snap_key = snapshot_key(REACH_STATES_SNAPSHOT_KIND, key[2], digest)
    stored = await read_snapshot(session, repo_id, REACH_STATES_SNAPSHOT_KIND, snap_key)
    if isinstance(stored, dict):
        return dict(_cache.remember(key, stored))

    async def walk(on: AsyncSession) -> dict[str, ReachState]:
        # Rank-free: ranking orders a file's tests, never whether it has one.
        rows = await any_tests_reaching(on, repo_id, seeds, rank=False)
        return {path: rows[path].state for path in sorted(rows)}

    if session.in_nested_transaction():
        # A writer's own, possibly uncommitted, graph: kept out of the shared cache.
        return await walk(session)
    if not await _checkout_present(session, repo_id):
        return dict(_cache.remember(key, await walk(session)))
    built: list[dict[str, ReachState]] = []

    async def build(on: AsyncSession) -> dict[str, ReachState]:
        built.append(await walk(on))
        return built[-1]

    await build_and_store(session, repo_id, REACH_STATES_SNAPSHOT_KIND, snap_key, build)
    return dict(_cache.remember(key, built[-1]))


async def _checkout_present(session: AsyncSession, repo_id: str) -> bool:
    """Whether the checkout is there to read: a directory holding something,
    since a drive not mounted can leave an empty mount point behind."""
    root = (
        await session.execute(select(Repository.local_path).where(Repository.id == repo_id))
    ).scalar_one_or_none()
    return bool(root) and await asyncio.to_thread(_non_empty_dir, Path(root))


def _non_empty_dir(path: Path) -> bool:
    try:
        return path.is_dir() and next(path.iterdir(), None) is not None
    except OSError:
        return False


async def reach_states_from_db(
    session: AsyncSession,
    repo_id: str,
    paths: Collection[str],
    *,
    changed_tests: Collection[str] = frozenset(),
    contents: Mapping[str, str | bytes] | None = None,
    masks: Mapping[str, Collection[str]] | None = None,
) -> dict[str, ReachRow]:
    """:func:`~.walk.reach_states` over the stored graph, with the origin gate on.

    Code that owes no test (generated, vendored, build, tooling, docs example,
    migration; the stored ``code_origin``, else the path) reads
    ``not_applicable``.
    """
    test_files = set(await cached_test_files(session, repo_id))
    files = await cached_file_paths(session, repo_id)
    walk = states_walk(
        list(paths),
        test_files,
        changed_tests=changed_tests,
        contents=contents,
        masks=masks,
        origins=await stored_origins(session, repo_id, list(paths)),
        named=lambda left: tests_named_for(left, test_files, files),
    )
    return await drive(walk, session, repo_id)


async def stored_origins(
    session: AsyncSession, repo_id: str, paths: list[str] | None
) -> dict[str, str | None]:
    """The stored ``health_file_metrics.code_origin`` of *paths*, one read per batch; unscored paths are absent.

    ``None`` reads every scored file in one read.
    """
    out: dict[str, str | None] = {}
    if paths is None:
        res = await session.execute(
            select(HealthFileMetric.file_path, HealthFileMetric.code_origin).where(
                HealthFileMetric.repository_id == repo_id
            )
        )
        return dict(res.tuples().all())
    paths = list(dict.fromkeys(paths))
    for start in range(0, len(paths), _IN_BATCH):
        res = await session.execute(
            select(HealthFileMetric.file_path, HealthFileMetric.code_origin).where(
                HealthFileMetric.repository_id == repo_id,
                HealthFileMetric.file_path.in_(paths[start : start + _IN_BATCH]),
            )
        )
        out.update(res.tuples().all())
    return out


async def tests_reaching_through_helpers(
    session: AsyncSession, repo_id: str, targets: list[str], test_files: set[str]
) -> dict[str, ReachedBy]:
    """:func:`~.walk.helper_walk` over the stored graph."""
    return await drive(helper_walk(targets, test_files), session, repo_id)


async def placed_test_files(session: AsyncSession, repo_id: str) -> set[str]:
    """Test files with a resolved dependency edge into a non-test file of the repository.

    Only these can be found by walking back from a changed file; a test with
    none (every import unresolved, or it only runs a subprocess) is invisible.
    An edge into test material (a conftest, a helper) or a third-party module
    (``external:``) does not count: it says nothing about which of the
    repository's files the test exercises.
    """
    params: dict[str, Any] = {"repo_id": repo_id, "is_test": True, "not_test": False}
    ets = _in_clause("e", sorted(FILE_DEPENDENCY_EDGE_TYPES), params)
    rows = await session.execute(
        text(
            "SELECT DISTINCT e.source_node_id FROM graph_edges e "
            "JOIN graph_nodes s ON s.repository_id = e.repository_id "
            "AND s.node_id = e.source_node_id "
            "JOIN graph_nodes t ON t.repository_id = e.repository_id "
            "AND t.node_id = e.target_node_id "
            f"WHERE e.repository_id = :repo_id AND e.edge_type IN ({ets}) "
            "AND s.is_test = :is_test AND t.is_test = :not_test AND t.node_type = 'file' "
            "AND t.node_id NOT LIKE 'external:%'"
        ),
        params,
    )
    return {row[0] for row in rows}


async def cached_placement(
    session: AsyncSession, repo_id: str
) -> tuple[frozenset[str], dict[str, str], frozenset[str]]:
    """Placed, always-run and unscanned test files, read once per index state.

    Every selection asks all three and each is a scan of the graph, so a
    process serving many calls on one index reads them once. Shared: the
    mapping is copied on the way out, the sets are frozen.
    """
    key = await _cache.key(session, repo_id, "placement")
    if key not in _cache:
        placed = frozenset(await placed_test_files(session, repo_id))
        always = await always_run_test_files(session, repo_id)
        unscanned = frozenset(await unscanned_test_files(session, repo_id))
        _cache.remember(key, (placed, always, unscanned))
    placed, always, unscanned = _cache.get(key)
    return placed, dict(always), unscanned


async def always_run_test_files(session: AsyncSession, repo_id: str) -> dict[str, str]:
    """``{test file: why}`` for the tests the indexer found the graph cannot see into.

    Stored per file at index time (``repowise.core.ingestion.always_run``), so
    this is one indexed read, never a scan of the test files.
    """
    res = await session.execute(
        select(GraphNode.node_id, GraphNode.always_run_reason).where(
            GraphNode.repository_id == repo_id,
            GraphNode.always_run_reason.is_not(None),
            GraphNode.always_run_reason != "",
        )
    )
    return {node_id: reason for node_id, reason in res.all()}


async def unscanned_test_files(session: AsyncSession, repo_id: str) -> set[str]:
    """Judged test files the indexer never stamped (an index built before the check).

    A stamped test holds ``""`` when it is ordinary, so ``NULL`` means unknown,
    not "nothing found": such a test may walk the tree unseen.
    """
    from repowise.core.ingestion.always_run import is_judged_test

    res = await session.execute(
        select(GraphNode.node_id).where(
            GraphNode.repository_id == repo_id,
            GraphNode.node_type == "file",
            GraphNode.is_test == True,  # noqa: E712
            GraphNode.always_run_reason.is_(None),
        )
    )
    return {node_id for (node_id,) in res.all() if is_judged_test(node_id)}


async def dependency_path(
    session: AsyncSession, repo_id: str, source: str, targets: Collection[str], max_depth: int = 64
) -> list[str]:
    """The shortest file-dependency route from *source* to any of *targets*, ends included.

    ``[]`` when none is found within *max_depth* hops. Breadth-first, one ``IN``
    query per level, over the same edges the import walk follows
    (``FILE_DEPENDENCY_EDGE_TYPES``, every resolution origin). Ceiling: a test
    found through the call walk alone may have no such route; following call
    edges with ``UNRELIABLE_CALL_ORIGINS`` excluded is the upgrade path.
    """
    goals = set(targets)
    parent: dict[str, str | None] = {source: None}
    frontier = [source]
    for _ in range(max_depth):
        if not frontier or goals & parent.keys():
            break
        level, frontier = frontier, []
        for dependent, dependency in await _edges_from(
            session, repo_id, level, sorted(FILE_DEPENDENCY_EDGE_TYPES)
        ):
            if dependency not in parent:
                parent[dependency] = dependent
                frontier.append(dependency)
    hit = goals & parent.keys()
    if not hit:
        return []
    route, node = [], min(hit)
    while node is not None:
        route.append(node)
        node = parent[node]
    return route[::-1]


async def tests_reaching(
    session: AsyncSession,
    repo_id: str,
    targets: list[str],
    *,
    call_depth: int = DEFAULT_CALL_DEPTH,
    import_depth: int = DEFAULT_MAX_DEPTH,
    test_files: set[str] | None = None,
) -> dict[str, list[str]]:
    """Test files that reach each of *targets*, keyed by target path.

    Targets nothing reaches are absent from the result. An empty dict is
    "no test reaches these"; the caller decides whether that reads as untested
    or as unknown.
    """
    found = await tests_reaching_by_tier(
        session,
        repo_id,
        targets,
        call_depth=call_depth,
        import_depth=import_depth,
        test_files=test_files,
    )
    return {target: reached.tests for target, reached in found.items()}


async def tests_reaching_by_tier(
    session: AsyncSession,
    repo_id: str,
    targets: list[str],
    *,
    call_depth: int = DEFAULT_CALL_DEPTH,
    import_depth: int = DEFAULT_MAX_DEPTH,
    symbol_seeds: Mapping[str, Collection[str]] | None = None,
    test_files: set[str] | None = None,
    avoid: Collection[str] = frozenset(),
    import_graph: ImportGraph | None = None,
    hubs: Collection[str] = frozenset(),
    helpers: bool = False,
    groups: Mapping[str, Collection[str]] | None = None,
    rank: bool = True,
) -> dict[str, ReachedBy]:
    """:func:`tests_reaching`, also saying which tier answered each target.

    *helpers* adds the helper or barrel hop and the package walk
    (:func:`~.walk.package_walk`) for the targets both tiers leave
    unanswered: the bar a caller must clear before it says "no test
    reaches this" (``pr_blast.file_tests``).

    *hubs* (:func:`cached_hub_files`) tags the call-tier tests that reach a
    target only through a hub, and lists them last (``ReachedBy.transitive``).

    *test_files* is :func:`load_test_files`'s answer, for a caller that walks
    more than once and need not read it twice. A target may be a symbol id
    (``path::name``); its tests are ranked against the file part.

    *symbol_seeds* narrows the call walk for the targets it names: the walk
    enters at exactly those symbol ids instead of at every symbol the file
    declares. A target it does not name, or names with no ids, keeps the
    ``defines`` lookup, and the
    import tier stays file-level either way.

    *avoid* names files the call walk does not pass reach through, except
    into a target's own symbols. The import tier is
    one hop, so it never passes through anything.

    *groups* names targets that stand for a set of files, walked as one unit
    and answered once (:func:`~.walk.tier_walk`).

    *import_graph* (:func:`load_import_graph`) answers the import tier's
    levels from memory, for a caller that walks deep or more than once.

    ``rank=False`` lists the tests by path, for a caller that asks only which.

    The walk is :func:`~.walk.tier_walk`, by default without those: the call walk
    first, then the import walk seeded with only the targets it left
    unanswered, so the weaker tier never speaks over the stronger one and
    costs nothing where the stronger one already spoke.

    Both walks are attributed: they run backwards from the targets carrying the
    seed each visited node came from, so the answer says *which* target each
    test guards rather than only that some test does. That is why these are
    separate walks rather than a filter over the forward one, and it stays cheap
    because the seed set is a change's files, not the repository - one ``IN``
    query per level, which is the shape ``pr_blast._transitive_affected``
    already uses.
    """
    if not any(targets):
        return {}
    if test_files is None:
        test_files = await cached_test_files(session, repo_id)
    walk = tier_walk(
        list(targets),
        test_files,
        call_depth=call_depth,
        import_depth=import_depth,
        symbol_seeds=symbol_seeds,
        avoid=avoid,
        helpers=helpers,
        hubs=hubs,
        groups=groups,
        rank=rank,
    )
    return await drive(walk, session, repo_id, import_graph=import_graph)


async def reach_into_symbols(
    session: AsyncSession,
    repo_id: str,
    symbol_ids: Collection[str],
    test_files: set[str],
    *,
    max_depth: int = DEFAULT_CALL_DEPTH,
    avoid: Collection[str] = frozenset(),
) -> dict[str, dict[str, ReachDistance]]:
    """Tests that call into each symbol id, keyed by the symbol, with their hops.

    The file walk answers "does a test reach this file"; this one answers how
    close each test gets to one symbol in it, which is what decides which of a
    file's many tests to run first after changing that symbol.
    """
    seeds = sorted({symbol for symbol in symbol_ids if symbol})
    if not seeds or not test_files:
        return {}
    walk = call_walk(
        seeds,
        test_files,
        max_depth,
        symbol_seeds={symbol: (symbol,) for symbol in seeds},
        avoid=avoid,
    )
    return await drive(walk, session, repo_id)


#: How a barrel refers to each name of a file, by barrel and file; ``"*"`` is the whole file.
_BarrelLinks = dict[tuple[str, str], dict[str, ReferenceKind]]


@dataclass(frozen=True, slots=True)
class ImportsByTest:
    """What each test takes from a file, keyed by file then test.

    ``names`` holds the names it imports; an empty set is an import of the
    module itself. ``kinds`` says how the test's code refers to each name, and to
    the file under ``""``: a test linked only by a framework has none.
    """

    names: dict[str, dict[str, frozenset[str]]] = field(default_factory=dict)
    kinds: dict[str, dict[str, dict[str, ReferenceKind]]] = field(default_factory=dict)

    def add(
        self, target: str, test: str, names: frozenset[str], kind: ReferenceKind | None
    ) -> None:
        by_test = self.names.setdefault(target, {})
        by_test[test] = by_test.get(test, frozenset()) | names
        if kind is not None:
            _note(self.kinds.setdefault(target, {}).setdefault(test, {}), ("", *names), kind)


def _note(
    kinds: dict[str, ReferenceKind], names: Collection[str], kind: ReferenceKind | None
) -> None:
    """Record *kind* for each name; an import statement says more than another use."""
    if kind is not None:
        kinds.update({name: kind for name in names if kind == "imports" or name not in kinds})


async def imports_by_test(
    session: AsyncSession, repo_id: str, files: Collection[str], test_files: set[str]
) -> ImportsByTest:
    """The names each test file imports from each of *files*, and how it refers to it.

    One hop, plus one through a re-export barrel (``index.ts``, ``__init__.py``)
    that imports the file: a test importing ``foo`` from the barrel imports it
    from the file. What a test names, not what it reaches.
    """
    out = ImportsByTest()
    targets = sorted({path for path in files if path})
    if not targets or not test_files:
        return out
    barrels: dict[str, dict[str, frozenset[str]]] = {}
    links: _BarrelLinks = {}
    for source, target, names, kind in await _import_rows(session, repo_id, targets):
        if source in test_files:
            out.add(target, source, names, kind)
        elif PurePosixPath(source).name in BARREL_FILENAMES:
            barrels.setdefault(source, {})[target] = names
            _note(links.setdefault((source, target), {}), names or ("*",), kind)
    if barrels:
        await _add_barrel_imports(session, repo_id, barrels, links, test_files, out)
    return out


async def _add_barrel_imports(
    session: AsyncSession,
    repo_id: str,
    barrels: dict[str, dict[str, frozenset[str]]],
    links: _BarrelLinks,
    test_files: set[str],
    out: ImportsByTest,
) -> None:
    """Credit each test importing a barrel with the names the barrel passes on from each file."""
    for source, barrel, names, kind in await _import_rows(session, repo_id, sorted(barrels)):
        if source not in test_files:
            continue
        for target, exported in barrels[barrel].items():
            # ``export *`` passes every name on; otherwise only the ones it re-exports.
            passed = names if not exported or "*" in exported else names & exported
            if passed or not names:
                out.add(target, source, passed, None)
                link = links[barrel, target]
                for name in passed or link:
                    out.add(target, source, passed & {name}, _through_barrel(link, name, kind))


def _through_barrel(
    link: Mapping[str, ReferenceKind], name: str, kind: ReferenceKind | None
) -> ReferenceKind | None:
    """How a test that refers to a barrel by *kind* refers to *name* of the barrel's file:
    only as strong as the weaker of the two links."""
    first = {link.get(name), link.get("*")}
    if kind is None or first == {None}:
        return None
    return kind if "imports" in first else "uses"


async def imported_names(
    session: AsyncSession, repo_id: str, targets: list[str]
) -> list[tuple[str, str, frozenset[str]]]:
    """``(importer, imported file, names)`` for every import edge into *targets*."""
    return [row[:3] for row in await _import_rows(session, repo_id, targets)]


async def _import_rows(
    session: AsyncSession, repo_id: str, targets: list[str]
) -> list[tuple[str, str, frozenset[str], ReferenceKind | None]]:
    """:func:`imported_names`, with how the importer's code refers to the file."""
    shared: dict[str, Any] = {"repo_id": repo_id}
    ets = _in_clause("e", sorted(FILE_DEPENDENCY_EDGE_TYPES), shared)
    targets = list(dict.fromkeys(targets))
    out = []
    for start in range(0, len(targets), _IN_BATCH):
        params = dict(shared)
        tgt = _in_clause("p", targets[start : start + _IN_BATCH], params)
        rows = await session.execute(
            text(
                "SELECT source_node_id, target_node_id, imported_names_json, edge_type, hint_source "
                "FROM graph_edges "
                "WHERE repository_id = :repo_id "
                f"AND target_node_id IN ({tgt}) AND edge_type IN ({ets})"
            ),
            params,
        )
        out.extend(
            (source, target, _names_of(names), reference_kind(edge_type, hint, source, target))
            for source, target, names, edge_type, hint in rows
        )
    return out


def _names_of(names_json: str | None) -> frozenset[str]:
    """The names an import edge records; unreadable JSON records none."""
    try:
        names = json.loads(names_json or "[]")
    except (TypeError, ValueError):
        return frozenset()
    return frozenset(n for n in names if isinstance(n, str))


async def load_import_graph(session: AsyncSession, repo_id: str) -> ImportGraph:
    """The edges the import walk follows (``_edges_into`` over every file), in one read."""
    params: dict[str, Any] = {"repo_id": repo_id}
    ets = _in_clause("e", sorted(FILE_DEPENDENCY_EDGE_TYPES), params)
    rows = await session.execute(
        text(
            "SELECT DISTINCT source_node_id, target_node_id FROM graph_edges "
            f"WHERE repository_id = :repo_id AND edge_type IN ({ets}){_LEGACY_CONFTEST_FILTER}"
            f"{_runs_filter(params)}"
        ),
        params,
    )
    importers: dict[str, list[str]] = {}
    for source, target in rows:
        importers.setdefault(target, []).append(source)
    # Sorted, so a bounded walk does not depend on the order rows come back in.
    return ImportGraph({t: tuple(sorted(s)) for t, s in importers.items()})


async def load_time_importers(session: AsyncSession, repo_id: str) -> ImportGraph:
    """The import edges that run when a module loads, reversed: type-only and deferred
    (function-body) imports left out, as cycle detection leaves them out."""
    rows = await session.execute(
        text(
            "SELECT DISTINCT source_node_id, target_node_id FROM graph_edges "
            "WHERE repository_id = :repo_id AND edge_type = 'imports' "
            "AND type_only = :no AND deferred = :no"
        ),
        {"repo_id": repo_id, "no": False},
    )
    importers: dict[str, list[str]] = {}
    for source, target in rows:
        importers.setdefault(target, []).append(source)
    return ImportGraph({t: tuple(sorted(s)) for t, s in importers.items()})


async def cached_import_graphs(
    session: AsyncSession, repo_id: str
) -> tuple[ImportGraph, ImportGraph]:
    """:func:`load_import_graph` and its :meth:`~ImportGraph.with_package_inits`,
    read once per index state. Shared, so neither is changed by a reader."""
    key = await _cache.key(session, repo_id, "import_graphs")
    if key in _cache:
        return _cache.get(key)
    graph = await load_import_graph(session, repo_id)
    return _cache.remember(key, (graph, graph.with_package_inits()))


async def cached_call_importers(session: AsyncSession, repo_id: str) -> ImportGraph:
    """Every execution edge between two files, reversed as :class:`ImportGraph` holds
    them, read once per index state.

    A call can reach a file its caller does not import (a dispatch to an
    override, a framework binding), so a walk over files that must miss no
    route reads these beside the imports. Name-guessed calls stay in: they
    only add reach.
    """
    key = await _cache.key(session, repo_id, "call_importers")
    if key in _cache:
        return _cache.get(key)
    params: dict[str, Any] = {"repo_id": repo_id}
    ets = _in_clause("e", sorted(EXECUTION_EDGE_TYPES), params)
    rows = await session.execute(
        text(
            "SELECT DISTINCT source_node_id, target_node_id FROM graph_edges "
            f"WHERE repository_id = :repo_id AND edge_type IN ({ets})"
        ),
        params,
    )
    importers: dict[str, set[str]] = {}
    for source, target in rows:
        caller, callee = file_of_symbol(source), file_of_symbol(target)
        if caller != callee:
            importers.setdefault(callee, set()).add(caller)
    return _cache.remember(key, ImportGraph({t: tuple(sorted(s)) for t, s in importers.items()}))


async def direct_dependents(
    session: AsyncSession, repo_id: str, files: list[str]
) -> dict[str, set[str]]:
    """Files with an import edge into each of *files*, or a call into a symbol it declares.

    One hop, no tests excluded: the direct callers and importers a change to
    them could have moved coverage through. A file with none is absent.
    """
    out: dict[str, set[str]] = {}
    for dependent, dependency in await _edges_into(
        session, repo_id, files, sorted(FILE_DEPENDENCY_EDGE_TYPES), frozenset()
    ):
        out.setdefault(dependency, set()).add(dependent)
    declared = await _edges_from(session, repo_id, files, ["defines"])
    owner = {symbol: path for path, symbol in declared}
    for caller, callee in await _edges_into(
        session, repo_id, sorted(owner), sorted(EXECUTION_EDGE_TYPES), UNRELIABLE_CALL_ORIGINS
    ):
        if (source := file_of_symbol(caller)) != owner[callee]:
            out.setdefault(owner[callee], set()).add(source)
    return out


# See :data:`~.maps.LEGACY_CONFTEST_HINT`.
_LEGACY_CONFTEST_FILTER = (
    " AND NOT (edge_type = 'dynamic_uses' "
    f"AND COALESCE(hint_source, '') = '{LEGACY_CONFTEST_HINT}')"
)


def _runs_filter(params: dict[str, Any]) -> str:
    """SQL leaving out the edges :func:`~.maps.never_runs` leaves out; binds into *params*."""
    params["never_runs"] = True
    sources = " OR ".join(f"source_node_id LIKE '%{s}'" for s in NEVER_RUN_SUFFIXES)
    return f" AND NOT (type_only = :never_runs AND ({sources}))"


def _reliable_filter(excluded: Collection[str], params: dict[str, Any]) -> str:
    """SQL leaving out the edges resolved in one of the *excluded* ways; binds into *params*."""
    if not excluded:
        return ""
    # NULL means the row predates the vocabulary, not "unknown", so it has
    # to survive the filter, and a bare NOT IN would drop it.
    bad = _in_clause("o", sorted(excluded), params)
    return f" AND (resolution_origin IS NULL OR resolution_origin NOT IN ({bad}))"


#: Edges a test file writes itself: imports and references, not the wiring a
#: test runner adds (a conftest or setup file reaches every test under it).
_AUTHORED_EDGE_TYPES = sorted(FILE_DEPENDENCY_EDGE_TYPES - {"framework"})


async def direct_importers(
    session: AsyncSession, repo_id: str, files: list[str]
) -> dict[str, set[str]]:
    """Per file of *files*, the files whose own code imports or references it, one hop."""
    rows = await _edges_into(session, repo_id, files, _AUTHORED_EDGE_TYPES, frozenset())
    out: dict[str, set[str]] = {}
    for source, target in rows:
        out.setdefault(target, set()).add(source)
    return out


async def _known_files(session: AsyncSession, repo_id: str, paths: list[str]) -> set[str]:
    """The subset of *paths* the index holds a node for."""
    out: set[str] = set()
    for start in range(0, len(paths), _IN_BATCH):
        batch = paths[start : start + _IN_BATCH]
        res = await session.execute(
            select(GraphNode.node_id).where(
                GraphNode.repository_id == repo_id,
                GraphNode.node_type == "file",
                GraphNode.node_id.in_(batch),
            )
        )
        out.update(row[0] for row in res.all())
    return out


def _in_clause(prefix: str, values: list[str], params: dict[str, Any]) -> str:
    """Bind *values* as ``:prefix0, :prefix1, ...`` and return the clause body."""
    params.update({f"{prefix}{i}": v for i, v in enumerate(values)})
    return ",".join(f":{prefix}{i}" for i in range(len(values)))


#: Values one ``IN`` list binds. SQLite refuses a statement with more variables
#: than SQLITE_MAX_VARIABLE_NUMBER (999 before 3.32, 32766 after), and the lists
#: below are a change's files or every file and symbol of a repository.
_IN_BATCH = 500


async def _edges_from(
    session: AsyncSession, repo_id: str, sources: list[str], edge_types: list[str]
) -> list[tuple[str, str]]:
    """``(source, target)`` pairs leaving *sources* along *edge_types*."""
    shared: dict[str, Any] = {"repo_id": repo_id}
    ets = _in_clause("e", edge_types, shared)
    out: list[tuple[str, str]] = []
    # Each source is in one batch only, so a pair is distinct across batches too.
    sources = list(dict.fromkeys(sources))
    for start in range(0, len(sources), _IN_BATCH):
        params = dict(shared)
        src = _in_clause("s", sources[start : start + _IN_BATCH], params)
        rows = await session.execute(
            text(
                "SELECT DISTINCT source_node_id, target_node_id FROM graph_edges "
                "WHERE repository_id = :repo_id "
                f"AND source_node_id IN ({src}) AND edge_type IN ({ets}){_runs_filter(params)}"
            ),
            params,
        )
        out.extend((s, t) for s, t in rows)
    return out


async def _edges_into(
    session: AsyncSession,
    repo_id: str,
    targets: list[str],
    edge_types: list[str],
    excluded_origins: frozenset[str],
) -> list[tuple[str, str]]:
    """``(source, target)`` pairs arriving at *targets* along *edge_types*.

    Raw text SQL with an ``IN`` list, matching ``pr_blast._transitive_affected``:
    the edge table is the one place a per-level parameterised ``IN`` beats
    loading every row, and the two walks should not disagree about how they read
    it.
    """
    shared: dict[str, Any] = {"repo_id": repo_id}
    ets = _in_clause("e", edge_types, shared)
    origin_filter = _reliable_filter(excluded_origins, shared) + _runs_filter(shared)
    out: list[tuple[str, str]] = []
    # Each target is in one batch only, so a pair is distinct across batches too.
    targets = list(dict.fromkeys(targets))
    for start in range(0, len(targets), _IN_BATCH):
        params = dict(shared)
        tgt = _in_clause("p", targets[start : start + _IN_BATCH], params)
        rows = await session.execute(
            text(
                "SELECT DISTINCT source_node_id, target_node_id FROM graph_edges "
                "WHERE repository_id = :repo_id "
                f"AND target_node_id IN ({tgt}) AND edge_type IN ({ets}){origin_filter}"
                f"{_LEGACY_CONFTEST_FILTER}"
            ),
            params,
        )
        out.extend((s, t) for s, t in rows)
    return out
