"""Flow-path expansion for ``get_answer``.

Some questions are not "what is X" but "how does X reach Y" — a flow that
crosses two subsystems the answer must traverse (``how does retrieval feed
synthesis in get_answer``, ``how does a parsed symbol's line range travel from
ingestion into a get_answer symbol body``). Plain 1-hop expansion does not
solve these: it walks outward from the top hit ranked by PageRank, so it pulls
in central hubs, not the specific far endpoint the question names. The far
endpoint sits 2-4 hops away and never surfaces (measured: ``enrichment.py`` is
absent from ``answer.py``'s 18-file 1-hop neighborhood).

This stage is the other mechanism. When a question anchors two or more
endpoints (a named symbol's file, a module the question names by basename), it
runs a bounded bidirectional BFS between those endpoints over the file-level
dependency graph and injects the files ON the connecting path as hits, so both
endpoints surface in one call with the chain between them.

File-level adjacency is built from two edge kinds:

* ``imports`` edges are already file-to-file (``a.py -> b.py``).
* ``calls`` edges are symbol-to-symbol (``a.py::f -> b.py::g``); we project
  each onto its two files and drop same-file self-loops. This is what triples
  the edge material over the imports-only surface and catches call-only
  relationships that carry no import (a function passed in, a registry lookup).

Guardrails, all from the live-index feasibility test: a confidence floor on
``calls`` edges (avg 0.90, but the floor drops the noise tail), a hop cap of 4
(the endpoints connect in 2-4), a per-token fan-out cap so a generic basename
(``models``, ``config``) that resolves to many files never seeds the search,
and a hard visited cap so a core-layer hub (100 neighbors) can't blow the
budget.
"""

from __future__ import annotations

import os
from typing import Any

from sqlalchemy import select

from repowise.core.code_origin import prefer_production
from repowise.core.exclusion import is_excluded, spec_key
from repowise.core.ingestion.symbol_identity import file_of_symbol
from repowise.core.persistence.models import GraphEdge, Page, WikiSymbol
from repowise.server._test_flags import FileTestFlags
from repowise.server.mcp_server._graph_files import (
    file_ext,
    graph_file_tests,
    keep_projected_edge,
    per_index,
)
from repowise.server.mcp_server._page_paths import PAGELESS_FILE

# Edge kinds that form the file-level dependency graph. ``imports`` is
# file-to-file already; ``calls`` is symbol-to-symbol and gets projected to
# files. The other kinds (co_changes, framework, extends, has_method, defines)
# are either not directed dependency flow or not answer-bearing, so they stay
# out of the path search.
_FLOW_EDGE_TYPES = ("imports", "calls")

# Depth cap for the path search. Endpoints connect in 2-4 hops on the measured
# graph; past 4 a "path" is a coincidence, not a flow.
_FLOW_MAX_DEPTH = 4

# A question token that resolves to more than this many files is too generic to
# be an endpoint (``models``, ``config``, ``__init__``). Drop it rather than
# seed the search from a dozen unrelated files.
_FLOW_MAX_FILES_PER_TOKEN = 3

# At least this many DISTINCT question-derived endpoints (named symbols +
# module-name matches, NOT the top retrieval hits) are required before the
# stage fires. Two endpoints is what makes a question a flow; one is a plain
# "what is X" that the normal pipeline already handles.
_FLOW_MIN_QUESTION_ANCHORS = 2

# Cap the anchor set so the pairwise BFS stays cheap.
_FLOW_MAX_ANCHORS = 6

# Cap how many new files the path can inject, so a long chain can't flood the
# 5-hit budget. Endpoints are injected before intermediate pass-through nodes.
_FLOW_MAX_INJECT = 4

# Damping for injected path files, mirroring ``_answer_pipeline``'s graph
# expansion: they did not surface in retrieval, so they sit below the confident
# top hit (dominance gate stays intact) but above the weak tail, landing in the
# top-5 the response serves.
_FLOW_DAMPING = 0.7

# Safety valve: stop the BFS frontier from exploding on a hub node. Bidirectional
# search meets in the middle well before this on real paths; the cap only bites
# on pathological fan-out.
_FLOW_MAX_VISITED = 4000


def _basename_stem(path: str) -> str:
    """``a/b/retrieval.py`` -> ``retrieval`` (lower-case, extension dropped)."""
    base = os.path.basename(path)
    stem = base.rsplit(".", 1)[0] if "." in base else base
    return stem.lower()


