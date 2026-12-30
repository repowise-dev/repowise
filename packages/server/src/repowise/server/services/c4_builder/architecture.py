from __future__ import annotations

import contextlib
import json
import logging
import os
from bisect import bisect_left
from collections import defaultdict
from typing import Any, NamedTuple

from sqlalchemy import exists, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from repowise.core.entries.store import parse_entries
from repowise.core.ids import ExternalSystemId, file_path_of, render
from repowise.core.ingestion.models import CONTAINMENT_EDGE_TYPES, NON_CODE_EDGE_TYPES
from repowise.core.persistence import (
    ExternalSystem,
    GraphEdge,
    GraphNode,
)
from repowise.core.persistence.crud import (
    file_node_meta_from_kg_nodes,
    get_kg_layers,
    get_kg_node_meta,
    get_kg_project_meta,
    get_kg_tour_steps,
    upsert_kg_layers,
    upsert_kg_node_meta,
    upsert_kg_project_meta,
    upsert_kg_tour_steps,
)
from repowise.core.persistence.crud.analysis.dead_code import dead_file_paths
from repowise.core.persistence.models import GitMetadata, Page
from repowise.server.services.file_edges import load_file_edges

from .models import (
    ArchEdge,
    ArchitectureView,
    ArchLayer,
    ArchNode,
    ArchSubGroup,
    ArchTourStep,
    ExternalSystemView,
)

logger = logging.getLogger(__name__)

_ENTRY_POINT_NAMES = frozenset(
    {
        "main.py",
        "app.py",
        "cli.py",
        "index.ts",
        "index.js",
        "index.tsx",
        "index.jsx",
        "server.py",
        "server.ts",
        "__main__.py",
        "manage.py",
    }
)

# Not "contains": that is a knowledge-graph *export* label derived from
# defines/has_method, never a persisted edge_type, so it would match nothing.
_SYMBOL_EDGE_TYPES = CONTAINMENT_EDGE_TYPES

_EXT_MAP = {
    ".py": "python",
    ".pyx": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".kt": "kotlin",
    ".cs": "csharp",
    ".rb": "ruby",
    ".swift": "swift",
    ".cpp": "cpp",
    ".c": "c",
}


async def _external_views(
    session: AsyncSession,
    repo_id: str,
) -> list[ExternalSystemView]:
    result = await session.execute(
        select(ExternalSystem).where(ExternalSystem.repository_id == repo_id)
    )
    rows = list(result.scalars())
    priority = {"framework": 3, "service": 2, "tool": 1, "library": 0}
    by_name: dict[str, ExternalSystem] = {}
    for row in rows:
        prev = by_name.get(row.name)
        if prev is None or priority.get(row.category, 0) > priority.get(prev.category, 0):
            by_name[row.name] = row

    views: list[ExternalSystemView] = []
    for name in sorted(by_name):
        row = by_name[name]
        views.append(
            ExternalSystemView(
                id=render(ExternalSystemId(name)),
                name=name,
                display_name=row.display_name or name,
                category=row.category,
                ecosystem=row.ecosystem,
                version=row.version,
                io_kind=row.io_kind,
            )
        )
    return views


def _classify_complexity(symbol_count: int, line_count: int = 0) -> str:
    if symbol_count <= 3 and line_count < 100:
        return "simple"
    if symbol_count > 15 or line_count > 500:
        return "complex"
    return "moderate"


def _tags_for(node_id: str, node_type: str, language: str) -> list[str]:
    tags: list[str] = []
    if node_type and node_type != "file":
        tags.append(node_type)
    if language:
        tags.append(language)
    parts = node_id.rsplit("/", 1)
    if len(parts) == 2:
        dirname = parts[0].rsplit("/", 1)[-1]
        if dirname:
            tags.append(dirname)
    return tags


def _top_dir(path: str) -> str:
    parts = path.split("/")
    return parts[0] if parts else path


def _percentile_ranks(values: list[float]) -> dict[int, float]:
    if not values:
        return {}
    sorted_vals = sorted(values)
    n = len(sorted_vals)
    result: dict[int, float] = {}
    for i, v in enumerate(values):
        rank = bisect_left(sorted_vals, v)
        result[i] = (rank / n) * 100.0
    return result


