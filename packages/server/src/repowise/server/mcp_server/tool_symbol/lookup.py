"""Index lookups: the shared id grammar, name scans and suggestions."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from repowise.core.ingestion.symbol_identity import base_symbol_id
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import WikiSymbol
from repowise.server._test_flags import file_test_flags

# Patchable names are read off the package at call time so patches reach them.
from repowise.server.mcp_server import tool_symbol as _pkg
from repowise.server.mcp_server._symbol_lookup import (
    NAME_SEPARATORS,
    bare_name,
    name_variants,
    namespace_functions,
    order_candidates,
    parse_symbol_id,
    resolve_symbol_rows,
    symbol_id_variants,
    symbol_rank_key,
)

# Rows read when matching a name across files. A scan that fills it is not
# exhaustive, so its single survivor is never taken as the only match.
_NAME_SCAN_CAP = 20
_CLASS_LIKE_KINDS = frozenset({"class", "struct", "enum", "record"})


# The symbol-id grammar, separator normalisation and lookup ladder are shared
# with get_context (see _symbol_lookup for why they cannot diverge). Re-exported
# under the module-private names this file has always used.
_NAME_SEPARATORS = NAME_SEPARATORS
_parse_symbol_id = parse_symbol_id
_name_variants = name_variants
_symbol_id_variants = symbol_id_variants
_bare_name = bare_name
_order_candidates = order_candidates
_resolve_symbol = resolve_symbol_rows


async def _symbols_named(
    session, repo_id: str, symbol_id: str, exclude_spec
) -> tuple[list[tuple[str, str, str]], bool]:
    """Non-excluded (id, path, kind) rows carrying the name in *symbol_id*.

    The second value says whether the scan saw every row with that name, so a
    caller can tell "exactly one" from "one survivor of a capped scan".
    """
    qualified = "::" in symbol_id
    # A bare name is matched whole: it has no path half to strip.
    name = _parse_symbol_id(symbol_id)[1] if qualified else symbol_id.strip()
    if not name:
        return [], True
    bare = _bare_name(name) if qualified else name
    res = await session.execute(
        select(
            WikiSymbol.symbol_id,
            WikiSymbol.file_path,
            WikiSymbol.name,
            WikiSymbol.qualified_name,
            WikiSymbol.kind,
            WikiSymbol.language,
            WikiSymbol.parent_name,
        )
        .where(WikiSymbol.repository_id == repo_id, WikiSymbol.name == bare)
        .order_by(WikiSymbol.symbol_id)
        .limit(_NAME_SCAN_CAP)
    )
    rows = res.all()
    flags = await file_test_flags(session, repo_id, (r.file_path for r in rows))
    kinds = await namespace_functions(session, repo_id, rows)
    # Best first, so the suggestions an agent retries lead with production code.
    ranked = sorted(
        rows,
        key=lambda r: symbol_rank_key(
            name,
            name=r.name,
            qualified_name=r.qualified_name,
            kind=kinds.get(r.symbol_id, r.kind),
            path=r.file_path,
            language=r.language,
            parent_name=r.parent_name,
            is_test=flags.get(r.file_path),
        ),
    )
    symbols: dict[str, tuple[str, str, str]] = {}
    for r in ranked:
        if r.symbol_id and not _pkg.is_excluded(r.file_path, exclude_spec):
            symbols.setdefault(r.symbol_id, (r.symbol_id, r.file_path, r.kind))
    return list(symbols.values()), len(rows) < _NAME_SCAN_CAP


def _class_with_only_named_constructors(
    symbols: list[tuple[str, str, str]], name: str
) -> str | None:
    """Return a class id when all other exact-name hits are its constructors."""
    classes = [symbol for symbol in symbols if symbol[2] in _CLASS_LIKE_KINDS]
    if len(classes) != 1:
        return None

    class_id = classes[0][0]
    constructor_id = f"{class_id}::{name}"
    members = [symbol for symbol in symbols if symbol[0] != class_id]
    if members and all(
        kind == "method" and base_symbol_id(symbol_id) == constructor_id
        for symbol_id, _, kind in members
    ):
        return class_id
    return None


async def _symbol_suggestions(session, repo_id: str, symbol_id: str, exclude_spec) -> list[str]:
    """Concrete symbol_ids to retry when a lookup misses entirely.

    The caller usually had the right leaf name but a wrong or partial path.
    Match that name across every file and hand back real ids (path-qualified)
    the agent can pass straight back to get_symbol — a bare "not found" would
    otherwise send it to get_context or a whole-file Read.
    """
    symbols, _ = await _symbols_named(session, repo_id, symbol_id, exclude_spec)
    return [symbol_id for symbol_id, _, _ in symbols[:5]]


async def _rows_in_scope(
    ctx: Any, repository: Any, symbol_id: str, rows: list[Any], exclude_spec: Any
) -> list[Any]:
    """Filter excluded rows and resolve an unambiguous bare-name match."""
    rows = [r for r in rows if not _pkg.is_excluded(r.file_path, exclude_spec)]
    if not rows and "::" not in symbol_id:
        # A capped scan is not exhaustive; several hits resolve only when they
        # are one class and its own same-named constructor overloads.
        async with get_session(ctx.session_factory) as session:
            symbols, complete = await _symbols_named(
                session, repository.id, symbol_id, exclude_spec
            )
            resolved_id = None
            if complete:
                if len(symbols) == 1:
                    resolved_id = symbols[0][0]
                elif len(symbols) > 1:
                    resolved_id = _class_with_only_named_constructors(symbols, symbol_id)
            if resolved_id:
                rows = await _resolve_symbol(session, repository.id, resolved_id)
    return rows