def _is_plumbing(path: str, flags: FileTestFlags | None = None) -> bool:
    """Package glue and tests: legitimate import hops but never a flow endpoint.

    ``__init__.py`` re-exports and test modules bridge unrelated files in the
    graph (a test imports both ends of the codebase), so they make good BFS
    coincidences and bad injected answers. Kept out of anchors and injection;
    ``__init__.py`` may still be traversed as an interior node; a test may not.

    Test material means the union, fixtures included: a factory module bridges
    the graph exactly the way a test does. The rules come from
    :mod:`repowise.core.test_paths` rather than the substring list this used to
    carry, which anchored on ``/tests/`` and so missed a repo's root-level
    ``tests/`` tree entirely (#1103).
    """
    base = path.replace("\\", "/").rsplit("/", 1)[-1]
    return base.lower() == "__init__.py" or (flags or FileTestFlags()).is_test_material(path)


def _token_matches_stem(token: str, stem: str) -> bool:
    """Match a question token to a file stem, tolerating a trailing plural.

    ``retrieval``/``retrieval``, ``symbol``/``symbols``, ``synthesis``/
    ``synthesis`` all match; unrelated words do not. Kept deliberately narrow
    (exact or single-``s`` plural) so a token can't fuzzily grab a file.
    """
    if token == stem:
        return True
    return token + "s" == stem or token == stem + "s"


async def _symbol_anchor_files(
    session: Any, repo_id: str, question_ids: set[str], flags: FileTestFlags
) -> list[str]:
    """Files defining a function, method or class the question names, in path order."""
    if not question_ids:
        return []
    res = await session.execute(
        select(WikiSymbol.file_path)
        .where(
            WikiSymbol.repository_id == repo_id,
            WikiSymbol.name.in_(sorted(question_ids)),
            WikiSymbol.kind.in_(("function", "method", "class", "interface")),
        )
        # Insertion order here decides which anchors survive the
        # _FLOW_MAX_ANCHORS cap, so it must not be the engine's whim.
        .order_by(WikiSymbol.file_path)
    )
    paths = list(dict.fromkeys(fp for (fp,) in res.all() if fp))
    return prefer_production(paths, test_flags=flags)


async def _resolve_question_anchors(
    session: Any,
    repo_id: str,
    question: str,
    question_ids: set[str],
    flags: FileTestFlags,
) -> dict[str, str]:
    """Map the question to the files it names, from two sources.

    * Named symbols: an identifier the question spells out (``get_answer``,
      ``DecisionExtractor``) that resolves to an indexed function/method/class
      -> its defining file.
    * Module names: a content word whose stem is a file basename with a wiki
      page (``retrieval`` -> ``.../retrieval.py``), skipping over-generic
      stems that resolve to many files.

    Returns ``{file_path: source}`` where source is ``"symbol"`` or
    ``"module"``. These are the endpoints the path search connects.
    """
    anchors: dict[str, str] = dict.fromkeys(
        await _symbol_anchor_files(session, repo_id, question_ids, flags), "symbol"
    )

    # Module-name matches. Build a stem -> file_page paths map once, then keep
    # tokens that resolve tightly (not the generic ones).
    # Sorted for the same reason as the query above: this loop's order is the
    # anchor insertion order.
    # Imported here, not at module scope: `tool_answer.retrieval` pulls in the
    # `tool_answer` package, whose __init__ imports `answer`, which imports this
    # module. At module scope that cycle makes this file unimportable first.
    from repowise.server.mcp_server.tool_answer.retrieval import _question_terms

    tokens = sorted({t for t in _question_terms(question) if len(t) >= 4})
    if tokens:
        stem_to_paths = await file_page_stems(session, repo_id)
        for token in tokens:
            for stem, paths in stem_to_paths.items():
                if not _token_matches_stem(token, stem):
                    continue
                if len(paths) > _FLOW_MAX_FILES_PER_TOKEN:
                    continue  # too generic to be an endpoint
                for p in paths:
                    if not _is_plumbing(p, flags):
                        anchors.setdefault(p, "module")

    return anchors


async def file_page_stems(session: Any, repo_id: str) -> dict[str, list[str]]:
    """:func:`_file_page_stems`, built once per index state."""
    return await per_index(
        session,
        repo_id,
        "file_page_stems",
        lambda: _file_page_stems(session, repo_id),
        persist=True,
    )