def _load_knowledge_graph(path: str) -> dict | None:
    """Read the curated knowledge-graph artifact, or ``None`` if unusable.

    The file is user-visible and hand-editable, so a trailing comma in it
    must not become a 500 on the architecture view — returning ``None``
    drops through to the community/directory rungs of the layer cascade.

    Parsing is not enough: ``"broken"`` and ``[]`` are valid JSON, and the
    readers below expect an object, so the shape is checked here rather than
    at every ``.get`` that follows.
    """
    if not path or not os.path.isfile(path):
        return None
    try:
        # Explicit utf-8: a bare open() decodes with the locale codec, so on a
        # default Windows install a non-ASCII knowledge graph cost the whole
        # C4 architecture view via the handler below.
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        logger.warning("kg_file_unreadable path=%s", path, exc_info=True)
        return None
    if not isinstance(data, dict):
        logger.warning("kg_file_not_an_object path=%s found=%s", path, type(data).__name__)
        return None
    return data


def _entries(raw: object) -> list[dict]:
    """The dict entries of a curated list, dropping anything that is not one.

    Every list in the artifact is hand-editable, so a scalar where an object
    belongs is a shape a user can produce. Skipping the bad entry keeps the
    rest of their curation.
    """
    if not isinstance(raw, list):
        return []
    return [entry for entry in raw if isinstance(entry, dict)]


def _file_paths(node_ids: object) -> list[str]:
    """Curated KG node ids to repo-relative file paths.

    KG ids carry a ``file:`` prefix the dependency graph does not use, and a
    layer's member list can also hold non-file ids — those resolve to nothing
    and are dropped rather than passed through as if they were paths.
    """
    if not isinstance(node_ids, list):
        return []
    return [p for p in (file_path_of(str(nid)) for nid in node_ids) if p]


def _sub_groups_from_raw(raw_sub_groups: object, node_ids: set[str]) -> list[dict]:
    """Map curated subGroups to plain dicts, dropping ids absent from the graph."""
    groups: list[dict] = []
    for sg in _entries(raw_sub_groups):
        mapped = _file_paths(sg.get("nodeIds", sg.get("node_ids", [])))
        matched = [nid for nid in mapped if nid in node_ids]
        if matched:
            groups.append(
                {
                    "id": sg.get("id", ""),
                    "name": sg.get("name", ""),
                    "node_ids": matched,
                }
            )
    return groups


def _layers_from_knowledge_graph(
    kg: dict,
    node_ids: set[str],
) -> list[dict]:
    layers = []
    for i, layer in enumerate(_entries(kg.get("layers"))):
        mapped = _file_paths(layer.get("nodeIds"))
        matched = [nid for nid in mapped if nid in node_ids]
        layers.append(
            {
                "id": layer.get("id", ""),
                "name": layer.get("name", ""),
                "description": layer.get("description", ""),
                "node_ids": matched,
                "display_order": layer.get("display_order", i),
                "sub_groups": _sub_groups_from_raw(layer.get("subGroups"), node_ids),
            }
        )
    return layers


def _layers_from_communities(
    nodes: list[GraphNode],
) -> list[dict]:
    groups: dict[int, list[str]] = defaultdict(list)
    meta: dict[int, str] = {}
    for n in nodes:
        if n.community_id and n.community_id > 0:
            groups[n.community_id].append(n.node_id)
            if n.community_meta_json and n.community_meta_json != "{}":
                meta[n.community_id] = n.community_meta_json

    layers = []
    for cid in sorted(groups):
        cm = {}
        if cid in meta:
            with contextlib.suppress(json.JSONDecodeError, TypeError):
                cm = json.loads(meta[cid])
        # The writer stores only ``label`` and ``cohesion`` in this blob;
        # there is no description to read back.
        layers.append(
            {
                "id": f"layer:community-{cid}",
                "name": cm.get("label") or f"Community {cid}",
                "description": "",
                "node_ids": groups[cid],
            }
        )
    return layers


