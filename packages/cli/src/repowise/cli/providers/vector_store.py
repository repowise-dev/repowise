"""Vector-store construction shared across CLI commands."""

from __future__ import annotations

from pathlib import Path
from typing import Any


async def recover_pending_decision_vectors(repo_path: Path, store: Any = None) -> None:
    """Settle interrupted decision writes while the caller holds the update lock."""
    from repowise.core.persistence.decision_id_migration import (
        DecisionVectorRecoveryError,
        recover_decision_vector_undo,
    )
    from repowise.core.persistence.vector_store.numpy_store import (
        NumpyVectorStore,
        has_pending_decision_rekey,
        vectors_dir,
    )

    if store is None:
        store_dir = vectors_dir(repo_path)
        if not has_pending_decision_rekey(store_dir):
            return
        from repowise.core.providers.embedding.base import MockEmbedder

        store = NumpyVectorStore(store_dir, MockEmbedder())
        try:
            await recover_pending_decision_vectors(repo_path, store)
        finally:
            await store.close()
        return

    if not isinstance(store, NumpyVectorStore) or not store.decision_rekey_pending():
        return

    from repowise.cli.helpers import repo_index_session

    async with repo_index_session(repo_path) as opened:
        if opened is None:
            raise DecisionVectorRecoveryError(
                "Cannot find the repository for the pending decision rekey"
            )
        session, repository_id = opened
        await recover_decision_vector_undo(session, repository_id, store)


async def prune_orphaned_vectors(repo_path: Path) -> int:
    """Delete vector ids that have no live page or decision row for this repository.

    Counterpart to ``FullTextSearch.prune_orphans`` for the vector store, run
    under the update lock so residue from interrupted deletes or older versions
    heals on ``repowise update`` without waiting for ``doctor --repair``.

    Preserves ids another repository owns in a shared store (#6748), canonical
    and retained rekeyed decision vectors, and missing vectors. Refuses to run
    while a decision rekey undo journal is pending, and never embeds anything.
    """
    from sqlalchemy import select

    from repowise.cli.commands.doctor_cmd._checks.stores import (
        _decision_vector_ids,
        _other_repository_ids,
    )
    from repowise.cli.helpers import repo_index_session
    from repowise.core.analysis.decisions.semantic_match import DECISION_VECTOR_PREFIX
    from repowise.core.persistence.database import has_db_store
    from repowise.core.persistence.models import (
        REKEYED_REASON,
        DecisionAlias,
        DecisionRecord,
        Page,
    )
    from repowise.core.persistence.vector_store.numpy_store import (
        NumpyVectorStore,
        has_pending_decision_rekey,
        vectors_dir,
    )
    from repowise.core.providers.embedding.base import MockEmbedder

    root = Path(repo_path)
    store_dir = vectors_dir(root)
    if not has_db_store(root) or not store_holds_vectors(store_dir):
        return 0
    if has_pending_decision_rekey(store_dir):
        return 0

    store = NumpyVectorStore(store_dir, embedder=MockEmbedder())
    try:
        await store.open()
        vs_ids = await store.list_page_ids()
        if not vs_ids:
            return 0

        async with repo_index_session(root) as opened:
            if opened is None:
                return 0
            session, repository_id = opened
            live_pages = set(
                (
                    await session.scalars(
                        select(Page.id).where(
                            Page.repository_id == repository_id,
                            Page.freshness_status != "tombstone",
                        )
                    )
                ).all()
            )
            decision_ids = await _decision_vector_ids(session, repository_id)
            other_repo_ids = await _other_repository_ids(session, repository_id)
            other_canonical = select(DecisionRecord.id).where(
                DecisionRecord.repository_id != repository_id
            )
            other_retained = (
                select(DecisionAlias.alias_id)
                .join(DecisionRecord, DecisionRecord.id == DecisionAlias.decision_id)
                .where(
                    DecisionAlias.repository_id != repository_id,
                    DecisionAlias.reason == REKEYED_REASON,
                    DecisionRecord.repository_id != repository_id,
                )
            )
            other_decision_ids = {
                f"{DECISION_VECTOR_PREFIX}{key}"
                for key in await session.scalars(other_canonical.union(other_retained))
            }

        orphans = sorted(vs_ids - live_pages - decision_ids - other_repo_ids - other_decision_ids)
        if not orphans or store.decision_rekey_pending():
            return 0
        # Pure delete commit: never invokes the embedder and preserves dim/embedder metadata.
        await store.delete_many(orphans)
        return len(orphans)
    finally:
        await store.close()