async def _file_page_stems(session: Any, repo_id: str) -> dict[str, list[str]]:
    """Each file page's basename stem, to the paths of the pages carrying it."""
    res = await session.execute(
        select(Page.target_path)
        .where(
            Page.repository_id == repo_id,
            Page.page_type == "file_page",
        )
        # Same reason as the symbol query: this feeds anchor insertion order.
        .order_by(Page.target_path)
    )
    stem_to_paths: dict[str, list[str]] = {}
    for (tp,) in res.all():
        if tp:
            stem_to_paths.setdefault(_basename_stem(tp), []).append(tp)
    return stem_to_paths


async def _load_file_adjacency(session: Any, repo_id: str) -> dict[str, list[str]]:
    """Undirected file-level adjacency from imports + projected calls edges.

    Both directions are added: a flow can be read caller->callee or the reverse,
    and the endpoints are anchored, not oriented. ``calls`` edges are projected
    from symbol node_ids onto their files and self-loops dropped.

    Neighbours come back **sorted**. Built as sets to dedupe, returned as lists
    because BFS walks them: set iteration order over strings moves with the
    per-process hash seed, so which of several equal-length paths was found
    changed between runs on identical data.
    """
    res = await session.execute(
        select(
            GraphEdge.source_node_id,
            GraphEdge.target_node_id,
            GraphEdge.edge_type,
            GraphEdge.confidence,
            GraphEdge.resolution_origin,
        ).where(
            GraphEdge.repository_id == repo_id,
            GraphEdge.edge_type.in_(_FLOW_EDGE_TYPES),
        )
    )
    adj: dict[str, set[str]] = {}
    for src, tgt, etype, conf, origin in res.all():
        src = file_of_symbol(src or "")
        tgt = file_of_symbol(tgt or "")
        if not keep_projected_edge(src, tgt, etype, conf, origin):
            continue
        adj.setdefault(src, set()).add(tgt)
        adj.setdefault(tgt, set()).add(src)
    return {node: sorted(neighbours) for node, neighbours in adj.items()}


async def file_adjacency(
    session: Any, repo_id: str, exclude_spec: Any = None
) -> dict[str, list[str]]:
    """:func:`_load_file_adjacency`, built once per index state. Read-only.

    With *exclude_spec*, excluded files are gone both as keys and as
    neighbours, so no walk passes through one. The raw adjacency is what goes
    to disk; the filtered copy is kept in memory per rule set, since the rules
    can change without the index moving.
    """
    raw = await per_index(
        session,
        repo_id,
        "file_adjacency",
        lambda: _load_file_adjacency(session, repo_id),
        persist=True,
    )
    if not exclude_spec:
        return raw

    async def _filtered() -> dict[str, list[str]]:
        return {
            node: [n for n in neighbours if not is_excluded(n, exclude_spec)]
            for node, neighbours in raw.items()
            if not is_excluded(node, exclude_spec)
        }

    return await per_index(
        session,
        repo_id,
        f"file_adjacency:{hash(spec_key(exclude_spec))}",
        _filtered,
    )


def _bfs_path(
    adj: dict[str, list[str]],
    src: str,
    dst: str,
    max_depth: int,
    flags: FileTestFlags | None = None,
) -> list[str] | None:
    """Shortest file path between ``src`` and ``dst`` (inclusive), or None.

    Bidirectional BFS bounded to ``max_depth`` hops and ``_FLOW_MAX_VISITED``
    nodes. Returns the node sequence ``[src, ..., dst]``.

    Frontiers are lists, not sets: with several shortest paths the one found is
    whichever neighbour is reached first, so the walk has to be ordered for the
    result to be. ``parents`` already dedupes, so no node is queued twice.
    """
    if src == dst:
        return [src]
    if src not in adj or dst not in adj:
        return None
    # Parents from each side; the sides meet in the middle. Each round advances
    # one side by a hop, so the combined reach after ``fwd_depth + bwd_depth``
    # rounds is that many hops — the loop runs while that sum is under the cap,
    # which lets a full ``max_depth``-hop path be found. Strict alternation (not
    # smaller-frontier-first) guarantees both sides advance; expanding only the
    # forward side would never close a path longer than the forward reach.
    if flags is None:
        flags = FileTestFlags()
    fwd: dict[str, Any] = {src: None}
    bwd: dict[str, Any] = {dst: None}
    fwd_frontier = [src]
    bwd_frontier = [dst]
    fwd_depth = 0
    bwd_depth = 0
    visited = 0
    expand_fwd = True
    while fwd_frontier and bwd_frontier and (fwd_depth + bwd_depth) < max_depth:
        if expand_fwd:
            frontier, parents, other = fwd_frontier, fwd, bwd
        else:
            frontier, parents, other = bwd_frontier, bwd, fwd
        nxt, meet, visited = _advance(adj, frontier, parents, other, visited, flags)
        if meet is not None:
            return _stitch(fwd, bwd, meet)
        if visited > _FLOW_MAX_VISITED:
            return None
        if expand_fwd:
            fwd_frontier = nxt
            fwd_depth += 1
        else:
            bwd_frontier = nxt
            bwd_depth += 1
        expand_fwd = not expand_fwd
    return None


