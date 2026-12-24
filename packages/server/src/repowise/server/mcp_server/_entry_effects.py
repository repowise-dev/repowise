"""What one entry point does outside the process: the ``effects`` block of a flow.

The walk and its facts belong to :mod:`repowise.core.workspace.effects`; this module
finds the stored contract rows of the repo asked about and says what was not read. An
empty list never stands alone: ``not_read`` and ``stopped`` say what the walk missed.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from repowise.core.ingestion.external_systems.io_kind import classify_io_kind
from repowise.core.persistence.crud.external_call_sites import external_call_sites_complete
from repowise.core.persistence.crud.statement_sites import stored_sites_fingerprint
from repowise.core.workspace.config import in_repo_contracts_on
from repowise.core.workspace.contract_places import rows_by_function
from repowise.core.workspace.contracts import INDEXED_KEY, read_contract_store
from repowise.core.workspace.effects import EntryEffects, ReachedEffect, entry_effects
from repowise.core.workspace.repo_contracts import repo_contracts_path
from repowise.core.workspace.statement_sites import STATEMENT_SUFFIXES
from repowise.server.mcp_server import _state
from repowise.server.mcp_server._helpers import node_is_excluded

#: Effects listed, nearest first; the total is always stated.
_ROWS = 30
#: Database and network packages named, most called first. A call of one with no row
#: beside it is an effect whose URL or table was not read.
_PACKAGES = 5
_OUTSIDE = frozenset({"db", "network"})

#: Rows read with no index open name no function, so no walk can meet them.
_UNBOUND = "the stored contracts were read before this repo had an index"

ContractsFor = Callable[[str], list[dict[str, Any]]]


def _nothing(_symbol_id: str) -> list[dict[str, Any]]:
    return []


async def _stored_contracts(ctx: Any) -> tuple[ContractsFor, str | None]:
    """The repo's contract rows by symbol id, and why there are none to read.

    The workspace's store when it holds this repo, else the repo's own: what a
    host passed, or the file in the checkout.
    """
    if _state._cross_repo_enricher is not None:
        enricher = _state.visible_enricher()
        if enricher is None:
            return _nothing, "this caller may not read the workspace's contracts"
        stamped = (enricher.contract_analysis.get("repo_provenance") or {}).get(ctx.alias)
        if stamped is not None:
            if not stamped.get(INDEXED_KEY):
                return _nothing, _UNBOUND

            def in_workspace(symbol_id: str) -> list[dict[str, Any]]:
                rows = enricher.get_contracts_for_symbol(symbol_id)
                return [row for row in rows if row.get("repo") == ctx.alias]

            return in_workspace, None
    passed = _state.served_contracts()
    if passed:
        rows, provenance = passed.get("contracts") or [], passed.get("repo_provenance") or {}
    elif passed is not None or ctx.path is None:
        return _nothing, "this server was given no contracts for this repo"
    elif not await asyncio.to_thread(in_repo_contracts_on, ctx.path):
        return (
            _nothing,
            "no contracts stored: contracts.in_repo is off here and no workspace has any for this repo",
        )
    else:
        store = await asyncio.to_thread(read_contract_store, repo_contracts_path(Path(ctx.path)))
        if store is None:
            return _nothing, "no contracts stored yet: `repowise update` reads them"
        rows, provenance = [c.to_dict() for c in store.contracts], store.repo_provenance
    if not any(stamp.get(INDEXED_KEY) for stamp in provenance.values()):
        return _nothing, _UNBOUND
    by_symbol: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in (row for stored in rows for row in rows_by_function(stored)):
        if row.get("symbol_id"):
            by_symbol[row["symbol_id"]].append(row)
    return (lambda symbol_id: by_symbol.get(symbol_id, [])), None


def _row(entry: str, reached: ReachedEffect) -> dict[str, Any]:
    found = reached.effect
    row: dict[str, Any] = {"effect": found.effect, "ref": found.ref}
    if found.symbol_id != entry:
        row["in"] = found.symbol_id
    row["line"] = found.line
    if reached.level is not None:
        row["hops"] = reached.hops
        row["link"] = reached.level
    if found.origin:
        row["read_from"] = str(found.origin)
    if reached.more_places:
        row["more_places"] = reached.more_places
    return row


def _stopped(found: EntryEffects) -> dict[str, Any]:
    """What the walk met and did not follow, without the zeros."""
    counts = {
        "beyond_max_depth": found.beyond_depth,
        "beyond_function_cap": found.beyond_cap,
        "guessed_links": found.guessed,
        "test_example_or_excluded": found.skipped,
        "statements_without_a_table": found.unnamed_statements,
    }
    out: dict[str, Any] = {key: n for key, n in counts.items() if n}
    boundary = [(p, n) for p, n in found.packages.items() if classify_io_kind(p) in _OUTSIDE]
    if boundary:
        out["packages_called"] = dict(sorted(boundary, key=lambda kv: (-kv[1], kv[0]))[:_PACKAGES])
    return out


async def effects_block(
    session: Any, ctx: Any, repo_id: str, entry: str, max_depth: int, exclude_spec: Any
) -> dict[str, Any]:
    """The ``effects`` block for the function *entry* names."""
    contracts_for, contracts_missing = await _stored_contracts(ctx)
    found = await entry_effects(
        session,
        repo_id,
        entry,
        contracts_for,
        max_depth=max_depth,
        excluded=lambda node_id: node_is_excluded(node_id, exclude_spec),
    )
    not_read: dict[str, str] = {}
    if contracts_missing:
        not_read["requests_and_messages"] = contracts_missing
    if await stored_sites_fingerprint(session, repo_id) is None:
        not_read["database"] = "this index holds no statement sites: run repowise update"
    elif unread := sorted(s for s in found.suffixes if s and s not in STATEMENT_SUFFIXES):
        not_read["database"] = f"queries in {', '.join(unread)} files, beyond literal SQL"
    if not await external_call_sites_complete(session, repo_id):
        not_read["packages"] = "this index holds no current package calls: run repowise update"
    # Nothing stored says these happened, so they cannot be counted: the rows are a floor.
    not_read["always"] = (
        "calls the index could not resolve, a URL or SQL text it could not read, "
        "and what an ORM loads or saves without a query in the code"
    )
    block: dict[str, Any] = {
        "rows": [_row(entry, reached) for reached in found.effects[:_ROWS]],
        "total": len(found.effects),
        "functions_walked": found.functions,
    }
    if stopped := _stopped(found):
        block["stopped"] = stopped
    block["not_read"] = not_read
    return block
