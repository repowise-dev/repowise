"""The indexed files a question writes out as paths."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, or_, select

from repowise.core.persistence.models import GraphNode
from repowise.server.mcp_server._helpers import LIKE_ESCAPE, escape_like, is_excluded
from repowise.server.mcp_server._query_shape import path_tokens


def written_paths(query: str) -> list[str]:
    """The path-shaped words of *query*, with forward slashes and no leading ``./``."""
    return [t.replace("\\", "/").removeprefix("./") for t in path_tokens(query)]


async def files_written_in(
    session: Any, repository_id: str, query: str, exclude_spec: Any = None
) -> list[str]:
    """Each indexed file *query* names by path or file name, in its order.

    An exact path wins. A name several files end with names none of them
    (ceiling: the question's words could pick one).
    """
    tokens = written_paths(query)
    if not tokens:
        return []
    node = func.lower(GraphNode.node_id)
    lows = [t.lower() for t in tokens]
    res = await session.execute(
        select(GraphNode.node_id).where(
            GraphNode.repository_id == repository_id,
            GraphNode.node_type == "file",
            or_(
                *(
                    or_(node == low, node.like(f"%/{escape_like(low)}", escape=LIKE_ESCAPE))
                    for low in lows
                )
            ),
        )
    )
    paths = {p for (p,) in res.all() if not is_excluded(p, exclude_spec)}
    named: list[str] = []
    for token, low in zip(tokens, lows, strict=True):
        found = (
            [p for p in paths if p == token]
            or [p for p in paths if p.lower() == low]
            or [p for p in paths if p.lower().endswith(f"/{low}")]
        )
        if len(found) == 1 and found[0] not in named:
            named.append(found[0])
    return named
