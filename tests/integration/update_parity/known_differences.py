"""What an update leaves different from a fresh index, and why.

The test fails for a difference that is not here, and for an entry that no longer occurs:
a fix deletes its entry. A label that ends in ``*`` stands for everything that starts so.
``steps`` limits an entry to the commits it is known for; it must then occur at each.
A label with `` @ text`` holds for the rows that have the text in their key or updated value,
and ``when`` for those the stores say so of.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import NamedTuple

from .scenarios import BUSIER_FILES
from .store_compare import Difference


class Stores(NamedTuple):
    """Both sides after a commit, the updated store after each commit before it, and the
    files the commit changed."""

    update: Path
    fresh: Path
    earlier: tuple[Path, ...] = ()
    changed: frozenset[str] = frozenset()


class Known(NamedTuple):
    reason: str
    labels: tuple[str, ...]
    steps: tuple[str, ...] | None = None
    when: Callable[[Difference, Stores], bool] | None = None

    def covers(self, found: Difference, step: str, stores: Stores) -> bool:
        return (
            (self.steps is None or step in self.steps)
            and any(names(pattern, found) for pattern in self.labels)
            and (self.when is None or self.when(found, stores))
        )


def matches(pattern: str, label: str) -> bool:
    return label.startswith(pattern[:-1]) if pattern.endswith("*") else label == pattern


def names(pattern: str, found: Difference) -> bool:
    label, _, text = pattern.partition(" @ ")
    return matches(label, found.label) and text in f"{found.row} {found.left}"


def _at(text: str, *labels: str) -> tuple[str, ...]:
    return tuple(f"{label} @ {text}" for label in labels)


def _of(prefix: str, *columns: str) -> tuple[str, ...]:
    return tuple(prefix + column for column in columns)


_MOVED = ("delete_a_file", "rename_a_file")
_COUNT_CHANGED = ("add_files", *_MOVED)
_RANK_CHANGED = (*_COUNT_CHANGED, "add_a_conftest_above_untouched_tests")

BY_DESIGN = (
    Known(
        "the commit a row was computed at, which an update leaves on the rows it keeps",
        (
            "graph_nodes[file].betweenness_commit",
            "graph_nodes[symbol].betweenness_commit",
            "health_file_metrics.analyzed_commit",
            "wiki_pages[file_page].metadata_json/sources_commit",
        ),
    ),
    Known(
        "how often a page was written",
        (
            "wiki_pages[changed api_contract].version",
            "wiki_pages[api_contract].version",
            "wiki_pages[changed file_page].version",
            "wiki_pages[file_page].version",
        ),
    ),
    Known(
        "only init writes the first look",
        ("reports.+row", "reports.-row", "reports/first-look.json:*"),
    ),
    Known(
        "a record of the runs, not of the repository",
        _of(
            "state.json:/",
            "config_dependency_fingerprints/state_only",
            "config_fingerprint",
            "git_history_coverage/*",
            "index_scope/git_history_coverage/*",
            "last_docs_commit",
            "last_full_rescore_at",
            "stale_pages_planned_commit",
            "total_pages",
        ),
    ),
    Known(
        "an update rewrites the pages of changed files, and leaves the others as they are",
        (
            *_of("page_fts[file_page].", "content", "summary"),
            *_of("page_fts[module_page].", "content", "digest"),
            "page_fts[onboarding].content",
            *_of("page_fts[repo_overview].", "content", "summary"),
            "wiki_pages[api_contract].metadata_json/backlinks",
            *_of("wiki_pages[file_page].", "content", "source_hash", "summary"),
            *_of(
                "wiki_pages[file_page].metadata_json/",
                "backlinks",
                "layer_role",
                "related_pages",
                "wiki_links",
            ),
            *_of(
                "wiki_pages[module_page].",
                "content",
                "digest",
                "source_hash",
                "structural_key",
            ),
            *_of(
                "wiki_pages[module_page].metadata_json/",
                "file_paths",
                "module_signals",
                "wiki_links",
            ),
            *_of(
                "wiki_pages[onboarding].",
                "content",
                "freshness_status",
                "metadata_json/wiki_links",
                "source_hash",
            ),
            *_of(
                "wiki_pages[repo_overview].",
                "content",
                "freshness_status",
                "metadata_json/guided_tour",
                "metadata_json/wiki_links",
                "source_hash",
                "summary",
            ),
        ),
    ),
    Known(
        "a module page that names a file that is gone is stale until ``update --full``",
        ("wiki_pages[module_page].freshness_status",),
        (
            "delete_a_file",
            "rename_a_file",
            "test_an_untouched_file",
            "edit_a_conftest",
            "add_a_conftest_above_untouched_tests",
            "mark_a_file_generated",
            "edit_docs_only",
            "edit_one_side_of_a_clone",
            "break_a_clone",
            "cool_untouched_hotspots",
        ),
    ),
    Known(
        "the same: an untouched page also keeps the links it gives to a changed one",
        (
            "wiki_pages[changed api_contract].metadata_json/backlinks",
            "wiki_pages[changed file_page].metadata_json/backlinks",
        ),
    ),
)


def _values(store: Path, query: str, key: str) -> list:
    with closing(sqlite3.connect(store / "wiki.db")) as db:
        return [row[0] for row in db.execute(query, (key,))]


def _was_never_written(found: Difference, stores: Stores) -> bool:
    path = found.row.partition(":")[2].partition("::")[0]
    page = "SELECT id FROM wiki_pages WHERE id = ?"
    return path not in stores.changed and not any(
        _values(store, page, found.row) for store in stores.earlier
    )


def _only_the_update_has_it(found: Difference, _stores: Stores) -> bool:
    return found.left is not None and found.right is None


def _only_the_order_differs(found: Difference, _stores: Stores) -> bool:
    return Counter(json.loads(found.left)) == Counter(json.loads(found.right))


TO_FIX = (
    Known(
        "a function that becomes important gets no page of its own while its file is untouched",
        _at(
            "symbol_spotlight:shop/tables.py::code",
            "page_fts[symbol_spotlight].+row",
            "wiki_pages[symbol_spotlight].+row",
        ),
        (
            "add_files",
            "delete_a_file",
            "rename_a_file",
            "test_an_untouched_file",
            "edit_a_conftest",
            "add_a_conftest_above_untouched_tests",
            "mark_a_file_generated",
            "edit_docs_only",
            "edit_one_side_of_a_clone",
            "break_a_clone",
        ),
        when=_was_never_written,
    ),
    Known(
        "the stored answer names the commit of the run before",
        ("read_snapshots.payload_json/basis",),
        ("delete_a_file", "edit_docs_only"),
    ),
    Known(
        "the snapshot of the commit that removes a path still counts it",
        ("health_snapshots.average_health",),
        _MOVED,
    ),
    Known(
        "the same, for the score of the path",
        ("health_snapshots.per_file_scores_json/*",),
        _MOVED,
        when=_only_the_update_has_it,
    ),
    Known("the same", ("health_snapshots.production_average",), ("delete_a_file",)),
    Known(
        "a finding of an untouched file keeps the share of files below it",
        (
            "health_findings[churn_risk].details_json/churn_percentile",
            "health_findings[churn_risk].reason",
            "health_findings[prior_defect].details_json/prior_defect_pct",
        ),
        _RANK_CHANGED,
    ),
    Known(
        "the same, where the rounded share in the text moves too",
        ("health_findings[prior_defect].reason",),
        ("add_files", "add_a_conftest_above_untouched_tests"),
    ),
    Known(
        "a finding of an untouched file keeps its change entropy",
        ("health_findings[change_entropy].details_json/change_entropy",),
    ),
    Known(
        "the same, for the counts and shares in the finding",
        (
            "health_findings[change_entropy].details_json/change_entropy_pct",
            "health_findings[change_entropy].reason",
            "health_findings[untested_hotspot].details_json/dependents_count",
            "health_findings[untested_hotspot].reason",
        ),
        _COUNT_CHANGED,
    ),
    Known(
        "an import that moves without changing the number of nodes, edges or communities "
        "does not rebuild the knowledge graph",
        (
            "knowledge-graph.json:/edges[]",
            "knowledge-graph.json:/nodes[]",
            "knowledge_graph_tour_steps[file_page].target_path",
            "knowledge_graph_tour_steps[file_page].title",
        ),
        ("change_an_import",),
    ),
    Known(
        "the exported tour lists no wiki pages where a fresh one leaves the key out",
        ("knowledge-graph.json:/tour[]",),
    ),
    Known(
        "the files of a layer keep the order they were added in",
        ("knowledge_graph_layers.node_ids_json",),
        ("edit_docs_only", "edit_one_side_of_a_clone", "break_a_clone"),
        when=_only_the_order_differs,
    ),
    Known(
        "a function keeps its recent commits after they leave the window",
        ("git_function_blame.recent_mod_count",),
        ("cool_untouched_hotspots",),
    ),
    Known(
        "the age of dead code stands still on a commit without code",
        ("dead_code_findings.age_days",),
        ("edit_docs_only",),
    ),
    Known(
        "a function whose last caller is gone keeps an empty list of tests",
        ("function_facts.tests_json",),
        ("delete_a_file",),
    ),
)

KNOWN = (*BY_DESIGN, *TO_FIX)


def _went(status: str, key: str, stores: Stores) -> bool:
    """Open after one commit and resolved after a later one."""
    states = [_values(store, status, key) for store in (*stores.earlier, stores.update)]
    return ["open"] in states and ["resolved"] in states[states.index(["open"]) :]


def _is_resolved(found: Difference, stores: Stores) -> bool:
    status = "SELECT status FROM performance_opportunities WHERE opportunity_id = ?"
    key = found.row.rpartition("|")[2]
    return (
        _went(status, key, stores)
        and _values(stores.update, status, key) == ["resolved"]
        and not _values(stores.fresh, status, key)
    )


def _went_and_came_back(found: Difference, stores: Stores) -> bool:
    status = "SELECT status FROM refactoring_suggestions WHERE public_id = ?"
    key = found.row.rpartition("|")[2]
    return (
        found.right is None
        and _went(status, key, stores)
        and _values(stores.update, status, key) == ["open"]
    )


def _page_is_equal(found: Difference, stores: Stores) -> bool:
    content = "SELECT content FROM wiki_pages WHERE id = ?"
    ours = _values(stores.update, content, found.row)
    return len(ours) == 1 and ours == _values(stores.fresh, content, found.row)


def _is_cut_from_an_unwritten_page(found: Difference, stores: Stores) -> bool:
    content = "SELECT content FROM wiki_pages WHERE id = ?"
    (ours,) = _values(stores.update, content, found.row)
    (theirs,) = _values(stores.fresh, content, found.row)
    before = _values(stores.earlier[-1], content, found.row)
    table, column = ("page_fts", "page_id") if "page_fts" in found.label else ("wiki_pages", "id")
    summary = _values(stores.earlier[-1], f"SELECT summary FROM {table} WHERE {column} = ?", found.row)
    return (
        before == [ours] != [theirs]
        and summary == [found.left]
        and found.left in ours
        and found.right in theirs
    )


# By design too, but only the commits of ``scenarios.py`` show them.
IN_SCENARIOS = (
    Known(
        "an opportunity that went stays as a resolved row, the history of the queue",
        ("performance_opportunities[*",),
        when=lambda found, stores: found.label.endswith("].-row") and _is_resolved(found, stores),
    ),
    Known(
        "a plan that went and came back keeps the time of it",
        ("refactoring_suggestions.status_changed_at",),
        when=_went_and_came_back,
    ),
    Known(
        "the commit a flow page was written at, on a page that says the same",
        ("wiki_pages[flow_page].metadata_json/sources_commit",),
        when=_page_is_equal,
    ),
    Known(
        "the summary is cut from the content, which an index-only update does not write again",
        ("page_fts[onboarding].summary", "wiki_pages[onboarding].summary"),
        when=_is_cut_from_an_unwritten_page,
    ),
)

# Differences the commits of ``scenarios.py`` found. Each commit named here is a strict
# expected failure, and differs in nothing else: a label stands for as many rows as
# ``ROWS_OF`` says, or one.
ROWS_OF = {("events.-row @ ownership_shift|shop|", "drop_the_busier_files"): 2}
# The same, for a file: a kill between writing the new state and moving it into place.
LEFT_BEHIND = {"killed_at_writing_state": r"[0-9a-f]{16}\.tmp"}
_SUMMARY = _of(
    "performance_summaries.",
    "opportunities_total",
    *(f"summary_json/{key}" for key in ("actionability", "boundary", "context", "proof")),
)
_PRIOR_DEFECT = _of("health_findings[prior_defect].", "details_json/prior_defect_pct", "reason")
_REACHED = "reliable_entry_reachability"

FINDINGS = (
    Known(
        "brain-method-bar: a file nobody touched is not judged again when the repository's "
        "bar for dependents rises",
        _at("rules/billing.py|", "health_findings[brain_method].-row"),
        ("raise_the_bar_for_much_used_code",),
    ),
    Known(
        "central-function-bar: a function out of reach of the change is not judged again when "
        "the repository's bar for callers rises",
        (
            *_at(
                "rules/pairs.py",
                "health_file_metrics.performance_score",
                "health_findings[nested_loop_quadratic].-row",
                "performance_opportunities[nested_loop_quadratic].-row",
            ),
            *_SUMMARY,
        ),
        ("raise_the_bar_for_much_used_code",),
    ),
    Known(
        "django-model-field: a file that reads a model is not judged again when the relation "
        "becomes a plain field",
        (
            *_at(
                "crm/tickets.py",
                "health_file_metrics.performance_score",
                "health_findings[lazy_load_in_loop].-row",
                "performance_opportunities[lazy_load_in_loop].-row",
                "refactoring_suggestions.-row",
            ),
            *_SUMMARY,
            *_of("performance_summaries.summary_json/", "default_queue", "with_plan_total"),
            "performance_opportunities[io_in_loop].rank_position",
            "performance_opportunities[nested_loop_quadratic].rank_position",
            "read_snapshots.payload_json/totals @ fix_first {",
            "read_snapshots.payload_json/excluded @ fix_first_counts {",
            *_at("fix_first_counts 8", *_of("read_snapshots.payload_json/", "in_scope", "inventory")),
            "refactoring_suggestions.rank_position",
        ),
        ("make_a_relation_a_plain_field",),
    ),
    Known(
        "untested-hotspot: a file that stops being a hotspot because others got busier keeps "
        "the finding and the score",
        (
            *_at(
                "shop/tables.py",
                *_of("health_file_metrics.", "defect_score", "score", "structure_deduction"),
                "health_findings[untested_hotspot].-row",
            ),
            "component_snapshots.facts_json/health",
            *_of(
                "health_snapshots.",
                "average_health",
                "per_file_scores_json/shop/tables.py",
                "production_average",
                "structure_average",
                "worst_performer_path",
                "worst_performer_score",
            ),
            "read_snapshots.payload_json/totals @ fix_first {",
            "read_snapshots.payload_json/excluded @ fix_first_counts {",
        ),
        ("outrank_untouched_hotspots",),
    ),
    Known(
        "entry-points: the list keeps a file that is no entry point any more, and findings "
        "keep what they say about being reached from one",
        (
            f"health_findings[io_in_loop].details_json/{_REACHED}",
            "kg_project_meta.entry_points_json",
            "performance_opportunities[io_in_loop].details_json/facets",
            f"performance_opportunities[io_in_loop].details_json/{_REACHED}",
            f"refactoring_suggestions.evidence_json/{_REACHED}",
        ),
        ("raise_the_bar_for_much_used_code",),
    ),
    Known(
        "removed-path-snapshot: the snapshot of the commit that removes a path still counts it",
        _of("health_snapshots.", "production_average", "structure_average"),
        ("drop_the_busier_files", "delete_and_rename"),
    ),
    Known(
        "removed-path-snapshot: the same, where many paths go",
        _of("health_snapshots.", "average_health", "maintainability_average"),
        ("drop_the_busier_files",),
    ),
    Known(
        "removed-path-snapshot: the scores of the removed paths",
        _of("health_snapshots.per_file_scores_json/", *BUSIER_FILES),
        ("drop_the_busier_files",),
        when=_only_the_update_has_it,
    ),
    Known(
        "removed-path-snapshot: the scores of the removed paths",
        _of("health_snapshots.per_file_scores_json/shop/", "accounts.py", "legacy.py"),
        ("delete_and_rename",),
        when=_only_the_update_has_it,
    ),
    Known(
        "removed-path-snapshot: it also misses the files that are hotspots again, and the "
        "stored answer names the commit before",
        (
            *_of("health_snapshots.", "history_average", "hotspot_health"),
            "read_snapshots.payload_json/basis",
        ),
        ("drop_the_busier_files",),
    ),
    Known(
        "tour-hotspot: the tour misses a file that is a hotspot again",
        _of("knowledge_graph_tour_steps[file_page].", "depth", "reason", "target_path", "title"),
        ("drop_the_busier_files",),
    ),
    Known(
        "prior-defect-share: a finding of an untouched file keeps the share of files below it",
        (*_at("shop/stock.py|", *_PRIOR_DEFECT), *_at("shop/tables.py|", *_PRIOR_DEFECT)),
        (
            "add_a_module_others_import",
            "outrank_untouched_hotspots",
            "delete_and_rename",
            "force_push",
        ),
    ),
    Known(
        "prior-defect-share: the same, for the file whose fix a force push drops",
        _at("web/src/format.ts|", *_PRIOR_DEFECT),
        ("add_a_module_others_import", "outrank_untouched_hotspots", "delete_and_rename"),
    ),
    Known(
        "layer-order: the files of a layer keep the order they were added in",
        (
            *_at("layer:application", "knowledge_graph_layers.node_ids_json"),
            *_at("layer:test", "knowledge_graph_layers.node_ids_json"),
        ),
        (
            "remove_a_sink_call",
            "put_the_sink_call_back",
            "shorten_a_clone",
            "make_the_clone_whole_again",
            "commit_to_be_dropped",
            "killed_at_writing_rows",
            "killed_at_rows_committed",
            "killed_at_writing_state",
        ),
        when=_only_the_order_differs,
    ),
    Known(
        "events: an update records what changed since the last index, a fresh one has no last",
        ("events.-row @ dead_code_growth|shop|", "events.jsonl"),
        ("outrank_untouched_hotspots", "drop_the_busier_files"),
    ),
    Known(
        "events: the same, with one for each of the two commits",
        ("events.-row @ ownership_shift|shop|",),
        ("outrank_untouched_hotspots", "drop_the_busier_files"),
    ),
    Known(
        "module-page: an untouched page keeps the links it had",
        ("wiki_pages[module_page].metadata_json/backlinks",),
        ("raise_the_bar_for_much_used_code",),
    ),
    Known(
        "module-page: stale until ``update --full`` when it names a file that is gone",
        ("wiki_pages[module_page].freshness_status",),
        ("delete_and_rename",),
    ),
    Known(
        "page-version: how often the onboarding page was written",
        ("wiki_pages[onboarding].version",),
        ("raise_the_bar_for_much_used_code",),
    ),
)