def _layers_from_directories(nodes: list[GraphNode]) -> list[dict]:
    groups: dict[str, list[str]] = defaultdict(list)
    for n in nodes:
        if n.node_type == "file":
            groups[_top_dir(n.node_id)].append(n.node_id)

    return [
        {
            "id": f"layer:dir-{dirname}",
            "name": dirname,
            "description": "",
            "node_ids": nids,
        }
        for dirname, nids in sorted(groups.items())
    ]


def _tour_from_knowledge_graph(kg: dict) -> list[ArchTourStep]:
    steps = []
    for entry in _entries(kg.get("tour")):
        node_ids = _file_paths(entry.get("nodeIds"))
        target_path = entry.get("target_path")
        if not node_ids and target_path:
            # Curated steps address one file by path, not a nodeIds list.
            node_ids = [target_path]
        steps.append(
            ArchTourStep(
                order=entry.get("order", 0),
                title=entry.get("title", ""),
                description=entry.get("description", ""),
                node_ids=node_ids,
                target_path=target_path,
                layer_id=entry.get("layer_id"),
                reason=entry.get("reason", ""),
                depth=entry.get("depth"),
                kind=entry.get("kind", ""),
                page_type=entry.get("page_type"),
            )
        )
    return steps


def _layers_from_db(db_layers: list, node_ids: set[str]) -> list[dict]:
    layers = []
    for i, row in enumerate(db_layers):
        raw_ids = json.loads(row.node_ids_json) if row.node_ids_json else []
        mapped = _file_paths(raw_ids)
        matched = [nid for nid in mapped if nid in node_ids]
        raw_sub_groups_json = getattr(row, "sub_groups_json", None)
        raw_sub_groups = json.loads(raw_sub_groups_json) if raw_sub_groups_json else []
        layers.append(
            {
                "id": row.layer_id,
                "name": row.name,
                "description": row.description or "",
                "node_ids": matched,
                "display_order": getattr(row, "display_order", i),
                "sub_groups": _sub_groups_from_raw(raw_sub_groups, node_ids),
            }
        )
    return layers


def _tour_from_db(db_steps: list) -> list[ArchTourStep]:
    steps = []
    for row in db_steps:
        node_ids = json.loads(row.node_ids_json) if row.node_ids_json else []
        node_ids = _file_paths(node_ids)
        target_path = getattr(row, "target_path", None)
        if not node_ids and target_path:
            node_ids = [target_path]
        steps.append(
            ArchTourStep(
                order=row.step_order,
                title=row.title,
                description=row.description or "",
                node_ids=node_ids,
                target_path=target_path,
                layer_id=getattr(row, "layer_id", None),
                reason=getattr(row, "reason", "") or "",
                depth=getattr(row, "depth", None),
                kind=getattr(row, "kind", "") or "",
                page_type=getattr(row, "page_type", None),
            )
        )
    return steps


async def _migrate_kg_file_to_db(
    caller_session: AsyncSession,
    repo_id: str,
    kg: dict,
) -> None:
    """Auto-migrate a file-based KG into the DB on first read.

    Runs in its OWN session (a fresh sessionmaker bound to the caller's
    engine) so a rollback here can never clobber writes that share the
    request-scoped caller session. The migration is delete-then-insert and
    carries no concurrency guard, so two concurrent first-readers can race to
    the unique constraints; we treat an ``IntegrityError`` as "another request
    migrated first" — the DB now holds the curated rows either way, so we
    swallow it and let the caller fall back to reading those rows. Any other
    failure propagates to the caller, which degrades to the file-based KG.
    """
    # ``caller_session.bind`` is the AsyncEngine; ``get_bind()`` would hand back
    # the sync engine, which ``async_sessionmaker`` rejects.
    migration_factory = async_sessionmaker(
        caller_session.bind, expire_on_commit=False, class_=AsyncSession
    )
    async with migration_factory() as session:
        try:
            layers = kg.get("layers", [])
            if layers:
                await upsert_kg_layers(session, repo_id, layers)
            tour = kg.get("tour", [])
            if tour:
                await upsert_kg_tour_steps(session, repo_id, tour)
            project = kg.get("project") or {}
            if project.get("entry_points"):
                await upsert_kg_project_meta(
                    session,
                    repo_id,
                    entry_points=project["entry_points"],
                )
            node_meta = file_node_meta_from_kg_nodes(kg.get("nodes", []))
            if node_meta:
                await upsert_kg_node_meta(session, repo_id, node_meta)
            await session.commit()
        except IntegrityError:
            # Concurrent first-reader already migrated; their rows win.
            await session.rollback()


