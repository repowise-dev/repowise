"""SQLAlchemy ORM models for repowise persistence layer.

All models use SQLAlchemy 2.0 declarative style with Mapped[] type annotations.
JSON blobs are stored as Text columns; the CRUD layer handles serialization.
The embedding column for pgvector is added conditionally by the Alembic migration
and is not declared here (keeps models dialect-neutral).

Note: the ORM symbol model is named WikiSymbol (not Symbol) to avoid shadowing
repowise.core.ingestion.models.Symbol in files that import from both modules.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def _new_uuid() -> str:
    return uuid4().hex


#: The source a decision carries when nothing names one. Shared by the column
#: default and by the id derivation, which has to agree with it.
DEFAULT_DECISION_SOURCE = "cli"


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _derive_decision_id_default(context: Any) -> str:
    """Derive a ``DecisionRecord`` id from the row being inserted.

    The two callers that build a record explicitly derive the id already. This
    catches every other construction path, so a record cannot reach the store
    with a random id merely because it was created somewhere neither covers.

    Imported inside the function because the derivation lives beside the dedupe
    query it has to agree with, in a module that imports this one. It runs at
    flush time, by which point both modules are loaded.
    """
    from .crud.decisions import derive_decision_id

    params = context.get_current_parameters()
    # Column defaults are applied in column order and ``id`` comes first, so a
    # record that left ``source`` to its default has not been given one yet.
    # This and the column read the same constant, so neither the column order
    # nor the default's spelling can make them disagree.
    return derive_decision_id(
        params["repository_id"],
        params.get("title") or "",
        source=params.get("source") or DEFAULT_DECISION_SOURCE,
        evidence_file=params.get("evidence_file"),
        affected_files=json.loads(params.get("affected_files_json") or "[]"),
        evidence_line=params.get("evidence_line"),
        # The same fallback ``upsert_decision`` uses: a path that supplies no
        # quote still pins something, and the two agree on what.
        identity_quote=(
            params.get("identity_quote")
            or params.get("decision")
            or params.get("title")
            or ""
        ),
    )


class Base(DeclarativeBase):
    pass


class Repository(Base):
    __tablename__ = "repositories"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False, default="")
    local_path: Mapped[str] = mapped_column(Text, nullable=False)
    default_branch: Mapped[str] = mapped_column(String(255), nullable=False, default="main")
    head_commit: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # Whole-history git totals captured at index time via cheap ``git rev-list``
    # calls. The per-commit ``git_commits`` table is deliberately bounded to the
    # newest N commits (churn/co-change need no more), so project age and total
    # commit count must be read from these repo-level fields rather than derived
    # from that sample — otherwise a multi-year repo reads as a few months old
    # (issue #730). NULL until the first index writes them / for non-git repos.
    total_commit_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # ``total_commit_count`` is non-merge commits reachable from HEAD, the one
    # meaning "commits" has everywhere; merges are counted here instead.
    total_merge_commit_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    first_commit_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # All-time unique authors (mailmap-folded) and the founding author's name.
    # Contributor count shares the #730 bug when read off the bounded sample;
    # the founder rides along free (the root commit is already loaded for the
    # first-commit date). Both NULL until the first index writes them.
    total_contributor_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    first_commit_author: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # The root commit's subject line, and lifetime churn across the whole
    # history. Both share the #730 reasoning: the bounded ``git_commits`` sample
    # cannot answer either without understating a long-lived repo. Churn is NULL
    # when the history was too deep to walk (see ``_lifetime_churn``).
    first_commit_subject: Mapped[str | None] = mapped_column(Text, nullable=True)
    total_lines_added: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_lines_deleted: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The commit the two churn totals above were computed at, so the next capture
    # can add the range since it instead of re-walking the whole history (the
    # walk was the single most expensive git call on the update path). Written
    # only together with a churn figure, and only trusted after the next capture
    # re-proves it is still an ancestor of HEAD and that the commit counts
    # reconcile. NULL on indexes written before this, which just means the next
    # capture walks once and anchors itself.
    churn_anchor_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # The repo-wide 80th percentile of per-function modification counts, the
    # gate ``function_hotspot`` scores against. Stored for the same reason as
    # the totals above: the only other repo-wide source is the
    # ``git_function_blame`` rollup, and that table is keyed by
    # ``{path}::{name}``, so every same-named function in a file collapses to
    # one row and the percentile is taken over a population missing those
    # samples. A full index computes this over every walked function and writes
    # it here; an incremental update reads it back, so a hotspot verdict does
    # not flip between ``init`` and ``update`` (issue #1484). NULL until the
    # first full index after this field landed, where the reader falls back.
    function_mod_p80: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # What that percentile is taken from: each file's function changes
    # (``analysis.health.function_churn``), zlib-packed JSON, so an update can
    # put its files' counts in and move the bar. NULL until a full index
    # counts them. Deferred: only the health writers read it.
    function_churn: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True, deferred=True)
    # ``graph_fingerprint()`` of the build that last wrote this repo's
    # ``graph_edges``. An incremental update only rewrites the git-changed
    # files' edges, so a query/extractor change would otherwise reach a file
    # only when that file happened to change. A mismatch here widens the next
    # update's edge reconcile to every parsed file, once. NULL on stores written
    # before this, which is treated as a mismatch and heals the same way.
    graph_edges_parser_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    settings_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # A commit witness for the corresponding LanceDB decision-vector undo file.
    decision_vector_revision: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    # When the index last synced to the checkout, read through
    # ``crud.index_synced_at``. No ``onupdate``: only the sync stampers move it,
    # so a settings edit or a command that merely opens the row cannot make a
    # days-old index read as fresh.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )


class GenerationJob(Base):
    __tablename__ = "generation_jobs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    provider_name: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    model_name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    total_pages: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completed_pages: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_pages: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    current_level: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    config_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Page(Base):
    """A generated wiki page.

    The primary key is ``(repository_id, id)``, where ``id`` is
    ``"{page_type}:{target_path}"``, the same format as ``GeneratedPage.page_id``.
    It is a natural key, so callers can upsert without knowing a row id, and it
    names the repository, so repositories sharing a database can hold the same
    path.
    """

    __tablename__ = "wiki_pages"
    __table_args__ = (PrimaryKeyConstraint("repository_id", "id", name="pk_wiki_pages"),)

    id: Mapped[str] = mapped_column(Text, nullable=False)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    page_type: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # 1-3 sentence purpose blurb. Always populated (LLM-extracted from content
    # for full mode, deterministic structure summary for index-only mode).
    # Surfaced by get_context as the default narrative; content is gated
    # behind include=["full_doc"] to keep MCP responses small.
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Agent digest (markdown): what a page carries for search and agents but
    # not for a reader, e.g. the questions it answers, its identifiers, public
    # API and git signals. Indexed and served by MCP beside ``content``; the
    # reader shows it only on request. See ``generation/agent_digest.py``.
    digest: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    target_path: Mapped[str] = mapped_column(Text, nullable=False)
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # Cross-run reuse key: a stable digest of the page's subject (the file /
    # group / repo it documents) folded with a fingerprint of the renderer
    # (prompt template, system prompt, language, style). Unlike ``source_hash``
    # it survives RAG-context drift between runs, so an unchanged page is
    # reused instead of re-billed on every full run. Empty for pages written
    # before the key existed, or for a page with no stable subject.
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    provider_name: Mapped[str] = mapped_column(String(64), nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cached_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    generation_level: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    freshness_status: Mapped[str] = mapped_column(String(32), nullable=False, default="fresh")
    # JSON-encoded dict (metadata is a reserved SQLAlchemy attribute name)
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # Developer-authored notes that survive LLM re-generation.
    human_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    # A user hand-requested this page (UI "Generate doc"): it is regenerated
    # on every reindex regardless of the selection heuristic, so the doc a
    # user asked for keeps following the code instead of silently
    # disappearing again (issue #812).
    pinned: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # --- Where the page sits in the wiki -----------------------------------
    # Hierarchy lives here rather than being reassembled by each reader from
    # page_type and target_path prefixes, so MCP, the web app and the editor
    # extension all navigate the same tree.
    #
    # parent_page_id references another page's id but carries no foreign key,
    # because the generated-page sweep deletes parents whose structural key
    # moved and the surviving children have to outlive them. Placement drops
    # any edge that does not land on a real page, so a dangling parent is
    # prevented where the tree is built rather than by the database.
    parent_page_id: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    # Rank among siblings sharing a parent. Reading order, deliberately not
    # generation_level, which is a build dependency order and unrelated.
    display_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    # Dotted position in the outline, e.g. "2.4.1". Display only: it is
    # recomputed from the tree, so nothing may key on it.
    section_number: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The stable identity a structurally-keyed page is derived from, kept
    # alongside the id so a key change is visible rather than only inferable
    # from a page that stopped being reproduced.
    structural_key: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PageVersion(Base):
    """Historical snapshot of a wiki page, created each time the page is re-generated."""

    __tablename__ = "wiki_page_versions"
    # Each update asks whether any of a repository's pages is over the
    # version cap; this answers it from the index alone.
    __table_args__ = (
        ForeignKeyConstraint(
            ["repository_id", "page_id"],
            ["wiki_pages.repository_id", "wiki_pages.id"],
            name="fk_wiki_page_versions_page",
        ),
        Index("ix_wiki_page_versions_repo_page", "repository_id", "page_id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    page_id: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    repository_id: Mapped[str] = mapped_column(String(32), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    page_type: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    provider_name: Mapped[str] = mapped_column(String(64), nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    archived_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )


class PageArchive(Base):
    """A complete retired page record, excluded from live retrieval.

    A structural page id can be reused after retirement. Each retirement has
    its own identity, so the next incarnation never claims the old history.
    The JSON snapshot preserves every column without a second page schema.
    """

    __tablename__ = "page_archive"
    __table_args__ = (
        Index("ix_page_archive_repo_page", "repository_id", "page_id"),
        Index("ix_page_archive_repo_retired", "repository_id", "retired_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    page_id: Mapped[str] = mapped_column(Text, nullable=False)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    record_json: Mapped[str] = mapped_column(Text, nullable=False)
    retired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reason: Mapped[str] = mapped_column(String(64), nullable=False)
    superseded_by: Mapped[str | None] = mapped_column(Text, nullable=True)


class PageVersionArchive(Base):
    """A retired version, owned by one specific page retirement."""

    __tablename__ = "page_version_archive"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    archive_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("page_archive.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    record_json: Mapped[str] = mapped_column(Text, nullable=False)


class GraphNode(Base):
    __tablename__ = "graph_nodes"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    # Relative file path (for file nodes) or symbol ID (for symbol nodes)
    node_id: Mapped[str] = mapped_column(Text, nullable=False)
    node_type: Mapped[str] = mapped_column(String(32), nullable=False, default="file")
    language: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    symbol_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    has_error: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_test: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_entry_point: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Dead-code exempt: reached from outside the graph. Every entry point is one.
    is_reachability_root: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    # Why a test file runs with every selected subset (it walks the source tree
    # or runs the project in a child process). "" on a test checked and found
    # ordinary; NULL on a test never checked (an older index) and on non-tests.
    always_run_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # On a symbol a package exports, the barrel or entry file exporting it
    # (``analysis.public_api``); "" on one checked and not exported; NULL on
    # file nodes and on symbols never checked (an older index).
    public_api: Mapped[str | None] = mapped_column(Text, nullable=True)
    pagerank: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    betweenness: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    # The commit ``betweenness`` was last actually computed at. Betweenness is
    # reused across small structural changes, so a node that appeared since the
    # last scoring holds the ``0.0`` default unmeasured; NULL keeps that apart
    # from a symbol genuinely on no shortest path. Same "omitted reads as not
    # recorded" contract as ``analyzed_commit``. The other metrics on this row
    # are recomputed every run and need no stamp.
    betweenness_commit: Mapped[str | None] = mapped_column(String(40), nullable=True)
    community_id: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    community_meta_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # Symbol-level fields (null for file nodes)
    kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    name: Mapped[str | None] = mapped_column(Text, nullable=True)
    qualified_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    file_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    start_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    visibility: Mapped[str | None] = mapped_column(String(16), nullable=True)
    signature: Mapped[str | None] = mapped_column(Text, nullable=True)
    parent_symbol_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Set when this node represents an `external:*` import that we resolved to
    # a known third-party dependency declared in a manifest. Powers C4 L1.
    external_system_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("external_systems.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )

    __table_args__ = (
        UniqueConstraint("repository_id", "node_id", name="uq_graph_node"),
        # ``node_type == "file"`` is the most-issued predicate on this table and
        # nothing covered it: ``uq_graph_node`` is keyed ``(repository_id,
        # node_id)``, so every "all the file nodes" read seeked on the repo and
        # then filtered ~36k rows in memory to return ~3.4k. Measured on the
        # repowise index, the two reads ``get_health`` issues per dashboard call
        # (language map, test-path set): 29.0ms -> 9.2ms and 27.2ms -> 8.4ms.
        # Audited for the LIMIT-without-ORDER-BY hazard 0046 records — every
        # ``node_type``-filtered query in the tree that limits also orders.
        Index("ix_graph_nodes_repo_type", "repository_id", "node_type"),
        # Nothing covered ``file_path``, so "the symbols these few files own" —
        # what a changed-file read asks — walked the whole table instead of
        # seeking. Additive, so ``_reconcile_schema`` creates it on existing
        # databases at the next ``init_db``.
        Index("ix_graph_nodes_repo_file", "repository_id", "file_path"),
        # Exact symbol lookups by name (e.g. resolution.py, call_graph.py,
        # callers.py) filter on ``name``, which previously scanned every row
        # for the repository.
        Index("ix_graph_nodes_repo_name", "repository_id", "name"),
    )


class ExternalSystem(Base):
    """A third-party dependency declared in a repo manifest (package.json,
    pyproject.toml, Cargo.toml, go.mod, .csproj).

    Populated during ingestion by repowise.core.ingestion.external_systems.
    Consumed by the C4 builder service to render L1 (System Context) and the
    external boundary of L2/L3.
    """

    __tablename__ = "external_systems"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    ecosystem: Mapped[str] = mapped_column(String(32), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False, default="library")
    # Boundary type in {db, network, filesystem, subprocess, lock}; nullable.
    # NULL means "untyped" and every consumer (C4, perf, security) degrades
    # gracefully. Populated by ingestion.external_systems.io_kind.
    io_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    declared_in: Mapped[str] = mapped_column(Text, nullable=False)
    is_dev_dep: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Registry package when ``name`` is a manifest alias or rename of it (npm
    # ``npm:<pkg>@<range>``, Cargo ``package = "..."``); NULL when ``name`` is
    # the package. ``name`` keeps the manifest key, which imports link to.
    package: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )

    __table_args__ = (
        UniqueConstraint("repository_id", "name", "declared_in", name="uq_external_system"),
    )


class GraphEdge(Base):
    __tablename__ = "graph_edges"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    source_node_id: Mapped[str] = mapped_column(Text, nullable=False)
    target_node_id: Mapped[str] = mapped_column(Text, nullable=False)
    imported_names_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    edge_type: Mapped[str] = mapped_column(String(64), nullable=False, default="imports")
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    # Provenance of a synthesised edge (e.g. "same_package", "header_source_pair").
    # NULL for edges that come from a real import/using directive. Cycle detection
    # reads it to drop intra-compilation-unit edges; see
    # repowise.core.ingestion.cohesion. Persisted because the health engine and
    # incremental updates run against a graph rehydrated from these rows.
    hint_source: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Which resolution strategy produced a ``calls`` / ``references`` edge, from
    # the closed ``ResolutionOrigin`` vocabulary. NULL means the row predates
    # the vocabulary or the edge is not resolver-produced — not "unknown".
    # Persisted because the graph is rehydrated from these rows, so an
    # unpersisted origin would exist only on the indexing run that minted it.
    resolution_origin: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Resolved call sites collapse to one graph edge per symbol pair. Preserve
    # every source line so consumers can identify the exact first hop without
    # reparsing the repository. JSON keeps the additive migration portable.
    call_lines_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default="[]"
    )
    # True when an import edge is purely type-level (e.g. TypeScript `import type`).
    # Cycle detection skips these edges so mutual type imports are not flagged.
    # Persisted so graphs rehydrated on incremental updates or rescores preserve it.
    type_only: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # True when every import along the edge sits in a function body (a lazy
    # import), so it runs on first call, not at module load. Skipped by cycle
    # detection and persisted for the same reason as ``type_only``.
    deferred: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # True when no import along the edge runs at load unguarded and at least
    # one sits in a ``try`` body with an ``except ImportError`` fallback.
    # Skipped by cycle detection and persisted for the same reason.
    guarded: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # No longer written or read. The column stays until a migration drops it.
    module_form: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )

    __table_args__ = (
        UniqueConstraint(
            "repository_id",
            "source_node_id",
            "target_node_id",
            "edge_type",
            name="uq_graph_edge_typed",
        ),
        # The unique constraint above serves every read keyed on
        # ``source_node_id`` and nothing keyed on ``target_node_id``, so the
        # inbound half of every adjacency question — "what depends on this?" —
        # scanned the table. ``get_graph_edges_for_node`` records the measured
        # cost in its own docstring: on django's 120k-edge index the hottest
        # node goes 10.9ms to 38.2ms once the inbound branch has to sort its
        # scan into a temp b-tree for the ranked cut. The file page pays that
        # twice per view, through that function and through
        # ``get_node_degree_counts``. Additive, so ``_reconcile_schema``
        # creates it on existing databases at the next ``init_db``.
        Index("ix_graph_edges_repo_target", "repository_id", "target_node_id"),
    )


class GraphMetric(Base):
    """Materialized file-level graph metrics snapshot (large-repo scale).

    Lets metric reads be served from SQL without recomputing the expensive
    NetworkX centrality kernels on big graphs. Written after the graph is
    built (additive to ``graph_nodes``) and read back into a GraphBuilder via
    ``load_metrics_from_sql``.
    """

    __tablename__ = "graph_metrics"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False, index=True
    )
    node_id: Mapped[str] = mapped_column(Text, nullable=False)
    pagerank: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    betweenness: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    community_id: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    in_degree: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    out_degree: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )

    __table_args__ = (UniqueConstraint("repository_id", "node_id", name="uq_graph_metric"),)


class GraphNodeMembership(Base):
    """Materialized component memberships — SCCs and symbol communities.

    Persists two structural facts the graph carries but never exposed as
    queryable rows: file-level strongly-connected components (import cycles,
    ``scc_id`` / ``scc_size`` with ``scc_size >= 2``) and symbol-level
    communities (``symbol_community_id``). The break-cycle and move-method
    refactoring detectors compute the same structure from the in-memory graph
    at health time; this snapshot lets the web layer read cycles and
    communities without rebuilding the graph. Additive to ``graph_nodes`` /
    ``graph_metrics``; non-load-bearing.
    """

    __tablename__ = "graph_node_membership"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False, index=True
    )
    node_id: Mapped[str] = mapped_column(Text, nullable=False)
    node_type: Mapped[str] = mapped_column(String(16), nullable=False, default="file")
    scc_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    scc_size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    symbol_community_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )

    __table_args__ = (
        UniqueConstraint("repository_id", "node_id", name="uq_graph_node_membership"),
    )


class WebhookEvent(Base):
    __tablename__ = "webhook_events"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="SET NULL"), nullable=True
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    delivery_id: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    processed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    job_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("generation_jobs.id", ondelete="SET NULL"), nullable=True
    )
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )


class WikiSymbol(Base):
    """ORM representation of a code symbol.

    Named WikiSymbol (not Symbol) to avoid shadowing
    repowise.core.ingestion.models.Symbol in files that import both.
    """

    __tablename__ = "wiki_symbols"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    # "{path}::{name}" — the ingestion Symbol.id field
    symbol_id: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    qualified_name: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    signature: Mapped[str] = mapped_column(Text, nullable=False, default="")
    start_line: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    docstring: Mapped[str | None] = mapped_column(Text, nullable=True)
    visibility: Mapped[str] = mapped_column(String(16), nullable=False, default="public")
    is_async: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    complexity_estimate: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    language: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    parent_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )

    __table_args__ = (
        UniqueConstraint("repository_id", "symbol_id", name="uq_wiki_symbol"),
        # The unique constraint's implicit index is keyed on ``symbol_id``, so a
        # lookup by *file* could only seek on ``repository_id`` and then filter
        # the repo's symbols in memory. That is the shape behind every
        # file-scoped symbol join (health findings -> symbol ids, the file
        # drawer, the symbol panel), not just one caller. Measured on a real
        # 28,175-symbol index, a 400-path lookup returning 6,937 rows went
        # 33.3ms -> 11.7ms, the plan flipping to a keyed seek, same rows.
        #
        # Adding this changed which index the planner picks for *other* queries
        # on this table, and an unordered ``LIMIT`` there is decided by whatever
        # order the chosen index walks. ``augment_cmd``'s symbol rescue had two
        # such queries and now orders explicitly — see ``symbols_named``.
        Index("ix_wiki_symbols_repo_path", "repository_id", "file_path"),
        # Name lookups on hot MCP paths (resolution, symbols, pointers, flows)
        # filter on ``name``, which previously scanned the entire repository's
        # symbols.
        Index("ix_wiki_symbols_repo_name", "repository_id", "name"),
    )


class GitMetadata(Base):
    """Per-file git history metadata: commit counts, ownership, co-change partners."""

    __tablename__ = "git_metadata"
    __table_args__ = (UniqueConstraint("repository_id", "file_path", name="uq_git_metadata"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    file_path: Mapped[str] = mapped_column(Text, nullable=False)

    # Commit volume
    commit_count_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    commit_count_90d: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    commit_count_30d: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Timeline
    first_commit_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_commit_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Ownership
    primary_owner_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    primary_owner_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # The primary owner is the blame owner when blame ran. commit_pct is their
    # share of the file's commits, line_pct their share of current lines (NULL
    # without blame); the two can rank different people first.
    primary_owner_commit_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    primary_owner_line_pct: Mapped[float | None] = mapped_column(Float, nullable=True)

    # JSON fields (stored as Text, parsed/serialized in CRUD layer)
    top_authors_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    significant_commits_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    co_change_partners_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")

    # Derived signals
    is_hotspot: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_stable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    churn_percentile: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    age_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    commit_count_capped: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # A non-code file: history tier only (counts, span, authors), no blame or
    # churn signals, and left out of the repo-relative rankings.
    history_only: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())

    # Diff size (Phase 2)
    lines_added_90d: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lines_deleted_90d: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    avg_commit_size: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)

    # Commit classification (Phase 2)
    commit_categories_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")

    # Recent ownership & bus factor (Phase 2)
    recent_owner_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    recent_owner_commit_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    bus_factor: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    contributor_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Rename tracking & merge conflict proxy (Phase 3)
    original_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    merge_commit_count_90d: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Prior-defect history: bug-fix commits touching this file in the trailing
    # ~6-month defect window (anchored to the index's as_of reference). Consumed
    # by the ``prior_defect`` health biomarker — a leakage-aware process signal.
    #
    # ``prior_defect_count`` keeps only fixes whose diff changes production code
    # (see ingestion.git_indexer.fix_shape); ``prior_defect_raw_count`` is every
    # subject-matched fix, kept alongside so the filtered-out noise stays
    # inspectable instead of silently vanishing from the count.
    prior_defect_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    prior_defect_raw_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Bug-magnet rollup over this file's ``fix_events``, recomputed after every
    # index and update. ``fix_mass`` is ``prior_defect_count`` with a 90-day
    # half-life applied (analysis.health.fix_attribution), so a file whose fixes
    # all sit at the window's trailing edge stops looking like one fixed three
    # times this month; ``bug_magnet`` is that mass past the three-fresh-fixes
    # trigger. ``fix_symbol_counts_json`` maps ``WikiSymbol.symbol_id`` to how
    # many of those fixes landed in it. The mass is stored beside the flag on
    # purpose: a bare boolean cannot be argued with.
    fix_mass: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    bug_magnet: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_fix_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    fix_symbol_counts_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")

    # Temporal hotspot score: exponentially time-decayed churn signal
    temporal_hotspot_score: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)

    # Change entropy (Hassan History Complexity Metric): decay-weighted sum of
    # per-commit scatter (log2(files-touched)/files-touched) and its repo-wide
    # percentile. Populated by the FULL-tier co-change walk.
    change_entropy: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    change_entropy_pct: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)

    # Co-change breadth, measured over every partner rather than over the
    # truncated ``co_change_partners_json`` list: the distinct-partner total,
    # the commit-decayed sum of their pair weights, and the repo-relative rank
    # of that mass among files that have any (as ``change_entropy_pct`` does).
    # All zero when the walk did not run, which keeps the biomarker silent.
    co_change_partner_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    co_change_mass: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    co_change_scatter_pct: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)

    # Repo-relative rank of prior_defect_count, so the entry gate is a share of
    # this repository rather than a fixed number of fixes in six months, which
    # a busy repository clears for most of its files.
    prior_defect_pct: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)

    # Agent-provenance rollup (deterministic local channels; see
    # ingestion.git_indexer.agent_provenance). attribution_known_count is the
    # file's commits with a known source (agent or human-attested), and
    # agent_authored_pct the agent share of those, never of all commits: unknown
    # is not human (repowise.core.attribution). agent_tier_counts_json maps
    # autonomy tier ("1" near-autonomous / "2" human-driven / "3" assisted)
    # to commit counts.
    agent_commit_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    attribution_known_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    agent_authored_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    agent_tier_counts_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")

    # Line-level agent share (agent-trace standard): distinct file
    # lines an AI/mixed contributor wrote, interval-union deduped across every
    # trace record for this path, plus a {model_id: line_count} breakdown
    # (opus vs sonnet). The denominator ("N% AI-written") is the file's current
    # LOC, applied downstream — the git indexer stores only the AI numerator so
    # it stays LOC-decoupled. Both stay 0/"{}" unless the repo ships
    # .agent-trace/traces.jsonl. Model buckets can overlap (a line touched by
    # two models counts in both), so their sum may exceed agent_line_count.
    agent_line_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    agent_line_model_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )


class GitCommit(Base):
    """Per-commit git history: one row per commit in the indexed window.

    Captures the change-level signals the per-file ``GitMetadata`` aggregates
    away — diff size/diffusion (Kamei change metrics) and a calibrated
    just-in-time ``change_risk`` score — written during the same single
    repo-wide ``git log`` walk that builds the commit index (no extra git
    pass). The walk excludes merges, so every row is a real content change.
    Bounded by the indexer's ``commit_limit`` (newest-first), like the rest of
    the git data.
    """

    __tablename__ = "git_commits"
    __table_args__ = (
        UniqueConstraint("repository_id", "sha", name="uq_git_commit"),
        Index("ix_git_commits_repo_risk", "repository_id", "change_risk_score"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    sha: Mapped[str] = mapped_column(String(40), nullable=False)

    # Authorship + timeline
    author_name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    author_email: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    committed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Minutes east of UTC when the commit was made. ``committed_at`` is stored as
    # a UTC instant, which loses the author's local wall-clock — so time-of-day
    # analysis (stats punch card, per-author peak hour) needs this to avoid
    # reporting a 10pm commit in Mumbai as a mid-afternoon one. NULL on rows
    # written before the offset was captured.
    committed_offset_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    subject: Mapped[str] = mapped_column(Text, nullable=False, default="")

    # Kamei change features (diff size + diffusion of THIS change)
    lines_added: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lines_deleted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    files_changed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    dirs_changed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    subsystems_changed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    entropy: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    is_fix: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # Author experience at the time of the commit: the author's cumulative prior
    # commit count, reconstructed in-memory over the walk (no extra git pass).
    # The one change-risk feature not derivable from the diff alone — persisted
    # so the per-commit risk breakdown reproduces the stored score exactly.
    author_experience: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Just-in-time change-risk: 0-10 score + level ("low"/"moderate"/"high")
    # from the calibrated linear ``change_risk`` model. Author experience is
    # computed in-memory across the walk (cumulative prior-commit count); the
    # score is pure arithmetic on already-parsed diff data (zero LLM, no blame).
    change_risk_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    change_risk_level: Mapped[str | None] = mapped_column(String(16), nullable=True)

    # Agent provenance: which coding agent (if any) authored this commit, at
    # what autonomy tier (1 near-autonomous bot account · 2 human-driven agent
    # · 3 assisted/co-authored), via which attribution channel, and with what
    # confidence band. Deterministic local-git channels only. attribution is the
    # three-state label (agent / human_attested / unknown); NULL on rows written
    # before it existed (read through repowise.core.attribution.commit_label) or
    # while attribution is switched off.
    agent_name: Mapped[str | None] = mapped_column(String(32), nullable=True)
    agent_autonomy_tier: Mapped[int | None] = mapped_column(Integer, nullable=True)
    agent_channel: Mapped[str | None] = mapped_column(String(32), nullable=True)
    agent_confidence: Mapped[str | None] = mapped_column(String(8), nullable=True)
    # Model that wrote the change, in models.dev ``provider/model`` form (e.g.
    # ``anthropic/claude-opus-4``), read from the agent-trace record that
    # attributed the commit. Set only for the ``agent_trace`` channel (no other
    # local channel carries a model); NULL for human or non-trace commits.
    agent_model_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attribution: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # One EVOLUTION_CATEGORIES label from the subject; NULL on rows written
    # before it was stored. Update re-labels rows the classifier now reads
    # differently, so the column follows the classifier.
    category: Mapped[str | None] = mapped_column(String(16), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )


class Change(Base):
    """One merged change (a PR, MR, Gerrit change or lone commit) on the main line.

    Reconstructed from git alone by :mod:`repowise.core.changes`: each
    first-parent commit of HEAD is one change; a merge commit's change also
    holds the commits its other parents brought in. ``change_id`` is the stable
    public id (``pr-123``, ``change-I…``, ``merge-<sha>``, ``commit-<sha>``).
    Forge metadata columns stay NULL (unknown) unless a metadata source filled
    them; ``metadata_source`` names it. Provenance columns are NULL while AI
    attribution is switched off.
    """

    __tablename__ = "changes"
    __table_args__ = (
        UniqueConstraint("repository_id", "change_id", name="uq_change"),
        Index("ix_changes_repo_merged", "repository_id", "merged_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    change_id: Mapped[str] = mapped_column(String(96), nullable=False)
    identity_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    identity_value: Mapped[str] = mapped_column(String(64), nullable=False)
    # merge | squash | commit: how the change was read off the main line.
    shape: Mapped[str] = mapped_column(String(16), nullable=False)
    forge: Mapped[str] = mapped_column(String(16), nullable=False, default="generic")
    forge_ref: Mapped[str | None] = mapped_column(String(32), nullable=True)
    title: Mapped[str] = mapped_column(Text, nullable=False, default="")
    merged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    head_sha: Mapped[str] = mapped_column(String(40), nullable=False)
    author_name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    author_email: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    commit_shas_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    # [{"path", "added", "deleted"}] against the first parent; ``files_changed``
    # is the full count when the stored list is capped.
    files_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    files_changed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lines_added: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lines_deleted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    category: Mapped[str] = mapped_column(String(16), nullable=False, default="other")
    # agent | human_attested | unknown over the change's commits, with the
    # counts behind it (coverage = known / commits).
    provenance: Mapped[str | None] = mapped_column(String(16), nullable=True)
    provenance_agent: Mapped[int | None] = mapped_column(Integer, nullable=True)
    provenance_known: Mapped[int | None] = mapped_column(Integer, nullable=True)
    metadata_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reviewers_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    approvals: Mapped[int | None] = mapped_column(Integer, nullable=True)
    labels_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    linked_issues_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Evidence checklist JSON, built on first read and kept until a refresh.
    evidence_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )


class ChangeSummary(Base):
    """A model-written summary of one change, keyed by its head commit and the prompt.

    Kept apart from ``changes`` so a full re-index, which rebuilds that table,
    never pays for the same summary twice: the same head sha under the same
    prompt version is the same input. Written by ``repowise.core.changes.summary``.
    """

    __tablename__ = "change_summaries"
    __table_args__ = (
        UniqueConstraint(
            "repository_id", "head_sha", "prompt_version", name="uq_change_summary"
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    head_sha: Mapped[str] = mapped_column(String(40), nullable=False)
    prompt_version: Mapped[int] = mapped_column(Integer, nullable=False)
    # {"headline", "before_after", "mechanism", "architecture", "watch"}
    summary_json: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    model: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )


class ChangeShape(Base):
    """What one change did to the code's shape, read once and kept.

    Files added, removed or renamed, dependencies and new links between
    components (``changes.structure``), as the "what changed" ranking reads
    them. Reading one costs a git diff, so it is kept by head sha and
    :data:`version`, apart from ``changes`` so a re-index keeps it. Written by
    ``changes.ranking``. A window's interface compare, which parses both ends,
    is kept here too, ``head_sha`` holding the name of its two ends
    (``changes.interface.Ends.key``).
    """

    __tablename__ = "change_shapes"
    __table_args__ = (
        UniqueConstraint("repository_id", "head_sha", "version", name="uq_change_shape"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    head_sha: Mapped[str] = mapped_column(String(40), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    # A change: {"files", "dependencies", "links"}, a fact that was not read
    # null. A window's compare: ``changes.interface`` names its fields.
    shape_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )


class ChangeBriefing(Base):
    """A model-written "what changed" briefing over one set of changes.

    Keyed by a digest of the window's change ids and summaries, the depth
    (``plain`` or ``technical``) and the prompt version: the same window is
    never written twice. Written by ``changes.briefing``.
    """

    __tablename__ = "change_briefings"
    __table_args__ = (
        UniqueConstraint(
            "repository_id", "window_key", "depth", "prompt_version", name="uq_change_briefing"
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    window_key: Mapped[str] = mapped_column(String(64), nullable=False)
    depth: Mapped[str] = mapped_column(String(16), nullable=False)
    prompt_version: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    model: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )


class ChangeCommit(Base):
    """One commit a change landed: ``changes.commit_shas_json`` as rows.

    Lets the health filters join a change to its commits' stored deltas in SQL
    instead of binding every matching change id. Written with the change.
    """

    __tablename__ = "change_commits"
    __table_args__ = (
        UniqueConstraint("repository_id", "change_id", "sha", name="uq_change_commit"),
        Index("ix_change_commits_repo_sha", "repository_id", "sha"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    change_id: Mapped[str] = mapped_column(String(96), nullable=False)
    sha: Mapped[str] = mapped_column(String(40), nullable=False)


class ChangeFile(Base):
    """One path a change stores: ``changes.files_json`` as rows (the same capped list)."""

    __tablename__ = "change_files"
    __table_args__ = (
        UniqueConstraint("repository_id", "change_id", "file_path", name="uq_change_file"),
        Index("ix_change_files_repo_path", "repository_id", "file_path"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    change_id: Mapped[str] = mapped_column(String(96), nullable=False)
    file_path: Mapped[str] = mapped_column(Text, nullable=False)


class GitCommitFile(Base):
    """One file a commit touched, and the lines it changed there.

    The per-file detail ``GitCommit`` aggregates away. No change type:
    ``--numstat`` gives paths and counts only.
    """

    __tablename__ = "git_commit_files"
    __table_args__ = (
        UniqueConstraint("repository_id", "sha", "file_path", name="uq_git_commit_file"),
        Index("ix_git_commit_files_repo_sha", "repository_id", "sha"),
        Index("ix_git_commit_files_repo_path", "repository_id", "file_path"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    sha: Mapped[str] = mapped_column(String(40), nullable=False)
    file_path: Mapped[str] = mapped_column(Text, nullable=False)

    # 0/0 is a real answer for a binary file, not missing data.
    lines_added: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lines_deleted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )


class GitCommitHealthDelta(Base):
    """What one commit did to code health, precomputed at index time.

    The comparison behind it needs both sides of every changed file and a
    working tree, so it cannot run on a hosted read path. This row is that
    answer, stored.

    ``status`` distinguishes the three outcomes a reader must not conflate:
    ``available`` (compared cleanly), ``partial`` (some files were skipped),
    and no row at all (never scanned — a scan is bounded, so old commits can
    legitimately have none).

    The three version columns pin the row to the analyzer that produced it.
    A reader compares them against the current versions and treats a mismatch
    as absent rather than stale-but-usable, because findings from two analyzer
    versions cannot be counted together.
    """

    __tablename__ = "git_commit_health_deltas"
    __table_args__ = (
        UniqueConstraint("repository_id", "sha", name="uq_git_commit_health_delta"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    sha: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="available")

    analyzer_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rules_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    performance_model_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Totals for the whole comparison. `findings_stored` can be lower, because
    # the stored findings are capped; the difference is what the UI is hiding.
    introduced_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    worsened_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    resolved_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Findings that dropped a metric, and findings carried to another file with their code.
    improved_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    moved_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    files_analyzed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    files_skipped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    findings_stored: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )


class GitCommitHealthFinding(Base):
    """One thing a commit introduced or worsened, as the delta reported it.

    Only ``introduced`` and ``worsened`` findings are surfaced by the
    comparison, so only those are stored; the ``resolved`` count lives on
    :class:`GitCommitHealthDelta` without per-finding detail.

    ``position`` is the worst-first rank the scan assigned. It is stored rather
    than re-derived so the cap and the display order stay the same answer.
    """

    __tablename__ = "git_commit_health_findings"
    __table_args__ = (
        UniqueConstraint(
            "repository_id", "sha", "change_finding_id", name="uq_git_commit_health_finding"
        ),
        Index("ix_git_commit_health_findings_repo_sha", "repository_id", "sha"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    sha: Mapped[str] = mapped_column(String(40), nullable=False)
    change_finding_id: Mapped[str] = mapped_column(String(64), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    change_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    dimension: Mapped[str] = mapped_column(String(32), nullable=False)
    biomarker_type: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    # Only set for `worsened`: what the severity was before the commit.
    severity_before: Mapped[str | None] = mapped_column(String(16), nullable=True)

    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    symbol: Mapped[str | None] = mapped_column(Text, nullable=True)
    line_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    line_end: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # How the finding is tied to the commit, least-to-most direct. Kept so a
    # reader can tell "this change wrote it" from "this change touched it".
    attribution_basis: Mapped[str] = mapped_column(String(24), nullable=False, default="unknown")
    health_impact: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Set when the finding's code moved here from another file in this commit.
    moved_from_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    moved_from_symbol: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )


class GitCommitHealthScan(Base):
    """A commit the scan reached that has no :class:`GitCommitHealthDelta` row.

    Most commits that store nothing (only lockfiles or docs changed, too many
    files) store nothing every time, so without this marker each scan would
    pay to find that out again. Readers never use it: a commit with no delta
    row still reads as "not analysed".

    ``outcome`` is the delta status that was not stored, ``too_large``, or
    ``deferred``. A ``deferred`` commit was too big for an
    update's inline budget and still waits for a scan with a full budget.
    The version columns work as on the delta row: a marker from another
    analyzer counts as absent.
    """

    __tablename__ = "git_commit_health_scans"
    __table_args__ = (UniqueConstraint("repository_id", "sha", name="uq_git_commit_health_scan"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    sha: Mapped[str] = mapped_column(String(40), nullable=False)
    outcome: Mapped[str] = mapped_column(String(24), nullable=False)
    analyzer_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rules_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    performance_model_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )


class FixEvent(Base):
    """One bug-fix commit's effect on one file, with its bug-introducing candidates.

    ``GitMetadata.prior_defect_count`` is the aggregate of these rows; this table
    is the evidence underneath it. Each row records what a fix commit did to one
    file (:mod:`ingestion.git_indexer.fix_shape` kind, the old-side line ranges it
    replaced, how many lines it changed) and, for ``code_fix`` rows, the ranked
    commits that ``git blame`` puts on those lines at ``fix^`` — the SZZ
    bug-introducing candidates.

    ``committed_at`` is load-bearing. Rows are stored **undecayed**: every recency
    weight downstream (biomarker mass, bug-magnet flag, rollups) is derived at read
    time from this column, so changing a half-life is a read-time decision and
    never needs a reindex.

    Joins: ``fix_sha`` and each inducing sha to :class:`GitCommit` (which already
    carries agent provenance), and ``file_path`` + ``old_ranges_json`` to
    :class:`WikiSymbol` / :class:`GitFunctionBlame` line ranges.

    Retention mirrors the ``prior_defect`` window: a full index seeds the trailing
    window, updates append newer fix commits and prune rows that have aged out, so
    the table always holds exactly the window a fresh index would produce.
    """

    __tablename__ = "fix_events"
    __table_args__ = (
        UniqueConstraint("repository_id", "fix_sha", "file_path", name="uq_fix_event"),
        Index("ix_fix_events_repo_path", "repository_id", "file_path"),
        Index("ix_fix_events_repo_time", "repository_id", "committed_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    fix_sha: Mapped[str] = mapped_column(String(40), nullable=False)
    file_path: Mapped[str] = mapped_column(Text, nullable=False)

    # fix_shape kind for the WHOLE commit, repeated on each of its file rows:
    # the classification is a property of the diff, not of one file in it.
    shape_kind: Mapped[str] = mapped_column(String(16), nullable=False, default="code_fix")

    # Inclusive ``[[start, end], ...]`` spans on the PRE-fix file. Empty for a
    # pure insertion, which replaced nothing.
    old_ranges_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    changed_loc: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # DEAD, always ``"[]"``. Once held ranked SZZ blame candidates naming the
    # commit that introduced each bug. Nothing ever read it: the surfaces that
    # would have are cut, so the blame pass that filled it was removed too. The
    # column stays because emptying it is free and dropping it is a table
    # rebuild. Do NOT read this as "traced and found nothing".
    inducing_shas_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")

    # Per-bucket changed-line counts from the fix taxonomy. Always empty: the
    # taxonomy classifier was measured and cut, never built.
    taxonomy_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")

    # ``WikiSymbol.symbol_id``s whose CURRENT line span overlaps this row's
    # ``old_ranges_json``, so a file-level fix history can be read per symbol.
    # ``attribution`` says how much to trust the join: ``exact`` only when
    # nothing has touched the file since the fix (so the current spans are the
    # spans the fix saw), ``approximate`` when lines may have shifted underneath,
    # ``none`` when there was nothing to attribute — a pure insertion, an
    # unparsed file. See analysis.health.fix_attribution.
    symbol_ids_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    attribution: Mapped[str] = mapped_column(String(16), nullable=False, default="none")

    committed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )


class GitFunctionBlame(Base):
    """Per-function blame rollup: function-granular git signals derived from the
    per-line ``BlameIndex`` during FULL-tier health analysis.

    The blame index is built once per file (one ``git blame`` call) and was
    previously consumed in-memory by the ``function_hotspot`` /
    ``code_age_volatility`` biomarkers and then discarded. This table persists
    the cheap per-function rollup (bounded by the number of *modified*
    functions) so a function-level health surface can read it without
    re-blaming: modification count, median line age, recent-modification count,
    and the blame owner over the function's line range. Raw per-line blame is
    NOT persisted (size ~ LOC x history; recomputable).

    Keyed ``(repository_id, symbol_id)`` where ``symbol_id = "{path}::{name}"``
    mirrors :class:`WikiSymbol.symbol_id`, so callers can join straight to the
    symbol graph.
    """

    __tablename__ = "git_function_blame"
    __table_args__ = (
        UniqueConstraint("repository_id", "symbol_id", name="uq_git_function_blame"),
        Index("ix_git_function_blame_repo_mods", "repository_id", "mod_count"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    # "{path}::{name}" — mirrors WikiSymbol.symbol_id. Text, not a bounded
    # VARCHAR: a deeply-nested generated file (protobuf/OpenAPI bindings)
    # routinely produces a path::name past any fixed width (#2162).
    symbol_id: Mapped[str] = mapped_column(Text, nullable=False)
    file_path: Mapped[str] = mapped_column(Text, nullable=False, default="")
    function_name: Mapped[str] = mapped_column(Text, nullable=False, default="")
    start_line: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    line_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Distinct commits touching the function's line range (its churn).
    mod_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Distinct commits touching the range within the recent window.
    recent_mod_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Median author time (unix seconds) over the range — a line-age proxy that
    # ages naturally; the UI derives "median age" relative to display time.
    median_author_time: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Blame owner over the function's lines.
    owner_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    owner_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    owner_line_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    # JSON list of the most recent distinct commits over the range, capped at
    # ``function_blame_rollup.COMMIT_SET_LIMIT``. Split File's co-change edge
    # reads it when a re-score has no blame index. NULL on rows written before.
    commit_shas_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Blamed for the function's owner and last change only: a file under the
    # commit floor, or a production file over the biomarkers' size cap. The
    # health readers (function mod percentile, Split File sets, Fix first,
    # plan annotations) skip these rows, so they read what the biomarkers saw.
    history_only: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )


class DecisionRecord(Base):
    """A decision record: recorded by an agent or a person, read from an ADR,
    or mined from inline markers, commits, pull request bodies and comments.

    Mined records are background until someone puts them in force; authority
    lives in :class:`DecisionAcceptance`, never in ``status``."""

    __tablename__ = "decision_records"
    __table_args__ = (
        UniqueConstraint(
            "repository_id",
            "title",
            "source",
            "evidence_file",
            name="uq_decision_record",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(32), primary_key=True, default=_derive_decision_id_default
    )
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )

    # Core content
    title: Mapped[str] = mapped_column(Text, nullable=False)
    # Legacy currency projection, kept so readers that predate the entity split
    # keep working. Authority itself lives in ``DecisionAcceptance``: a record
    # with no acceptance row is a candidate whatever this column says.
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="proposed"
    )  # proposed | active | deprecated | superseded | dismissed
    # Which of the two nouns this is. ``architectural`` is the default because
    # it is the checkable one: a record wrongly left here keeps the contract it
    # already had, while one wrongly called an agreement stops being checked
    # against the code at all.
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False, default="architectural"
    )  # architectural | agreement
    context: Mapped[str] = mapped_column(Text, nullable=False, default="")
    decision: Mapped[str] = mapped_column(Text, nullable=False, default="")
    rationale: Mapped[str] = mapped_column(Text, nullable=False, default="")

    # JSON arrays stored as Text (same pattern as GitMetadata.*_json)
    alternatives_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    consequences_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    affected_files_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    affected_modules_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    tags_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    evidence_commits_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")

    # Provenance
    source: Mapped[str] = mapped_column(
        String(32), nullable=False, default=DEFAULT_DECISION_SOURCE
    )  # git_archaeology | inline_marker | adr | pr | comment | session | agent | cli
    evidence_file: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: The verbatim span this record's identity is keyed on, written once
    #: at first capture and never revised. Re-extraction rewords a quote
    #: freely, and the id follows the identity, so re-deriving this would
    #: move the id of an unchanged decision every time a model phrased it
    #: differently. Empty on a record captured before the column existed;
    #: the id migration fills it from the strongest evidence row it holds.
    identity_quote: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=""
    )
    #: How ``affected_files_json`` was arrived at, and so whether this record
    #: may answer "what governs this path". ``commit_footprint`` means the
    #: files are the file list of the commit the record was mined from: kept
    #: for provenance and staleness, skipped by every path-scoped surface.
    #: ``commit_selected`` means the same miner asked the model which of that
    #: commit's files the decision was about and stored the answer, so the
    #: list is a claim and binds.
    #: See :func:`~repowise.core.analysis.decisions.scope.binds_to_paths`.
    scope_basis: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default=""
    )
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)

    # Verification (anti-hallucination gate, Phase 1D). Aggregate over the
    # decision's evidence rows: "exact" if any headline field is a verbatim
    # quote of its source span, "fuzzy" if only token-overlap matched,
    # "unverified" if nothing could be grounded.
    verification: Mapped[str] = mapped_column(
        String(16), nullable=False, default="unverified"
    )  # exact | fuzzy | unverified

    # Staleness
    last_code_change: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    staleness_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    # Every file and path the record names is absent at HEAD, renames followed.
    artifacts_gone: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    # Whether the rule itself still holds once the files moved, from
    # ``analysis.decisions.rule_check``: holds | drifted | unknown, NULL until
    # checked. ``holds`` clears a churn-only ``needs_review``; ``drifted`` sets it.
    rule_check: Mapped[str | None] = mapped_column(String(16), nullable=True)
    rule_check_basis: Mapped[str | None] = mapped_column(Text, nullable=True)
    # HEAD the verdict was read at; a later change to the scope rechecks it.
    rule_checked_commit: Mapped[str | None] = mapped_column(String(64), nullable=True)
    superseded_by: Mapped[str | None] = mapped_column(String(32), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )


class DecisionEvidence(Base):
    """One verbatim provenance row supporting a :class:`DecisionRecord`.

    Provenance accretes rather than overwrites: when two sources describe the
    same decision they merge into one ``DecisionRecord`` with N evidence rows.
    The decision's headline fields come from the highest-``source_rank`` row;
    its confidence is a function of the best rank plus corroboration count.
    """

    __tablename__ = "decision_evidence"
    __table_args__ = (
        UniqueConstraint(
            "decision_id",
            "source",
            "evidence_file",
            "evidence_commit",
            name="uq_decision_evidence",
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    decision_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("decision_records.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # Provenance — which source attested to this decision, and how trusted it is.
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    source_rank: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    # The verbatim span this evidence was drawn from.
    evidence_file: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    evidence_commit: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_quote: Mapped[str] = mapped_column(Text, nullable=False, default="")

    # Per-evidence confidence + substring-gate verdict.
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    verification: Mapped[str] = mapped_column(
        String(16), nullable=False, default="unverified"
    )  # exact | fuzzy | unverified

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )


class DecisionEdge(Base):
    """A typed, directed edge between two :class:`DecisionRecord` rows.

    The decision graph (Phase 3): decisions are nodes, time/relationships are
    edges. ``kind`` is one of:

    - ``supersedes``     — ``src`` replaces ``dst`` (e.g. JWT supersedes sessions).
    - ``refines``        — ``src`` narrows/extends ``dst`` without reversing it.
    - ``relates_to``     — same topic, no ordering implied.
    - ``conflicts_with`` — two *active* decisions that contradict; neither
      clearly supersedes the other (a governance smell surfaced in health).

    An edge exists because someone named it, as ``decision deprecate
    --superseded-by`` does. Nothing infers one from text similarity
    (``SEMANTIC_SUPERSESSION_ENABLED`` is off).
    """

    __tablename__ = "decision_edges"
    __table_args__ = (
        UniqueConstraint(
            "src_decision_id",
            "dst_decision_id",
            "kind",
            name="uq_decision_edge",
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    src_decision_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("decision_records.id", ondelete="CASCADE"), nullable=False
    )
    dst_decision_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("decision_records.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False
    )  # supersedes | refines | relates_to | conflicts_with
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.5)
    evidence: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )


class DecisionNodeLink(Base):
    """A first-class decision→code link (file or module governed by a decision).

    Promotes the linkage that ``DecisionRecord.affected_files_json`` /
    ``affected_modules_json`` hold as a denormalized cache into rows that are
    indexed on both ``decision_id`` and ``node_id`` — so the graph can be walked
    in either direction (file → governing decisions, decision → governed code).
    Kept in sync from the JSON arrays on every ``bulk_upsert_decisions``.
    """

    __tablename__ = "decision_node_links"
    __table_args__ = (
        UniqueConstraint(
            "decision_id",
            "node_id",
            "link_type",
            name="uq_decision_node_link",
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    decision_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("decision_records.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    node_id: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    link_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="file"
    )  # file | module
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )


class DecisionAcceptance(Base):
    """The event that turned a candidate into a governing decision.

    A ``DecisionRecord`` row is a *candidate* until it has one of these. That is
    the structural separation between the two entities: nothing in the record
    itself says "accepted", so a decision read is a join onto this table and a
    candidate cannot be reached through it. Recurrence, confidence and model
    verdicts write records; only an explicit action or a tracked authoritative
    artifact writes acceptances.

    Append-only. Reaffirming, superseding, dismissing and returning a decision
    to review each add a row rather than editing one, so the authority history
    survives every later action. The highest ``seq`` for a decision is its
    current authority; ``currency`` on that row is its product state.

    The CHECK constraints are the acceptance contract, enforced by the database
    rather than by whichever caller happens to be writing: a reason, a scope, an
    evidence reference, and an accepter or artifact identity.

    ``accepter_kind`` is the fifth: the identity says who, this says what.
    """

    __tablename__ = "decision_acceptances"
    __table_args__ = (
        UniqueConstraint("decision_id", "seq", name="uq_decision_acceptance_seq"),
        CheckConstraint("reason <> ''", name="ck_acceptance_reason"),
        CheckConstraint("scope_json NOT IN ('', '[]')", name="ck_acceptance_scope"),
        CheckConstraint("evidence_json NOT IN ('', '[]')", name="ck_acceptance_evidence"),
        CheckConstraint("accepter <> '' OR artifact <> ''", name="ck_acceptance_identity"),
        # A local store takes its columns from the additive reconciler and
        # never this CHECK, so ``record_acceptance`` is the enforcement.
        CheckConstraint(
            "accepter_kind IN ('', 'person', 'agent', 'import')",
            name="ck_acceptance_accepter_kind",
        ),
        CheckConstraint(
            "currency IN ('active', 'needs_review', 'uncheckable', 'superseded', 'dismissed')",
            name="ck_acceptance_currency",
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    decision_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("decision_records.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    #: Per-decision monotone counter. Ordering by timestamp alone ties when two
    #: actions land in the same transaction, and the tie decides who governs.
    seq: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    #: accepted | reaffirmed | superseded | dismissed | returned_to_review | merged
    #: | deprecated
    action: Mapped[str] = mapped_column(String(24), nullable=False, default="accepted")
    currency: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    #: The rationale, or the explicit reason a constraint has none.
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    #: Scope and evidence snapshotted at acceptance time: what the accepter
    #: actually agreed to, not what a later re-extraction rewrote it into.
    scope_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    #: Exactly one is set. ``artifact`` is a tracked, version-controlled path,
    #: the only accepter that is not a person.
    accepter: Mapped[str] = mapped_column(Text, nullable=False, default="")
    artifact: Mapped[str] = mapped_column(Text, nullable=False, default="")
    #: person | agent | import, or '' on a row written before provenance.
    accepter_kind: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    #: The agent session that signed, when one did.
    accepter_session: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )


class DecisionCandidateMeta(Base):
    """Review state for a ``DecisionRecord`` that has not been accepted.

    One row per candidate, holding what review needs and a decision does not:
    where the claim came from, how well it was grounded, whether it bundles two
    choices, and whether it has already been rejected. Split out rather than
    widened onto ``decision_records`` so the two entities do not share a column
    set, and so ``review_state`` is never confused with a decision's currency.

    ``dismissed`` here is the tombstone that survives re-extraction.
    """

    __tablename__ = "decision_candidate_meta"
    __table_args__ = (
        CheckConstraint(
            "review_state IN ('open', 'accepted', 'merged', 'needs_split', 'dismissed')",
            name="ck_candidate_review_state",
        ),
        Index("ix_candidate_meta_repo_state", "repository_id", "review_state"),
    )

    decision_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("decision_records.id", ondelete="CASCADE"),
        primary_key=True,
    )
    repository_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    review_state: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    #: Review ordering hint, highest first. Derived, never a promotion gate.
    review_priority: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    #: The grounding verdict the extraction lane recorded, as JSON.
    grounding_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    #: Which extraction produced it, so a bad vintage can be found later.
    extractor_version: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    #: The lane that raised it (``session_discovery`` and the deterministic
    #: miner both store ``source="session"``; this is what tells them apart).
    lane: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    needs_split: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    scope_unresolved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    #: Set when review folded this candidate into another record.
    merged_into: Mapped[str | None] = mapped_column(String(32), nullable=True)
    dismissed_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    #: Who set ``dismissed_reason`` (a dismissal or a split request), signed
    #: like an acceptance row. Here, not in the acceptance log, because a row
    #: there would make the candidate a decision. Null predates the columns.
    dismissed_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    dismissed_by_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    dismissed_session: Mapped[str | None] = mapped_column(String(64), nullable=True)
    first_seen: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    last_seen: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )


#: ``DecisionAlias.reason`` values. ``merged``: the id's record was folded into
#: another. ``rekeyed``: the same record moved to its derived id.
MERGED_REASON = "merged"
REKEYED_REASON = "rekeyed"
#: A pre-fix ``supersede_decision`` pointer at the successor. Nothing writes it
#: now and readers skip it.
SUPERSEDED_REASON = "superseded"


class DecisionAlias(Base):
    """A retired decision id that still resolves to a live record.

    Merging a candidate into a decision, and moving a record onto its derived
    id, both leave an id in circulation: in a manifest someone committed, in an
    agent's notes, in a link. The alias keeps it resolving instead of failing to
    find anything, which is what makes merge and the move safe to perform.

    Superseding writes none: the superseded record keeps its id, and the
    successor lives in ``DecisionRecord.superseded_by`` and a ``supersedes``
    edge. Rows with reason ``superseded`` predate that; readers skip them.
    """

    __tablename__ = "decision_aliases"

    alias_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    repository_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    decision_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("decision_records.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    reason: Mapped[str] = mapped_column(String(32), nullable=False, default=MERGED_REASON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )


class Conversation(Base):
    """A chat conversation for a repository.

    A headless session also carries the caller's opaque thread key
    (``namespace`` plus ``external_ref``, unique together), its scope, the
    principal that opened it, the policy frozen at open, and running token
    and turn counts. Conversations started from the web leave them empty.
    """

    __tablename__ = "conversations"
    __table_args__ = (
        Index("uq_conversations_external_ref", "namespace", "external_ref", unique=True),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(Text, nullable=False, default="New conversation")
    pinned: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    namespace: Mapped[str | None] = mapped_column(String(128), nullable=True)
    external_ref: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # {"kind": "repo" | "workspace", "alias": str | None}; NULL reads as repo.
    scope_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    principal_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    policy_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    input_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    output_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    turns: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )


class ChatMessage(Base):
    """A single message in a chat conversation."""

    __tablename__ = "chat_messages"
    __table_args__ = (
        Index(
            "uq_chat_messages_idempotency_key", "conversation_id", "idempotency_key", unique=True
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    conversation_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(32), nullable=False)  # user | assistant
    content_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    #: On a user message: the caller's key for this send, so a retry returns
    #: the stored reply instead of running the turn again.
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )


class LlmCost(Base):
    """A single LLM API call cost record."""

    __tablename__ = "llm_costs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now_utc)
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    operation: Mapped[str] = mapped_column(String(50), nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    cost_usd: Mapped[float] = mapped_column(Float, nullable=False)
    file_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)


class SecurityFinding(Base):
    """A security signal detected during file ingestion or full-history scan.

    Working-tree findings (from indexing) store ``""`` for ``commit_sha`` (not
    NULL). Full-history scans (``repowise security scan --history``) populate
    ``commit_sha`` / ``commit_at`` so a finding can be tied to the commit that
    introduced it. The ``(repository_id, file_path, kind, line_number,
    commit_sha)`` constraint makes re-runs idempotent: the same signal in the
    same commit is never double-inserted, while a signal that recurs across
    distinct commits stays a separate row (its provenance differs).
    """

    __tablename__ = "security_findings"
    __table_args__ = (
        UniqueConstraint(
            "repository_id",
            "file_path",
            "kind",
            "line_number",
            "commit_sha",
            name="uq_security_finding_provenance",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    file_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    kind: Mapped[str] = mapped_column(String(100), nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False)
    snippet: Mapped[str | None] = mapped_column(Text, nullable=True)
    line_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Full-history provenance. Working-tree rows store "" (not NULL); history
    # rows store the introducing commit SHA. The constraint above uses these
    # for dedup.
    commit_sha: Mapped[str | None] = mapped_column(String(40), nullable=True, default="")
    commit_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )

    @property
    def found_in_history(self) -> bool:
        """True when this finding was sourced from git history (has a commit)."""
        return bool(self.commit_sha)


class DeadCodeFinding(Base):
    """Dead code finding: unreachable files, unused exports, zombie packages."""

    __tablename__ = "dead_code_findings"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(
        String(32), nullable=False
    )  # unreachable_file, unused_export, etc.
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    symbol_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    symbol_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    last_commit_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    commit_count_90d: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # NULL when the analyzer could not count the lines (never an estimate).
    lines: Mapped[int | None] = mapped_column(Integer, nullable=True)
    start_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # ``package`` dropped: it was ``Path(file_path).parts[0]``, equal to the
    # path's own first segment on 445/445 findings, so it carried nothing the
    # row did not already show. Safe to remove because it was nullable —
    # ``commit_count_90d`` is NOT NULL, and the local SQLite reconciler is
    # additive-only, so removing that one would break inserts against every
    # index already on disk. It is surfaced instead.
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    safe_to_delete: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    primary_owner: Mapped[str | None] = mapped_column(String(255), nullable=True)
    age_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="open"
    )  # open, acknowledged, resolved, false_positive
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    analyzed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )

    # The table had no index, so the per-file lookup the file page issues
    # full-scanned every finding in the repo to return the handful on one path.
    __table_args__ = (Index("ix_dead_code_repo_path", "repository_id", "file_path"),)


class DocDriftReference(Base):
    """One resolved ``(document, file)`` reference - the reverse index.

    Where :class:`DocDriftFinding` stores what a document got *wrong*, this
    stores what it got right: ``document_path`` names ``target_path`` and the
    repository still has it. Complements, not two views of one thing: a
    drifted reference resolves to nothing, so it can never appear here, and no
    surface may read one as evidence against the other.

    A table, not a graph edge, for :class:`TestCoverageSource`'s reason - the
    consumer is a straight lookup keyed by file path. It is stored at all
    because the process answering "which documents mention this file" holds no
    ``source_map``: 0.7 ms to serve, 243 ms to re-run the pass, 1,562 ms on a
    document-heavy tree.

    ``ix_doc_drift_ref_repo_target`` is the hot index, the direction the
    findings table lacks; the document index serves the scoped rewrite and the
    prune. Rows are replaced per run under the same ``authoritative_paths`` as
    findings, so a document a run could not read keeps its rows.
    """

    __tablename__ = "doc_drift_references"
    __table_args__ = (
        UniqueConstraint(
            "repository_id",
            "document_path",
            "kind",
            "line_number",
            "target_path",
            name="uq_doc_drift_reference_site",
        ),
        # Reverse index (file -> documents naming it) is the hot path.
        Index("ix_doc_drift_ref_repo_target", "repository_id", "target_path"),
        # Forward index (document -> what it names), for the scoped rewrite.
        Index("ix_doc_drift_ref_repo_doc", "repository_id", "document_path"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    #: The document making the reference, which is the file a reader edits.
    document_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    #: The file it resolved to. Not what the document wrote: a relative link
    #: resolves against its own directory.
    target_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    #: The enclosing heading trail, carried because the reverse view shows it:
    #: it is how a reader finds the passage rather than just the file.
    section: Mapped[str] = mapped_column(Text, nullable=False, default="")


class DocDriftFinding(Base):
    """An assertion a document makes that the repository no longer satisfies.

    ``file_path`` is the **document** that is wrong, not the target it names:
    that is the file a reader has to edit, so it is the one the finding is
    filed against.

    Persisted on the security-findings pattern rather than dead code's, because
    a drift finding is a line-level hit rather than a graph-derived aggregate.
    The ``(repository_id, file_path, kind, line_number, target)`` constraint
    makes re-runs idempotent. ``target`` is in the key because one line can
    carry two references --- a markdown link yields both a ``link`` row and an
    ``anchor`` row --- and dropping it would silently collapse them.
    """

    __tablename__ = "doc_drift_findings"
    __table_args__ = (
        UniqueConstraint(
            "repository_id",
            "file_path",
            "kind",
            "line_number",
            "target",
            name="uq_doc_drift_finding_site",
        ),
        Index("ix_doc_drift_repo_path", "repository_id", "file_path"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    file_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    target: Mapped[str] = mapped_column(String(1024), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    #: Which named resolution strategy concluded this, from ``DriftOrigin``.
    #: Every origin carries a fixed confidence, so the origin distribution and
    #: the confidence histogram are two views of the same data.
    origin: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    #: The reference exactly as written, and the line it was written on.
    raw: Mapped[str] = mapped_column(Text, nullable=False, default="")
    context: Mapped[str] = mapped_column(Text, nullable=False, default="")
    #: The likely replacement for a missing target, and the ``SUGGESTION_BASIS``
    #: that produced it. Null when none was found; never changes the verdict.
    suggestion: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    suggestion_basis: Mapped[str | None] = mapped_column(String(32), nullable=True)
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    #: When this (document, kind, target) was first found, carried across
    #: rewrites. Null when it was already present at the first check.
    first_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class QueueVerdict:
    """A unit's place in the default queue, judged once at index time by
    ``analysis.health.queue`` so lists filter and count it in SQL.

    ``queue_eligible`` is NULL until the first judgement (a store written
    before the columns), ``False`` with the one ``queue_reason`` that kept the
    unit out, or ``True``; ``queue_value`` (0-4) and ``queue_tier`` are set on
    eligible units only. ``queue_value`` is the reach-aware band: a central
    file (top fifth by importers) adds a step, churn does not.
    """

    queue_eligible: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    queue_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    queue_value: Mapped[int | None] = mapped_column(Integer, nullable=True)
    queue_tier: Mapped[str | None] = mapped_column(String(8), nullable=True)


class HealthFinding(QueueVerdict, Base):
    """One biomarker hit produced by the code-health analyzer."""

    __tablename__ = "health_findings"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    biomarker_type: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    function_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    line_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    line_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    details_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    health_impact: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Health dimension this finding homes under (defect / maintainability /
    # performance). Nullable + no backfill: old rows stay NULL until the next
    # index recomputes them; new writes always set it (defaults to "defect").
    dimension: Mapped[str | None] = mapped_column(String(16), nullable=True, default="defect")
    # The finding's stable public identity, from
    # ``analysis.health.finding_identity``. Stored so a quoted id resolves by
    # index instead of by hashing every open row. Nullable while stores written
    # before the column existed still carry NULL.
    public_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The causal performance opportunity this observation belongs to, on
    # performance rows only. Also inside ``details_json``; the column is what
    # makes "the evidence for this opportunity" an indexed seek.
    opportunity_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open")
    # Why a person gave the current status (an ack or false positive needs
    # one); ``None`` when no person gave a reason.
    status_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )

    # The table had no index at all, so every read full-scanned it. Four shapes
    # are served: a file-scoped lookup (``get_health`` with targets, the call an
    # agent makes to self-check a file before and after an edit), a repo-wide
    # top-N ordered by impact, a quoted public id, and the evidence for one
    # causal opportunity. The first turns the scan into a seek; the second lets
    # the ranked read stop early instead of sorting the whole table into a temp
    # B-tree; the last two keep drill-down proportional to the page.
    __table_args__ = (
        Index("ix_health_findings_repo_status_path", "repository_id", "status", "file_path"),
        Index("ix_health_findings_repo_status_impact", "repository_id", "status", "health_impact"),
        Index("ix_health_findings_repo_public_id", "repository_id", "public_id"),
        Index(
            "ix_health_findings_repo_status_dimension_opportunity",
            "repository_id",
            "status",
            "dimension",
            "opportunity_id",
        ),
        # Counting and the unjudged check group by the stored verdict.
        Index("ix_health_findings_repo_status_queue", "repository_id", "status", "queue_eligible"),
    )


class RefactoringSuggestion(Base):
    """One deterministic refactoring opportunity from the refactoring layer.

    Mirrors the ``RefactoringSuggestion`` dataclass in
    ``analysis/health/refactoring/models.py``. ``plan_json`` /
    ``evidence_json`` / ``blast_radius_json`` carry the structured,
    type-specific payloads (open dicts) so later refactoring types add no
    columns. Written delete-then-insert per repo (or upserted per changed
    file on incremental updates), exactly like ``health_findings``.
    """

    __tablename__ = "refactoring_suggestions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    refactoring_type: Mapped[str] = mapped_column(String(32), nullable=False)
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    target_symbol: Mapped[str] = mapped_column(Text, nullable=False, default="")
    line_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    line_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    plan_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    impact_delta: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    effort_bucket: Mapped[str] = mapped_column(String(8), nullable=False, default="")
    blast_radius_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    confidence: Mapped[str] = mapped_column(String(16), nullable=False, default="medium")
    source_biomarker: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # The performance opportunity this plan addresses, on ``performance_fix``
    # rows only. The id also sits inside ``plan_json``; the column is the
    # repository-scoped link the queue joins on, so linking a page of
    # opportunities to their plans is one indexed batch rather than a scan of
    # every plan's JSON.
    opportunity_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Content-derived public identity (``refac<version>_<digest>``) and the model
    # that minted it. Nullable because a store written before the columns existed
    # carries rows nothing has restamped yet; the writer resolves those rather
    # than reusing them.
    public_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # "open" | "acknowledged" | "resolved" | "false_positive" - the finding
    # triage vocabulary, one system across Code Health.
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open")
    # Why the row reached its current status: "no_longer_detected" when the
    # writer resolved it (with ":acknowledged" when a person had acknowledged
    # it), "user" when a person did. Distinguishing them is what lets a
    # re-detected plan reopen without overriding a human decision.
    status_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Why a person gave the current status (an ack or false positive needs
    # one); ``None`` when no person gave a reason.
    status_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    status_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # The plan's place in the canonical rank, its rank factors and validation
    # profile (``rank_json``) and its change surface, written at finalize for
    # every live plan so a plan list is an ``ORDER BY``, not a hydration. NULL
    # on a row the last finalize did not rank: readers fall back to ranking live.
    rank_position: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # A column only so the ``blast`` sort can be an ORDER BY.
    blast_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rank_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )

    __table_args__ = (
        Index(
            "ix_refactoring_suggestions_repo_status_rank",
            "repository_id",
            "status",
            "rank_position",
        ),
        Index(
            "ix_refactoring_suggestions_repo_type_opportunity",
            "repository_id",
            "refactoring_type",
            "opportunity_id",
        ),
        Index("ix_refactoring_suggestions_repo_status", "repository_id", "status"),
        Index(
            "ix_refactoring_suggestions_repo_status_type",
            "repository_id",
            "status",
            "refactoring_type",
        ),
        Index(
            "ix_refactoring_suggestions_repo_status_path",
            "repository_id",
            "status",
            "file_path",
        ),
        # A unique index rather than a UniqueConstraint: the SQLite reconciler
        # that upgrades an existing local store replays declared indexes and
        # cannot add a table constraint without rebuilding the table.
        Index(
            "uq_refactoring_suggestions_repo_model_public_id",
            "repository_id",
            "model_version",
            "public_id",
            unique=True,
        ),
    )


class PerformanceOpportunity(QueueVerdict, Base):
    """One causal performance opportunity, materialized for serving.

    The queue used to be rebuilt from every open performance finding on every
    request, so a page of twenty cost the whole repository. Grouping happens
    once, when findings are persisted, and lands here; a page is then an
    indexed range scan.

    Filter, order, and identity live in columns because SQLite and PostgreSQL
    both index those and neither indexes a JSON predicate portably. Everything
    explanatory - facets, rank factors, why-ranked, prerequisites, path suffix -
    stays in ``details_json``, where a new fact costs no migration.
    """

    __tablename__ = "performance_opportunities"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    # Public causal id, ``perf<model>_<digest>``. Unique per repository *and*
    # model version, never globally: the same cause in two repositories is two
    # rows, and two model versions disagree about membership by construction.
    opportunity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    performance_model_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # ``open`` or ``resolved``. A cause that stops being observed is resolved,
    # not deleted, so a quoted id keeps answering after the code was fixed.
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open")
    # Position in the deterministic total order, so the queue reads in rank
    # order from an index rather than sorting the repository per request.
    rank_position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rank_score: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    execution_context: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown")
    boundary_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    biomarker_type: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    actionability_state: Mapped[str] = mapped_column(String(16), nullable=False, default="investigate")
    evidence_confidence: Mapped[str] = mapped_column(String(16), nullable=False, default="low")
    # ``available`` | ``no_safe_plan`` | ``not_persisted``, decided once by the
    # writer that also decides whether a plan row exists.
    plan_state: Mapped[str] = mapped_column(String(16), nullable=False, default="no_safe_plan")
    # ``eligibility.QUEUE_PROOFS`` (``proven`` | ``unproven`` |
    # ``background_unproven``): whether the code or a run shows the cost, as
    # the queue judges it. Still written for readers that predate
    # ``static_cost``. A store written before the column reads ``proven``
    # until its next analysis, as it was served then.
    cost_proof: Mapped[str] = mapped_column(
        String(32), nullable=False, default="proven", server_default="proven"
    )
    # ``worth.STATIC_COSTS``: what the code alone shows about the cost, never
    # what a run measured (that stays in the details' facets). NULL only
    # between the column's addition and ``fill_static_costs``.
    static_cost: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # ``execution_roles.ExecutionRole`` of the hottest member's loop owner, so
    # the queue can leave out startup, CLI, tooling and test loops in SQL.
    execution_role: Mapped[str] = mapped_column(
        String(16), nullable=False, default="unknown", server_default="unknown"
    )
    fix_strategy: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fix_safety: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # The file holding the symbol worth editing, so target scoping is a column.
    file_path: Mapped[str] = mapped_column(Text, nullable=False, default="")
    intervention_symbol: Mapped[str | None] = mapped_column(Text, nullable=True)
    terminal_sink: Mapped[str | None] = mapped_column(Text, nullable=True)
    observations_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    affected_call_sites_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    affected_files_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    details_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    analyzed_commit: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )

    __table_args__ = (
        UniqueConstraint(
            "repository_id",
            "performance_model_version",
            "opportunity_id",
            name="uq_performance_opportunities_repo_model_id",
        ),
        Index("ix_performance_opportunities_repo_id", "repository_id", "opportunity_id"),
        Index(
            "ix_performance_opportunities_repo_status_rank",
            "repository_id",
            "status",
            "rank_position",
        ),
        Index(
            "ix_performance_opportunities_repo_status_context_rank",
            "repository_id",
            "status",
            "execution_context",
            "rank_position",
        ),
        Index(
            "ix_performance_opportunities_repo_status_action_rank",
            "repository_id",
            "status",
            "actionability_state",
            "rank_position",
        ),
        Index("ix_performance_opportunities_repo_status_path", "repository_id", "status", "file_path"),
        Index(
            "ix_performance_opportunities_repo_status_queue",
            "repository_id",
            "status",
            "queue_eligible",
            "rank_position",
        ),
    )


class PerformanceSummary(Base):
    """The current performance headline for one repository, in one row.

    A bare dashboard call must be able to lead with something actionable
    without touching the queue, so the lead and the counts are written by the
    same transaction that materializes the opportunities and read back by
    primary key. One row per repository: this is the *current* state, not
    history, and must never be served from a trend snapshot.
    """

    __tablename__ = "performance_summaries"

    repository_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        primary_key=True,
    )
    performance_model_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    opportunities_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Counts, context split, and the single lead. Read whole or not at all, so
    # there is nothing to filter on and no reason to spend columns.
    summary_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    analyzed_commit: Mapped[str | None] = mapped_column(String(40), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )


class FunctionFact(Base):
    """One function symbol: what runs it and what its body does.

    Written by the health writers: facts for the files a run walked, the
    execution role for every row each run, since a role moves with seeds and
    calls in other files. One row per function, so later per-function
    measures are new columns here rather than a second table.

    Lean on purpose: the file, name and lines are on ``graph_nodes`` under the
    same ``symbol_id`` (``path::name``), so they are joined, not copied, and a
    file's rows are a key range of ``symbol_id``. Booleans cost no body bytes
    in SQLite (0 and 1 are header-only), and on SQLite the table is clustered
    on its key, so the key is stored once.
    """

    __tablename__ = "function_facts"

    repository_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        primary_key=True,
    )
    # Bytewise order on PostgreSQL, so a file's rows are one key range
    # (``crud.analysis.function_facts.file_rows``); SQLite compares bytes already.
    symbol_id: Mapped[str] = mapped_column(
        Text().with_variant(Text(collation="C"), "postgresql"), primary_key=True
    )
    # ``execution_roles.ExecutionRole``.
    execution_role: Mapped[str] = mapped_column(
        String(16), nullable=False, default="unknown", server_default="unknown"
    )
    # ``dataflow.slice.FunctionFacts``; NULL where the walk produced none.
    awaits: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    is_generator: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    uses_receiver: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # Whether ``receiver_assigns_json`` is the whole set of fields assigned:
    # NULL in that column then means none, otherwise unknown.
    receiver_assigns_known: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    receiver_assigns_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    early_exits: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The complexity walk's size measures (``FunctionComplexity.stored_metrics``).
    # NULL where the walk did not measure them; ``params`` is NULL rather than 0
    # when no parameter was found, since the walk cannot tell that from none.
    ccn: Mapped[int | None] = mapped_column(Integer, nullable=True)
    nloc: Mapped[int | None] = mapped_column(Integer, nullable=True)
    params: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_nesting: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The normalized body's digest (32 hex) and token count
    # (``analysis.symbol_body``): how a later run recognizes this body under a
    # new name or path. NULL where the walk produced no token rows.
    body_digest: Mapped[str | None] = mapped_column(String(32), nullable=True)
    body_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The function's identity across renames and moves (16 hex,
    # ``analysis.lineage``). NULL on rows written before it existed.
    lineage_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # The nearest test functions (``analysis.function_test_map``), as
    # ``[[selector, hops], ...]``: ``[]`` when no test reaches the function,
    # NULL when no run has mapped it. Restamped every run, like the role.
    tests_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Values the body builds as an eager ``setdefault`` default, built on every
    # call (``analysis.health.perf.eager_defaults``), as ``[[callee, line], ...]``;
    # NULL when there are none or the walk did not look (only Python is read).
    eager_defaults_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = ({"sqlite_with_rowid": False},)


class SymbolLineageEvent(Base):
    """One lineage decision a run made when it rewrote ``function_facts``.

    A function that moved, was renamed or had its file renamed carries its
    ``lineage_id`` to the new symbol id; a ``broken`` row says why a candidate
    was not taken (``analysis.lineage``). Append-only, newest
    ``crud.analysis.function_facts.LINEAGE_EVENT_CAP`` per repository kept.
    """

    __tablename__ = "symbol_lineage_events"
    __table_args__ = (
        Index("ix_symbol_lineage_events_repo_from", "repository_id", "from_symbol_id"),
    )

    # Insertion order, which the prune keeps the newest of.
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    # The surviving lineage, or the one that ended for ``broken``.
    lineage_id: Mapped[str] = mapped_column(String(16), nullable=False)
    from_symbol_id: Mapped[str] = mapped_column(Text, nullable=False)
    # NULL for ``broken``.
    to_symbol_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The commit the run analysed; NULL when it could not be read.
    commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # ``file_rename``, ``verbatim_move``, ``body_rename``, ``edited_move``, ``broken``.
    method: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(24), nullable=True)
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )


class RefactoringPayoff(Base):
    """What happened to a plan the writer resolved as no longer detected.

    One row per plan, written when the writer resolves it and removed when it
    reopens. ``before_*`` come from the stored ``function_facts`` row of the
    plan's target, ``after_*`` from the run that resolved it, so nothing is
    measured again when the plan is read. The prediction stays on the plan row.
    """

    __tablename__ = "refactoring_payoffs"

    suggestion_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("refactoring_suggestions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    # ``refactoring.payoff.PAYOFF_OUTCOMES``.
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    # The commit the resolving run analysed; NULL when it was not recorded.
    resolved_commit: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resolved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    before_ccn: Mapped[int | None] = mapped_column(Integer, nullable=True)
    before_nloc: Mapped[int | None] = mapped_column(Integer, nullable=True)
    before_params: Mapped[int | None] = mapped_column(Integer, nullable=True)
    after_ccn: Mapped[int | None] = mapped_column(Integer, nullable=True)
    after_nloc: Mapped[int | None] = mapped_column(Integer, nullable=True)
    after_params: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # A function the resolving run found in the target's file and the run
    # before did not, sized like the plan's slice or carrying its suggested
    # name: the helper, when the plan was applied.
    new_symbol: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (Index("ix_refactoring_payoffs_repo_outcome", "repository_id", "outcome"),)


class RefactoringOpportunity(QueueVerdict, Base):
    """One file's composed refactoring work, materialized for serving.

    Composition folds a file's plans into one ordered, precondition-aware
    opportunity. Folding at read time costs the whole repository per request
    (measured: 91 ms over 2,283 plans, 787 ms at ten times that), and the
    validation profile behind each step costs another second of test-reachability
    walking. Both run once, when plans are persisted, and land here; a page is
    then an indexed range scan.

    Filter, order and identity live in columns because SQLite and PostgreSQL
    both index those and neither indexes a JSON predicate portably. The ordered
    steps, evidence, rank factors and validation profiles stay in
    ``details_json``, where a new fact costs no migration.
    """

    __tablename__ = "refactoring_opportunities"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    # ``refop<model>_<digest>``, the digest of the member plan ids. Unique per
    # repository *and* model version, for the reason the plan id is.
    opportunity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    refactoring_model_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Rolled up from the member plans' triage, never written directly here.
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open")
    # Position in the deterministic rank order.
    rank_position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Position in the diversified default order. Separate column because the
    # two orders answer different questions and both have to be indexed: rank
    # answers "what scores highest", queue answers "what should a queue show
    # first" when the ranked head is a run of ties from one package.
    queue_position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rank_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    file_path: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # The file's dominant biomarker; ``None`` when no finding names one.
    lead_biomarker: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lead_refactoring_type: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    # Tri-state on purpose: ``None`` means no lead was available to compare
    # against, which is not the same claim as "does not address it".
    addresses_primary_problem: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    effort_bucket: Mapped[str] = mapped_column(String(4), nullable=False, default="M")
    confidence: Mapped[str] = mapped_column(String(16), nullable=False, default="medium")
    step_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    mechanical_steps: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    judgment_steps: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    evidence_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    affected_files_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    recoverable_health: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    details_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    analyzed_commit: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )

    __table_args__ = (
        UniqueConstraint(
            "repository_id",
            "refactoring_model_version",
            "opportunity_id",
            name="uq_refactoring_opportunities_repo_model_id",
        ),
        Index("ix_refactoring_opportunities_repo_id", "repository_id", "opportunity_id"),
        Index(
            "ix_refactoring_opportunities_repo_status_queue",
            "repository_id",
            "status",
            "queue_position",
        ),
        Index(
            "ix_refactoring_opportunities_repo_status_rank",
            "repository_id",
            "status",
            "rank_position",
        ),
        Index(
            "ix_refactoring_opportunities_repo_status_type_rank",
            "repository_id",
            "status",
            "lead_refactoring_type",
            "rank_position",
        ),
        Index(
            "ix_refactoring_opportunities_repo_status_path",
            "repository_id",
            "status",
            "file_path",
        ),
        # The ``fix_first`` scope's page, in queue order; its reason counts
        # read the same (repository, status) prefix.
        Index(
            "ix_refactoring_opportunities_repo_status_eligible",
            "repository_id",
            "status",
            "queue_eligible",
            "queue_position",
        ),
    )


class RefactoringSummary(Base):
    """The current refactoring headline for one repository, in one row.

    A bare dashboard has to lead with one actionable opportunity without
    touching the queue, so the lead and the rollup are written by the
    transaction that materializes the opportunities and read back by primary
    key. Current state, never history.
    """

    __tablename__ = "refactoring_summaries"

    repository_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        primary_key=True,
    )
    refactoring_model_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    opportunities_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    summary_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    analyzed_commit: Mapped[str | None] = mapped_column(String(40), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )


class HealthFileMetric(Base):
    """Per-file aggregate metrics + final score."""

    __tablename__ = "health_file_metrics"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    # NULL for a file whose language health has no dialect for: nothing walked
    # it, so a number would claim a measurement that never happened. A store
    # created while these were NOT NULL is rebuilt by ``init_db``.
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_ccn: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_nesting: Mapped[int | None] = mapped_column(Integer, nullable=True)
    nloc: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duplication_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    has_test_file: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    line_coverage_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    branch_coverage_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    module: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Three-signal split. ``score`` above stays the overall surfaced number and
    # equals ``defect_score`` until a deliberate blend decision. ``performance_score``
    # is NULL until the performance detectors land. All nullable + no backfill:
    # recompute on the next index repopulates them.
    defect_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    maintainability_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    performance_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    # The defect deduction split into the half a rewrite can move and the half
    # only time can. They sum to the total deduction, so ``SCORE_MAX`` minus
    # both is the file's unclamped score — the only way a file held at the
    # floor can show progress. NULL on rows written before the split.
    structure_deduction: Mapped[float | None] = mapped_column(Float, nullable=True)
    history_deduction: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Whether this file is test material, decided by the shared path
    # classifier and stamped here so every surface that narrows to production
    # reads a column instead of re-deriving the answer. The performance pillar
    # stores ``execution_context`` for the same reason. NULL on rows written
    # before the column existed; derived from the path, so ``backfill_is_test``
    # fills those in without re-scoring anything.
    is_test: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # Where the file's code comes from (``production`` / ``test`` /
    # ``vendored`` / ``docs_example`` / ``generated`` / ``tooling`` /
    # ``build``), decided
    # by ``repowise.core.code_origin`` with the file's head in hand, so a
    # reader ranking what to fix never re-reads or re-parses the file. NULL on
    # rows written before the column existed.
    code_origin: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Commit this row was scored against. Health is a separate pass from indexing
    # and can lag it, so ``Repository.head_commit`` does not answer "how old is
    # this score". Per-row rather than per-repo because the incremental path
    # (``upsert_health_metrics``) rewrites only the files that changed, so the
    # table legitimately holds rows from several passes at once. NULL on every
    # row written before this column existed.
    analyzed_commit: Mapped[str | None] = mapped_column(String(40), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )

    __table_args__ = (
        UniqueConstraint("repository_id", "file_path", name="uq_health_file_metrics"),
    )


class HealthSnapshot(Base):
    """KPI history + compact per-file score map. Keep last 50 per repo."""

    __tablename__ = "health_snapshots"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    taken_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    # NULL when the repo had no scored hotspot file: averaging an empty set
    # would read as perfect hotspots. Snapshots before migration 0108 hold 10.0.
    hotspot_health: Mapped[float | None] = mapped_column(Float, nullable=True)
    average_health: Mapped[float] = mapped_column(Float, nullable=False, default=10.0)
    worst_performer_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    worst_performer_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    per_file_scores_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # ``{path: total_deduction}`` for the files whose score is held at the
    # floor, and only those — everywhere else the deduction is exactly
    # ``10 - score``, so this carries what the clamp destroys and nothing more.
    # A sibling column rather than a richer value inside ``per_file_scores_json``
    # because that blob's ``{path: score}`` shape is parsed by three readers,
    # two of which would fail quietly if a value became a dict.
    per_file_deductions_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # The repo-wide halves of ``average_health``, in deduction points, so a
    # trend can attribute a move to code shape or to history without replaying
    # every finding at every snapshot. NULL on snapshots taken before the split.
    structure_average: Mapped[float | None] = mapped_column(Float, nullable=True)
    history_average: Mapped[float | None] = mapped_column(Float, nullable=True)
    # ``average_health`` over production files only, NLOC-weighted the same
    # way. Stored rather than derived: the per-file map carries scores without
    # the line counts that weight them, so a narrowed trend rebuilt at read
    # time would be a differently-weighted number wearing the same name.
    production_average: Mapped[float | None] = mapped_column(Float, nullable=True)
    # The maintainability pillar at the same instant as ``average_health``, so
    # the trend can draw the number a refactor is meant to move beside the one
    # history drags on. NULL on snapshots taken before it was recorded.
    maintainability_average: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Stored documentation drift findings at this instant. NULL before recorded.
    doc_drift_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # ``HEALTH_ANALYZER_VERSION`` of the writer, so a trend can tell a scoring
    # change from a code change. NULL on snapshots taken before it was recorded.
    analyzer_version: Mapped[int | None] = mapped_column(Integer, nullable=True)


class SnapshotRun(Base):
    """One index run's component snapshot (see :mod:`repowise.core.events`).

    ``stamp`` joins the analyzer and parser versions the facts were computed
    under; a run is only diffed against a predecessor with the same stamp.
    ``compacted`` marks a run kept as its week's representative.
    """

    __tablename__ = "snapshot_runs"
    __table_args__ = (Index("ix_snapshot_runs_repo_taken", "repository_id", "taken_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    taken_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    commit_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    stamp: Mapped[str] = mapped_column(String(64), nullable=False)
    compacted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class ComponentSnapshot(Base):
    """One component's facts at one :class:`SnapshotRun`, as versioned JSON."""

    __tablename__ = "component_snapshots"
    __table_args__ = (UniqueConstraint("run_id", "component", name="uq_component_snapshot"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    run_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("snapshot_runs.id", ondelete="CASCADE"), nullable=False
    )
    component: Mapped[str] = mapped_column(String(255), nullable=False)
    facts_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")


class EngineEventRecord(Base):
    """A typed event from two consecutive same-stamp snapshot runs, or a new
    production error group from a stored evidence run.

    ``id`` is derived from the commit pair, kind, component and subject, so a
    re-delivered event keeps its id. Events outlive the runs they came from.
    """

    __tablename__ = "events"
    __table_args__ = (Index("ix_events_repo_occurred", "repository_id", "occurred_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    component: Mapped[str | None] = mapped_column(String(255), nullable=True)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    commit_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    base_commit_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    stamp: Mapped[str] = mapped_column(String(64), nullable=False)
    # {"evidence", "vcs", "source"}: what the wire form needs beyond the columns.
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class CoverageFile(Base):
    """Per-file coverage data, overwritten on each --coverage run."""

    __tablename__ = "coverage_files"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    source_format: Mapped[str] = mapped_column(String(32), nullable=False)
    line_coverage_pct: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    branch_coverage_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    covered_lines_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    total_coverable_lines: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # How many lines ``covered_lines_json`` names, so aggregates count covered
    # lines without reading the blob. NULL on rows written before the column.
    covered_line_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Lines the report calls executable, hit or not. Patch coverage needs it to
    # tell an uncovered changed line from a changed comment. "[]" means the
    # report did not say (or the row predates the column), never "none".
    coverable_lines_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    # Branches per line, ``{"line": [taken, total]}``. NULL when the report
    # carried no per-line branch data (or the row predates the column).
    branch_lines_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # True when the ingest that wrote these rows mapped fewer than half of the
    # report's files to the repo tree (severe path-mapping loss). The rows are
    # still written — a partial report is better than none — but consumers
    # must not present the subset's aggregate as repository-wide coverage.
    mapping_partial: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    ingested_commit_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)

    __table_args__ = (UniqueConstraint("repository_id", "file_path", name="uq_coverage_files"),)


class CoverageIngest(Base):
    """Where the stored ``coverage_files`` rows came from: one row per ingest.

    Kept as history: the newest row describes the stored coverage rows, and
    older ones (pruned past ``COVERAGE_HISTORY_RETENTION``) keep the repo-wide
    figures of earlier reports for the trend. The path counts are over the
    report's own file entries, matched or not, which the coverage rows cannot
    say (they keep only matches). NULL counts mean the writer did not know
    them; NULL figures mean the row predates them.
    """

    __tablename__ = "coverage_ingests"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    # Every distinct report format merged, in report order.
    source_formats_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    report_path_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    matched_path_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    unmatched_path_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ambiguous_path_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # A capped sample of the report paths that did not map, for the diagnostic.
    unmatched_sample_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    mapping_partial: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    ingested_commit_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # The repo-wide figures this ingest wrote, aggregated the way the summary
    # aggregates the stored rows, so the trend reads one row per report.
    line_coverage_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    branch_coverage_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    covered_lines: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_lines: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # ``CoverageScope.to_dict()``: the reports and ignore globs measured, so a
    # later measurement can tell whether it is comparable. NULL: not recorded.
    scope_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index("ix_coverage_ingests_repo_ingested", "repository_id", "ingested_at"),
    )


class ActionState(Base):
    """A person's answer to one next action: dismissed, snoozed, or done.

    Actions themselves are derived from the other stores (``analysis.actions``,
    cached in :class:`ReadSnapshot`), so this is the only half a person writes.
    ``action_id`` is stable across re-index because it is
    derived from the rule and its target. ``fingerprint`` is the one the action
    carried when the person acted; a dismissal holds only while it still
    matches, so an action whose facts changed materially comes back.
    """

    __tablename__ = "action_states"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    action_id: Mapped[str] = mapped_column(String(32), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Why the person answered so; ``None`` when they gave no reason.
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )

    __table_args__ = (
        UniqueConstraint("repository_id", "action_id", name="uq_action_states"),
    )


class ReadSnapshot(Base):
    """A read view built at index or update time, served while its key holds.

    ``kind`` names the view (the Fix first queue, the next-actions view) and
    ``key`` the code that built it (repowise and model versions). Any write
    to a store a view reads deletes the rows in the same transaction
    (``persistence.read_snapshots``), so a row that exists is current and a
    missing one is built live. Derived data: losing a row costs one build.
    """

    __tablename__ = "read_snapshots"

    repository_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        primary_key=True,
    )
    kind: Mapped[str] = mapped_column(String(32), primary_key=True)
    key: Mapped[str] = mapped_column(Text, nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now_utc,
        onupdate=_now_utc,
        server_default=func.now(),
    )


