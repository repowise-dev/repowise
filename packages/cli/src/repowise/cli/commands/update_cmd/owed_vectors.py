"""Embed the wiki pages and decisions that earlier runs left without a current vector."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from rich.markup import escape

from repowise.cli.helpers import load_config, load_state, run_async, save_state, warn

if TYPE_CHECKING:
    from repowise.core.persistence.vector_store import EmbedOutcome, NumpyVectorStore
    from repowise.core.persistence.vector_store._base import EmbeddingItem


def embedder_of_run(repo_path: Path, cfg: dict[str, Any], *, index_only: bool) -> str:
    """The embedder an update of this repo uses: a no-spend run takes no inferred one."""
    from repowise.cli.providers import resolve_embedder

    from .deterministic import deterministic_embedder_name

    if index_only:
        return deterministic_embedder_name(cfg, repo_path=repo_path)
    return resolve_embedder(cfg.get("embedder"), repo_path=repo_path)


def settle_member(repo_path: Path, *, index_only: bool, docs_flag: bool | None) -> str | None:
    """:func:`embed_owed_pages` for a workspace member that is up to date; the error, if any."""
    from .mode import _resolve_index_only_mode

    if not _owes(repo_path):
        return None
    no_spend = _resolve_index_only_mode(
        index_only=index_only, docs_flag=docs_flag, state=load_state(repo_path)
    )
    embedder = embedder_of_run(repo_path, load_config(repo_path), index_only=no_spend)
    try:
        outcome = embed_owed_pages(repo_path, embedder)
    except Exception as exc:
        return f"pages an earlier run left out of semantic search were not embedded: {exc}"
    if outcome is None:
        return None
    if outcome.failed:
        return " ".join(outcome.warnings())
    for message in outcome.warnings():
        warn(escape(message))
    return None


def embed_owed_pages(repo_path: Path, embedder_name: str) -> EmbedOutcome | None:
    """Embed what the store owes; ``None`` when nothing is recorded as owed.

    A result without failures marks semantic search available again. Skipped
    while another run writes the index: the next update does it.
    """
    from repowise.cli.providers import build_embedder, build_vector_store
    from repowise.core.update_lock import holding_update_lock

    if embedder_name == "mock" or not _owes(repo_path):
        return None
    with holding_update_lock(repo_path) as locked:
        store = build_vector_store(repo_path, build_embedder(embedder_name, repo_path)) if locked else None
        if store is None:
            return None
        outcome = run_async(_embed_owed(repo_path, store))
        if outcome is not None and not outcome.failed:
            _mark_available(repo_path)
        return outcome


def _owes(repo_path: Path) -> bool:
    """Whether a run recorded a loss: a debt file, or the state an older version left.

    That state only counts over a store with vectors. An empty one was never
    built, and ``repowise reindex`` is what the state names for it.
    """
    from repowise.cli.providers.vector_store import store_holds_vectors
    from repowise.core.persistence.vector_store import DEBT_FILENAME
    from repowise.core.persistence.vector_store.numpy_store import vectors_dir

    store_dir = vectors_dir(repo_path)
    if (store_dir.parent / DEBT_FILENAME).is_file():
        return True
    scope = load_state(repo_path).get("index_scope")
    search = scope.get("search") if isinstance(scope, dict) else None
    return (
        isinstance(search, dict)
        and search.get("semantic") == "unavailable"
        and store_holds_vectors(store_dir)
    )


async def _embed_owed(repo_path: Path, store: NumpyVectorStore) -> EmbedOutcome | None:
    from sqlalchemy import func, select

    from repowise.cli.helpers import repo_index_session
    from repowise.core.persistence.crud import get_pages
    from repowise.core.persistence.models import Page
    from repowise.core.persistence.vector_store import (
        STORED_SNIPPET_CHARS,
        embed_owed,
        owed_page_ids,
    )

    async with repo_index_session(repo_path) as opened:
        if opened is None:
            return None
        session, repository_id = opened
        rows = await session.execute(
            select(Page.id, Page.title, func.substr(Page.content, 1, STORED_SNIPPET_CHARS)).where(
                Page.repository_id == repository_id,
                Page.freshness_status != "tombstone",
                Page.page_type != "document_section",
            )
        )
        openings = {page_id: (title or "", text or "") for page_id, title, text in rows}
        owed = await owed_page_ids(store, openings)
        if not openings or owed is None:
            return None
        pages = await get_pages(session, repository_id, owed) if owed else []
        items = _page_items(repo_path, pages)
        items += await _missing_decisions(session, repository_id, await store.list_page_ids())
    try:
        return await embed_owed(store, items)
    finally:
        await store.close()


def _page_items(repo_path: Path, pages: list[Any]) -> list[EmbeddingItem]:
    from repowise.cli.commands.doctor_cmd._checks.stores import _is_stub_fallback_row
    from repowise.core.exclusion import build_exclude_spec, is_excluded
    from repowise.core.persistence.vector_store import embed_item

    excluded = build_exclude_spec(repo_path)
    items = [
        embed_item(
            page.id,
            title=page.title,
            page_type=page.page_type or "",
            target_path=page.target_path or "",
            summary=page.summary or "",
            content=page.content or "",
            page_metadata=page.metadata_json,
            digest=page.digest or "",
        )
        for page in pages
        # A stub without a vector is how ``init --resume`` knows to write the page.
        if (page.title or "").strip()
        and not _is_stub_fallback_row(page)
        and not is_excluded((page.target_path or "").split("::", 1)[0], excluded)
    ]
    return [item for item in items if item is not None]


async def _missing_decisions(
    session: Any, repository_id: str, stored: set[str]
) -> list[EmbeddingItem]:
    """The decisions a stopped or partly failed reindex left without a vector."""
    from sqlalchemy import select

    from repowise.core.analysis.decision_semantic_match import (
        DECISION_VECTOR_PREFIX,
        decision_vector_item,
    )
    from repowise.core.persistence.models import DecisionRecord

    records = await session.scalars(
        select(DecisionRecord).where(DecisionRecord.repository_id == repository_id)
    )
    items = [
        decision_vector_item(
            record.id,
            title=record.title or "",
            decision=record.decision or "",
            evidence_file=record.evidence_file,
        )
        for record in records
        if f"{DECISION_VECTOR_PREFIX}{record.id}" not in stored
    ]
    return [item for item in items if item is not None]


def _mark_available(repo_path: Path) -> None:
    from repowise.core.index_scope import stamp_index_scope

    state = load_state(repo_path)
    if "index_scope" not in state:
        return
    search = {"semantic": "available", "next_command": None}
    stamp_index_scope(state, load_config(repo_path), search=search)
    save_state(repo_path, state)
