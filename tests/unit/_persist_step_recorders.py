"""Recorders for the steps the update persisters call, shared by the step-order tests.

Each step is replaced, in the module namespace it is looked up in at call
time, by a stand-in that appends its label to one shared call log and can be
told to raise. Most steps are imported inside the function body, so patching
the defining module is enough; a step imported at module level is also patched
at every module that re-exports it (``where=``).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import networkx as nx

FAILURE = "boom"

#: The calls behind ``INDEX_STEPS``, which both persisters run first.
INDEX_ORDER = [
    "reconcile_full_index_scope",
    "restore_stored_complexity",
    "tombstone_candidates",
    "mark_tombstone_pages",
    "persist_git_refresh",
    "persist_incremental_commits",
    "replace_dead_code_findings",
    "replace_doc_drift_guarded",
    "persist_graph_nodes",
    "persist_incremental_symbols",
    "persist_incremental_edges",
    "persist_partial_health",
    "persist_incremental_security_findings",
    "refresh_external_systems",
    "prune_deleted_file_rows",
    "prune_absent_synthetic_nodes",
    "recompute_git_percentiles",
    "_analyzed_commit",
    "finalize_performance_opportunities",
    "snapshot_health_from_store",
    "apply_fix_rollups",
]
#: What the refactoring queue's own step calls, once health or the prune owes it.
QUEUE_ORDER = ["_analyzed_commit", "finalize_refactoring_opportunities"]
#: The same when every step fails: health that was not written gets no snapshot and owes
#: no refactoring queue, and new dead code is checked on the stored evidence because health could not.
INDEX_ORDER_FAILING = [x for x in INDEX_ORDER if x != "snapshot_health_from_store"]
INDEX_ORDER_FAILING.insert(
    INDEX_ORDER_FAILING.index("persist_partial_health") + 1, "refresh_ran_findings"
)
#: What those failures are reported as.
INDEX_FAILURES = [
    f"{step}: {FAILURE}"
    for step in (
        "Config scope reconciliation",
        "Stored complexity restore",
        "Tombstone marking",
        "Git persist",
        "Commit capture",
        "Dead-code persist",
        "Doc-drift persist",
        "Graph nodes persist",
        "Symbol persist",
        "Graph edges persist",
        "Health persist",
        "Security persist",
        "External systems refresh",
        "Synthetic graph node prune",
        "Git ranks after prune",
        "Queue rebuild after prune",
        "Git rollups",
    )
]


class StepRecorder:
    def __init__(self, monkeypatch: Any, *, fail: frozenset[str] = frozenset()) -> None:
        self.monkeypatch = monkeypatch
        self.fail = fail
        self.calls: list[tuple[str, tuple, dict]] = []

    @property
    def order(self) -> list[str]:
        return [label for label, _args, _kwargs in self.calls]

    def args_of(self, label: str) -> list[tuple[tuple, dict]]:
        return [(args, kwargs) for name, args, kwargs in self.calls if name == label]

    def _record(self, label: str, args: tuple, kwargs: dict, ret: Any) -> Any:
        self.calls.append((label, args, kwargs))
        if label in self.fail:
            raise RuntimeError(FAILURE)
        # A fresh copy: callers extend returned lists in place.
        return list(ret) if isinstance(ret, list) else ret

    def assert_all_called(self, labels: Any) -> None:
        """Fail on any label that never ran, i.e. a patch that missed its lookup site."""
        missing = [label for label in labels if label not in self.order]
        assert not missing, f"steps never called: {missing}"

    def patch(
        self,
        module: Any,
        attr: str,
        *,
        ret: Any = None,
        sync: bool = False,
        where: tuple[Any, ...] = (),
    ) -> None:
        """Replace ``attr`` on its defining ``module`` and on every module in ``where``."""
        if sync:

            def stand_in(*args, **kwargs):
                return self._record(attr, args, kwargs, ret)

        else:

            async def stand_in(*args, **kwargs):
                return self._record(attr, args, kwargs, ret)

        for target in (module, *where):
            self.monkeypatch.setattr(target, attr, stand_in)

    def fts_class(self) -> type:
        rec = self

        from repowise.core.persistence.search import FullTextSearch

        class _FTS(FullTextSearch):
            async def ensure_index(self) -> None:
                rec._record("fts.ensure_index", (), {}, None)

            async def index_pages(self, pages: Any) -> None:
                rec._record("fts.index_pages", (list(pages),), {}, None)

            async def delete_many(self, page_ids: Any) -> None:
                rec._record("fts.delete_many", (list(page_ids),), {}, None)

        return _FTS

    def vector_store(self) -> Any:
        rec = self

        class _Vectors:
            async def delete_many(self, ids: Any) -> None:
                rec._record("vectors.delete_many", (list(ids),), {}, None)

        return _Vectors()


# Returned ids are what make the post-transaction cleanup run.
TOMBSTONED = "file_page:src/gone.py"
SWEPT = "onboarding:retired"
REFUSAL = "Refused to prune src/kept.py"


def install_shared_steps(rec: StepRecorder, *, prune_ret: tuple[int, list[str]] = (1, [])) -> None:
    """Steps both persisters call: the incremental list and its cleanup tail."""
    import repowise.core.generation.related_pages as related_pages
    import repowise.core.persistence as persistence
    import repowise.core.persistence.search as search
    import repowise.core.pipeline.commit_health as commit_health
    import repowise.core.pipeline.fix_rollups as fix_rollups
    import repowise.core.pipeline.incremental as incremental
    import repowise.core.pipeline.incremental.commits as commits
    import repowise.core.pipeline.incremental.external_systems as external_systems
    import repowise.core.pipeline.incremental.health as health
    import repowise.core.pipeline.incremental.persist_index as persist_index
    import repowise.core.pipeline.page_tree_sync as page_tree_sync
    import repowise.core.pipeline.persist as persist
    from repowise.core.persistence import crud

    rec.patch(persist, "reconcile_full_index_scope", ret=[])
    rec.patch(persist, "tombstone_pages_outside_generation", ret=[])
    rec.patch(persist, "restore_stored_complexity")
    rec.patch(persist, "sweep_store_hygiene", ret=[SWEPT])
    rec.patch(persist, "sweep_absent_symbol_spotlights", ret=[])
    rec.patch(persist, "sweep_deselected_pages", ret=[])
    rec.patch(persist, "sweep_deselected_flow_pages", ret=[])
    # One value for both persisters, so their sweep inputs compare equal.
    rec.monkeypatch.setattr(persist_index, "_generation_config", lambda _path: "config")
    rec.patch(persist, "tombstone_candidates", ret=[], sync=True)
    rec.patch(persist, "mark_tombstone_pages", ret=[TOMBSTONED])
    rec.patch(page_tree_sync, "rebuild_page_tree")
    rec.patch(persist, "persist_git_refresh")
    # Package callers look these up at call time, the core writer on its own module.
    reexported = (incremental, persist_index)
    rec.patch(commits, "persist_incremental_commits", where=reexported)
    rec.patch(crud, "replace_dead_code_findings")
    rec.patch(crud, "refresh_ran_findings")
    rec.patch(crud, "replace_doc_drift_guarded")
    rec.patch(persist, "persist_graph_nodes")
    # True: the refactoring queue was left for its own step.
    rec.patch(health, "persist_partial_health", ret=True, where=reexported)
    rec.patch(persist, "snapshot_health_from_store")
    rec.patch(persist, "persist_incremental_symbols")
    rec.patch(persist, "persist_incremental_security_findings")
    rec.patch(persist, "persist_incremental_edges")
    rec.patch(related_pages, "file_import_edges", ret={}, sync=True)
    rec.patch(crud, "backfill_related_pages", ret=0)
    rec.patch(persist, "persist_kg")
    rec.patch(external_systems, "refresh_external_systems", where=reexported)
    rec.patch(crud, "purge_proposed_decisions_by_source")
    rec.patch(persist, "refresh_governance_findings")
    rec.patch(persist, "prune_deleted_file_rows", ret=prune_ret)
    rec.patch(persist, "prune_absent_synthetic_nodes", ret=0)
    rec.patch(persist, "_analyzed_commit", ret="abc123")
    rec.patch(crud, "finalize_performance_opportunities")
    rec.patch(crud, "finalize_refactoring_opportunities")
    rec.patch(crud, "recompute_git_percentiles", ret=0)
    rec.patch(fix_rollups, "apply_fix_rollups", ret=0)
    rec.patch(commit_health, "refresh_commit_health_after_update")
    # Core reads it from the search module, the CLI from the package.
    # Patch the lazy export on repowise.core.persistence first so __getattr__
    # caches the real class before search.FullTextSearch is replaced.
    fts = rec.fts_class()
    rec.monkeypatch.setattr(persistence, "FullTextSearch", fts)
    rec.monkeypatch.setattr(search, "FullTextSearch", fts)


def install_decision_chain(rec: StepRecorder) -> None:
    """The decision repairs shared by ``persist_analysis`` and the CLI full update."""
    import repowise.core.analysis.decision_evolution as decision_evolution
    import repowise.core.analysis.decisions.adr_presence as adr_presence
    import repowise.core.analysis.decisions.head_artifacts as head_artifacts
    import repowise.core.analysis.decisions.reverts as reverts
    import repowise.core.persistence.decision_id_migration as decision_id_migration
    import repowise.core.persistence.decision_migration as decision_migration
    import repowise.core.persistence.decision_retention as decision_retention
    import repowise.core.pipeline.persist as persist
    from repowise.core.persistence import crud

    rec.patch(crud, "unretire_auto_superseded")
    rec.patch(crud, "purge_proposed_decisions_by_source")
    rec.patch(crud, "purge_private_decisions")
    rec.patch(crud, "reconcile_source_ranks")
    rec.patch(crud, "reconcile_decision_confidence")
    rec.patch(decision_id_migration, "apply_id_migration")
    for name in (
        "apply_migration",
        "prune_unindexed_scope_files",
        "backfill_scope_basis",
        "backfill_session_scope_basis",
        "backfill_decision_node_links",
    ):
        rec.patch(decision_migration, name)
    rec.patch(crud, "bulk_upsert_decisions", ret=["decision-1"])
    rec.patch(
        decision_evolution,
        "detect_supersessions_and_conflicts",
        ret={"superseded": 0, "conflicts": 0},
    )
    rec.patch(crud, "recompute_decision_staleness", ret=0)
    rec.patch(reverts, "apply_revert_supersession")
    rec.patch(adr_presence, "apply_adr_presence")
    rec.patch(head_artifacts, "apply_head_artifact_check")
    rec.patch(decision_retention, "apply_retention")
    rec.patch(persist, "refresh_governance_findings")


def graph_builder() -> Any:
    graph = nx.DiGraph()
    graph.add_node("src/a.py", node_type="file")
    return SimpleNamespace(
        graph=lambda: graph,
        pagerank=lambda: {"src/a.py": 1.0},
        traversed_file_paths={"src/a.py"},
    )


def parsed_files() -> list[Any]:
    return [SimpleNamespace(file_info=SimpleNamespace(path="src/a.py"))]


def file_diffs() -> list[Any]:
    from repowise.core.ingestion.change_detector import FileDiff

    return [FileDiff("src/a.py", "modified", None, None, None, None)]


def dead_code_report() -> Any:
    return SimpleNamespace(findings=[], authoritative_paths={"src/a.py"})


GIT_META = {"src/a.py": {"file_path": "src/a.py"}}