class StoredReport(Base):
    """A report document as written, one row per kind and commit.

    Unlike a read snapshot it is a record, not a cache: an index write leaves
    it, and a rewrite at a new commit adds a row beside the old one. The
    newest ``created_at`` per kind is the current report.
    """

    __tablename__ = "reports"

    repository_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        primary_key=True,
    )
    kind: Mapped[str] = mapped_column(String(32), primary_key=True)
    #: The commit the report describes; ``""`` when the index held none.
    commit_sha: Mapped[str] = mapped_column(String(64), primary_key=True)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )


class TestCoverageTest(Base):
    """One test of the per-test coverage map, numbered within its repository.

    :class:`TestCoverageSource` rows name tests by ``test_no``, so a long test
    id is stored once rather than once per file it covers.
    """

    __tablename__ = "test_coverage_tests"
    # Not a pytest test class despite the ``Test`` prefix.
    __test__ = False

    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), primary_key=True
    )
    test_no: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    # The test's id from the report: a pytest nodeid (phases merged) or an
    # lcov ``TN:`` name.
    test_id: Mapped[str] = mapped_column(Text, nullable=False)
    # Canonical repo key of the test's own source file, when resolvable.
    test_file: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (Index("ix_test_coverage_tests_repo_test", "repository_id", "test_id"),)


