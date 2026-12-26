"""What an update leaves different from a fresh index, and why.

The test fails for a difference that is not here, and for an entry that no longer occurs:
a fix deletes its entry. A label that ends in ``*`` stands for everything that starts so.
``steps`` limits an entry to the commits it is known for; it must then occur at each.
"""

from __future__ import annotations

from typing import NamedTuple


class Known(NamedTuple):
    reason: str
    labels: tuple[str, ...]
    steps: tuple[str, ...] | None = None

    def covers(self, label: str, step: str) -> bool:
        return (self.steps is None or step in self.steps) and any(
            matches(pattern, label) for pattern in self.labels
        )


def matches(pattern: str, label: str) -> bool:
    return label.startswith(pattern[:-1]) if pattern.endswith("*") else label == pattern


def _of(prefix: str, *columns: str) -> tuple[str, ...]:
    return tuple(prefix + column for column in columns)


_ADDED = ("add_files", "rename_a_file", "add_a_conftest_above_untouched_tests")
_MOVED = ("delete_a_file", "rename_a_file")
_COUNT_CHANGED = ("add_files", *_MOVED)
_WHILE_GENERATED = (
    "mark_a_file_generated",
    "edit_docs_only",
    "edit_one_side_of_a_clone",
    "break_a_clone",
)
_RANK_CHANGED = (*_COUNT_CHANGED, "add_a_conftest_above_untouched_tests", *_WHILE_GENERATED)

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
                "sources",
                "wiki_links",
            ),
            *_of("wiki_pages[module_page].", "content", "digest", "source_hash", "structural_key"),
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
)

TO_FIX = (
    Known(
        "the page of an added file is written before the file has a layer",
        (
            "page_fts[changed file_page].content",
            *_of(
                "wiki_pages[changed file_page].",
                "content",
                "metadata_json/layer_role",
                "source_hash",
            ),
        ),
        _ADDED,
    ),
    Known(
        "the same, where the layer is in the first paragraph",
        ("page_fts[changed file_page].summary", "wiki_pages[changed file_page].summary"),
        ("add_files", "add_a_conftest_above_untouched_tests"),
    ),
    Known(
        "a page an update writes is linked only with the pages of the same run",
        (
            "wiki_pages[changed api_contract].metadata_json/backlinks",
            *_of("wiki_pages[changed file_page].metadata_json/", "backlinks", "related_pages"),
        ),
    ),
    Known(
        "a function that becomes important gets no page of its own while its file is untouched",
        ("page_fts[symbol_spotlight].+row", "wiki_pages[symbol_spotlight].+row"),
    ),
    Known(
        "a .gitattributes change does not reach the code origin of the files it names",
        (
            "component_snapshots.facts_json/hotspots",
            "health_file_metrics.code_origin",
            "health_findings[churn_risk].queue_reason",
            "health_findings[prior_defect].queue_reason",
            "health_findings[ungoverned_hotspot].-row",
            "health_snapshots.hotspot_health",
            "health_snapshots.production_average",
            *_of("read_snapshots.payload_json/", "excluded", "in_scope", "totals"),
        ),
        _WHILE_GENERATED,
    ),
    Known(
        "the full rescore that corrects it runs after the snapshot is taken",
        ("health_snapshots.production_average",),
        ("cool_untouched_hotspots",),
    ),
    Known(
        "the stored answer names the commit of the run before",
        ("read_snapshots.payload_json/basis",),
        ("delete_a_file", "mark_a_file_generated", "edit_docs_only"),
    ),
    Known(
        "the snapshot of the commit that removes a path still counts it",
        ("health_snapshots.average_health", "health_snapshots.per_file_scores_json/*"),
        _MOVED,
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
        ("add_files", "add_a_conftest_above_untouched_tests", *_WHILE_GENERATED),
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
        ("break_a_clone",),
    ),
    Known(
        "an update does not store the bar a function's commits are judged by",
        ("repositories.function_mod_p80",),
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