class _GitFacts(NamedTuple):
    """The git metadata columns an ArchNode reads, one row per file."""

    file_path: str
    is_hotspot: bool
    primary_owner_name: str | None
    primary_owner_commit_pct: float | None
    bus_factor: int


class _NodeFacts(NamedTuple):
    """Per-node enrichment the ArchNode rows are built from."""

    git_by_path: dict[str, _GitFacts]
    dead_files: set[str]
    page_map: dict[str, str]
    curated_meta: dict[str, tuple[str, str, list[str]]]
    pr_pcts: dict[int, float]
    in_degree: dict[str, int]
    out_degree: dict[str, int]


def _empty_view(project_name: str) -> ArchitectureView:
    return ArchitectureView(
        project_name=project_name,
        project_description="",
        layers=[],
        nodes=[],
        edges=[],
        tour=[],
        total_files=0,
        total_symbols=0,
        total_edges=0,
        languages=[],
        frameworks=[],
        external_systems=[],
    )


def _in_view(endpoint: Any, include_symbols: bool) -> Any:
    """``endpoint`` is a node of the view: any node with symbols, else a file node."""
    node = aliased(GraphNode)
    where = [node.repository_id == GraphEdge.repository_id, node.node_id == endpoint]
    if not include_symbols:
        where.append(node.node_type == "file")
    return exists().where(*where)


async def _view_edges(
    session: AsyncSession, repo_id: str, include_symbols: bool
) -> list[tuple[str, str, str, float]]:
    """``(source, target, edge_type, confidence)`` of the edges this view returns.

    Both endpoints are in the view, and containment edges only come with symbols.

    Degree is counted from the same list the arrows are drawn from: counting
    every row instead made a file's out-degree include the ``defines`` edge to
    each symbol it declares, none of which are shown when symbols are excluded.

    Filtered in SQL and read as plain rows of the four columns used: the edge
    table holds every symbol edge too (300k rows on a 7k-file repository), and
    loading all of it as ORM objects to keep a fraction cost seconds. Rows are
    plain tuples (attribute access on a SQLAlchemy row measured about 3x slower
    than unpacking at 70k edges), ordered by the edge's unique key so the view
    and the exports built from it read the same on every run and database; the
    key's index serves the order, so it adds no sort.

    The endpoint tests are correlated ``EXISTS`` probes of the node key, not
    ``IN (subquery)``: with two ``IN`` lists SQLite may drive the read from
    their cross product (a minute on an 8k-file repository) where a probe per
    edge is bounded by the edge count. The file-only view reads the same
    probes through :func:`load_file_edges`, kept per index state.
    """
    if not include_symbols:
        # The file layer is read once per index state and shared with the
        # other graph views; the type filter and the key order below are the
        # query's, in Python.
        skip = NON_CODE_EDGE_TYPES | _SYMBOL_EDGE_TYPES
        return sorted(
            (source, target, edge_type, confidence)
            for _id, source, target, _names, edge_type, confidence in await load_file_edges(
                session, repo_id
            )
            if edge_type not in skip
        )
    query = select(
        GraphEdge.source_node_id,
        GraphEdge.target_node_id,
        GraphEdge.edge_type,
        GraphEdge.confidence,
    ).where(
        GraphEdge.repository_id == repo_id,
        _in_view(GraphEdge.source_node_id, include_symbols),
        _in_view(GraphEdge.target_node_id, include_symbols),
        # A doc naming a file, or a co-change partner, is not an architecture arrow, nor a degree.
        GraphEdge.edge_type.not_in(NON_CODE_EDGE_TYPES),
    )
    query = query.order_by(GraphEdge.source_node_id, GraphEdge.target_node_id, GraphEdge.edge_type)
    return [tuple(row) for row in await session.execute(query)]


