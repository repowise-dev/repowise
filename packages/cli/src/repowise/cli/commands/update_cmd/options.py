"""Inputs and per-run state for one single-repo ``repowise update``."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from repowise.core.ingestion.extractor_claims import ClaimChanges
from repowise.core.pipeline import PhaseTimings
from repowise.core.pipeline.incremental.rescore import LeftOutPass
from repowise.core.pipeline.index_ahead import IndexAhead

from .config_changes import ConfigChanges


@dataclass(frozen=True)
class UpdateOptions:
    """The arguments of one :func:`run_update` call, exactly as passed."""

    path: str | None
    provider_name: str | None
    model: str | None
    since: str | None
    reasoning: str | None
    cascade_budget: int | None
    dry_run: bool
    workspace: bool
    no_workspace: bool
    repo_alias: str | None
    index_only: bool = False
    docs_flag: bool | None = None
    full: bool = False
    yes: bool = False
    agents_md: bool | None = None
    concurrency: int = 10
    no_cost_tracking: bool = False
    verbose: bool = False
    progress: str = "rich"
    skip_cross_repo_hooks: bool = False
    include_working_tree: bool = False
    defer_docs: bool = False
    refresh_git: bool = False


@dataclass
class UpdateRun:
    """Per-run state; target, preflight and page planning bind their fields in order."""

    start: float
    timings: PhaseTimings
    emitter: Any = None
    # Shows the completion panel, once nothing is left to wait for.
    show_completion: Callable[[], None] | None = None
    repo_path: Path = field(init=False, repr=False)

    # Preflight: stored state, the resolved mode and the commit range.
    state: dict = field(default_factory=dict)
    cfg: dict = field(default_factory=dict)
    index_only: bool = False
    # None when the index has no commit to diff from and diffs content instead.
    base_ref: str | None = field(init=False, repr=False)
    # Git no longer has the synced commit: every file is read again (see lost_base.py).
    index_lost: bool = False
    # Git no longer has the commit the wiki was written at: the stored pages say what changed.
    docs_base_lost: bool = False
    # What a stopped docs run left in the index that this run must re-read.
    index_ahead: IndexAhead | None = None
    defer_docs: bool = False
    dry_run: bool = False
    head: str | None = None
    # The workspace whose lock this run took (#5341), released when run_update returns.
    workspace_lock_root: Path | None = None
    # With no commit: the stored content baseline, the walk's snapshot now and
    # the diffs between them (see ``repowise.core.ingestion.content_baseline``).
    content_baseline: dict[str, str] | None = None
    content_snapshot: dict[str, str] | None = None
    content_diffs: list = field(default_factory=list)
    content_digest: str | None = None
    # The repair marker this run could not check, so it keeps it (see
    # ``unchecked_repair_marker``).
    unchecked_repair: dict | None = None
    # The run gave the marker up, and the stored state still names it.
    repair_dropped: bool = False
    # A docs update keeps its base and also reads the files changed since this, the
    # marker's commit.
    repair_from: str | None = None
    # The files only that repair brings: for the steps that ask no model.
    repair_only: frozenset[str] = frozenset()
    config: ConfigChanges = field(init=False, repr=False)
    prev_renderer_fp: str | None = None
    curr_renderer_fp: str = ""
    renderer_changed: bool = False
    # An upgrade asked this run to rebuild the wiki once (see wiki_rebuild.py).
    wiki_rebuild: bool = False
    # The whole wiki is due with the weekly health re-score, and this run renders it
    # (see wiki_refresh.py).
    wiki_refresh_due: bool = False
    wiki_refresh: bool = False
    # The page plan before the refresh widened it, for a run that has to give the refresh up.
    ordinary_plan: Any = None

    # Change detection.
    detector: Any = None
    working_tree_diffs: list = field(default_factory=list)
    # Files an earlier update read with an edit that has been undone since.
    undone_reads: list = field(default_factory=list)
    # The files this run reads from disk to redo them, None when it analyses none.
    redone_paths: set[str] | None = None
    analyzer_changed: bool = False
    history_stale: bool = False
    refresh_git: bool = False
    git_is_current: bool = False
    extraction_changed: bool = False
    # Health has not read the stored coverage of some file, and no commit brings it to.
    coverage_unread: bool = False
    # Extensions whose document extractor moved since the last index.
    claim_changes: ClaimChanges = field(default_factory=ClaimChanges)
    # Source-code extensions newly supported since the last index.
    language_changes: frozenset[str] = field(default_factory=frozenset)
    # True when inferring newly supported extensions failed; keeps the stamp absent.
    language_check_failed: bool = False
    scanner_changed: bool = False
    stale_db_paths: list[str] = field(default_factory=list)
    stale_deterministic_ids: set[str] = field(default_factory=set)
    # Stale pages this mode cannot regenerate: left stale, reported, never a reason to run.
    stale_pages_deferred: int = 0
    # Stale pages a run at this commit already planned around: left for the next commit.
    stale_pages_planned: int = 0
    # Eligible files the index has no page for and no cap explains: render them.
    fill_file_pages: bool = False
    file_diffs: list = field(default_factory=list)

    # Index: the rebuilt graph, the page plan and the partial analyses.
    # Each best-effort step that fails appends here; shown in the completion panel.
    degraded: list[str] = field(default_factory=list)
    exclude_patterns: list[str] = field(default_factory=list)
    git_decay_map: dict[str, dict] = field(default_factory=dict)
    full_git_summaries: list[Any] = field(default_factory=list)
    working_tree_only: bool = False
    head_ts: float | None = None
    parsed_files: Any = None
    source_map: Any = None
    graph_builder: Any = None
    repo_structure: Any = None
    file_count: int = 0
    git_meta_map: Any = None
    # git_meta_map plus the stored rows of every re-rendered file; render only.
    render_git_meta: Any = None
    cascade_budget: int = field(init=False, repr=False)
    affected: Any = None
    partial_health_report: Any = None
    dead_code_report: Any = None
    # The dead-code pass was asked for and raised.
    dead_code_failed: bool = False
    # The health pass raised.
    health_failed: bool = False
    # Set when that pass was left out: this run re-scores every file.
    left_out_health: LeftOutPass | None = None
    doc_drift_report: Any = None
    persisted_git_meta: Any = None
    knowledge_graph_result: Any = None
    # The graph kept its shape: the refresh patches only the changed files' nodes.
    knowledge_graph_shape_unchanged: bool = False
    # The stored graph is of other code: its refresh failed, or waits for the commit.
    knowledge_graph_outdated: bool = False

    @property
    def sync_point(self) -> str | None:
        """What a once-per-commit stamp keys on: HEAD, or the content digest without one."""
        return self.head or self.content_digest

    @property
    def kg_data(self) -> dict | None:
        """The knowledge graph a render reads. ``None``: the stored file, which is current.

        Empty when there is no current one: a page then takes its layer from its path.
        """
        if self.knowledge_graph_result is not None:
            return self.knowledge_graph_result.to_dict()
        return {} if self.knowledge_graph_outdated else None

    @property
    def full_generation(self) -> bool:
        """Whether this run regenerates the whole page set, every level included."""
        config = getattr(self, "config", None)
        return bool(config and config.generation_changed) or self.wiki_rebuild

    @property
    def user_asked_for_wiki(self) -> bool:
        """Whether a generation config edit asks for every page again.

        Not a new release, nor an index whose commit is gone: those are no reason to
        replace a page a model wrote.
        """
        return self.config.generation_changed and not self.index_lost

    @property
    def whole_wiki(self) -> bool:
        """Whether this run renders every page of a wiki built from code."""
        return self.full_generation or self.renderer_changed or self.wiki_refresh


def own_diffs(run: UpdateRun) -> list:
    """``file_diffs`` without a repair's: all that pages and decisions may ask a model about."""
    return [fd for fd in run.file_diffs if fd.path not in run.repair_only]


