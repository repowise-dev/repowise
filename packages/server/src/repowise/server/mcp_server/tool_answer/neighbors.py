"""Inbound users of the file an impact answer leads with.

Impact questions are mostly phrased by behaviour, so no named symbol resolves
and ``graph_callers`` stays empty. The file the answer leads with still has
users in the graph: code calling its symbols (and one hop past forwarding
wrappers) or starting them as a job, files importing it, and value references.
They are served as ``graph_neighbors``, one row per user file, production first.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.ingestion.models import TRIGGER_EDGE_TYPES
from repowise.core.ingestion.resolution_basis import is_guess
from repowise.core.ingestion.symbol_identity import file_of_symbol
from repowise.core.persistence.crud import get_graph_nodes_by_ids
from repowise.core.persistence.models import GraphEdge, GraphNode
from repowise.server._test_flags import file_test_flags
from repowise.server.mcp_server._budget import cap_collection
from repowise.server.mcp_server._edit_sites import (
    CALL_LINE_FIELDS,
    attach_call_text,
    call_line_fields,
    drop_call_line,
    import_sites,
)
from repowise.server.mcp_server._helpers import (
    fetch_allowed_edges,
    filter_dicts_by_key,
    is_excluded,
)
from repowise.server.mcp_server._wrapper_callers import (
    MIN_CALL_CONFIDENCE,
    forwarding_wrapper_callers,
    imported_names,
)
from repowise.server.mcp_server.tool_answer.callers import caller_row, guess_note, short_id

#: Kinds of use, strongest first; a file using the lead several ways keeps its strongest row.
_USE_RANK = {"calls": 0, "starts_job": 1, "dynamic_imports": 2, "references": 3, "imports": 4}
#: Inbound symbol edges read for one file, best confidence first, so a hub stays bounded.
_MAX_EDGES = 200
#: Question-relevant symbols read on their own first, so a hub's popular symbols
#: cannot crowd them out of the capped read.
_MAX_RELEVANT = 2
_MAX_RELEVANT_EDGES = 50
#: Symbols whose forwarding wrappers are followed one hop.
_MAX_FOCUS = 3
_MAX_ROWS = 8


def lead_file(payload: dict) -> str | None:
    """The file the answer names first: its first citation, else the top guess or fallback."""
    for path in payload.get("citations") or []:
        if isinstance(path, str) and path:
            return path
    for guess in payload.get("best_guesses") or []:
        if isinstance(guess, dict) and guess.get("file"):
            return guess["file"]
    targets = payload.get("fallback_targets") or []
    return targets[0] if targets and isinstance(targets[0], str) else None


def _relevance(hits: list[dict], lead: str) -> dict[str, float]:
    """Symbol name -> how many of the question's terms retrieval found in it."""
    hit = next((h for h in hits if h.get("target_path") == lead), {})
    return {s.get("name"): s.get("_relevance") or 0 for s in hit.get("symbols") or []}


def _focus(symbols: dict[str, GraphNode], edges: list[GraphEdge], relevance: dict[str, float]):
    """The lead's symbols ranked by the question's terms, then by how many other files run them."""
    callers: dict[str, set[str]] = {}
    for e in edges:
        if e.edge_type in TRIGGER_EDGE_TYPES:
            callers.setdefault(e.target_node_id, set()).add(file_of_symbol(e.source_node_id))
    ranked = sorted(
        callers,
        key=lambda sid: (-relevance.get(symbols[sid].name, 0), -len(callers[sid]), sid),
    )
    return {sid: i for i, sid in enumerate(ranked)}


async def _inbound(
    session: AsyncSession, repo_id: str, targets: list[str], limit: int, exclude_spec: Any = None
) -> list[GraphEdge]:
    """Calls, job starts and value references into *targets*, best confidence first.

    Sources in excluded files are dropped before the cap, so they never take
    the place of allowed users or steer focus and wrapper discovery.
    """
    if not targets:
        return []
    stmt = (
        select(GraphEdge)
        .where(
            GraphEdge.repository_id == repo_id,
            GraphEdge.target_node_id.in_(targets),
            GraphEdge.edge_type.in_((*TRIGGER_EDGE_TYPES, "references")),
            GraphEdge.confidence >= MIN_CALL_CONFIDENCE,
        )
        .order_by(GraphEdge.confidence.desc(), GraphEdge.source_node_id, GraphEdge.id)
    )
    found = await fetch_allowed_edges(
        session, stmt, exclude_spec, limit=limit, endpoints=lambda row: (row[0].source_node_id,)
    )
    return [e for (e,) in found]