class TestCoverageSource(Base):
    """The per-test coverage of one source file - the test-to-code map.

    Where :class:`CoverageFile` stores per-file aggregate coverage (a file is
    covered, merged across every test), this keeps the test dimension:
    ``tests_json`` lists ``[test_no, "1-4,9"]`` for each test that ran a line
    of ``source_file``, lines as inclusive ranges. It backs the reverse index
    "given changed lines, which tests hit them" that run-only-affected-tests
    and coverage-backed missing-test signals lean on, which reads one row per
    changed file.

    One row per file rather than per ``(test, file)`` pair: a large suite has
    a million pairs, and a row per pair repeated the test id and source path
    in every row and two indexes (about 1 KB a pair).

    Point-in-time only: rows are overwritten per ingest run (delete-then
    -insert by ``repository_id``), no history - mirroring ``CoverageFile``.
    Populated only from context-carrying reports.
    """

    __tablename__ = "test_coverage_sources"
    # Not a pytest test class despite the ``Test`` prefix.
    __test__ = False

    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), primary_key=True
    )
    # Canonical repo key of the covered source file.
    source_file: Mapped[str] = mapped_column(Text, primary_key=True)
    tests_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    # How many tests ``tests_json`` lists, so the map's size reads without decoding it.
    test_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    source_format: Mapped[str] = mapped_column(String(32), nullable=False)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    ingested_commit_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)