def _advance(
    adj: dict[str, list[str]],
    frontier: list[str],
    parents: dict[str, Any],
    other: dict[str, Any],
    visited: int,
    flags: FileTestFlags,
) -> tuple[list[str], str | None, int]:
    """One BFS hop from *frontier*: the next frontier, the node where the two
    sides meet (or None), and the running visit count. Stops early past the
    visit cap, as the caller then gives up."""
    nxt: list[str] = []
    for node in frontier:
        for nb in adj.get(node, ()):
            # A test imports both ends of the codebase, so a path through one
            # connects files that do not call each other. A test endpoint (the
            # other side's root) is still reachable.
            endpoint = nb in other and other[nb] is None
            if nb in parents or (flags.is_test_material(nb) and not endpoint):
                continue
            parents[nb] = node
            visited += 1
            if nb in other:
                return nxt, nb, visited
            nxt.append(nb)
        if visited > _FLOW_MAX_VISITED:
            break
    return nxt, None, visited


def _stitch(fwd: dict[str, Any], bwd: dict[str, Any], meet: str) -> list[str]:
    """Reconstruct the full path from the two BFS parent maps at ``meet``."""
    left: list[str] = []
    node: Any = meet
    while node is not None:
        left.append(node)
        node = fwd.get(node)
    left.reverse()
    right: list[str] = []
    node = bwd.get(meet)
    while node is not None:
        right.append(node)
        node = bwd.get(node)
    return left + right


def _grounded_paths(
    adj: dict[str, list[str]], endpoints: list[str], retrieved: set[str], flags: FileTestFlags
) -> list[list[str]]:
    """The bounded shortest path between each pair of *endpoints* that is grounded."""
    paths: list[list[str]] = []
    for i in range(len(endpoints)):
        for j in range(i + 1, len(endpoints)):
            path = _bfs_path(adj, endpoints[i], endpoints[j], _FLOW_MAX_DEPTH, flags)
            if path and len(path) >= 2 and _is_grounded(path, retrieved):
                paths.append(path)
    return paths


def _is_grounded(path: list[str], retrieved: set[str]) -> bool:
    """Whether *path* is a flow the question asked about, not a walk to a file name.

    A module anchor only matched a file name (``level`` -> ``levels.py``). When
    retrieval also returned that file, or the question named a symbol in it,
    any path within the depth cap counts. Otherwise only a direct neighbour
    does: a longer path to it runs through hub files and joins unrelated code.
    """
    return len(path) == 2 or (path[0] in retrieved and path[-1] in retrieved)


