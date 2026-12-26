"""Who calls the symbols a change edits, moves or deletes, from outside the change.

File reach (``get_risk``) names every file that imports a changed one. This names
the callers of the changed symbol itself, and says how many more calls the
resolver could not decide, so a short list is never read as a proof.
"""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Collection, Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.change_health.models import ChangedSymbol
from repowise.core.analysis.changed_lines import change_set
from repowise.core.ingestion.resolution_basis import is_guess, supports_claim
from repowise.core.ingestion.symbol_identity import (
    constructed_class,
    constructs_label,
    file_of_symbol,
)
from repowise.core.persistence.crud import get_links_into
from repowise.core.persistence.crud.graph import construction_edges
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import GraphNode
from repowise.core.test_paths import is_unambiguous_test_path
from repowise.server.mcp_server import tool_change_risk as _pkg
from repowise.server.mcp_server._basis import call_resolution_basis, stored_open_calls
from repowise.server.mcp_server._index_state import index_state_key
from repowise.server.mcp_server.tool_context.interface_callers import VIA_INTERFACE

#: Callers listed per changed symbol; ``callers_total`` counts all.
CALLERS_LIMIT = 5

#: Kinds a call runs. The rest are read or extended, which no call shows.
_CALLED = frozenset({"function", "method"})

#: The method that ``new X`` runs, where the index links that call to the class alone.
_CONSTRUCTOR = {
    "typescript": "constructor",
    "javascript": "constructor",
    "php": "__construct",
    "python": "__new__",
}

#: Languages that store an accessor as a method, though no call names it.
_ACCESSOR_AS_METHOD = frozenset({"typescript", "javascript", "dart", "ruby"})

#: Links that name the symbol without a call written in the source, by their ``via``.
_NAMED_VIA = {"references": "reference", "framework_binds": "framework"}

# How surely a caller reaches the symbol: the list keeps this order.
_CALL, _INTERFACE, _NAMED, _GUESS = range(4)

#: ``(how surely, via)`` of one caller.
_Reach = tuple[int, str]


async def attach_callers(
    ctx: Any,
    block: dict[str, Any],
    symbols: Sequence[ChangedSymbol],
    revspec: str | None,
    *,
    working_tree: bool,
) -> None:
    """Add its callers to each ``changed_symbols`` row of *block*, rows of *symbols* in order.

    A symbol the change adds, one the index does not hold, or one that is not
    called (a class, a property, a constant) gets no field: nothing is known of
    its users, which is not the same as none. An index that cannot vouch for a
    zero leaves out ``unresolved_call_sites``.
    """
    rows = block.get("changed_symbols")
    session_factory = getattr(ctx, "session_factory", None)
    if not rows or session_factory is None:
        return
    ids = [_stored_ids(symbol) for symbol in symbols[: len(rows)]]
    if not any(ids):
        return
    try:
        # Every path of the change: ``changed_lines`` drops a file that only lost lines.
        change = await asyncio.to_thread(
            change_set, str(ctx.path), revspec or "HEAD", working_tree=working_tree
        )
        async with get_session(session_factory) as session:
            repository = await _pkg._get_repo(session)
            found = await _callers(
                session,
                repository,
                {i for held in ids for i in held},
                {*change.files, *change.deleted},
            )
    except (LookupError, SQLAlchemyError, ValueError, subprocess.SubprocessError, OSError):
        # No repository row is "no index", as in the sibling enrichments.
        return
    for row, held in zip(rows, ids, strict=True):
        row.update(next((found[i] for i in held if i in found), {}))


def _stored_ids(symbol: ChangedSymbol) -> list[str]:
    """The ids the index may hold *symbol* under: its own, then the one it had
    before the change moved it or renamed its file."""
    if symbol.change == "added" or symbol.kind not in _CALLED:
        return []
    ids = [f"{symbol.path}::{symbol.symbol}"]
    if symbol.moved_from:
        path, name = symbol.moved_from
        owner, sep, _ = symbol.symbol.rpartition("::")
        ids.append(f"{path}::{owner}{sep}{name}")
    elif symbol.base_path:
        ids.append(f"{symbol.base_path}::{symbol.symbol}")
    return ids


