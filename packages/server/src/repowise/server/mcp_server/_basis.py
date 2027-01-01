"""What an empty callers/callees/used_by list, or a short callers list, actually rests on.

An empty list from the call graph reads the same whether the resolver bound
almost every call site in that language or guessed at most of them. These
helpers attach the basis next to the zero: how many call edges the language
has, and how large a share of them came from a strategy the resolution
vocabulary ranks as a guess.

For one symbol the basis also says in how many places its name is called where the
resolver could not decide what runs (``open_calls``): functions, and module code as
one place per file. That counts calls nobody could settle, never callers: names
collide. An index that recorded no such calls answers None, not zero.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Collection
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from repowise.core.ingestion.languages.families import can_call
from repowise.core.ingestion.languages.go_build_constraints import (
    ConstraintError,
    render,
    source_expr,
)
from repowise.core.ingestion.resolution_basis import GUESS_PHRASE, guessed_share
from repowise.core.ingestion.symbol_identity import SYMBOL_SEP
from repowise.core.persistence.crud import StoredOpenCalls, load_open_calls
from repowise.core.persistence.models import GraphEdge, GraphNode
from repowise.server.mcp_server._graph_files import per_index
from repowise.server.mcp_server._helpers import read_repo_file_text
from repowise.server.mcp_server._symbol_lookup import is_header_declaration

RESOLVED_NOTE = (
    "Call sites the resolver could not bind or decide are not counted, so an empty list "
    "means no resolved edge reaches this symbol, not proof that nothing calls it."
)

NO_EDGES_NOTE = (
    "No call edges were resolved for this language, so an empty list carries no information."
)

# One aggregate query per repo per index commit, and nothing more: the whole
# per-language grouping is cached under a key that moves when the index does.
_CACHE: dict[tuple[str, str], dict[str, dict[str | None, int]]] = {}
_CACHE_MAX = 32
# Targets of one call resolve concurrently; the lock keeps a cold cache to one query.
_LOCK = asyncio.Lock()


def reset_cache() -> None:
    """Drop every cached grouping. For tests and for a re-index in-process."""
    _CACHE.clear()


def drop_repo(repo_id: str) -> None:
    """Drop every grouping cached for *repo_id*."""
    for key in [k for k in _CACHE if k[0] == repo_id]:
        del _CACHE[key]


def set_limit(entries: int) -> None:
    """Keep at most *entries* groupings, dropping the oldest now."""
    global _CACHE_MAX
    _CACHE_MAX = entries
    while len(_CACHE) > entries:
        _CACHE.pop(next(iter(_CACHE)))


async def _grouping(
    session: AsyncSession, repo_id: str, cache_key: str
) -> dict[str, dict[str | None, int]]:
    """Call-edge counts for this repo, by source-node language then origin."""
    key = (repo_id, cache_key)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    async with _LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            return cached
        return await _query_grouping(session, key)


async def _query_grouping(
    session: AsyncSession, key: tuple[str, str]
) -> dict[str, dict[str | None, int]]:
    repo_id = key[0]
    stmt = (
        select(GraphNode.language, GraphEdge.resolution_origin, func.count(GraphEdge.id))
        .join(
            GraphNode,
            (GraphNode.repository_id == GraphEdge.repository_id)
            & (GraphNode.node_id == GraphEdge.source_node_id),
        )
        .where(
            GraphEdge.repository_id == repo_id,
            GraphEdge.edge_type == "calls",
        )
        .group_by(GraphNode.language, GraphEdge.resolution_origin)
    )
    grouping: dict[str, dict[str | None, int]] = {}
    for language, origin, count in await session.execute(stmt):
        grouping.setdefault(language or "", {})[origin] = int(count or 0)

    if len(_CACHE) >= _CACHE_MAX:
        _CACHE.pop(next(iter(_CACHE)))
    _CACHE[key] = grouping
    return grouping


def _entry(language: str, origins: dict[str | None, int]) -> dict[str, Any]:
    total = sum(origins.values())
    if not total:
        return {
            "language": language,
            "resolved_call_edges": 0,
            "guessed_share": None,
            "unresolved_call_sites": None,
            "note": NO_EDGES_NOTE,
        }
    return {
        "language": language,
        "resolved_call_edges": total,
        "guessed_share": round(guessed_share(origins) or 0.0, 2),
        "unresolved_call_sites": None,
        "note": RESOLVED_NOTE,
    }


async def call_resolution_basis(
    session: AsyncSession, repo_id: str, language: str | None, *, cache_key: str
) -> dict[str, Any]:
    """Basis for one language's empty call-graph list."""
    grouping = await _grouping(session, repo_id, cache_key)
    return _entry(language or "", grouping.get(language or "", {}))