def _degrees(
    view_edges: list[tuple[str, str, str, float]],
) -> tuple[dict[str, int], dict[str, int]]:
    """``(in_degree, out_degree)`` per node over *view_edges*."""
    in_degree: dict[str, int] = defaultdict(int)
    out_degree: dict[str, int] = defaultdict(int)
    for source, target, _, _ in view_edges:
        out_degree[source] += 1
        in_degree[target] += 1
    return in_degree, out_degree


async def _load_enrichment(
    session: AsyncSession, repo_id: str, cut: dict | None
) -> tuple[dict[str, _GitFacts], set[str], dict[str, str]]:
    """Git metadata by path, unreachable files, and wiki page summaries by target."""
    # Only the columns ``_git_fields`` reads: a full row carries the authors,
    # commits and co-change JSON blobs, which made this read 5x slower.
    git_result = await session.execute(
        select(
            GitMetadata.file_path,
            GitMetadata.is_hotspot,
            GitMetadata.primary_owner_name,
            GitMetadata.primary_owner_commit_pct,
            GitMetadata.bus_factor,
        ).where(GitMetadata.repository_id == repo_id)
    )
    git_by_path = {row[0]: _GitFacts(*row) for row in git_result}

    dead_files = await dead_file_paths(session, repo_id, cut)

    page_result = await session.execute(
        select(Page.target_path, Page.summary).where(
            Page.repository_id == repo_id,
        )
    )
    page_map: dict[str, str] = {row[0]: row[1] for row in page_result.all()}
    return git_by_path, dead_files, page_map


def _find_page_summary(page_map: dict[str, str], path: str) -> str:
    """The summary of *path*'s page, else of its nearest ancestor's."""
    hit = page_map.get(path)
    if hit:
        return hit
    parent = path
    while "/" in parent:
        parent = parent.rsplit("/", 1)[0]
        hit = page_map.get(parent)
        if hit:
            return hit
    return ""


def _repo_kg_file(local_path: str | None) -> dict | None:
    """The file-based knowledge graph under *local_path*, if one is there."""
    if not local_path:
        return None
    for kg_dir in (".repowise", ".understand-anything"):
        candidate = os.path.join(local_path, kg_dir, "knowledge-graph.json")
        if os.path.isfile(candidate):
            return _load_knowledge_graph(candidate)
    return None


async def _raw_layers(
    session: AsyncSession,
    repo: Any,
    repo_id: str,
    node_id_set: set[str],
    file_nodes: list[GraphNode],
) -> tuple[list[dict], dict | None]:
    """Layers by the cascade DB, file KG (migrated on first read), communities, directories.

    Returns the layers and the file KG when one was loaded.
    """
    db_layers = await get_kg_layers(session, repo_id)
    if db_layers:
        return _layers_from_db(db_layers, node_id_set), None
    kg = _repo_kg_file(repo.local_path if repo else None)
    if kg and kg.get("layers"):
        # Migration runs in its own session and commits there; a failure
        # cannot roll back the caller's session. On failure we degrade to
        # serving this read from the already-loaded file-based KG.
        try:
            await _migrate_kg_file_to_db(session, repo_id, kg)
        except Exception:
            logger.warning("kg_file_to_db_migration_failed", exc_info=True)
        return _layers_from_knowledge_graph(kg, node_id_set), kg
    if any(n.community_id and n.community_id > 0 for n in file_nodes):
        return _layers_from_communities(file_nodes), kg
    return _layers_from_directories(file_nodes), kg


async def _curated_meta(
    session: AsyncSession, repo_id: str, kg: dict | None
) -> dict[str, tuple[str, str, list[str]]]:
    """``node_id -> (node_type, summary, tags)`` from the file KG if loaded, else the DB."""
    curated: dict[str, tuple[str, str, list[str]]] = {}
    if kg:
        for meta in file_node_meta_from_kg_nodes(kg.get("nodes", [])):
            curated[meta["node_id"]] = (meta["node_type"], meta["summary"], meta["tags"])
    else:
        for row in await get_kg_node_meta(session, repo_id):
            row_tags = json.loads(row.tags_json) if row.tags_json else []
            curated[row.node_id] = (row.node_type, row.summary, row_tags)
    return curated