def store_holds_vectors(store_dir: Path) -> bool:
    """Whether the store at *store_dir* holds vectors. A LanceDB one from before 0.63 does not."""
    from repowise.core.persistence.vector_store.numpy_store import read_vector_manifest

    manifest = read_vector_manifest(store_dir)
    return manifest is not None and bool(manifest.get("segments"))


#: Stores whose "run repowise reindex" notice this process already printed.
_LEGACY_NOTICE_SHOWN: set[Path] = set()


def legacy_store_notice(store_dir: Path) -> str | None:
    """The one notice for an index whose only vectors are in a pre-0.63 LanceDB store."""
    from repowise.core.persistence.vector_store.numpy_store import (
        LEGACY_STORE_MESSAGE,
        legacy_store_needs_reindex,
    )

    if not legacy_store_needs_reindex(store_dir):
        return None
    return (
        f"Semantic search is off: {LEGACY_STORE_MESSAGE}. Run repowise reindex to "
        "rebuild it (embedding calls only, no LLM). Full-text search still works."
    )


def existing_vector_dim(store_dir: Path) -> int | None:
    """Return the width of the vectors already stored at *store_dir*.

    The store records what built it, which makes this the one embedder fact
    that cannot drift from reality. ``None`` means "could not establish" (no
    store, or a store with no vectors yet) and every caller treats that as
    "do not act", never as a difference. Read from the store's manifest, so
    it never imports numpy.

    A keyless run writes no store, only a marker (see
    :func:`build_vector_store`). No vectors plus that marker answers the
    mock's width, which is what a keyless run's store used to hold. "No
    vectors" rather than "no directory": a real-embedder run that failed
    before its first write must still re-embed on the next run.
    """
    from repowise.core.persistence.vector_store.numpy_store import (
        keyless_store_marked,
        read_recorded_vector_dim,
        read_vector_manifest,
    )

    if not store_holds_vectors(store_dir) and keyless_store_marked(store_dir):
        from repowise.core.providers.embedding.base import MockEmbedder

        return MockEmbedder.dimensions
    if read_vector_manifest(store_dir) is None:
        from repowise.core.persistence.vector_store.numpy_store import legacy_recorded_dim

        return legacy_recorded_dim(store_dir)
    return read_recorded_vector_dim(store_dir)


def semantic_search_status(embedder: str | None, embed_failed_pages: int, store: Any = None) -> str:
    """Whether a run left semantic search usable: ``available`` or not.

    Read from what the run did, not only from the embedder's name: a real
    embedder whose vector writes failed leaves the same empty index the mock
    does, and calling it available hid exactly that. Likewise a named embedder
    that could not be built: the run's *store* then embedded keyless vectors.
    """
    from repowise.core.providers.embedding import store_has_semantic_vectors

    if not embedder or embedder == "mock" or embed_failed_pages:
        return "unavailable"
    if store is not None and not store_has_semantic_vectors(store):
        return "unavailable"
    return "available"


def embed_failure_message(embedder: str | None, embed_failed_pages: int) -> str | None:
    """The error a run exits with when a real embedder failed to write.

    ``None`` for the mock: its vectors were never semantic, so losing them
    changes nothing a reader relies on.
    """
    if not embed_failed_pages or not embedder or embedder == "mock":
        return None
    return (
        f"Embedding failed for {embed_failed_pages} page(s), so semantic search is "
        "unavailable (full-text search still works). Fix the cause in the warning "
        "above, then run: repowise reindex."
    )


def truncated_embed_warning(count: int) -> str | None:
    """One-line warning when embedding inputs exceeded ``EMBED_TEXT_MAX_CHARS``."""
    if count <= 0:
        return None
    from repowise.core.persistence.vector_store import EMBED_TEXT_MAX_CHARS

    if count == 1:
        return (
            f"1 page was longer than the {EMBED_TEXT_MAX_CHARS:,}-character "
            "embedding input and was embedded from its start. Run with -v to list it."
        )
    return (
        f"{count:,} pages were longer than the {EMBED_TEXT_MAX_CHARS:,}-character "
        "embedding input and were embedded from their start. Run with -v to list them."
    )


def warn_truncated_embed_pages() -> int:
    """Emit one ``warn()`` line when embedded inputs were capped, returning the count."""
    from repowise.cli._helpers.console import warn
    from repowise.core.persistence.vector_store import consume_truncated_embed_count

    count = consume_truncated_embed_count()
    message = truncated_embed_warning(count)
    if message is not None:
        warn(message)
    return count