async def expand_via_flow_path(
    session: Any,
    repo_id: str,
    hits: list[dict],
    question: str,
    question_ids: set[str],
    exclude_spec: Any = None,
) -> tuple[list[dict], list[list[str]]]:
    """Inject the graph path between question-anchored endpoints into ``hits``.

    No-op (returns ``hits`` unchanged, ``[]``) unless the question resolves to
    ``>= _FLOW_MIN_QUESTION_ANCHORS`` distinct endpoints AND a bounded path
    connects at least one pair. On a hit, each path's two endpoints are surfaced
    into the served top-5 (a buried one is boosted, an absent one injected, both
    at a damped score), and the ordered paths are returned for the answer to
    lead with.
    """
    if not hits:
        return hits, []

    # The best page, so a pageless row leading the window never moves the
    # pages: it neither picks the flow's language nor scales its boost.
    parent = next((h for h in hits if h.get("page_type") != PAGELESS_FILE), hits[0])
    top_hit = parent.get("target_path")

    flags = await graph_file_tests(session, repo_id)
    anchors = await _resolve_question_anchors(session, repo_id, question, question_ids, flags)
    # A flow is single-language, and the confident top hit fixes which one: a
    # Python question retrieves a Python top hit, so a same-named file in another
    # language (``symbols.ts`` for a ``symbols.py`` question) is not an endpoint.
    # Dropping off-language anchors here keeps the pairwise BFS from stitching
    # two coincidental cross-package matches of a generic token.
    primary_ext = file_ext(top_hit) if top_hit else ""
    if primary_ext:
        anchors = {p: src for p, src in anchors.items() if file_ext(p) == primary_ext}
    if len(anchors) < _FLOW_MIN_QUESTION_ANCHORS:
        return hits, []

    # Endpoints to connect: the question-derived anchors, plus the confident top
    # hit as a bridge (a question often names one endpoint and the top hit is
    # the other). Cap the set so the pairwise BFS stays cheap.
    #
    # Retrieval rank decides who survives the cap. The anchors arrive in path
    # order, so a plain cap would keep the six alphabetically-first files — a
    # stable bias toward whichever package sorts early. A file retrieval already
    # ranked is the better endpoint, and unranked anchors keep path order behind
    # them, which leaves the whole thing deterministic either way.
    rank = {h.get("target_path"): i for i, h in enumerate(hits) if h.get("target_path")}
    endpoints = sorted(anchors, key=lambda p: (rank.get(p, len(hits)), p))
    if top_hit and top_hit not in anchors:
        endpoints.append(top_hit)
    endpoints = endpoints[:_FLOW_MAX_ANCHORS]

    adj = await file_adjacency(session, repo_id, exclude_spec)

    retrieved = {file_of_symbol(h.get("target_path") or "") for h in hits}
    retrieved.update(p for p, src in anchors.items() if src == "symbol")
    paths = _grounded_paths(adj, endpoints, retrieved, flags)

    if not paths:
        return hits, []

    # Surface only the two ENDPOINTS of each path — the files the question
    # actually named. The interior is what proves the endpoints connect (so a
    # coincidental basename match is rejected), but injecting it as extra hits
    # just hands the agent pass-through files to drill into for a two-file
    # question. Shortest paths first so a direct neighbor beats a 4-hop
    # coincidence; capped at _FLOW_MAX_INJECT. The path itself breaks a length
    # tie, so `flow_path` and the injected node order do not depend on which of
    # two equally short paths happened to be enumerated first.
    paths.sort(key=lambda p: (len(p), p))
    path_nodes: list[str] = []
    seen_nodes: set[str] = set()
    for path in paths:
        for node in (path[0], path[-1]):
            if node not in seen_nodes and not _is_plumbing(node, flags):
                seen_nodes.add(node)
                path_nodes.append(node)
    path_nodes = path_nodes[:_FLOW_MAX_INJECT]

    hit_by_path = {h.get("target_path"): h for h in hits}
    parent_score = parent.get("score", 0.0)
    flow_score = parent_score * _FLOW_DAMPING
    # The score is a share of the parent's, so it is read on the parent's
    # confidence scale: unscaled, a placed file could tie the page it hangs off.
    scale = parent.get("_confidence_score_factor", 1.0)

    # A path file already in the candidate set is usually ranked below the cap
    # (that is the whole flow-miss failure: the far endpoint was retrieved but
    # buried). Boost it to the flow score so it rises into the served top-5
    # rather than injecting a duplicate. Genuinely absent path files are fetched
    # and injected fresh.
    absent = [p for p in path_nodes if p not in hit_by_path]
    meta_by_path: dict[str, tuple[str, str]] = {}
    if absent:
        res = await session.execute(
            select(Page.target_path, Page.summary, Page.page_type).where(
                Page.repository_id == repo_id,
                Page.target_path.in_(absent),
                Page.page_type == "file_page",
            )
        )
        meta_by_path = {
            tp: (summary or "", ptype or "file_page") for tp, summary, ptype in res.all()
        }

    additions: list[dict] = []
    touched = False
    for path in path_nodes:
        existing_hit = hit_by_path.get(path)
        if existing_hit is not None:
            found = existing_hit.get("score", 0.0)
            if found < flow_score:
                # Never below the confidence search gave it: that would widen the
                # parent's lead because of a link.
                own = found * existing_hit.get("_confidence_score_factor", 1.0) / flow_score
                existing_hit["score"] = flow_score
                existing_hit["_confidence_score_factor"] = max(scale, own)
                existing_hit.setdefault("_sources", set()).add("graph_path")
                touched = True
            continue
        if path not in meta_by_path:
            continue
        summary, ptype = meta_by_path[path]
        additions.append(
            {
                "page_id": f"file_page:{path}",
                "target_path": path,
                "title": f"File: {path}",
                "summary": summary,
                "snippet": summary[:200],
                "page_type": ptype,
                "score": flow_score,
                "_sources": {"graph_path"},
                "_expanded_from": "flow",
                "_confidence_score_factor": scale,
            }
        )
        touched = True

    if not touched:
        return hits, paths

    combined = hits + additions
    combined.sort(key=lambda h: h["score"], reverse=True)
    return combined, paths