def _node_location(
    n: GraphNode, summary: str
) -> tuple[str, str | None, tuple[int, int] | None, str]:
    """``(name, file_path, line_range, summary)`` for a file or a symbol node."""
    if n.node_type == "file":
        return (
            n.node_id.rsplit("/", 1)[-1],
            n.node_id,
            None,
            summary or f"Handles {_top_dir(n.node_id)} logic",
        )
    name = n.name or n.node_id.rsplit("::", 1)[-1]
    line_range = (n.start_line, n.end_line) if n.start_line and n.end_line else None
    return name, n.file_path, line_range, summary or ""


def _git_fields(gm: _GitFacts | None) -> dict[str, Any]:
    """The ArchNode fields read from a file's git metadata."""
    if not gm:
        return {
            "is_hotspot": False,
            "primary_owner": None,
            "primary_owner_pct": None,
            "bus_factor": None,
        }
    return {
        "is_hotspot": gm.is_hotspot,
        "primary_owner": gm.primary_owner_name,
        "primary_owner_pct": gm.primary_owner_commit_pct,
        "bus_factor": gm.bus_factor,
    }


def _arch_node(i: int, n: GraphNode, facts: _NodeFacts) -> ArchNode:
    """One graph node as an ArchNode, enriched with git, docs and curated meta."""
    gm = facts.git_by_path.get(n.node_id) or facts.git_by_path.get(n.file_path or "")
    page_summary = _find_page_summary(facts.page_map, n.node_id)
    curated_type, curated_summary, curated_tags = facts.curated_meta.get(n.node_id, ("", "", []))
    name, file_path, line_range, summary = _node_location(n, curated_summary or page_summary)
    git = _git_fields(gm)

    return ArchNode(
        id=n.node_id,
        node_type=curated_type or n.node_type,
        name=name,
        file_path=file_path,
        line_range=line_range,
        summary=summary,
        complexity=_classify_complexity(n.symbol_count, (n.end_line or 0) - (n.start_line or 0)),
        tags=curated_tags or _tags_for(n.node_id, n.node_type, n.language),
        language=n.language or None,
        pagerank=n.pagerank,
        pagerank_percentile=round(facts.pr_pcts.get(i, 0.0), 1),
        betweenness=n.betweenness,
        in_degree=facts.in_degree.get(n.node_id, 0),
        out_degree=facts.out_degree.get(n.node_id, 0),
        community_id=n.community_id if n.community_id else None,
        is_entry_point=n.is_entry_point,
        is_test=n.is_test,
        is_hotspot=git["is_hotspot"],
        is_dead=n.node_id in facts.dead_files,
        has_doc=n.node_id in facts.page_map,
        primary_owner=git["primary_owner"],
        primary_owner_pct=git["primary_owner_pct"],
        bus_factor=git["bus_factor"],
    )


def _arch_edges(view_edges: list[tuple[str, str, str, float]]) -> list[ArchEdge]:
    return [
        ArchEdge(
            source=source,
            target=target,
            edge_type=edge_type,
            direction="forward",
            weight=confidence,
            confidence=confidence,
        )
        for source, target, edge_type, confidence in view_edges
    ]


async def _tour(session: AsyncSession, repo_id: str, kg: dict | None) -> list[ArchTourStep]:
    """The tour from the DB, else from the file KG already loaded."""
    db_tour_steps = await get_kg_tour_steps(session, repo_id)
    if db_tour_steps:
        return _tour_from_db(db_tour_steps)
    if kg:
        return _tour_from_knowledge_graph(kg)
    return []


