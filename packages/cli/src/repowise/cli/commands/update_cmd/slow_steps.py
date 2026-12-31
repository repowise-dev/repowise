"""Plain names for the steps an update times, and which of them took longest."""

from __future__ import annotations

from collections.abc import Mapping

from repowise.cli.ui import format_elapsed

#: What a person reads -> the ``PhaseTimings`` rows it adds up. Rows nest
#: (``rebuild.git.ranks`` runs inside ``rebuild.git``), so only the outer one is
#: named; a row that only holds others (``rebuild``, ``persist``) is left out.
STEPS: dict[str, tuple[str, ...]] = {
    "finding what changed": ("detect_changes",),
    "reading and parsing files": ("rebuild.traverse", "rebuild.read", "rebuild.parse"),
    "building the graph": (
        "rebuild.seed_load",
        "rebuild.graph",
        "rebuild.framework",
        "rebuild.dynamic_hints",
        "persist.graph_seed_cache",
    ),
    "graph metrics": ("rebuild.metrics",),
    "git history": ("rebuild.git", "persist.git", "persist.commits", "persist.git_rollups"),
    "code health": (
        "analysis.stored_reads",
        "analysis.health",
        "persist.health",
        "persist.governance",
        # Runs after governance on an update, not inside ``persist.health``.
        "persist.health.finalize_refactoring",
        "persist.commit_health",
        "rescore",
    ),
    "security scan": ("persist.security", "security_rescan"),
    "removing deleted files": ("persist.prune",),
    "dead code": ("analysis.dead_code", "persist.dead_code"),
    "database queries in the code": ("persist.statement_sites",),
    "routes and contracts": ("rebuild.routes", "persist.routes", "routes", "contracts"),
    "knowledge graph": ("knowledge_graph", "knowledge_graph.enrich", "persist.kg"),
    "decisions": ("decisions", "persist.decisions", "decisions_shared"),
    "writing documentation": (
        "plan_pages",
        "generate",
        "render",
        "render.structure",
        "render.persist",
        "persist.pages",
        "persist.related_pages",
        "persist.page_tree",
    ),
    "search": ("persist.fts", "persist.vectors", "orphan_vectors", "owed_vectors"),
    "saving files, symbols and links": (
        "persist.graph_nodes",
        "persist.symbols",
        "persist.edges",
        "persist.external_calls",
        "persist.commit",
    ),
    "tables and files for agents and the web app": ("read_snapshots", "editor_files"),
    "syncing connected sources": ("sources",),
}

#: How many steps the panel names, and the shortest worth naming.
_NAMED = 3
_WORTH_NAMING_SECONDS = 1.0


def slowest_steps(totals: Mapping[str, float]) -> str:
    """The longest steps of a run's ``PhaseTimings.totals``, longest first; "" with none."""
    took = {
        name: seconds
        for name, rows in STEPS.items()
        if (seconds := sum(totals.get(row, 0.0) for row in rows)) >= _WORTH_NAMING_SECONDS
    }
    longest = sorted(took, key=took.__getitem__, reverse=True)[:_NAMED]
    return " · ".join(f"{name} {format_elapsed(took[name])}" for name in longest)