# ---------------------------------------------------------------------------
# Runtime evidence: what a real run showed, joined to the code.
#
# One ``evidence_runs`` row per ingested evidence file, and the rows of one
# kind under it (per-symbol costs, benchmark results, test timings, query
# counts). Raw stacks and samples are never stored, only per-symbol
# aggregates. No row means unknown: a symbol, test or benchmark a run did not
# report has no row, never a zero. Local stores never run Alembic and the
# reconciler never changes a key or constraint, so these keys are final.
# ``lineage_id`` columns stay NULL until function lineage fills them.
# ---------------------------------------------------------------------------


class EvidenceRun(Base):
    """One ingested evidence file: where it came from and how much of it mapped.

    ``run_key`` digests the content and the workload, so the same file
    ingested again at the same commit restamps this row instead of adding a
    second measurement (``crud.analysis.evidence``). The unit counts cover the
    file's own entries: ``units_matched`` became rows, ``units_skipped`` did
    not (reasons in ``skipped_json``), ``units_outside_repo`` named a path
    outside ``checkout_root``, ``units_truncated`` were dropped by a cap.
    NULL counts and values mean the writer did not know them.
    """

    __tablename__ = "evidence_runs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    run_key: Mapped[str] = mapped_column(String(32), nullable=False)
    # The evidence kind (``profile``, ``benchmark``, ``test_timing``,
    # ``query_count``): which table holds the run's rows.
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # The file format the rows came from, e.g. ``repowise-evidence-v1``.
    format: Mapped[str] = mapped_column(String(32), nullable=False)
    # Who stored it (``cli``). ``production`` workloads come only from a
    # verified source, never from a flag.
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    workload_name: Mapped[str] = mapped_column(Text, nullable=False)
    # The command line that ran the workload (``evidence add --command``, or
    # read from the profile); NULL when not said, and a verify line then never
    # prints the name as a command (``evidence.next_step.workload_command``).
    workload_command: Mapped[str | None] = mapped_column(Text, nullable=True)
    # ``unit_test``, ``benchmark``, ``entry_point``, ``load_test``, ``production``.
    workload_class: Mapped[str] = mapped_column(String(16), nullable=False)
    # ``cpu`` or ``wall`` for time; NULL where the kind has none (counts).
    value_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    unit: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Where it ran (``local``, ``ci``, ...); ``unknown`` when not said. Part of
    # the test-stats key, so it is never NULL.
    environment: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unknown", server_default="unknown"
    )
    tool_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tool_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The commit measured. Evidence from another commit than the indexed one
    # keeps its own commit and reads as stale; it is never re-mapped.
    commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Uncommitted changes at measurement; NULL: unknown.
    dirty: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    checkout_root: Mapped[str | None] = mapped_column(Text, nullable=True)
    measured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    units_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    units_matched: Mapped[int | None] = mapped_column(Integer, nullable=True)
    units_skipped: Mapped[int | None] = mapped_column(Integer, nullable=True)
    units_outside_repo: Mapped[int | None] = mapped_column(Integer, nullable=True)
    units_truncated: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # ``{reason: count}`` for the skipped units.
    skipped_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # A capped sample of the entries that did not map, for the diagnostic.
    unmatched_sample_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The run's whole value (samples or time), and the part with a resolved
    # production frame anywhere on the stack (kept for older readers; it says
    # nothing about cost).
    total_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    explained_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Where a profile run's time went (``evidence.profile_convert``): production
    # repo code itself, blocked in waits, in libraries. NULL: not recorded.
    repo_self_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    wait_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    library_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    # How many samples the whole run holds, whatever its unit: the ``n`` of a
    # share's interval. NULL when the profiler counted none (a traced or an
    # evented profile).
    total_samples: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Joined profile rows outside production code (``code_origin``), counted
    # before the per-run cap drops any; NULL for other kinds or older runs.
    unlisted_symbols: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Fewer than half the units mapped: stored, but not a basis for ranking.
    mapping_partial: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # Tests that failed in a profiled test suite (the run is still a full
    # workload); NULL when the profile does not say.
    tests_failed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # A test-timing run's every test folded before the row cap: seconds and
    # tests per test file and a duration histogram (``evidence.suite_cost.
    # timing_summary``). NULL for other kinds and for runs stored before it.
    timing_summary_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Speedscope profiles and longest declared span in the same unit as total_value.
    profile_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    longest_profile_span: Mapped[float | None] = mapped_column(Float, nullable=True)
    # The window a production run covers, when its source said (counters run
    # across deploys), and the oldest commit deployed in it: ``commit_sha`` is
    # then the newest, or NULL when the deployed commit is unknown.
    window_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    window_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    base_commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)

    __table_args__ = (
        Index("ix_evidence_runs_repo_ingested", "repository_id", "ingested_at"),
        Index("ix_evidence_runs_repo_key", "repository_id", "run_key", "commit_sha"),
    )