async def _entry_points(
    session: AsyncSession, repo_id: str, kg: dict | None, node_id_set: set[str]
) -> tuple[list[str], list[str]]:
    """Curated entry points in the view (file KG if loaded, else DB), and the files
    holding the repository's known entries."""
    project_meta = await get_kg_project_meta(session, repo_id)
    if kg:
        entry_points = list((kg.get("project") or {}).get("entry_points", []))
    else:
        entry_points = json.loads(project_meta.entry_points_json or "[]") if project_meta else []
    listed = parse_entries(project_meta.entry_candidates_json) if project_meta else None
    entry_candidates = list(dict.fromkeys(e.file for e in listed.entries)) if listed else []
    entry_points = [p for p in entry_points if p in node_id_set]
    entry_candidates = [p for p in entry_candidates if p in node_id_set]
    return entry_points, entry_candidates


def _arch_layers(raw_layers: list[dict], arch_nodes: list[ArchNode]) -> list[ArchLayer]:
    """Layers with each one's complexity distribution."""
    node_complexity: dict[str, str] = {an.id: an.complexity for an in arch_nodes}
    arch_layers: list[ArchLayer] = []
    for idx, rl in enumerate(raw_layers):
        dist: dict[str, int] = {"simple": 0, "moderate": 0, "complex": 0}
        for nid in rl["node_ids"]:
            c = node_complexity.get(nid, "simple")
            dist[c] += 1
        arch_layers.append(
            ArchLayer(
                id=rl["id"],
                name=rl["name"],
                description=rl["description"],
                node_ids=rl["node_ids"],
                file_count=len(rl["node_ids"]),
                complexity_distribution=dist,
                health_score=None,
                sub_groups=[
                    ArchSubGroup(id=sg["id"], name=sg["name"], node_ids=sg["node_ids"])
                    for sg in rl.get("sub_groups", [])
                ],
                display_order=rl.get("display_order", idx),
            )
        )
    return arch_layers


async def build_architecture_view(
    session: AsyncSession,
    repo_id: str,
    include_symbols: bool = False,
    cut: dict | None = None,
) -> ArchitectureView:
    """The architecture view; *cut* is the dead-code cross-repo cut's inputs
    (``deps.cross_repo_cut_inputs``)."""
    from . import load_repo

    repo = await load_repo(session, repo_id)
    empty = _empty_view(repo.name if repo else repo_id)
    if repo is None:
        return empty

    node_query = select(GraphNode).where(GraphNode.repository_id == repo_id)
    if not include_symbols:
        node_query = node_query.where(GraphNode.node_type == "file")
    result = await session.execute(node_query)
    all_nodes: list[GraphNode] = list(result.scalars())
    if not all_nodes:
        return empty

    node_id_set = {n.node_id for n in all_nodes}
    file_nodes = [n for n in all_nodes if n.node_type == "file"]

    view_edges = await _view_edges(session, repo_id, include_symbols)
    in_degree, out_degree = _degrees(view_edges)

    externals = await _external_views(session, repo_id)
    git_by_path, dead_files, page_map = await _load_enrichment(session, repo_id, cut)
    pr_pcts = _percentile_ranks([n.pagerank for n in all_nodes])
    raw_layers, kg = await _raw_layers(session, repo, repo_id, node_id_set, file_nodes)
    facts = _NodeFacts(
        git_by_path=git_by_path,
        dead_files=dead_files,
        page_map=page_map,
        curated_meta=await _curated_meta(session, repo_id, kg),
        pr_pcts=pr_pcts,
        in_degree=in_degree,
        out_degree=out_degree,
    )

    arch_nodes = [_arch_node(i, n, facts) for i, n in enumerate(all_nodes)]
    arch_edges = _arch_edges(view_edges)
    tour = await _tour(session, repo_id, kg)
    entry_points, entry_candidates = await _entry_points(session, repo_id, kg, node_id_set)

    return ArchitectureView(
        project_name=repo.name,
        project_description="",
        layers=_arch_layers(raw_layers, arch_nodes),
        nodes=arch_nodes,
        edges=arch_edges,
        tour=tour,
        total_files=len(file_nodes),
        total_symbols=sum(n.symbol_count for n in file_nodes),
        total_edges=len(arch_edges),
        languages=sorted({n.language for n in all_nodes if n.language}),
        frameworks=sorted(e.name for e in externals if e.category == "framework"),
        external_systems=externals,
        entry_points=entry_points,
        entry_candidates=entry_candidates,
    )