async def _callers(
    session: AsyncSession, repository: Any, ids: set[str], changed_files: Collection[str]
) -> dict[str, dict[str, Any]]:
    held = await session.execute(
        select(GraphNode).where(
            GraphNode.repository_id == repository.id, GraphNode.node_id.in_(ids)
        )
    )
    nodes = {node.node_id: node for node in held.scalars()}
    found = await _reaching(session, repository.id, nodes)
    open_calls = await stored_open_calls(session, repository.id)
    key = index_state_key(repository)

    def outside(symbol_id: str) -> bool:
        path = file_of_symbol(symbol_id)
        return path not in changed_files and not is_unambiguous_test_path(path)

    out = {}
    for symbol_id, node in nodes.items():
        name = node.name.lower() if node.language == "php" else node.name
        if node.kind == "method" and name == _CONSTRUCTOR.get(node.language):
            continue  # a subclass that calls it would read as the only caller
        callers = {c: reach for c, reach in found[symbol_id].items() if outside(c)}
        # One per function, as ``callers_basis`` counts them; a listed caller may
        # hold an undecided call too.
        undecided = {call.caller for call in open_calls.reaching(node)}
        count = sum(map(outside, undecided))
        basis = await call_resolution_basis(session, repository.id, node.language, cache_key=key)
        row = _row(
            callers,
            count,
            unseen=_may_be_used_unseen(node),
            resolved=bool(basis["resolved_call_edges"]),
            all_read=open_calls.recorded and not open_calls.unread_files,
        )
        if row:
            out[symbol_id] = row
    return out


def _row(
    callers: dict[str, _Reach], count: int, *, unseen: bool, resolved: bool, all_read: bool
) -> dict[str, Any]:
    """The fields of one symbol with *count* undecided calls; a zero only where it is known."""
    row: dict[str, Any] = {}
    # A file whose calls went unread may hold one, so there is no zero to state.
    known = all_read and not unseen
    if callers or (known and (count or resolved)):
        surest = sorted(callers, key=lambda c: (callers[c][0], c))[:CALLERS_LIMIT]
        row["callers"] = [_caller(c, callers[c]) for c in surest]
        row["callers_total"] = len(callers)
    if guesses := sum(sure == _GUESS for sure, _ in callers.values()):
        row["guessed_callers"] = guesses
    if count or (known and resolved):
        row["unresolved_call_sites"] = count
    return row


def _may_be_used_unseen(node: GraphNode) -> bool:
    """Whether *node* may be in use with no call that names it, so an empty list says nothing."""
    if node.kind != "method":
        return False
    # ``len(x)`` runs ``__len__``. Python's ``__helper`` is an ordinary method.
    ends = "__" if node.language == "python" else ""
    magic = node.name != "__init__" and node.name.startswith("__") and node.name.endswith(ends)
    return magic or node.language in _ACCESSOR_AS_METHOD


def _caller(symbol_id: str, reach: _Reach) -> dict[str, Any]:
    sure, via = reach
    row: dict[str, Any] = {"symbol_id": symbol_id}
    if via:
        row["via"] = via
    if sure == _GUESS:
        row["guess"] = True
    return row


async def _reaching(
    session: AsyncSession, repo_id: str, ids: Collection[str]
) -> dict[str, dict[str, _Reach]]:
    """``{symbol: {caller: its surest reach}}``: calls, mentions, calls into a base method
    that dispatches to the symbol, and for a Python ``__init__`` what constructs its class."""
    out: dict[str, dict[str, _Reach]] = {symbol_id: {} for symbol_id in ids}

    def add(symbol_id: str, caller: str, origin: str | None, sure: int, via: str) -> None:
        if caller == symbol_id or not supports_claim(origin, caller):
            return
        reach = (_GUESS if is_guess(origin, caller) else sure, via)
        reached = out[symbol_id]
        reached[caller] = min(reach, reached.get(caller, reach))

    bases: dict[str, list[str]] = {}
    for link in await get_links_into(
        session, repo_id, ids, ("calls", "dispatches_to", *_NAMED_VIA)
    ):
        if link.edge_type == "dispatches_to":
            bases.setdefault(link.source, []).append(link.target)
        elif via := _NAMED_VIA.get(link.edge_type):
            add(link.target, link.source, link.origin, _NAMED, via)
        else:
            add(link.target, link.source, link.origin, _CALL, "")
    for link in await get_links_into(session, repo_id, bases):
        for symbol_id in bases[link.target]:
            add(symbol_id, link.source, link.origin, _INTERFACE, VIA_INTERFACE)
    for symbol_id, edges in (await construction_edges(session, repo_id, sorted(ids))).items():
        via = constructs_label(constructed_class(symbol_id) or "")
        for edge in edges:
            add(symbol_id, edge.source_node_id, edge.resolution_origin, _CALL, via)
    return out