def _evidence_run_fk() -> Any:
    return ForeignKey("evidence_runs.id", ondelete="CASCADE")


def _repository_fk() -> Any:
    return ForeignKey("repositories.id", ondelete="CASCADE")


class EvidenceSymbolCost(Base):
    """One symbol's cost in one profile run, in the run's ``unit``.

    ``symbol_id`` is the id at the evidence commit. ``self`` is what the
    symbol costs: its own body and the built-ins and libraries it called,
    waits excluded; ``total`` includes its callees. Sample counts are kept
    beside the values because a time unit hides how many samples it rests on.
    ``call_count`` comes only from deterministic tracers, never inferred.
    """

    __tablename__ = "evidence_symbol_costs"

    run_id: Mapped[str] = mapped_column(String(32), _evidence_run_fk(), primary_key=True)
    symbol_id: Mapped[str] = mapped_column(Text, primary_key=True)
    repository_id: Mapped[str] = mapped_column(String(32), _repository_fk(), nullable=False)
    lineage_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # The line the evidence named, at the evidence commit.
    line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    self_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    self_samples: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_samples: Mapped[int | None] = mapped_column(Integer, nullable=True)
    call_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # How the entry was joined to the symbol (``declared``: the file named it).
    resolution: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # ``function_facts.body_digest`` of the symbol when the run was joined at
    # the commit it measured; NULL otherwise. A later index compares it to
    # tell an unchanged body from an edited one.
    body_digest: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # What the symbol's time went to and what drove it, as shares of ``total``
    # (``evidence.profile_convert``): JSON lists of up to three ``{name, kind,
    # share}`` callees and ``{name, share, symbol | path}`` callers; NULL when
    # the run did not say.
    inside_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    drivers_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = ({"sqlite_with_rowid": False},)


