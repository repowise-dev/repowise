"""CRUD operations for the pages domain (repowise persistence layer).

Split out of the former monolithic ``crud.py``; ``crud/__init__.py`` re-exports
every public name, so existing imports are unaffected.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import case, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from ...utc import as_utc
from ..batches import scalars_in
from ..models import (
    GitMetadata,
    GraphNode,
    KnowledgeGraphLayer,
    Page,
    PageVersion,
    Repository,
    _new_uuid,
    _now_utc,
)
from ._shared import _parse_dt, run_sync
from .page_archive import restore_page_marks
from .tombstoned_pages import SEARCH_ONLY_PAGE_TYPE

# ---------------------------------------------------------------------------
# Page CRUD (with versioning)
# ---------------------------------------------------------------------------


def _would_bury_prose(existing: Page | None, metadata: dict | None) -> bool:
    """True when writing this page would replace real prose with a failure stub.

    The generator substitutes a structural stub for a model page whose provider
    call failed (issue #1089) so the page has a row to be found by. That is the
    right answer when nothing was there. It is the wrong one on top of a page a
    model already wrote: one 529 during ``update`` would otherwise cost the user
    the page and file the good version behind a snapshot nobody knows to look
    for.

    Narrow on purpose. A stub landing on a row that is *itself* a stub is not
    prose loss, so it falls through to the normal idempotent path and keeps
    refreshing the fields that say where the page sits.

    Imported lazily to keep persistence independent of generation at module
    load, the same reason :func:`load_prior_pages` defers ``PriorPage``.
    """
    if existing is None or not metadata:
        return False
    from repowise.core.generation.models import STUB_FALLBACK_ERROR
    from repowise.core.providers.llm.template import TEMPLATE_PROVIDER_NAME

    return STUB_FALLBACK_ERROR in metadata and existing.provider_name != TEMPLATE_PROVIDER_NAME


def _apply_page_upsert(
    session: AsyncSession,
    existing: Page | None,
    *,
    keep_existing_prose: bool = False,
    page_id: str,
    repository_id: str,
    page_type: str,
    title: str,
    content: str,
    summary: str,
    digest: str,
    target_path: str,
    source_hash: str,
    content_hash: str,
    model_name: str,
    provider_name: str,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int,
    generation_level: int,
    confidence: float,
    freshness_status: str,
    meta_json: str,
    parent_page_id: str | None,
    display_order: int,
    section_number: str | None,
    structural_key: str | None,
    created_at: datetime,
    updated_at: datetime,
    now: datetime,
    snapshotted: list[str] | None = None,
) -> Page:
    """Apply the insert / version-snapshot / idempotent-touch branch for one
    page against a PRE-RESOLVED ``existing`` row.

    Extracted verbatim from :func:`upsert_page` so the single-page and batch
    callers share one implementation of the version semantics. Does NOT flush:
    the caller owns the flush (one per call for ``upsert_page``, one per batch
    for :func:`upsert_pages_from_generated`). A page that gets a new snapshot
    has its id appended to *snapshotted*, so the caller can trim its history.
    """
    if existing is not None:
        # The page keeps the prose it already has (see
        # :func:`_would_bury_prose`), but it still moved: placement is decided
        # after generation, by a pass that mutates the page objects, and this
        # write is where it lands. Refreshing those fields and nothing else
        # keeps the tree correct without touching what the page says. The
        # failure marker deliberately does not go to ``metadata_json`` — this
        # row has prose, so recording it as a stub would be a lie the stub
        # counters and ``generate`` would both read.
        if keep_existing_prose:
            existing.title = title
            existing.target_path = target_path
            existing.parent_page_id = parent_page_id
            existing.display_order = display_order
            existing.section_number = section_number
            existing.structural_key = structural_key
            return existing
        # Idempotent no-op: content, prompt hash and model all unchanged, so
        # do not bump the version or spawn a PageVersion snapshot; only refresh
        # the cheap derived fields (metadata enrichment lands here).
        #
        # "Cheap derived" means anything describing where a page sits rather
        # than what it says. Those fields come from the repo's structure, not
        # from the page's own bytes, so they can legitimately change while the
        # content hash does not: a renamed page, or one whose siblings moved.
        # A field left out here is frozen at whatever the first run wrote.
        #
        # ``confidence`` belongs here for the same reason ``freshness_status``
        # does: it is decided by *how* the page was written, not by what the
        # page says, so it can move while the bytes do not. A stub renders
        # identically whether the run never asked for prose or asked and lost
        # the call, and its ``source_hash`` is a hash of that render, so both
        # transitions land in this branch with every compared field equal:
        #
        #   * a keyless page written at 0.3 by a version that stamped both
        #     stub kinds alike stays 0.3 forever, on every subsequent run,
        #     because nothing else would ever write the corrected value;
        #   * a provider outage over an existing keyless stub records the
        #     failure in ``metadata_json`` (right below) while leaving the
        #     confidence saying nothing went wrong.
        #
        # The second is the one that matters: the marker and the number would
        # disagree on the same row, and they are meant to be two halves of one
        # statement.
        if (
            existing.content == content
            and existing.source_hash == source_hash
            and existing.model_name == model_name
        ):
            existing.title = title
            existing.summary = summary
            # Git signals and identifiers in the digest move without the prose.
            existing.digest = digest
            existing.target_path = target_path
            existing.freshness_status = freshness_status
            existing.confidence = confidence
            existing.metadata_json = meta_json
            existing.parent_page_id = parent_page_id
            existing.display_order = display_order
            existing.section_number = section_number
            existing.structural_key = structural_key
            # The reuse key describes the *subject*, so it can change while
            # the bytes do not (the same file documented under a new style).
            # Refresh it on the touch path so an unchanged page still picks
            # up the current renderer fingerprint (issue #1089).
            existing.content_hash = content_hash or existing.content_hash
            return existing

        # Archive the current state before overwriting
        snapshot = PageVersion(
            id=_new_uuid(),
            page_id=existing.id,
            repository_id=existing.repository_id,
            version=existing.version,
            page_type=existing.page_type,
            title=existing.title,
            content=existing.content,
            source_hash=existing.source_hash,
            model_name=existing.model_name,
            provider_name=existing.provider_name,
            input_tokens=existing.input_tokens,
            output_tokens=existing.output_tokens,
            confidence=existing.confidence,
            archived_at=now,
        )
        session.add(snapshot)
        if snapshotted is not None:
            snapshotted.append(existing.id)

        # Update Page in place (preserves created_at)
        existing.page_type = page_type
        existing.title = title
        existing.content = content
        existing.summary = summary
        existing.digest = digest
        existing.target_path = target_path
        existing.source_hash = source_hash
        existing.content_hash = content_hash or existing.content_hash
        existing.model_name = model_name
        existing.provider_name = provider_name
        existing.input_tokens = input_tokens
        existing.output_tokens = output_tokens
        existing.cached_tokens = cached_tokens
        existing.generation_level = generation_level
        existing.version = existing.version + 1
        existing.confidence = confidence
        existing.freshness_status = freshness_status
        existing.metadata_json = meta_json
        existing.parent_page_id = parent_page_id
        existing.display_order = display_order
        existing.section_number = section_number
        existing.structural_key = structural_key
        existing.updated_at = updated_at
        return existing

    page = Page(
        id=page_id,
        repository_id=repository_id,
        page_type=page_type,
        title=title,
        content=content,
        summary=summary,
        digest=digest,
        target_path=target_path,
        source_hash=source_hash,
        content_hash=content_hash,
        model_name=model_name,
        provider_name=provider_name,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_tokens=cached_tokens,
        generation_level=generation_level,
        version=1,
        confidence=confidence,
        freshness_status=freshness_status,
        metadata_json=meta_json,
        parent_page_id=parent_page_id,
        display_order=display_order,
        section_number=section_number,
        structural_key=structural_key,
        created_at=created_at,
        updated_at=updated_at,
    )
    session.add(page)
    return page


async def upsert_page(
    session: AsyncSession,
    *,
    page_id: str,
    repository_id: str,
    page_type: str,
    title: str,
    content: str,
    summary: str = "",
    digest: str = "",
    target_path: str,
    source_hash: str,
    content_hash: str = "",
    model_name: str,
    provider_name: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cached_tokens: int = 0,
    generation_level: int = 0,
    confidence: float = 1.0,
    freshness_status: str = "fresh",
    metadata: dict | None = None,
    parent_page_id: str | None = None,
    display_order: int = 0,
    section_number: str | None = None,
    structural_key: str | None = None,
    created_at: datetime | None = None,
    updated_at: datetime | None = None,
) -> Page:
    """Insert or update a wiki page, creating a PageVersion snapshot on update.

    First call  → inserts Page at version=1.
    Subsequent  → archives the current Page as a PageVersion, then updates the
                  Page in-place (version += 1, created_at preserved).

    ``content_hash`` is the cross-run reuse key: a stable digest of the page's
    subject folded with a renderer fingerprint, surviving RAG-context drift
    that invalidates ``source_hash`` on every full run (issue #1089). Empty
    when the caller has no subject digest (pre-key callers keep working).
    """
    now = _now_utc()
    meta_json = json.dumps(metadata or {})

    # A query, not ``get_page``: the session can still hold a row deleted in bulk.
    existing = await session.scalar(
        select(Page).where(Page.repository_id == repository_id, Page.id == page_id)
    )

    snapshotted: list[str] = []
    page = _apply_page_upsert(
        session,
        existing,
        keep_existing_prose=_would_bury_prose(existing, metadata),
        page_id=page_id,
        repository_id=repository_id,
        page_type=page_type,
        title=title,
        content=content,
        summary=summary,
        digest=digest,
        target_path=target_path,
        source_hash=source_hash,
        content_hash=content_hash,
        model_name=model_name,
        provider_name=provider_name,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_tokens=cached_tokens,
        generation_level=generation_level,
        confidence=confidence,
        freshness_status=freshness_status,
        meta_json=meta_json,
        parent_page_id=parent_page_id,
        display_order=display_order,
        section_number=section_number,
        structural_key=structural_key,
        created_at=created_at or now,
        updated_at=updated_at or now,
        now=now,
        snapshotted=snapshotted,
    )
    if existing is None:
        await restore_page_marks(session, repository_id, [page])
    await session.flush()
    await _trim_snapshotted(session, repository_id, snapshotted)
    return page


async def load_prior_pages(
    session: AsyncSession,
    repository_id: str,
    page_ids: list[str] | None = None,
    *,
    include_content: bool = True,
) -> dict[str, Any]:
    """Return a ``page_id → PriorPage`` map for cross-run cache reuse.

    Loads every existing wiki page for the repository so the generator can
    short-circuit the LLM call when the page's subject still matches under
    the same model — keyed on ``content_hash`` when one is stored, else on
    the freshly rendered prompt's ``source_hash``. Returns an empty dict if
    nothing has been generated yet. Rows a model never wrote (``template``
    provider — keyless stubs, or stubs left by failed provider calls) carry
    their ``provider_name`` so the reuse gate can refuse to copy them
    (issue #1089). *page_ids* narrows the read to those pages. Set
    *include_content* to False for revision planning without reading bodies.
    """
    # Import lazily — keeps persistence independent of generation models at
    # module-load time.
    from repowise.core.generation.models import STUB_FALLBACK_ERROR
    from repowise.core.generation.page_generator import PriorPage

    prior: dict[str, Any] = {}
    for row in await get_pages(session, repository_id, page_ids, include_content=include_content):
        try:
            metadata = json.loads(row.metadata_json or "{}")
        except (TypeError, ValueError):
            metadata = {}
        # A failed provider response is unfinished paid work, not a cache hit.
        # Reusing it drops the failure marker when GeneratedPage is rebuilt and
        # can let a resumed upgrade stamp placeholder prose as model-written.
        if STUB_FALLBACK_ERROR in metadata:
            continue
        prior[row.id] = PriorPage(
            source_hash=row.source_hash,
            content_hash=row.content_hash or "",
            model_name=row.model_name,
            content=row.content if include_content else "",
            digest=(row.digest or "") if include_content else "",
            input_tokens=row.input_tokens if include_content else 0,
            output_tokens=row.output_tokens if include_content else 0,
            cached_tokens=row.cached_tokens if include_content else 0,
            metadata=metadata,
            provider_name=row.provider_name,
            freshness_status=row.freshness_status or "",
            summary=(row.summary or "") if include_content else "",
            title=row.title or "",
            updated_at=written.isoformat() if (written := as_utc(row.updated_at)) else "",
        )
    return prior


async def upsert_page_from_generated(
    session: AsyncSession,
    generated_page: object,  # repowise.core.generation.models.GeneratedPage
    repository_id: str,
) -> Page:
    """Convenience wrapper that unpacks a GeneratedPage dataclass.

    This keeps the CRUD layer independent of the generation models at the
    import level while still providing a clean API for callers that have a
    GeneratedPage in hand.
    """
    gp = generated_page  # type alias for brevity
    return await upsert_page(
        session,
        page_id=gp.page_id,  # type: ignore[attr-defined]
        repository_id=repository_id,
        page_type=gp.page_type,  # type: ignore[attr-defined]
        title=gp.title,  # type: ignore[attr-defined]
        content=gp.content,  # type: ignore[attr-defined]
        summary=getattr(gp, "summary", "") or "",
        digest=getattr(gp, "digest", "") or "",
        target_path=gp.target_path,  # type: ignore[attr-defined]
        source_hash=gp.source_hash,  # type: ignore[attr-defined]
        content_hash=getattr(gp, "content_hash", "") or "",
        model_name=gp.model_name,  # type: ignore[attr-defined]
        provider_name=gp.provider_name,  # type: ignore[attr-defined]
        input_tokens=gp.input_tokens,  # type: ignore[attr-defined]
        output_tokens=gp.output_tokens,  # type: ignore[attr-defined]
        cached_tokens=gp.cached_tokens,  # type: ignore[attr-defined]
        generation_level=gp.generation_level,  # type: ignore[attr-defined]
        confidence=gp.confidence,  # type: ignore[attr-defined]
        freshness_status=gp.freshness_status,  # type: ignore[attr-defined]
        metadata=gp.metadata,  # type: ignore[attr-defined]
        parent_page_id=getattr(gp, "parent_page_id", None),
        display_order=getattr(gp, "display_order", 0),
        section_number=getattr(gp, "section_number", None),
        structural_key=getattr(gp, "structural_key", None),
        created_at=_parse_dt(gp.created_at),  # type: ignore[attr-defined]
        updated_at=_parse_dt(gp.updated_at),  # type: ignore[attr-defined]
    )


#: ``wiki.page_versions_keep`` when no config sets it; the registry holds the same.
DEFAULT_PAGE_VERSIONS_KEEP = 10


#: Highest cap the setting accepts; any SQL integer bind holds it.
MAX_PAGE_VERSIONS_KEEP = 100_000


def page_versions_keep(repo_root: Path | str | None) -> int | None:
    """How many earlier versions each page keeps: ``wiki.page_versions_keep``.

    The default when there is no root or the config does not set it. ``None``
    when the config cannot be read or holds a value the setting refuses: a
    user who set a higher cap must not lose history to a typo, so the caller
    trims nothing until the value is fixed.
    """
    if not repo_root:
        return DEFAULT_PAGE_VERSIONS_KEEP
    try:
        from repowise.core.settings.writers import current

        resolved = current(repo_root, "wiki.page_versions_keep")
    except Exception:  # a broken config.yaml must not fail a page write
        return None
    value = resolved.value
    if resolved.problem is not None or isinstance(value, bool) or not isinstance(value, int):
        return None
    if not 1 <= value <= MAX_PAGE_VERSIONS_KEEP:
        return None
    return value


async def prune_page_versions(
    session: AsyncSession,
    repository_id: str,
    keep: int,
    *,
    page_ids: Iterable[str] | None = None,
) -> int:
    """Delete all but the *keep* newest versions of each page; return rows deleted.

    *page_ids* limits the trim to those pages, in chunks that each cost one
    DELETE through the ``page_id`` index. Without it every page of the
    repository is trimmed, which reads its whole history once.
    The live page is a ``wiki_pages`` row and is never touched here.

    Newest is the highest ``version``, then the latest ``archived_at`` (two
    writers racing on one page can snapshot the same version), then the id.
    """
    if keep < 1:
        raise ValueError(f"keep must be at least 1, got {keep}")
    keep = min(keep, MAX_PAGE_VERSIONS_KEEP)
    chunks: list[list[str] | None]
    if page_ids is None:
        chunks = [None]
    else:
        unique = list(dict.fromkeys(page_ids))
        chunks = [
            unique[i : i + _PAGE_SELECT_CHUNK] for i in range(0, len(unique), _PAGE_SELECT_CHUNK)
        ]
    deleted = 0
    for chunk in chunks:
        recency = (
            func.row_number()
            .over(
                partition_by=PageVersion.page_id,
                order_by=(
                    PageVersion.version.desc(),
                    PageVersion.archived_at.desc(),
                    PageVersion.id.desc(),
                ),
            )
            .label("recency")
        )
        ranked = select(PageVersion.id, recency).where(PageVersion.repository_id == repository_id)
        if chunk is not None:
            ranked = ranked.where(PageVersion.page_id.in_(chunk))
        sub = ranked.subquery()
        stmt = delete(PageVersion).where(
            PageVersion.id.in_(select(sub.c.id).where(sub.c.recency > keep))
        )
        # "fetch" drops the deleted rows from the session too, so a snapshot the
        # caller loaded earlier is not flushed or read back after it is gone.
        result = await session.execute(stmt, execution_options={"synchronize_session": "fetch"})
        deleted += result.rowcount or 0
    return deleted


async def _trim_snapshotted(session: AsyncSession, repository_id: str, page_ids: list[str]) -> None:
    """Hold each page that just took a snapshot to its repository's cap."""
    if not page_ids:
        return
    keep = page_versions_keep(
        await session.scalar(select(Repository.local_path).where(Repository.id == repository_id))
    )
    if keep is not None:
        await prune_page_versions(session, repository_id, keep, page_ids=page_ids)


async def page_versions_over_cap(session: AsyncSession, repository_id: str, keep: int) -> bool:
    """Whether any of *repository_id*'s pages holds more than *keep* earlier versions.

    Counts through the ``(repository_id, page_id)`` index alone, so it costs
    milliseconds where a trim of the whole table costs seconds, and another
    repository's history in a shared store never sets it off.
    """
    over = (
        select(PageVersion.page_id)
        .where(PageVersion.repository_id == repository_id)
        .group_by(PageVersion.page_id)
        .having(func.count() > keep)
        .limit(1)
    )
    return (await session.execute(over)).first() is not None


# Chunk the id SELECT to stay under SQLite's host-parameter limit (same reason
# as ``persist._PRUNE_CHUNK``).
_PAGE_SELECT_CHUNK = 500


async def upsert_pages_from_generated(
    session: AsyncSession,
    generated_pages: list,  # list[GeneratedPage]
    repository_id: str,
) -> list[Page]:
    """Batch equivalent of looping :func:`upsert_page_from_generated`.

    The end-of-run generation persist re-upserts every page. The per-page
    durability sink already wrote them once during generation; this pass
    exists to flush the post-generation metadata enrichment (related-pages /
    interlinking mutate ``page.metadata`` in place after the sink ran), which
    lands through the idempotent-touch branch. Doing that one page at a time
    is an N+1: a SELECT + flush each, i.e. one round-trip per page on a remote
    DB. This resolves every existing row in one (chunked) SELECT and flushes
    once, preserving :func:`upsert_page`'s exact semantics via the shared
    :func:`_apply_page_upsert` (version snapshot on content change, no-op touch
    on metadata-only change, insert on new).

    It flushes once at the end, so an interrupt mid-batch persists nothing of
    the batch. A streaming sink that commits per page must keep calling
    :func:`upsert_page_from_generated`; one that commits per batch (init's
    incremental sink) can call this.

    Assumes ``generated_pages`` carries no duplicate ``page_id`` (true by
    construction: ids are deterministic, one page per target). Returns the rows
    in id order.
    """
    # Rows are inserted in this order. One order for every run, so two writing
    # the same pages at once wait for each other instead of deadlocking.
    pages = sorted(generated_pages, key=lambda gp: gp.page_id)
    if not pages:
        return []

    # page_id (== Page.id) is unique per page within the run and each row is
    # resolved independently, so one SELECT is equivalent to the per-page
    # loop's fresh SELECT-per-page.
    ids = [gp.page_id for gp in pages]
    existing_by_id = {row.id: row for row in await get_pages(session, repository_id, ids)}

    now = _now_utc()
    out: list[Page] = []
    snapshotted: list[str] = []
    for gp in pages:
        out.append(
            _apply_page_upsert(
                session,
                existing_by_id.get(gp.page_id),
                keep_existing_prose=_would_bury_prose(existing_by_id.get(gp.page_id), gp.metadata),
                page_id=gp.page_id,
                repository_id=repository_id,
                page_type=gp.page_type,
                title=gp.title,
                content=gp.content,
                summary=getattr(gp, "summary", "") or "",
                digest=getattr(gp, "digest", "") or "",
                target_path=gp.target_path,
                source_hash=gp.source_hash,
                content_hash=getattr(gp, "content_hash", "") or "",
                model_name=gp.model_name,
                provider_name=gp.provider_name,
                input_tokens=gp.input_tokens,
                output_tokens=gp.output_tokens,
                cached_tokens=gp.cached_tokens,
                generation_level=gp.generation_level,
                confidence=gp.confidence,
                freshness_status=gp.freshness_status,
                meta_json=json.dumps(gp.metadata or {}),
                parent_page_id=getattr(gp, "parent_page_id", None),
                display_order=getattr(gp, "display_order", 0),
                section_number=getattr(gp, "section_number", None),
                structural_key=getattr(gp, "structural_key", None),
                created_at=_parse_dt(gp.created_at) or now,
                updated_at=_parse_dt(gp.updated_at) or now,
                now=now,
                snapshotted=snapshotted,
            )
        )
    await restore_page_marks(
        session, repository_id, [page for page in out if page.id not in existing_by_id]
    )
    await session.flush()
    await _trim_snapshotted(session, repository_id, snapshotted)
    return out


async def backfill_related_pages(
    session: AsyncSession,
    repository_id: str,
    *,
    import_edges: list[tuple[str, str]] | None = None,
    pagerank: dict[str, float] | None = None,
) -> int:
    """Recompute ``metadata['related_pages']`` and ``['backlinks']`` of every persisted page.

    LLM-free, so an init runs it once its document sections are written, and
    every update flavor (docs, index-only, workspace) can heal
    pages generated before related-pages shipped — or drifted by new
    imports — without a regeneration run.

    Pages this run generated are read again too: they were linked before the
    document sections were written, and from a selection of changed files,
    which does not know the modules, and only with the links of the run's own pages.

    Co-change partners are the stored ones of every file, which the caller has
    written for the files it re-indexed.

    Returns the number of rows whose metadata changed.
    """
    # Import lazily — keeps persistence independent of generation models at
    # module-load time (same pattern as load_prior_pages above).
    from types import SimpleNamespace

    from repowise.core.generation.interlinking import attach_backlinks
    from repowise.core.generation.related_pages import attach_related_pages

    # Five columns, not whole ORM rows. The recompute reads nothing but the
    # id, type, title, target path and metadata, while ``select(Page)`` also
    # drags every page's rendered ``content`` across the wire — megabytes on a
    # repo of any size, for a metadata field. The whole live page set is still
    # read: ``attach_related_pages`` resolves neighbours against the page set it
    # is handed, so narrowing the *rows* (to the affected pages and one hop)
    # rather than the *columns* would silently resolve fewer neighbours and
    # need a periodic full pass to heal itself. Narrowing columns costs nothing
    # in accuracy.
    result = await session.execute(
        select(
            Page.id,
            Page.page_type,
            Page.title,
            Page.target_path,
            Page.metadata_json,
        ).where(
            Page.repository_id == repository_id,
            Page.freshness_status != "tombstone",
        )
    )
    rows = result.all()
    if not rows:
        return 0
    partners = await session.execute(
        select(GitMetadata.file_path, GitMetadata.co_change_partners_json).where(
            GitMetadata.repository_id == repository_id
        )
    )

    shims = []
    prior_related: list[Any] = []
    prior_backlinks: list[Any] = []
    for row in rows:
        try:
            meta = json.loads(row.metadata_json or "{}")
        except ValueError:
            meta = {}
        prior_related.append(meta.get("related_pages"))
        prior_backlinks.append(meta.get("backlinks") or [])
        shims.append(
            SimpleNamespace(
                page_id=row.id,
                page_type=row.page_type,
                title=row.title,
                target_path=row.target_path,
                metadata=meta,
            )
        )

    members, apart = await _module_files(session, repository_id, shims)

    attach_related_pages(
        # A link to a document opens its first section, so sections go in document order.
        sorted(shims, key=lambda s: s.metadata.get("start_line") or 0),  # type: ignore[arg-type]  # duck-typed GeneratedPage view
        import_edges=import_edges,
        git_meta_map={path: {"co_change_partners_json": found} for path, found in partners},
        pagerank=pagerank,
        members=members,
        apart=apart,
    )

    # A document section is the repository's own text, which has no wiki links.
    attach_backlinks([s for s in shims if s.page_type != "document_section"])

    updates: dict[str, str] = {}
    for shim, related, backlinks in zip(shims, prior_related, prior_backlinks, strict=True):
        moved = (
            shim.metadata.get("related_pages") != related
            or (shim.metadata.get("backlinks") or []) != backlinks
        )
        if moved:
            updates[shim.page_id] = json.dumps(shim.metadata)

    # ORM rows are hydrated only for the pages whose metadata actually moved,
    # which on a steady-state update is usually none of them.
    changed = 0
    ids = list(updates)
    for i in range(0, len(ids), _PAGE_SELECT_CHUNK):
        batch = ids[i : i + _PAGE_SELECT_CHUNK]
        page_rows = (
            (
                await session.execute(
                    select(Page).where(Page.repository_id == repository_id, Page.id.in_(batch))
                )
            )
            .scalars()
            .all()
        )
        for page in page_rows:
            page.metadata_json = updates[page.id]
            changed += 1
    if changed:
        await session.flush()
    return changed


async def _module_files(
    session: AsyncSession, repository_id: str, pages: list[Any]
) -> tuple[dict[str, list[str]], list[list[str]]]:
    """The files of each module page, and the modules of files that none lists."""
    from repowise.core.generation.page_generator.helpers import is_infra_path
    from repowise.core.generation.related_pages import module_members, place_unlisted_files
    from repowise.core.generation.selection.selector import without_support_files
    from repowise.core.ingestion.languages.registry import REGISTRY
    from repowise.core.ingestion.package_roots import package_roots_from_paths

    members = module_members(pages)
    listed = set().union(*members.values())
    documented = listed.union(p.target_path for p in pages if p.page_type == "file_page")
    if documented == listed:
        return members, []
    nodes = (
        await session.execute(
            select(GraphNode.node_id, GraphNode.language, GraphNode.is_test).where(
                GraphNode.repository_id == repository_id, GraphNode.node_type == "file"
            )
        )
    ).all()
    # The files the selection groups. The graph does not say which are API contracts;
    # each of those has its own page.
    contracts = {p.target_path for p in pages if p.page_type == "api_contract"}
    code_languages = REGISTRY.code_languages()
    indexed = {path for path, _, _ in nodes}
    production = [
        path
        for path, language, is_test in nodes
        if language in code_languages
        and not is_test
        and path not in contracts
        and not is_infra_path(path, language, is_test=is_test)
    ]
    layers = await session.execute(
        select(KnowledgeGraphLayer.layer_id, KnowledgeGraphLayer.node_ids_json).where(
            KnowledgeGraphLayer.repository_id == repository_id
        )
    )
    layer_of_file: dict[str, str] = {}
    for layer_id, node_ids in layers:
        for node_id in json.loads(node_ids or "[]"):
            layer_of_file.setdefault(node_id.removeprefix("file:"), layer_id)
    # A file that neither a module nor a page of its own documents is a near clone the
    # selection dropped. Ceiling: a new file without a page (a pure re-export) reads as
    # one too; the store does not tell them apart.
    return place_unlisted_files(
        members,
        documented.intersection(without_support_files(production, indexed)),
        layer_of_file=layer_of_file,
        package_roots=package_roots_from_paths(indexed),
    )


async def get_page(session: AsyncSession, repository_id: str, page_id: str) -> Page | None:
    """Return *repository_id*'s page with this id, or None."""
    return await session.get(Page, (repository_id, page_id))


async def get_pages(
    session: AsyncSession,
    repository_id: str,
    page_ids: Iterable[str] | None,
    *,
    include_content: bool = True,
) -> list[Page]:
    """*repository_id*'s pages among *page_ids*, in no set order; every one for ``None``.

    *include_content* False reads only the columns revision planning compares.
    """
    query = select(Page).where(Page.repository_id == repository_id)
    if not include_content:
        query = query.options(
            load_only(
                Page.id,
                Page.source_hash,
                Page.content_hash,
                Page.model_name,
                Page.metadata_json,
                Page.provider_name,
                Page.freshness_status,
                Page.title,
                Page.updated_at,
            )
        )
    return await scalars_in(session, query, Page.id, page_ids)


async def page_owners(session: AsyncSession, page_id: str) -> list[str]:
    """The ids of the repositories that hold a page with this id.

    Only for a caller given a page id and no repository, such as an HTTP route
    on an old link. Everything else knows its repository and calls :func:`get_page`.
    """
    result = await session.execute(
        select(Page.repository_id).where(Page.id == page_id).order_by(Page.repository_id)
    )
    return list(result.scalars().all())


async def page_keys_of_type(session: AsyncSession, page_type: str) -> list[tuple[str, str]]:
    """The ``(repository_id, id)`` of every page of *page_type*, for a caller as in
    :func:`page_owners`."""
    result = await session.execute(
        select(Page.repository_id, Page.id)
        .where(Page.page_type == page_type)
        .order_by(Page.repository_id, Page.id)
    )
    return [(repository_id, page_id) for repository_id, page_id in result]


async def set_page_pinned(
    session: AsyncSession, repository_id: str, page_id: str, pinned: bool
) -> Page | None:
    """Set the user-requested pin on a page (issue #812).

    A pinned page is regenerated on every reindex regardless of the normal
    selection heuristic, so the doc a user asked for keeps following the
    code instead of silently disappearing again. Returns None when the
    repository has no such page.
    """
    page = await get_page(session, repository_id, page_id)
    if page is None:
        return None
    page.pinned = pinned
    await session.flush()
    return page


@dataclass(frozen=True)
class PageListing:
    """Which pages a listing returns, and in what order and window."""

    page_type: str | None = None
    has_prose: bool | None = None
    include_tombstones: bool = True
    limit: int = 100
    offset: int = 0
    sort_by: str = "updated_at"
    order: str = "desc"


async def list_pages(
    session: AsyncSession,
    repository_id: str,
    *,
    page_type: str | None = None,
    has_prose: bool | None = None,
    include_tombstones: bool = True,
    limit: int = 100,
    offset: int = 0,
    sort_by: str = "updated_at",
    order: str = "desc",
) -> list[Page]:
    """Return pages for a repository, optionally filtered by page_type.

    ``has_prose`` filters on whether a model has written a page's prose, which is
    only a meaningful question for the model-written page types (the concept tree
    and onboarding); every other type renders from structure and never has prose.
    So the filter is scoped to those types: ``has_prose=True`` returns the ones a
    model has written, ``has_prose=False`` the ones still stubs, and ``None``
    (default) returns every page of every type. A stub is a model-written type
    still stamped ``provider_name='template'``.

    ``include_tombstones`` defaults to True to preserve the raw row set for
    callers that reconcile against deleted files. Pass ``False`` for a
    reader-facing count or listing, where a tombstoned page (its file is gone)
    should not be shown or counted.
    """
    listing = PageListing(
        page_type=page_type,
        has_prose=has_prose,
        include_tombstones=include_tombstones,
        limit=limit,
        offset=offset,
        sort_by=sort_by,
        order=order,
    )
    q = _filter_page_listing(select(Page), repository_id, listing)
    result = await session.execute(q)
    return list(result.scalars().all())


# The columns a page listing sends, without the two heavy ones.
_SUMMARY_COLUMNS = (
    Page.id,
    Page.repository_id,
    Page.page_type,
    Page.title,
    Page.target_path,
    Page.source_hash,
    Page.model_name,
    Page.provider_name,
    Page.input_tokens,
    Page.output_tokens,
    Page.cached_tokens,
    Page.generation_level,
    Page.version,
    Page.confidence,
    Page.freshness_status,
    Page.human_notes,
    Page.parent_page_id,
    Page.display_order,
    Page.section_number,
    Page.structural_key,
    Page.created_at,
    Page.updated_at,
)
# The metadata keys a summary row promotes; only blobs that mention one are read.
SUMMARY_METADATA_KEYS = ("layer_id", "is_chapter", "nav_title")


async def list_outline_labels(session: AsyncSession, repository_id: str) -> list[Any]:
    """Every outline page's id, parent and navigation label, for naming rows in place.

    The outline is the overview, onboarding, module and walkthrough pages: a
    few hundred rows at most, read with their metadata only where it names a
    chosen label.
    """
    from types import SimpleNamespace

    from repowise.core.generation.nav_titles import NAV_TITLE_KEY, page_nav_title

    rows = await session.execute(
        select(
            Page.id,
            Page.parent_page_id,
            Page.page_type,
            Page.title,
            case((Page.metadata_json.contains(NAV_TITLE_KEY), Page.metadata_json), else_=None),
        ).where(
            Page.repository_id == repository_id,
            Page.page_type.in_(("repo_overview", "onboarding", "module_page", "flow_page")),
            Page.freshness_status != "tombstone",
        )
    )
    return [
        SimpleNamespace(
            id=pid,
            parent_page_id=parent,
            nav_title=page_nav_title(page_type, title or "", meta),
        )
        for pid, parent, page_type, title, meta in rows.tuples().all()
    ]


async def list_page_summaries(
    session: AsyncSession, repository_id: str, listing: PageListing
) -> list[Any]:
    """:func:`list_pages` as column rows, without ``content``.

    Each row carries ``content_chars`` (the body's length, counted by the
    database) and ``metadata_json`` only when the blob holds a key in
    :data:`SUMMARY_METADATA_KEYS`, else ``None``. No ORM entities are built:
    on an 8.8k-page wiki loading full pages to drop their bodies cost
    seconds per listing.
    """
    # The window is picked over ids first: sorting the full rows would carry
    # every page's length and metadata blob through the sort on every trip.
    window = _filter_page_listing(select(Page.id), repository_id, listing)
    mentions_key = or_(*(Page.metadata_json.contains(k) for k in SUMMARY_METADATA_KEYS))
    q = (
        select(
            *_SUMMARY_COLUMNS,
            func.length(Page.content).label("content_chars"),
            case((mentions_key, Page.metadata_json), else_=None).label("metadata_json"),
        )
        .where(Page.repository_id == repository_id, Page.id.in_(window.scalar_subquery()))
        .order_by(*_listing_order(listing.sort_by, listing.order))
    )
    return list((await session.execute(q)).all())


def _filter_page_listing(q: Any, repository_id: str, listing: PageListing) -> Any:
    """The filters, order and window shared by both page listings."""
    q = q.where(Page.repository_id == repository_id)
    if listing.page_type is not None:
        q = q.where(Page.page_type == listing.page_type)
    else:
        # Section rows exist for search; the Docs tree and listings never show them.
        q = q.where(Page.page_type != SEARCH_ONLY_PAGE_TYPE)
    if not listing.include_tombstones:
        q = q.where(Page.freshness_status != "tombstone")
    if listing.has_prose is not None:
        from repowise.core.generation.models import MODEL_WRITTEN_PAGE_TYPES

        q = q.where(Page.page_type.in_(sorted(MODEL_WRITTEN_PAGE_TYPES)))
        if listing.has_prose:
            q = q.where(Page.provider_name != "template")
        else:
            q = q.where(Page.provider_name == "template")
    order = _listing_order(listing.sort_by, listing.order)
    return q.order_by(*order).limit(listing.limit).offset(listing.offset)


def _listing_order(sort_by: str, order: str) -> tuple[Any, Any]:
    """The listing's sort, with the id breaking ties so pages never overlap."""
    sort_col = {
        "updated_at": Page.updated_at,
        "confidence": Page.confidence,
        "created_at": Page.created_at,
    }.get(sort_by, Page.updated_at)
    return (sort_col.asc() if order == "asc" else sort_col.desc(), Page.id.asc())


async def get_page_versions(
    session: AsyncSession,
    repository_id: str,
    page_id: str,
    *,
    limit: int = 50,
) -> list[PageVersion]:
    """Return historical versions of a page, newest first."""
    result = await session.execute(
        select(PageVersion)
        .where(PageVersion.repository_id == repository_id, PageVersion.page_id == page_id)
        .order_by(
            PageVersion.version.desc(),
            PageVersion.archived_at.desc(),
            PageVersion.id.desc(),
        )
        .limit(limit)
    )
    return list(result.scalars().all())


async def get_stale_pages(
    session: AsyncSession,
    repository_id: str,
) -> list[Page]:
    """Return pages with freshness_status in ('stale', 'expired')."""
    result = await session.execute(
        select(Page).where(
            Page.repository_id == repository_id,
            Page.freshness_status.in_(["stale", "expired"]),
        )
    )
    return list(result.scalars().all())


#: Page types a scoped ``update`` can re-render for one file. Every other
#: Page types the changed-file renderer can refresh from one file path. Whole-
#: repository deterministic targets are handled separately below by exact id.
_FILE_SCOPED_PAGE_TYPES = frozenset({"file_page", "symbol_spotlight"})

# Model-written whole-repository pages an update re-renders only while they are
# still the keyless rendering: refreshing one costs no tokens and writes over
# no prose. Once a model has written one it waits for ``generate --stale``,
# like every other page a model writes.
_UPDATE_WIDE_STUB_PAGE_TYPES = frozenset({"flow_page"})


async def get_stale_update_targets(
    session: AsyncSession,
    repository_id: str,
) -> tuple[list[str], set[str]]:
    """Return the stale pages an ordinary update can heal without a model.

    The first item contains file paths for the existing file-scoped renderer.
    The second contains exact ids for deterministic whole-repository pages,
    which must be rendered from the complete parsed/graph view.  Returning both
    from one query keeps the up-to-date fast path to a single store read.
    """
    from repowise.core.generation.models import MODEL_FREE_PAGE_TYPES, is_model_free

    # Metadata only where it decides: a file page's is the bulk of the row.
    model_free_meta = case(
        (Page.page_type.in_(MODEL_FREE_PAGE_TYPES), Page.metadata_json), else_=None
    )
    result = await session.execute(
        select(
            Page.id, Page.page_type, Page.target_path, Page.provider_name, model_free_meta
        ).where(
            Page.repository_id == repository_id,
            Page.page_type.in_(
                sorted(
                    _FILE_SCOPED_PAGE_TYPES | _UPDATE_WIDE_STUB_PAGE_TYPES | MODEL_FREE_PAGE_TYPES
                )
            ),
            Page.freshness_status.in_(["stale", "expired"]),
        )
    )
    stale_paths: list[str] = []
    deterministic_ids: set[str] = set()
    for page_id, page_type, target_path, provider_name, metadata_json in result:
        if page_type in MODEL_FREE_PAGE_TYPES:
            if is_model_free(metadata_json):
                deterministic_ids.add(page_id)
            continue
        if page_type in _UPDATE_WIDE_STUB_PAGE_TYPES:
            if provider_name == "template":
                deterministic_ids.add(page_id)
            continue
        file_path = (target_path or "").split("::", 1)[0]
        if file_path:
            stale_paths.append(file_path)
    return list(dict.fromkeys(stale_paths)), deterministic_ids


async def get_stale_structural_file_paths(
    session: AsyncSession,
    repository_id: str,
) -> list[str]:
    """File paths whose file-scoped pages are marked ``stale`` or ``expired``.

    Covers ``file_page`` rows (``target_path`` is the file) and
    ``symbol_spotlight`` rows (``target_path`` is ``<file>::<symbol>``), which
    are the two page kinds a scoped ``update`` re-renders for a file. The
    caller feeds these paths into the same regeneration list the renderer
    staleness path uses, so an already-stale page is reconciled even when HEAD
    has not moved.
    """
    stale_paths, _ = await get_stale_update_targets(session, repository_id)
    return stale_paths


def load_stale_structural_file_paths(repo_path: Any) -> list[str]:
    """Sync entry point for :func:`_load_stale_structural_file_paths_async`."""
    from pathlib import Path

    return run_sync(lambda: _load_stale_structural_file_paths_async(Path(repo_path)))


def load_stale_update_targets(repo_path: Any) -> tuple[list[str], set[str]]:
    """Sync entry point returning both file paths and whole-repo page ids."""
    from pathlib import Path

    return run_sync(lambda: _load_stale_update_targets_async(Path(repo_path)))


async def _load_stale_structural_file_paths_async(repo_path: Any) -> list[str]:
    """Load the stale file-scoped page paths for *repo_path* from its store.

    Returns ``[]`` when no store is reachable: no configured database URL and
    no local ``wiki.db``. A store that is reachable but fails to answer raises,
    because reading that as "nothing is stale" would silently retire the
    reconciliation this exists for.
    """
    from pathlib import Path

    import structlog

    from ..database import (
        create_engine,
        create_session_factory,
        get_configured_db_url,
        get_repo_db_path,
        get_session,
        resolve_db_url,
    )
    from .repository import get_repository_by_path

    logger = structlog.get_logger(__name__)
    path_obj = Path(repo_path)

    if get_configured_db_url() is None and not get_repo_db_path(path_obj).exists():
        return []

    url = resolve_db_url(path_obj)
    engine = create_engine(url)
    try:
        sf = create_session_factory(engine)
        async with get_session(sf) as session:
            repo = await get_repository_by_path(session, str(path_obj))
            if repo is None:
                return []
            return await get_stale_structural_file_paths(session, repo.id)
    except Exception as exc:
        logger.warning("load_stale_structural_file_paths_failed", error=str(exc))
        raise
    finally:
        await engine.dispose()


async def _load_stale_update_targets_async(repo_path: Any) -> tuple[list[str], set[str]]:
    """Load all no-model stale targets for an ordinary update."""
    from pathlib import Path

    import structlog

    from ..database import (
        create_engine,
        create_session_factory,
        get_configured_db_url,
        get_repo_db_path,
        get_session,
        resolve_db_url,
    )
    from .repository import get_repository_by_path

    logger = structlog.get_logger(__name__)
    path_obj = Path(repo_path)

    if get_configured_db_url() is None and not get_repo_db_path(path_obj).exists():
        return [], set()

    engine = create_engine(resolve_db_url(path_obj))
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(path_obj))
            if repo is None:
                return [], set()
            return await get_stale_update_targets(session, repo.id)
    except Exception as exc:
        logger.warning("load_stale_update_targets_failed", error=str(exc))
        raise
    finally:
        await engine.dispose()


async def get_stale_file_page_ages(
    session: AsyncSession,
    repository_id: str,
) -> dict[str, float]:
    """``{file_path: staleness_age_seconds}`` for stale/expired file pages.

    The cascade-budget ordering in
    :meth:`~repowise.core.ingestion.change_detector.ChangeDetector.get_affected_pages`
    consumes this so a constrained regeneration run bubbles the *oldest* stale
    pages to the top rather than reordering purely by importance (issues #847 /
    #851). Staleness age is measured from ``updated_at`` — the last time the
    page was regenerated — so the page whose prose lagged the code longest
    carries the largest value.

    Only ``file_page`` rows are returned: the cascade reaches file paths, and
    the module / SCC / repo-wide containers are derived from the selected files
    rather than selected themselves. Returns an empty dict when nothing is
    stale (or the repository has no file pages), which keeps the pure-importance
    ordering.
    """
    result = await session.execute(
        select(Page.id, Page.target_path, Page.updated_at).where(
            Page.repository_id == repository_id,
            Page.page_type == "file_page",
            Page.freshness_status.in_(["stale", "expired"]),
        )
    )
    now = datetime.now(UTC)
    ages: dict[str, float] = {}
    for _pid, target_path, updated_at in result:
        if not target_path:
            continue
        if updated_at is None:
            ages[target_path] = float("inf")
            continue
        dt = updated_at
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        ages[target_path] = max(0.0, (now - dt).total_seconds())
    return ages