async def stored_open_calls(session: AsyncSession, repo_id: str) -> StoredOpenCalls:
    """The calls this index could not decide, read once per index state."""
    return await per_index(
        session, repo_id, "open_calls", lambda: load_open_calls(session, repo_id)
    )


async def _called_namesakes(session: AsyncSession, repo_id: str, method: GraphNode) -> list[str]:
    """The other methods of *method*'s name that code able to call *method* does call. A C++
    function of a namespace can be stored as either kind."""
    caller = aliased(GraphNode)
    kinds = ("function", "method") if method.language == "cpp" else ("method",)
    rows = await session.execute(
        select(GraphNode.node_id, caller.language)
        .join(
            GraphEdge,
            (GraphEdge.repository_id == GraphNode.repository_id)
            & (GraphEdge.target_node_id == GraphNode.node_id),
        )
        .join(
            caller,
            (caller.repository_id == GraphEdge.repository_id)
            & (caller.node_id == GraphEdge.source_node_id),
        )
        .where(
            GraphNode.repository_id == repo_id,
            GraphNode.name == method.name,
            GraphNode.kind.in_(kinds),
            GraphNode.node_id != method.node_id,
            GraphEdge.edge_type == "calls",
            # A call from its own body or the namesake's says nothing of outside callers.
            GraphEdge.source_node_id.not_in((GraphNode.node_id, method.node_id)),
        )
        .distinct()
    )
    return sorted({target for target, by in rows if can_call(by or "", method.language or "")})


def _may_run_as_a_namesake(node: GraphNode) -> bool:
    """Whether calls that run *node* may stand at another symbol of its name: a method is called
    through its bases, and the graph does not tie each C++ declaration to its body."""
    if node.kind == "method":
        return True
    if node.language != "cpp" or not is_header_declaration(node.file_path, node.kind, node.language):
        return False
    return json.loads(node.community_meta_json or "{}").get("defined_by", "") is None


def _open_callers(calls: StoredOpenCalls, node: GraphNode, listed: Collection[str]) -> int:
    """How many functions hold an undecided call that may run *node*, less those already
    *listed*. A call from its own body is no caller, as in the lists this stands beside."""
    return len({call.caller for call in calls.reaching(node)} - {node.node_id, *listed})


def _undecided(count: int) -> str:
    where = "1 place" if count == 1 else f"{count} places"
    return f"Could not decide the calls to this name in {where}"


async def open_callers(
    session: AsyncSession, repo_id: str, node: GraphNode, listed: Collection[str]
) -> int:
    """The places beyond the *listed* callers that may call *node*; 0 when none is known."""
    calls = await stored_open_calls(session, repo_id)
    return _open_callers(calls, node, listed) if calls.recorded else 0


async def listed_callers_basis(
    session: AsyncSession, repo_id: str, node: GraphNode, listed: Collection[str]
) -> dict[str, Any] | None:
    """Basis for a callers list that has rows: only the calls that may be missing from it."""
    count = await open_callers(session, repo_id, node, listed)
    if not count:
        return None
    note = f"{_undecided(count)}, so this list may be short."
    return {"unresolved_call_sites": count, "note": note}


async def callers_basis(
    session: AsyncSession, repo_id: str, node: GraphNode, *, cache_key: str
) -> dict[str, Any]:
    """Basis for *node*'s empty callers list: its language's, and the undecided calls of its name."""
    basis = await call_resolution_basis(session, repo_id, node.language, cache_key=cache_key)
    calls = await stored_open_calls(session, repo_id)
    if not calls.recorded:
        return basis
    count = _open_callers(calls, node, set())
    unread = len(calls.unread_files)
    partly = f"Calls in {unread} file{'s' if unread > 1 else ''} were not read in full" if unread else ""
    if count:
        note = f"{_undecided(count)}, so an empty list is not proof that nothing calls it."
        if partly:
            note += f" {partly}."
        return {**basis, "unresolved_call_sites": count, "note": note}
    if partly:
        # A call of this name may be in one of those files, so there is no count to state.
        return {**basis, "note": f"{partly}, and one may call this symbol. {basis['note']}"}
    if not basis["resolved_call_edges"]:
        return basis
    # A call through a base or interface the graph does not tie to this class is bound there.
    if _may_run_as_a_namesake(node) and (called := await _called_namesakes(session, repo_id, node)):
        others = called[0] if len(called) == 1 else f"{len(called)} other {node.kind}s"
        note = (
            f"Some calls to this name were bound to {others}, "
            "so an empty list is not proof that nothing calls this one."
        )
        return {**basis, "unresolved_call_sites": 0, "note": note}
    note = (
        "No undecided call could run this symbol. A name built at run time and code outside "
        "the index are not seen."
    )
    return {**basis, "unresolved_call_sites": 0, "note": note}