class EvidenceBenchmarkResult(Base):
    """One benchmark's result in one run; a series is one key across runs.

    ``benchmark_key`` is the benchmark's full name as the tool reports it,
    parameters included. One run holds each benchmark once: a writer folds
    repeated reports (``-count=N``) into one row with ``rounds``. Only the
    statistics the tool gave are set. ``allocs_per_op`` and ``bytes_per_op``
    are exact where a tool reports them; time is not.
    """

    __tablename__ = "evidence_benchmark_results"

    run_id: Mapped[str] = mapped_column(String(32), _evidence_run_fk(), primary_key=True)
    benchmark_key: Mapped[str] = mapped_column(Text, primary_key=True)
    repository_id: Mapped[str] = mapped_column(String(32), _repository_fk(), nullable=False)
    # The benchmark function itself, when it resolved to an indexed symbol.
    symbol_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    lineage_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    unit: Mapped[str | None] = mapped_column(String(16), nullable=True)
    lower_is_better: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    median: Mapped[float | None] = mapped_column(Float, nullable=True)
    mean: Mapped[float | None] = mapped_column(Float, nullable=True)
    min: Mapped[float | None] = mapped_column(Float, nullable=True)
    max: Mapped[float | None] = mapped_column(Float, nullable=True)
    stddev: Mapped[float | None] = mapped_column(Float, nullable=True)
    rounds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    iterations: Mapped[int | None] = mapped_column(Integer, nullable=True)
    allocs_per_op: Mapped[float | None] = mapped_column(Float, nullable=True)
    bytes_per_op: Mapped[float | None] = mapped_column(Float, nullable=True)

    __table_args__ = (
        Index("ix_evidence_benchmark_results_repo_key", "repository_id", "benchmark_key"),
        {"sqlite_with_rowid": False},
    )


