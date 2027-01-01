"""Controls for incremental graph update support."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

_INCREMENTAL_GRAPH_ENV = "REPOWISE_INCREMENTAL_GRAPH"


def incremental_graph_enabled() -> bool:
    """Whether updates may patch the graph instead of rebuilding it.

    On by default: an ineligible change still takes the full rebuild.
    ``REPOWISE_INCREMENTAL_GRAPH=0`` turns it off, and then no seed or
    resolved-import cache is read or written. The seed snapshot is removed: the
    update moves the store past it.
    """
    return os.environ.get(_INCREMENTAL_GRAPH_ENV, "1") != "0"


def stamp_graph_update(state: dict[str, Any], decision: dict[str, Any] | None = None) -> None:
    """Record in ``state["graph_update"]`` how this run built the graph.

    *decision* is an update's patch-or-rebuild summary
    (``graph_builder.incremental_graph_decision``); ``None`` means a full
    index, which records whether it primed the patch caches. The next update
    reads the seed snapshot only when the record says ``enabled``. ``built_by``
    names the code that built it, for :func:`graph_rebuild_tried`; an older
    release writes the record without it. ``version`` is that code's release.
    """
    from repowise.core import __version__
    from repowise.core.ingestion.graph_fingerprint import graph_fingerprint

    if decision is None:
        enabled = incremental_graph_enabled()
        decision = {
            "enabled": enabled,
            "mode": "full",
            "reason": (
                "initial full graph build; incremental cache primed"
                if enabled
                else "feature disabled"
            ),
            "files": [],
        }
    # Also after a failed node write: a rebuild owes a re-score (``owe_rescore``), which
    # writes every node again and stays owed until it succeeds.
    state["graph_update"] = {
        **decision,
        "built_by": graph_fingerprint(),
        "version": __version__,
    }


def graph_rebuild_tried(state: Mapping[str, Any]) -> bool:
    """Whether this code already built and wrote the graph of the repo *state* describes.

    The store's own stamp stays old when a file did not parse, since the other
    files' rows were kept. The next commit rebuilds it again; without this, a
    file that never parses would cost a rebuild on every update.
    """
    from repowise.core.ingestion.graph_fingerprint import graph_fingerprint

    record = state.get("graph_update")
    return (
        isinstance(record, dict)
        and record.get("built_by") == graph_fingerprint()
        and not state.get("pending_repair")
    )