def rework_pending(run: UpdateRun, *, defer_renderer: bool = False) -> bool:
    """Whether a moved version stamp or a forced re-read owes work no commit explains.

    The one list every shortcut checks (nothing to do, config only, working
    tree only, dead code reuse); a new recompute stamp joins here once.
    ``defer_renderer`` leaves a renderer change to a later run.
    """
    return bool(
        run.analyzer_changed
        or run.extraction_changed
        or run.coverage_unread
        or (run.renderer_changed and not defer_renderer)
        or run.wiki_rebuild
        or run.docs_base_lost
        or run.history_stale
        or run.refresh_git
    )


@dataclass
class DocsPass:
    """State of the model-backed half of a docs update."""

    config: Any
    provider: Any
    cost_tracker: Any
    new_decision_markers: list = field(default_factory=list)
    session_decisions: list = field(default_factory=list)
    # Decision records touched by evolution, surfaced in the completion panel.
    decisions_evolved: int = 0
    # Git archaeology was re-mined in full for a history-window change, so its
    # earlier mined records may be replaced and the persist must not fail.
    git_history_remined: bool = False
    decision_vector_store: Any = None
    prior_pages: dict = field(default_factory=dict)
    generated_pages: list = field(default_factory=list)
    # Planned pages whose generation raised: their stored version stays stale.
    failed_page_ids: list[str] = field(default_factory=list)
    full_stats: dict = field(default_factory=dict)
    db_total_pages: int = 0
    # Range-scoped persist steps that failed, the index write's included; they
    # become the repair marker.
    failed_steps: list[str] = field(default_factory=list)
    #: The run's finished index write (``full_persist.IndexSave``).
    index: Any = None