class EvidenceTestTiming(Base):
    """One test's duration and outcome in one run.

    ``test_id`` is in the ``test_coverage.test_id`` namespace
    (``path::qualname``), so timings and the test-to-code map join. A test
    run more than once in one run (reruns) is folded to one row by the writer.
    """

    __tablename__ = "evidence_test_timings"
    # Not a pytest test class despite the ``Test`` in the name.
    __test__ = False

    run_id: Mapped[str] = mapped_column(String(32), _evidence_run_fk(), primary_key=True)
    test_id: Mapped[str] = mapped_column(Text, primary_key=True)
    repository_id: Mapped[str] = mapped_column(String(32), _repository_fk(), nullable=False)
    test_file: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The test function, when it resolved to an indexed symbol; a case written
    # as a callback (JavaScript's ``it("...", () => ...)``) has none, so it is
    # the test file's module symbol (``<path>::__module__``).
    symbol_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    lineage_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # NULL when the test reported no duration (a skip, a collection error).
    duration_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    # ``passed``, ``failed``, ``skipped``, ``error``; NULL: not reported.
    outcome: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # The first test the run reports for its class: its time may include
    # fixtures the whole class or module shares. NULL: not said.
    first_in_class: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    __table_args__ = ({"sqlite_with_rowid": False},)


class EvidenceTestStats(Base):
    """A test's rolling duration series in one environment, across runs.

    Derived from ``evidence_test_timings`` as runs arrive, and kept when the
    runs themselves are pruned. Only ``unit_test`` workloads feed it, so a
    load test never mixes into a test's own series. ``durations_json`` is the newest durations,
    ``[[commit_sha, seconds], ...]``, oldest first.
    """

    __tablename__ = "evidence_test_stats"
    __test__ = False

    repository_id: Mapped[str] = mapped_column(String(32), _repository_fk(), primary_key=True)
    environment: Mapped[str] = mapped_column(String(32), primary_key=True)
    test_id: Mapped[str] = mapped_column(Text, primary_key=True)
    symbol_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    lineage_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    durations_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    median_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_duration_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )

    __table_args__ = ({"sqlite_with_rowid": False},)


class EvidenceQueryCount(Base):
    """Statements one call site issued within one scope of one run.

    The scope is a test or a request (``scope_kind``, ``scope_id``), the site
    the function that issued the statements. ``statement_fp`` is a digest of
    the normalised statement; the statement text is never stored. Counts are
    exact, which is why they may confirm a finding where timing may not.
    """

    __tablename__ = "evidence_query_counts"

    run_id: Mapped[str] = mapped_column(String(32), _evidence_run_fk(), primary_key=True)
    scope_kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    scope_id: Mapped[str] = mapped_column(Text, primary_key=True)
    site_symbol_id: Mapped[str] = mapped_column(Text, primary_key=True)
    statement_fp: Mapped[str] = mapped_column(String(32), primary_key=True)
    repository_id: Mapped[str] = mapped_column(String(32), _repository_fk(), nullable=False)
    lineage_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # The line the evidence named, at the evidence commit.
    site_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # How many items the scope ran over (its input size), when the run said.
    scope_items: Mapped[int | None] = mapped_column(Integer, nullable=True)
    query_count: Mapped[int] = mapped_column(Integer, nullable=False)
    # The most identical statements from this site in the scope.
    identical_max: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_ms: Mapped[float | None] = mapped_column(Float, nullable=True)

    __table_args__ = ({"sqlite_with_rowid": False},)


class EvidenceRouteLatency(Base):
    """One route's requests in one production run (``route_latency``).

    ``route`` is the template the framework routes by (``/users/:id``),
    never a requested URL. ``handler_symbol_id`` is the route's handler once
    the route table links it; NULL until then.
    """

    __tablename__ = "evidence_route_latency"

    run_id: Mapped[str] = mapped_column(String(32), _evidence_run_fk(), primary_key=True)
    method: Mapped[str] = mapped_column(String(16), primary_key=True)
    route: Mapped[str] = mapped_column(Text, primary_key=True)
    repository_id: Mapped[str] = mapped_column(String(32), _repository_fk(), nullable=False)
    handler_symbol_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    lineage_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    request_count: Mapped[int] = mapped_column(BigInteger, nullable=False)
    p50_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    p95_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    error_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    __table_args__ = ({"sqlite_with_rowid": False},)


class EvidenceStatementStats(Base):
    """One normalized statement's totals in one production run (``statement_stats``).

    ``statement_fp`` is the source's statement id as hex (``pg_stat_statements``
    ``queryid``) or a digest of the text. ``query_text`` is normalized, cut
    short and has every value masked (``evidence.format_v1.statement_text``).
    ``symbol_id`` is the function that issues it, when the statement-site
    join (``evidence.statement_join``) finds exactly one, or the ORM
    relationship (``<file>::<Owner>::<attr>``) whose own load sends it.
    ``issuer`` says what the join found: ``function``, ``relationship``,
    ``ambiguous`` (several could),
    ``database_schedule`` (only a ``cron.schedule`` job runs it), NULL when
    nothing matched.
    """

    __tablename__ = "evidence_statement_stats"

    run_id: Mapped[str] = mapped_column(String(32), _evidence_run_fk(), primary_key=True)
    statement_fp: Mapped[str] = mapped_column(String(32), primary_key=True)
    repository_id: Mapped[str] = mapped_column(String(32), _repository_fk(), nullable=False)
    query_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    symbol_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    issuer: Mapped[str | None] = mapped_column(String(32), nullable=True)
    lineage_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    calls: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    mean_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    row_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    #: The line of the one site in ``symbol_id`` that sends it; None when the
    #: function holds several matching sites, or the join named no function.
    site_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Whether one call can carry many items (``statement_join.batched_statement``),
    #: read from the whole text at ingest; None without text.
    batched: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    __table_args__ = ({"sqlite_with_rowid": False},)