def _mock_would_clobber(store_dir: Path, embedder: Any) -> bool:
    """True when writing *embedder* into the store at *store_dir* would drop it.

    The mock is the keyless default, and its 8-wide vectors written into a
    store some earlier run filled at 1536 would rebuild the store at the new
    width, taking every page *and* decision embedding with it. That is the
    right call when a real embedder changes model, and never the right call
    for the mock: nothing is gained, a working index is lost, and the user is
    told nothing. So only the mock is refused here; a real-to-real width
    change is still the intended rebuild.
    """
    from repowise.core.providers.embedding.base import MockEmbedder

    if not isinstance(embedder, MockEmbedder):
        return False
    existing = existing_vector_dim(store_dir)
    return existing is not None and existing != embedder.dimensions


def build_vector_store(repo_path: Path, embedder: Any, *, summaries: bool = False) -> Any | None:
    """Build the repo-local vector store at ``.repowise/vectors``.

    Persistent, so previously-embedded pages and decisions stay matchable
    across runs. There is no in-memory fallback: a store that cannot be read
    fails on first use with a named error, which the embed step reports as a
    failed embed rather than a run that only looked healthy.

    Returns ``None`` when the index has only a LanceDB store from before 0.63
    (printing :func:`legacy_store_notice` once: ``repowise reindex`` is the
    fix, and writing a new store here would hide the old one's pages), when
    handing back a store would destroy the existing one
    (see :func:`_mock_would_clobber`), and for the keyless embedder on a repo
    with no vectors yet: nothing searches its vectors, and writing them cost a
    store on disk for no reader. Every caller already treats ``None`` as "embedding
    is off for this run"; full-text search is unaffected either way.

    *summaries* is for a run whose model generation reads earlier pages'
    summaries back from the store (dependency context, and the overview's
    corpus of pages the run did not rewrite). That reader needs no semantic
    vectors, so it still gets a store when the embedder is keyless.
    """
    from repowise.core.persistence.vector_store.numpy_store import vectors_dir
    from repowise.core.providers.embedding.base import is_semantic_embedder

    store_dir = vectors_dir(repo_path)
    notice = legacy_store_notice(store_dir)
    if notice is not None:
        from repowise.cli.helpers import err_console

        # stderr for the same reason as the notice below. Once per process:
        # one run can build the store several times.
        if store_dir not in _LEGACY_NOTICE_SHOWN:
            _LEGACY_NOTICE_SHOWN.add(store_dir)
            err_console.print(f"[yellow]{notice}[/yellow]", markup=True, highlight=False)
        return None
    if _mock_would_clobber(store_dir, embedder):
        # Say it once, here, rather than in each caller: skipping silently is
        # how someone ends up wondering why search went quiet. Worded as
        # "not updating" rather than "skipped" because the generation phase
        # substitutes a throwaway in-memory store for a None one, so this run
        # does still embed; it just does not persist anywhere.
        #
        # stderr, not stdout: this fires two modules below whichever command
        # asked for a store, so a command-level "divert notices in --format
        # json" cannot reach it, and on stdout it would land inside the JSON
        # document. Same defect that corrupted ``search --format json`` from
        # ``build_embedder``; fixed at the source for the same reason.
        from repowise.cli.helpers import err_console

        err_console.print(
            "[yellow]Search index left unchanged:[/yellow] this run has no real embedder, "
            "and the\nexisting index was built with one. Kept it rather than overwrite it. "
            "Set an\nembedder key and run [cyan]repowise reindex[/cyan] to refresh it."
        )
        return None
    if not summaries and not store_holds_vectors(store_dir) and not is_semantic_embedder(embedder):
        # The marker records what a keyless run's store used to tell later
        # runs: these pages were embedded keyless, so the first real-embedder
        # ``update`` re-embeds every page. A store an earlier run wrote is
        # still kept current (retired pages leave it, ``doctor --repair`` can
        # clean it, later model runs read its summaries), so only repos that
        # have none skip the store.
        from repowise.core.persistence.vector_store.numpy_store import mark_keyless_store

        mark_keyless_store(store_dir)
        return None
    from repowise.core.persistence.vector_store import NumpyVectorStore

    # Nothing is created on disk until the store's first write.
    return NumpyVectorStore(store_dir, embedder=embedder)