def same_file_basis(users: int, guessed: int = 0, undecided: int = 0) -> dict[str, Any]:
    """Basis for an empty ``used_by`` whose only users share the symbol's file.

    The resolver-coverage figures answer "could a user have been missed"; here
    users were found, so the zero says only where they are. A use that is not
    a call (a subclass, a reference) is served under ``relations``. *guessed* of the
    users rest on a guess alone. *undecided* more places may call it, so the count is no total.
    """
    uses = "1 use" if users == 1 else f"{users} uses"
    note = f" ({guessed} {GUESS_PHRASE})" if guessed else ""
    listed = 'include=["callers"] lists them in callers or relations.'
    if undecided:
        return {"note": f"{uses} found{note}, in this file; {listed} {_undecided(undecided)}."}
    return {"note": f"{uses}{note}, all in this file; {listed}"}


async def call_resolution_bases(
    session: AsyncSession, repo_id: str, *, cache_key: str
) -> list[dict[str, Any]]:
    """One basis entry per language that has call edges in this repo."""
    grouping = await _grouping(session, repo_id, cache_key)
    return [_entry(lang, origins) for lang, origins in sorted(grouping.items()) if origins]


async def go_variant_basis(
    session: AsyncSession, repo_id: str, symbol_id: str, repo_root: str | Path | None
) -> dict[str, Any] | None:
    """Why a Go build variant has no callers, or None when *symbol_id* is not one.

    A Go function written once per platform (``f`` in ``x_linux.go`` and
    ``x_windows.go``) is one name, and a call binds only to the copies its
    own file's build constraints can be built with. A copy no resolved caller
    builds with is empty for that reason, so its basis names the other
    copies and their callers, and this copy's constraint when the file reads.
    """
    path, sep, member = symbol_id.partition(SYMBOL_SEP)
    # ``init`` repeats per file by design, and types are never call targets.
    if not sep or not path.endswith(".go") or member == "init":
        return None
    parent = PurePosixPath(path).parent
    pattern = f"{'' if str(parent) == '.' else f'{parent}/'}%{SYMBOL_SEP}{member}"
    rows = await session.execute(
        select(GraphNode.node_id).where(
            GraphNode.repository_id == repo_id,
            GraphNode.node_id.like(pattern),
            GraphNode.kind.in_(("function", "method")),
        )
    )
    siblings = sorted(
        node_id
        for (node_id,) in rows
        if node_id != symbol_id
        and node_id.partition(SYMBOL_SEP)[2] == member
        and PurePosixPath(node_id.partition(SYMBOL_SEP)[0]).parent == parent
        # A ``_test.go`` file beside a plain one holding the name is an external
        # test package, not a copy.
        and node_id.partition(SYMBOL_SEP)[0].endswith("_test.go") == path.endswith("_test.go")
    )
    if not siblings:
        return None
    counts = dict(
        (
            await session.execute(
                select(GraphEdge.target_node_id, func.count(GraphEdge.id))
                .where(
                    GraphEdge.repository_id == repo_id,
                    GraphEdge.edge_type == "calls",
                    GraphEdge.target_node_id.in_(siblings),
                )
                .group_by(GraphEdge.target_node_id)
            )
        ).all()
    )
    copies = [
        {"file": node_id.partition(SYMBOL_SEP)[0], "callers": int(counts.get(node_id, 0))}
        for node_id in siblings
    ]
    basis: dict[str, Any] = {"other_copies": copies}
    constraint = await asyncio.to_thread(_live_constraint, repo_root, path)
    if constraint is not None:
        basis["constraint"] = constraint
    if any(copy["callers"] for copy in copies):
        why = "so no resolved caller builds together with this copy."
    else:
        why = "and no copy has a resolved caller."
    basis["note"] = (
        "A Go build variant: other files of this package define the same name. A call "
        "binds to each copy its own file's build constraints (//go:build lines, "
        f"_GOOS/_GOARCH file names) can be built with, {why}"
    )
    return basis


def _live_constraint(repo_root: str | Path | None, path: str) -> str | None:
    """*path*'s build constraint read from the working tree, or None when unreadable."""
    text = read_repo_file_text(repo_root, path, allow_extracted=False) if repo_root else None
    if text is None:
        return None
    try:
        return render(source_expr(path, text))
    except ConstraintError:
        return None