class EvidenceErrorGroup(Base):
    """One production error group in one run (``error_event``,
    ``evidence.error_groups``).

    ``count`` and ``users`` are the group's totals over the run's window; the
    ``sample_*`` columns, the route and the frames come from one sample event,
    joined at that sample's commit. ``raised_symbol_id`` is the function the
    error was raised in, or NULL with ``raised_reason``. ``frames_json`` holds
    at most 30 frames as ``{symbol_id, reason, depth, chain}``. No message,
    user, request or URL is stored.
    """

    __tablename__ = "evidence_error_groups"

    run_id: Mapped[str] = mapped_column(String(32), _evidence_run_fk(), primary_key=True)
    group_key: Mapped[str] = mapped_column(Text, primary_key=True)
    repository_id: Mapped[str] = mapped_column(String(32), _repository_fk(), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    exc_type: Mapped[str] = mapped_column(Text, nullable=False)
    handled: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    level: Mapped[str | None] = mapped_column(String(16), nullable=True)
    status: Mapped[str | None] = mapped_column(String(40), nullable=True)
    count: Mapped[int] = mapped_column(BigInteger, nullable=False)
    users: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    first_seen: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: What ``first_seen``/``last_seen``/``count`` cover: ``window``, ``lifetime`` or ``events``.
    seen_scope: Mapped[str | None] = mapped_column(String(16), nullable=True)
    sample_event: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sample_commit: Mapped[str | None] = mapped_column(String(64), nullable=True)
    method: Mapped[str | None] = mapped_column(String(16), nullable=True)
    route: Mapped[str | None] = mapped_column(Text, nullable=True)
    handler_symbol_id: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    raised_symbol_id: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    raised_line: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    raised_reason: Mapped[str | None] = mapped_column(String(40), nullable=True)
    frames_json: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = ({"sqlite_with_rowid": False},)


class SymbolHotness(Base):
    """The read model over runtime evidence: one row per measured symbol.

    Derived from the evidence tables and rebuilt whole, so losing it costs
    one rebuild. No row means no evidence, which readers show as unknown,
    never as cold. ``symbol_id`` is the current id. Only production code
    (``code_origin``) has rows; the numbers come from one basis run
    (``run_id``), chosen by ``evidence.hotness`` (rules and tiers there).
    """

    __tablename__ = "symbol_hotness"

    repository_id: Mapped[str] = mapped_column(String(32), _repository_fk(), primary_key=True)
    symbol_id: Mapped[str] = mapped_column(Text, primary_key=True)
    lineage_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # ``measured``, ``ranked`` or ``lead_candidate`` (``evidence.hotness.TIERS``).
    tier: Mapped[str | None] = mapped_column(String(16), nullable=True)
    total_share: Mapped[float | None] = mapped_column(Float, nullable=True)
    self_share: Mapped[float | None] = mapped_column(Float, nullable=True)
    workload_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The basis run's ``workload_command``, for the row's verify line.
    workload_command: Mapped[str | None] = mapped_column(Text, nullable=True)
    workload_class: Mapped[str | None] = mapped_column(String(16), nullable=True)
    run_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    evidence_commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    measured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    built_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    # The basis run (``evidence_runs.id``) the numbers below come from.
    run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 1-based place among the run's production functions by self time (the
    # cost, waits excluded); NULL when the evidence is stale or the function
    # cost nothing itself.
    rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Self samples on the function and samples in the whole run; NULL when not counted.
    samples: Mapped[int | None] = mapped_column(Integer, nullable=True)
    run_samples: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The interval of the function's self share of all samples; NULL without counts.
    share_low: Mapped[float | None] = mapped_column(Float, nullable=True)
    share_high: Mapped[float | None] = mapped_column(Float, nullable=True)
    # The share of the run with a production frame anywhere on the stack (kept
    # for older readers; ``repo_self_share`` is the one surfaces state).
    explained_share: Mapped[float | None] = mapped_column(Float, nullable=True)
    # A partial newer run can displace this basis run from workload_hotness.
    own_wait_share: Mapped[float | None] = mapped_column(Float, nullable=True)
    # The basis run's split (``evidence.status.time_split``).
    repo_self_share: Mapped[float | None] = mapped_column(Float, nullable=True)
    wait_share: Mapped[float | None] = mapped_column(Float, nullable=True)
    library_share: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Functions the run measured outside production code: counted, not listed.
    run_unlisted: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # ``cpu`` or ``wall``.
    value_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # A deterministic tracer ran: the rank orders, and no share is given.
    ordering_only: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # ``current``, ``body_unchanged`` (older commit, same body), ``stale``, or
    # ``superseded`` (only older runs of its workloads measured it: history).
    freshness: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # The basis run's ``evidence_symbol_costs.inside_json`` and ``drivers_json``.
    inside_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    drivers_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = ({"sqlite_with_rowid": False},)


class WorkloadHotness(Base):
    """The read model per workload: the ranked functions of each workload's newest run.

    One row per (run, function), so a function two workloads both rank is
    listed under each. Derived with ``symbol_hotness`` by
    ``evidence.hotness`` and rebuilt whole; the run's own facts (workload,
    commit, age, time split) are read from ``evidence_runs``.
    """

    __tablename__ = "workload_hotness"

    repository_id: Mapped[str] = mapped_column(String(32), _repository_fk(), primary_key=True)
    # ``evidence_runs.id``: the workload's newest run.
    run_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    symbol_id: Mapped[str] = mapped_column(Text, primary_key=True)
    # 1-based place among the run's production functions by self time.
    rank: Mapped[int] = mapped_column(Integer, nullable=False)
    # ``ranked`` or ``lead_candidate``.
    tier: Mapped[str] = mapped_column(String(16), nullable=False)
    total_share: Mapped[float | None] = mapped_column(Float, nullable=True)
    self_share: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Own waits as a share of the run, only when they earned the rank.
    wait_share: Mapped[float | None] = mapped_column(Float, nullable=True)
    # The interval of the self share; NULL without sample counts.
    share_low: Mapped[float | None] = mapped_column(Float, nullable=True)
    share_high: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Self samples on the function; NULL when not counted.
    samples: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # ``current`` or ``body_unchanged``: a stale row is never ranked.
    freshness: Mapped[str] = mapped_column(String(16), nullable=False)
    # A deterministic tracer ran: the rank orders, and no share is given.
    ordering_only: Mapped[bool] = mapped_column(Boolean, nullable=False)

    __table_args__ = ({"sqlite_with_rowid": False},)


class BuildUnitRow(Base):
    """One build unit of a repository (``repowise.core.build_units.BuildUnit``).

    Replaced whole, with ``build_unit_deps`` and ``build_unit_files``, by every
    run whose graph build collected units (``crud.build_units``).
    """

    __tablename__ = "build_units"

    repository_id: Mapped[str] = mapped_column(String(32), _repository_fk(), primary_key=True)
    # Ecosystem-prefixed and stable across runs: ``npm:<package>``, ``cargo:<crate>``.
    unit_id: Mapped[str] = mapped_column(Text, primary_key=True)
    ecosystem: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    # Repo-relative POSIX directory, ``""`` at the repo root.
    root: Mapped[str] = mapped_column(Text, nullable=False)
    manifest: Mapped[str] = mapped_column(Text, nullable=False)
    # The reader that produced the unit (``npm-workspace``, ``manifest-root``).
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    # JSON ``UnitFacts``: the runtime and framework versions the unit's build
    # files declare, each with file and line. NULL when they declare none.
    facts_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = ({"sqlite_with_rowid": False},)


class HttpRoute(Base):
    """One HTTP route the repository registers (``workspace.repo_routes.Route``).

    Replaced whole by every read (``crud.http_routes``). ``path`` is the
    normalized template (``/users/{param}``); ``handler_symbol_id`` is the
    ``wiki_symbols`` id of the function serving the route, NULL for an inline
    handler or one the read could not resolve without guessing.
    """

    __tablename__ = "http_routes"

    repository_id: Mapped[str] = mapped_column(String(32), _repository_fk(), primary_key=True)
    method: Mapped[str] = mapped_column(String(16), primary_key=True)
    path: Mapped[str] = mapped_column(Text, primary_key=True)
    file_path: Mapped[str] = mapped_column(Text, primary_key=True)
    line: Mapped[int] = mapped_column(Integer, primary_key=True)
    framework: Mapped[str] = mapped_column(String(32), nullable=False)
    handler_symbol_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The handler expression as the registration writes it (``user.list``).
    handler: Mapped[str | None] = mapped_column(Text, nullable=True)
    service: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = ({"sqlite_with_rowid": False},)


class HttpRoutesStamp(Base):
    """Which read last wrote a repository's ``http_routes``.

    ``repo_routes.routes_fingerprint()`` of that read. An update re-reads the
    routes when a changed path can hold one or this differs, so an index
    written before the table, or by other extractors, fills on its next
    update. No row (or NULL) means read again.
    """

    __tablename__ = "http_routes_stamp"

    repository_id: Mapped[str] = mapped_column(String(32), _repository_fk(), primary_key=True)
    fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)


class StatementSiteRow(Base):
    """One place that issues a database statement (``evidence.statement_join.StatementSite``).

    The rows are those of the last read (``crud.statement_sites``). ``ordinal`` is
    the row's place in that read. ``name`` is the table or database function,
    NULL when only known at run time; ``symbol_id`` the function holding the
    site, NULL at module level or for a database schedule. ``columns_json``
    and ``filters_json`` hold ``Columns`` as JSON, NULL when the code does not
    say; ``clauses_json`` holds ``Clauses`` (a PostgREST chain's ``*``, order,
    count, upsert and returning), NULL when nothing was read;
    ``relationship_json`` holds ``SiteRelationship`` (the ORM relationship a
    lazy-load site stands for, its key filter and the functions that read
    it), NULL on every other site.
    """

    __tablename__ = "statement_sites"

    repository_id: Mapped[str] = mapped_column(String(32), _repository_fk(), primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    line: Mapped[int] = mapped_column(Integer, nullable=False)
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    target: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str | None] = mapped_column(Text, nullable=True)
    schema_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    verb: Mapped[str | None] = mapped_column(String(16), nullable=True)
    via: Mapped[str] = mapped_column(String(16), nullable=False)
    symbol_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    columns_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    filters_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    clauses_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    relationship_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = ({"sqlite_with_rowid": False},)


class StatementSitesStamp(Base):
    """Which read last wrote a repository's ``statement_sites``.

    ``statement_sites.sites_fingerprint()`` of that read, and ``inputs_json``
    what it used (``{"files": [...], "names": [...]}``); an update re-reads
    when a changed path touches those or this differs. No row (or NULL)
    means read again.
    """

    __tablename__ = "statement_sites_stamp"

    repository_id: Mapped[str] = mapped_column(String(32), _repository_fk(), primary_key=True)
    fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    inputs_json: Mapped[str | None] = mapped_column(Text, nullable=True)


class PackageAdvisory(Base):
    """One advisory on one package from the last imported advisory document.

    Replaced whole by every ``repowise packages import`` (``crud.package_advisories``),
    each row stamped with that document's format, file hash and import time. A
    package the document names with no advisory has one row with an empty
    ``advisory_id``, so "scanned, nothing found" differs from "never scanned".
    ``ecosystem`` is empty when the document gave none. The list columns are
    JSON: ``affected_json`` ``[{path, symbols}]``, ``ranges_json`` OSV ranges as
    ``[[[kind, version], ...], ...]``, ``versions_affected_json`` the record's
    explicit affected versions. ``direct`` comes from the document's dependency
    graph (CycloneDX); NULL when it has none.
    """

    __tablename__ = "package_advisories"

    repository_id: Mapped[str] = mapped_column(String(32), _repository_fk(), primary_key=True)
    ecosystem: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(Text, primary_key=True)
    advisory_id: Mapped[str] = mapped_column(Text, primary_key=True)
    versions_json: Mapped[str] = mapped_column(Text, nullable=False, server_default="[]")
    # True direct, False transitive, NULL when the document does not say.
    direct: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    aliases_json: Mapped[str] = mapped_column(Text, nullable=False, server_default="[]")
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    severity: Mapped[str | None] = mapped_column(String(16), nullable=True)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    affected_json: Mapped[str] = mapped_column(Text, nullable=False, server_default="[]")
    fixed_json: Mapped[str] = mapped_column(Text, nullable=False, server_default="[]")
    ranges_json: Mapped[str] = mapped_column(Text, nullable=False, server_default="[]")
    versions_affected_json: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="[]"
    )
    source_format: Mapped[str] = mapped_column(String(16), nullable=False)
    source_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source: Mapped[str | None] = mapped_column(Text, nullable=True)
    imported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )

    __table_args__ = ({"sqlite_with_rowid": False},)


class IssueLink(Base):
    """One commit linked to one tracker issue, as an ``issue-source`` returned it.

    Written by :func:`~repowise.core.persistence.crud.issue_links.store_issue_links`,
    from a ``repowise sources sync`` fetch or from links a host fetched itself.
    A ``bug`` or ``incident`` link makes its commit a fix for the defect walk
    (``prior_defects``), the fix events, ``git_commits.is_fix`` and the
    surfaces that read them; ``basis`` says how the commit names the issue.
    """

    __tablename__ = "issue_links"

    repository_id: Mapped[str] = mapped_column(String(32), _repository_fk(), primary_key=True)
    commit_sha: Mapped[str] = mapped_column(String(40), primary_key=True)
    issue_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    #: The registered source name that returned it.
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    #: ``bug``, ``incident``, ``feature``, ``task`` or ``other``.
    issue_type: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    title: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    url: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    basis: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )

    __table_args__ = ({"sqlite_with_rowid": False},)


class ExternalCallSiteRow(Base):
    """One reference into a package (``ingestion.external_calls.ExternalCallSite``).

    Kept beside ``graph_edges``, never in it: the callee is no repo symbol, and
    no graph metric may move. A full graph build replaces the repository's rows;
    a scoped patch replaces the re-resolved files' rows (``crud.external_call_sites``).
    Complete only when ``external_call_sites_stamp`` carries the current version.
    """

    __tablename__ = "external_call_sites"

    repository_id: Mapped[str] = mapped_column(String(32), _repository_fk(), primary_key=True)
    file_path: Mapped[str] = mapped_column(Text, primary_key=True)
    line: Mapped[int] = mapped_column(Integer, primary_key=True)
    caller_symbol_id: Mapped[str] = mapped_column(Text, primary_key=True)
    local_name: Mapped[str] = mapped_column(Text, primary_key=True)
    symbol_path: Mapped[str] = mapped_column(Text, primary_key=True)
    ecosystem: Mapped[str] = mapped_column(String(16), nullable=False)
    module: Mapped[str] = mapped_column(Text, nullable=False)
    package: Mapped[str] = mapped_column(Text, nullable=False)
    external_node: Mapped[str] = mapped_column(Text, nullable=False)
    binding: Mapped[str] = mapped_column(String(16), nullable=False)
    # ``ingestion.external_calls.ExternalRefKind``. Python and JS rows are all calls.
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False, default="call", server_default="call"
    )

    __table_args__ = (
        Index("ix_external_call_sites_repo_package", "repository_id", "package"),
        {"sqlite_with_rowid": False},
    )


class ExternalCallSitesStamp(Base):
    """The ``EXTERNAL_CALL_SITES_VERSION`` a repository's ``external_call_sites`` hold.

    No row, NULL or another version: the table is incomplete, readers answer
    "unknown", and the next update rebuilds the graph in full to refill it.
    """

    __tablename__ = "external_call_sites_stamp"

    repository_id: Mapped[str] = mapped_column(String(32), _repository_fk(), primary_key=True)
    version: Mapped[int | None] = mapped_column(Integer, nullable=True)


class OpenCallsRow(Base):
    """The calls of one file that nothing decided, as its graph node holds them.

    ``version`` and ``packed`` are the record of ``ingestion.open_calls``, which alone
    reads them. A file node without a row was not read: its calls are unknown, not none.
    """

    __tablename__ = "open_calls"

    repository_id: Mapped[str] = mapped_column(String(32), _repository_fk(), primary_key=True)
    file_path: Mapped[str] = mapped_column(Text, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    packed: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)

    __table_args__ = ({"sqlite_with_rowid": False},)


class BuildUnitDep(Base):
    """One in-repo dependency of a build unit on another."""

    __tablename__ = "build_unit_deps"

    repository_id: Mapped[str] = mapped_column(String(32), _repository_fk(), primary_key=True)
    unit_id: Mapped[str] = mapped_column(Text, primary_key=True)
    dep_unit_id: Mapped[str] = mapped_column(Text, primary_key=True)

    __table_args__ = ({"sqlite_with_rowid": False},)


class BuildUnitFile(Base):
    """One indexed file owned by one build unit; a file may have several owners."""

    __tablename__ = "build_unit_files"

    repository_id: Mapped[str] = mapped_column(String(32), _repository_fk(), primary_key=True)
    path: Mapped[str] = mapped_column(Text, primary_key=True)
    unit_id: Mapped[str] = mapped_column(Text, primary_key=True)

    __table_args__ = (
        Index("ix_build_unit_files_repo_unit", "repository_id", "unit_id"),
        {"sqlite_with_rowid": False},
    )


class AnswerCache(Base):
    """Cached LLM-synthesized answers from get_answer.

    Keyed by (repo_id, question_hash). The hash is a versioned digest of the
    normalized question and normalized scope. Answer cache invalidation on index
    change is handled by deleting rows for a repository when its alembic
    head advances (cheap to rebuild).

    Storing payload as a single JSON text column keeps the schema stable
    across get_answer response shape changes.
    """

    __tablename__ = "answer_cache"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    # SHA-256 hex of the versioned normalized question + scope identity.
    question_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # Original (un-normalized) question, kept for human inspection.
    question: Mapped[str] = mapped_column(Text, nullable=False)
    # Full JSON payload from get_answer (answer, citations, confidence,
    # fallback_targets, retrieval).
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    # Provider + model used for the synthesis call (lets us invalidate
    # selectively if a better model is configured later).
    provider_name: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    model_name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )

    __table_args__ = (UniqueConstraint("repository_id", "question_hash", name="uq_answer_cache_q"),)


class KnowledgeGraphLayer(Base):
    __tablename__ = "knowledge_graph_layers"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    layer_id: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    node_ids_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    display_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Curated sub-groups within the layer: [{"id", "name", "nodeIds"}].
    sub_groups_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )

    __table_args__ = (UniqueConstraint("repository_id", "layer_id", name="uq_kg_layer"),)


class KnowledgeGraphTourStep(Base):
    __tablename__ = "knowledge_graph_tour_steps"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    step_order: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    node_ids_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    # Curated, layer-aware tour fields (empty/None for legacy LLM tours).
    target_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    layer_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    depth: Mapped[int | None] = mapped_column(Integer, nullable=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False, default="")
    page_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )

    __table_args__ = (UniqueConstraint("repository_id", "step_order", name="uq_kg_tour_step"),)


class KnowledgeGraphProjectMeta(Base):
    """Project-level curated KG metadata — one row per repository.

    Holds the ranked entry points surfaced by the curation pass so the server
    never has to read workspace files at request time. JSON columns leave room
    for future project-level curated metadata.
    """

    __tablename__ = "kg_project_meta"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    entry_points_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    entry_candidates_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )

    __table_args__ = (UniqueConstraint("repository_id", name="uq_kg_project_meta"),)


class KnowledgeGraphNodeMeta(Base):
    """Per-node curated KG metadata (presentation view only).

    Stores the curated ``type``/``summary``/``tags`` for file nodes so the
    architecture view can prefer them over heuristics after the one-time
    file → DB migration. The AST graph's ``graph_nodes`` rows are untouched.
    """

    __tablename__ = "kg_node_meta"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    node_id: Mapped[str] = mapped_column(Text, nullable=False)
    node_type: Mapped[str] = mapped_column(Text, nullable=False, default="file")
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    tags_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )

    __table_args__ = (UniqueConstraint("repository_id", "node_id", name="uq_kg_node_meta"),)


class PipelineJob(Base):
    """Checkpoint/resume state for one execution of a pipeline phase.

    Inserted at the start of each phase that opts into checkpointing, then
    updated on a fixed cadence with the latest opaque ``cursor`` value
    (interpreted by the phase implementation — typically a file path,
    commit SHA, or batch index). On startup, the orchestrator queries
    rows in state ``running`` / ``pending`` for the active repo and
    offers to resume them.

    The full orchestrator integration is delivered in a follow-up phase;
    this revision introduces the table + ABC so plugin authors can target
    it.
    """

    __tablename__ = "pipeline_jobs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    phase: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    cursor: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now_utc, onupdate=_now_utc
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
