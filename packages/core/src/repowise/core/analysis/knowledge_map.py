"""Knowledge silos and onboarding targets, folded from rows the caller fetched.

Sync, no I/O, no clock. The server reads these rows with SQL; any other
producer can hand in the same keys from its own store. Rows may be dicts,
dataclasses or ORM/SQL rows (read through :func:`..health.rows.field`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from repowise.core.analysis.health.rows import field

#: A file (primary owner's share of commits) or a module (primary owner's
#: share of files) is a silo when its share is strictly above this threshold.
SILO_OWNER_PCT = 0.8

#: Onboarding targets returned per repository.
ONBOARDING_LIMIT = 10

#: Graph node ids that are not a file a reader can open: an import outside the
#: repo, a framework entry, or a symbol (``path::Name``).
_NOT_A_FILE = ("external:", "framework:")


def _is_file(node_id: str) -> bool:
    return not node_id.startswith(_NOT_A_FILE) and "::" not in node_id


def rank_silos(git_rows: Iterable[Any]) -> list[dict[str, Any]]:
    """Files whose primary owner holds more than :data:`SILO_OWNER_PCT`, riskiest first.

    Each row carries ``file_path``, ``primary_owner_email``,
    ``primary_owner_commit_pct``, ``commit_count_90d`` and ``is_hotspot``; rows at
    or under the threshold are dropped, so a caller may pass every file.
    """
    kept = [r for r in git_rows if (field(r, "primary_owner_commit_pct") or 0.0) > SILO_OWNER_PCT]
    # Activity first, concentration second: sole ownership of a file nobody
    # touches is a fact, not a risk, so previews should lead with live code.
    kept.sort(
        key=lambda r: (
            not field(r, "is_hotspot"),
            field(r, "commit_count_90d") is None,
            -(field(r, "commit_count_90d") or 0),
            -field(r, "primary_owner_commit_pct"),
        )
    )
    return [
        {
            "file_path": field(r, "file_path"),
            "owner_email": field(r, "primary_owner_email") or "",
            "owner_pct": round(float(field(r, "primary_owner_commit_pct")), 3),
            "commit_count_90d": int(field(r, "commit_count_90d") or 0),
            "is_hotspot": bool(field(r, "is_hotspot")),
        }
        for r in kept
    ]


def onboarding_targets(
    file_nodes: Iterable[Any],
    doc_size: Mapping[str, int],
    *,
    limit: int = ONBOARDING_LIMIT,
) -> list[dict[str, Any]]:
    """High-centrality files carrying the least documentation.

    ``file_nodes`` are non-test graph nodes with ``node_id`` and ``pagerank``;
    nodes without a positive pagerank, and nodes that are not files (external
    imports, framework entries, symbols), are skipped. ``doc_size`` maps a path to
    its file page's word count, or any measure that ranks like one; 0 or absent
    when undocumented. Rows report it as ``doc_words``, so a caller ranking by a
    proxy must swap exact words in. Sorted by size, then pagerank descending;
    ties keep input order.
    """
    candidates = [
        {
            "path": field(n, "node_id"),
            "pagerank": field(n, "pagerank"),
            "doc_words": doc_size.get(field(n, "node_id"), 0),
        }
        for n in file_nodes
        if (field(n, "pagerank") or 0.0) > 0.0 and _is_file(field(n, "node_id"))
    ]
    candidates.sort(key=lambda c: (c["doc_words"], -c["pagerank"]))
    return candidates[:limit]


__all__ = [
    "ONBOARDING_LIMIT",
    "SILO_OWNER_PCT",
    "onboarding_targets",
    "rank_silos",
]
