"""Production files that call a symbol's name where the graph has no edge for the call."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.security.masking import mask_comments_and_strings, mask_dialect
from repowise.core.evidence.ingest import load_origins
from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.core.ingestion.models import TRIGGER_EDGE_TYPES
from repowise.core.ingestion.symbol_identity import file_of_symbol
from repowise.core.persistence.models import GraphEdge, GraphNode
from repowise.server._test_flags import FileTestFlags
from repowise.server.mcp_server._helpers import is_excluded, read_repo_file_text
from repowise.server.mcp_server._wrapper_callers import MIN_CALL_CONFIDENCE

#: A name written in more files than this is too common for a count to say anything.
_MAX_UNRESOLVED_READ = 200


async def unresolved_files(
    session: AsyncSession,
    repo_id: str,
    root: Path,
    name: str,
    written_in: list[str] | None,
    exclude_spec: Any,
    flags: FileTestFlags,
) -> int:
    """How many production files call a member named *name* with no edge for any such call.

    A call through a receiver whose type the resolver cannot tell has no edge,
    so the graph's callers alone read as if these files did not exist.
    *written_in* is the files holding the name, ``None`` when git cannot say.
    """
    code = REGISTRY.all_code_extensions()
    paths = {
        p
        for p in written_in or ()
        if PurePosixPath(p).suffix.lower() in code and not is_excluded(p, exclude_spec)
    }
    if not paths:
        return 0
    nodes = (
        await session.execute(
            select(GraphNode.node_id, GraphNode.file_path).where(
                GraphNode.repository_id == repo_id,
                GraphNode.node_type == "symbol",
                GraphNode.name == name,
            )
        )
    ).all()
    # A file defining the name most likely calls its own.
    paths -= {path for _id, path in nodes}
    resolved = await session.scalars(
        select(GraphEdge.source_node_id).where(
            GraphEdge.repository_id == repo_id,
            GraphEdge.target_node_id.in_([node_id for node_id, _path in nodes]),
            GraphEdge.edge_type.in_(TRIGGER_EDGE_TYPES),
            GraphEdge.confidence >= MIN_CALL_CONFIDENCE,
        )
    )
    paths -= {file_of_symbol(source) for source in resolved}
    origins = await load_origins(session, repo_id, paths, test_flags=flags)
    paths = {p for p in paths if origins.get(p) == "production"}
    if len(paths) > _MAX_UNRESOLVED_READ:
        return 0
    return await asyncio.to_thread(_count_member_callers, root, paths, name)


def _count_member_callers(root: Path, paths: set[str], name: str) -> int:
    """How many of *paths* call *name* on something, outside comments and strings.

    Only member calls: a bare ``name(`` is also how C declares a function and
    how Go lists an interface's method, and ``Type::name(`` how C++ defines one.
    ``...name(`` spreads a bare call.
    Ceiling: a comment style the masker does not know (Lua's ``--``) counts.
    """
    # Imported here: its package loads networkx, which the web app starts without.
    from repowise.core.analysis.diff_risk.markers import HASH_COMMENT_LANGUAGES

    call = re.compile(rf"(?:(?<!\.)\.|->)\s*{re.escape(name)}\s*\(")
    count = 0
    for path in paths:
        text = read_repo_file_text(root, path)
        if not text or not call.search(text):
            continue
        language = REGISTRY.from_extension(PurePosixPath(path).suffix.lower())
        code = mask_comments_and_strings(
            text, hash_comments=language in HASH_COMMENT_LANGUAGES, **mask_dialect(path)
        )
        count += bool(call.search(code))
    return count


def unresolved_sentence(name: str, files: int, *, more: bool) -> str | None:
    """That *files* call *name* without an edge; never that they call the symbol.

    *more*: production callers are listed beside it.
    """
    if not files:
        return None
    who = f"{files} {'more ' if more else ''}production " + (
        "file calls" if files == 1 else "files call"
    )
    return f'{who} this name, unresolved by the graph: search_codebase("{name}").'