async def neighbor_evidence(
    session: AsyncSession,
    repo_id: str,
    lead: str | None,
    hits: list[dict],
    exclude_spec: Any = None,
    repo_root: str | Path | None = None,
) -> list[dict]:
    """Rows for the files that call, start, import, load or reference *lead*, production first."""
    if not lead or is_excluded(lead, exclude_spec):
        return []
    res = await session.execute(
        select(GraphNode).where(
            GraphNode.repository_id == repo_id,
            GraphNode.node_type == "symbol",
            GraphNode.file_path == lead,
        )
    )
    symbols = {n.node_id: n for n in res.scalars().all()}
    relevance = _relevance(hits, lead)
    relevant = sorted(
        (sid for sid, n in symbols.items() if relevance.get(n.name, 0) > 0),
        key=lambda sid: (-relevance[symbols[sid].name], sid),
    )[:_MAX_RELEVANT]
    edges: list[GraphEdge] = []
    seen_edges: set[tuple[str, str, str]] = set()
    for targets, limit in ((relevant, _MAX_RELEVANT_EDGES), (list(symbols), _MAX_EDGES)):
        for e in await _inbound(session, repo_id, targets, limit, exclude_spec):
            key = (e.source_node_id, e.target_node_id, e.edge_type)
            if key not in seen_edges and file_of_symbol(e.source_node_id) != lead:
                seen_edges.add(key)
                edges.append(e)
    res = await session.execute(
        select(GraphEdge).where(
            GraphEdge.repository_id == repo_id,
            GraphEdge.target_node_id == lead,
            GraphEdge.edge_type.in_(("imports", "dynamic_imports")),
        )
    )
    file_edges = sorted(res.scalars().all(), key=lambda e: e.source_node_id)
    focus = _focus(symbols, edges, relevance)
    nodes = await get_graph_nodes_by_ids(session, repo_id, list({e.source_node_id for e in edges}))

    candidates: list[dict] = []
    for e in edges:
        src = nodes.get(e.source_node_id)
        candidates.append(
            caller_row(
                e.source_node_id,
                file_of_symbol(e.source_node_id),
                src.start_line if src else None,
                e.target_node_id,
                e.edge_type,
                call_line_fields(e.call_lines_json),
                guess=is_guess(e.resolution_origin, e.source_node_id),
            )
        )
    for target_id in sorted(focus, key=focus.get)[:_MAX_FOCUS]:
        direct = [e.source_node_id for e in edges if e.target_node_id == target_id]
        for h in await forwarding_wrapper_callers(
            session,
            repo_id,
            symbols[target_id],
            direct,
            known_nodes=nodes,
            exclude_spec=exclude_spec,
        ):
            if h["file"] == lead:
                continue
            row = caller_row(
                h.get("symbol_id") or h["file"],
                h["file"],
                h.get("line"),
                target_id,
                h.get("edge_type") or "imports",
                {key: h[key] for key in CALL_LINE_FIELDS if key in h},
                guess=bool(h.get("guess")),
            )
            if h.get("wholesale"):
                row["wholesale"] = True
            row["via_wrapper"] = h["via_wrapper"]
            candidates.append(row)
    by_name = {n.name: n.node_id for n in symbols.values()}
    for e in file_edges:
        names = imported_names(e)
        named = next((by_name[n] for n in names if n in by_name), None)
        row = caller_row(e.source_node_id, e.source_node_id, None, named or lead, e.edge_type)
        if e.edge_type == "imports" and named is None and "*" in names:
            row["wholesale"] = True
        candidates.append(row)

    flags = await file_test_flags(session, repo_id, {lead} | {r["file"] for r in candidates})
    if flags.is_test(lead):
        return []
    for row in candidates:
        if flags.is_test(row["file"]):
            row["test"] = True
    candidates = filter_dicts_by_key(candidates, "file", exclude_spec)

    def _rank(row: dict) -> tuple:
        return (
            bool(row.get("test")),
            _USE_RANK.get(row["edge_type"], len(_USE_RANK)),
            "via_wrapper" in row,
            bool(row.get("wholesale")),
            bool(row.get("guess")),
            focus.get(row["target"], len(focus)),
        )

    rows: list[dict] = []
    seen: set[str] = set()
    for row in sorted(candidates, key=_rank):
        if row["file"] not in seen:
            seen.add(row["file"])
            rows.append(row)
    served = rows[:_MAX_ROWS]
    await attach_call_text(repo_root, served)
    # Unserved rows are never checked against the live file.
    for row in rows[_MAX_ROWS:]:
        drop_call_line(row)
    loaders = [r for r in served if r["edge_type"] in ("imports", "dynamic_imports")]
    sites = await import_sites(repo_root, [r["file"] for r in loaders], lead)
    for row in loaders:
        if site := sites.get(row["file"]):
            row["call_line"], row["text"], dynamic = site
            if dynamic:
                row["edge_type"] = "dynamic_imports"
                row.pop("wholesale", None)
    # A load found to be dynamic outranks a plain import within the served cut.
    rows[:_MAX_ROWS] = sorted(served, key=_rank)
    return rows


def _use(row: dict) -> str:
    return _statement(row) + guess_note(row)


def _statement(row: dict) -> str:
    where = row["file"]
    if line := row.get("call_line") or row.get("line"):
        where = f"{where}:{line}"
    symbol = short_id(row["target"]) if "::" in row["target"] else "it"
    kind = row["edge_type"]
    if kind == "calls":
        via = f" via wrapper {short_id(row['via_wrapper'])}" if row.get("via_wrapper") else ""
        return f"{where} calls {symbol}{via}"
    if kind == "starts_job":
        return f"{where} starts {symbol} as a job, which runs separately"
    if kind == "dynamic_imports":
        return f"{where} loads it with a dynamic import"
    if kind == "references":
        return f"{where} references {symbol}"
    return f"{where} imports {'it wholesale' if row.get('wholesale') else symbol}"


def attach_graph_neighbors(payload: dict, rows: list[dict], lead: str | None) -> dict:
    """Add ``graph_neighbors`` (shared count fields when cut) and the keyless clause naming two users."""
    if rows and lead:
        cap_collection(payload, "graph_neighbors", rows, _MAX_ROWS)
        production = [r for r in rows if not r.get("test")]
        if production:
            uses = [_use(r) for r in production[:2]]
            # A row a file, and a floor: a hub's edges are read up to a cap.
            if more := len(production) - len(uses):
                uses.append(f"at least {more} more file{'s' if more > 1 else ''} outside tests")
            payload["_graph_neighbors_answer"] = (
                f"From the graph, {lead} is used by: " + "; ".join(uses) + "."
            )
    return payload
