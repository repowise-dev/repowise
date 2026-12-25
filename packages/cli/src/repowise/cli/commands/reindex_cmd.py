"""``repowise reindex`` — rebuild vector embeddings from existing wiki pages."""

from __future__ import annotations

from pathlib import Path

import click

from repowise.cli.errors import failed_exit, reasoned_error
from repowise.cli.helpers import (
    console,
    ensure_repowise_dir,
    get_db_url_for_repo,
    resolve_repo_path,
    run_async,
    warn,
)
from repowise.cli.ui import make_progress

_PROVIDER_FAILURE_CIRCUIT_SLICES = 2
_INPUT_TOO_LONG_RETRIES = 4


@click.command("reindex")
@click.argument("path", required=False, default=None)
@click.option(
    "--embedder",
    type=click.Choice(
        [
            "gemini",
            "openai",
            "openrouter",
            "ollama",
            "fastembed",
            "edenai",
            "litellm",
            "mock",
            "auto",
        ]
    ),
    default="auto",
    help="Embedder to use. 'auto' keeps the repo's embedder, or detects one from env keys "
    "when the repo has none or only the keyless mock.",
)
@click.option(
    "--batch-size",
    type=click.IntRange(min=1),
    default=32,
    help="Pages per embedding batch.",
)
def reindex_command(path: str | None, embedder: str, batch_size: int) -> None:
    """Rebuild vector search index from existing wiki pages.

    Reads all pages from the database, embeds them using the configured
    embedder, and persists the vectors to ``.repowise/vectors``. No LLM
    calls, only embedding API calls. Fast and cheap.
    """
    repo_path = resolve_repo_path(path)
    from repowise.core.persistence.database import has_db_store

    # Before the embedder is resolved or ``.repowise/`` is created: with no
    # index there is nothing to embed, whatever embedder is available.
    if not has_db_store(repo_path):
        raise reasoned_error(
            f"{repo_path} has no Repowise index yet, so there is nothing to re-embed.",
            reason="no_index",
            next_step="repowise init",
        )
    ensure_repowise_dir(repo_path)

    # Load saved API keys from .repowise/.env (won't overwrite existing env vars)
    from repowise.cli.ui import load_dotenv

    load_dotenv(repo_path)

    index_only = _index_only_message(repo_path)
    if index_only:
        console.print(index_only)
        return
    run_async(_reindex(repo_path, embedder, batch_size))


def _index_only_message(repo_path) -> str | None:
    """What to run first on an Index only repo, which has no documentation to embed."""
    from repowise.cli.helpers import load_state
    from repowise.core.docs_mode import resolve_docs_mode
    from repowise.core.index_scope import FAST_TO_FULL_COMMAND

    state = load_state(repo_path)
    if not state or resolve_docs_mode(state) != "none":
        return None
    return (
        "[yellow]This repo is Index only: it has no documentation to embed yet.[/yellow] "
        f"Run [bold]{FAST_TO_FULL_COMMAND}[/bold] to build it from code (no key needed), "
        "then [bold]repowise reindex[/bold]."
    )


async def _reindex(repo_path, embedder_name: str, batch_size: int) -> None:
    from repowise.core.update_lock import holding_update_lock

    with holding_update_lock(repo_path) as locked:
        if not locked:
            raise reasoned_error(
                "Another update is writing this index. Retry reindex when it finishes.",
                reason="update_running",
            )
        await _reindex_locked(repo_path, embedder_name, batch_size)


async def _load_reindex_rows(factory, repo_path) -> tuple[list, list]:
    """This repository's live pages and its decisions; a shared store holds others'."""
    from sqlalchemy import select

    from repowise.core.persistence.crud import get_repository_by_path
    from repowise.core.persistence.database import get_session
    from repowise.core.persistence.models import DecisionRecord, Page

    async with get_session(factory) as session:
        repo = await get_repository_by_path(session, str(repo_path))
        if repo is None:
            return [], []
        # A tombstone's file is gone or its page is no longer selected; update takes
        # it out of both indexes, and doctor counts its vector as an orphan that
        # ``--repair`` deletes. Embedding it here put every tombstone back, so a
        # reindex followed by ``doctor --repair`` never converged.
        pages = await session.scalars(
            select(Page).where(
                Page.repository_id == repo.id, Page.freshness_status != "tombstone"
            )
        )
        decisions = await session.scalars(
            select(DecisionRecord).where(DecisionRecord.repository_id == repo.id)
        )
        return list(pages), list(decisions)


async def _reindex_locked(repo_path, embedder_name: str, batch_size: int) -> None:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from repowise.cli.helpers import load_config_for_write
    from repowise.cli.providers.vector_store import recover_pending_decision_vectors
    from repowise.core.persistence.database import create_engine, init_db
    from repowise.core.persistence.decision_id_migration import DecisionVectorRecoveryError

    # The run ends by writing config.yaml: refuse a file that does not parse
    # now, not after vectors from the new embedder are in the table.
    load_config_for_write(Path(repo_path))
    embedder_name, embedder_impl = _embedder_for(repo_path, embedder_name)

    # --- Open the vector store ---
    from repowise.core.persistence.vector_store import NumpyVectorStore
    from repowise.core.persistence.vector_store.numpy_store import vectors_dir

    store_dir = vectors_dir(repo_path)
    _refuse_mock_over_semantic_store(store_dir, embedder_impl)
    # A LanceDB store from before 0.63 is not refused: this run writes every
    # row itself, and it is the fix for an index that has only that store.
    vector_store = NumpyVectorStore(store_dir, embedder=embedder_impl, refuse_legacy=False)
    # An interrupted decision rekey is settled before anything below resets
    # or rewrites the store.
    try:
        await recover_pending_decision_vectors(Path(repo_path), vector_store)
    except DecisionVectorRecoveryError as exc:
        await vector_store.close()
        raise reasoned_error(str(exc), reason="decision_vectors_unsettled") from exc
    from repowise.core.persistence.vector_store import numpy_store

    if isinstance(vector_store, numpy_store.NumpyVectorStore):
        vector_store.enable_reindex_replacement()
        try:
            await vector_store.open()
            other_model = await vector_store.holds_other_model()
        except numpy_store.VectorStoreUnreadableError as exc:
            console.print(f"[yellow]Replacing an unreadable vector store ({exc}).[/yellow]")
            await vector_store.reset()
        else:
            if other_model:
                console.print("[yellow]Replacing vectors written by another model.[/yellow]")
            # Reclaim abandoned segments while keeping the published view.
            await vector_store.reclaim()

    # --- Open database ---
    db_url = get_db_url_for_repo(repo_path)
    engine = create_engine(db_url)
    await init_db(engine)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    pages, decisions = await _load_reindex_rows(factory, repo_path)
    total = len(pages) + len(decisions)
    console.print(
        f"Found [bold]{len(pages)}[/bold] wiki pages and [bold]{len(decisions)}[/bold] decision records to index."
    )

    from repowise.core.persistence.vector_store.numpy_store import clear_keyless_store_mark

    if total == 0:
        console.print("[yellow]Nothing to index. Run 'repowise init' first.[/yellow]")
        await vector_store.close()
        await engine.dispose()
        _reconcile_empty_store(repo_path, store_dir)
        # Nothing left to re-embed, so ``update`` must stop proposing it.
        clear_keyless_store_mark(store_dir)
        return

    indexed, failed, below_floor, provider_error = await _embed_reindex_batches(
        vector_store, pages, decisions, batch_size
    )
    await vector_store.close()
    await engine.dispose()
    if not indexed:
        _reconcile_empty_store(repo_path, store_dir)
    if provider_error is not None:
        if indexed:
            _record_embedder(Path(repo_path), embedder_name, clean=False)
        raise _circuit_error(provider_error)
    # Nothing failed, so the keyless marker has done its job; kept, it would
    # propose this re-embed on every ``update`` of a wiki whose pages all sit
    # below the information floor (no vector is ever written). After a failure
    # it stays, and the next ``update`` retries, as it did over a mock store.
    if not failed:
        clear_keyless_store_mark(store_dir)
    _report_reindex(repo_path, store_dir, embedder_name, indexed, failed, below_floor)


async def _embed_reindex_batches(vector_store, pages, decisions, batch_size: int):
    from repowise.core.analysis.decision_semantic_match import decision_vector_item

    # --- Embed and upsert pages in batches ---
    # The recipe is shared with generation and ``doctor --repair`` so a page
    # reindexed here gets the same vector it would have got from any of them.
    from repowise.core.persistence.vector_store import embed_item
    from repowise.core.providers.embedding.ollama import OllamaModelMissingError

    indexed = 0
    failed = 0
    below_floor = 0
    consecutive_provider_failures = 0
    warned = 0


    def _note_failure(message: str) -> None:
        """Count one failed item; only the first three are printed."""
        nonlocal failed, warned
        failed += 1
        warned += 1
        if warned <= 3:
            warn(message)

    async def _embed_slice(items: list[tuple[str, str, dict]]) -> Exception | None:
        """Embed one slice with bounded recovery for input-specific failures.

        The batched call is the fast path (one embedder request per
        chunk). The store reports exactly which internal chunks failed and
        whether embedding or persistence raised. Only an input-shaped HTTP
        error is isolated per item: retrying timeouts, rate limits, server
        errors, or failed writes one page at a time multiplies an outage
        into hours of duplicate work.
        """
        nonlocal indexed, failed
        try:
            await vector_store.embed_batch(items)
            indexed += len(items)
            return None
        except Exception as exc:
            successful, retry_items, terminal = _batch_recovery_plan(exc, items)
            indexed += successful

        missing = _missing_model(terminal)
        if missing is not None:
            # Every later request fails the same way: stop on the first one,
            # with no per-page warnings in front of the one line that fixes it.
            failed += len(terminal) + len(retry_items)
            return missing

        for (page_id, _text, _meta), stage, exc in terminal:
            _note_failure(f"  failed to embed {page_id} during {stage}: {exc}")

        for page_id, text, meta in retry_items:
            try:
                await _embed_one_with_input_recovery(vector_store, (page_id, text, meta))
                indexed += 1
            except Exception as exc:
                _note_failure(f"  failed to embed {page_id}: {exc}")
        return next((exc for _item, stage, exc in terminal if stage == "embedding"), None)

    def _page_items(batch):
        nonlocal below_floor
        items = []
        for page in batch:
            if not (page.title or "").strip():
                # The shared recipe refuses a blank title, and it is right
                # to: the row would be unfindable by name. Here that must
                # not abort a whole reindex over one bad row, so the page
                # is skipped and counted like any other failure.
                _note_failure(f"  skipped {page.id}: no title to index it by")
                continue
            item = embed_item(
                page.id,
                title=page.title,
                page_type=page.page_type or "",
                target_path=page.target_path or "",
                summary=page.summary or "",
                content=page.content or "",
                page_metadata=page.metadata_json,
                digest=page.digest or "",
            )
            if item is None:
                # Below the information floor. Not a failure — the page is
                # deliberately kept out of the index and is counted apart
                # from the ones that broke, because a reindex reporting
                # them together would read as an embedder losing rows.
                below_floor += 1
                continue
            items.append(item)
        return items

    def _decision_items(batch):
        return [
            item
            for d in batch
            if (
                item := decision_vector_item(
                    d.id,
                    title=d.title or "",
                    decision=d.decision or "",
                    evidence_file=getattr(d, "evidence_file", None),
                )
            )
            is not None
        ]

    with make_progress(console) as progress:
        task = progress.add_task("Indexing pages...", total=len(pages) + len(decisions), unit="pages")

        async def _index_batches(records, build_items):
            nonlocal consecutive_provider_failures
            for start in range(0, len(records), batch_size):
                batch = records[start : start + batch_size]
                provider_error = await _embed_slice(build_items(batch))
                progress.advance(task, advance=len(batch))
                if provider_error is None:
                    consecutive_provider_failures = 0
                    continue
                consecutive_provider_failures += 1
                # A missing model fails every request alike, so stop immediately.
                if (
                    consecutive_provider_failures >= _PROVIDER_FAILURE_CIRCUIT_SLICES
                    or isinstance(provider_error, OllamaModelMissingError)
                ):
                    return provider_error
            return None

        provider_error = await _index_batches(pages, _page_items)
        if decisions and provider_error is None:
            progress.update(task, description="Indexing decisions...")
            provider_error = await _index_batches(decisions, _decision_items)
    return indexed, failed, below_floor, provider_error


def _report_reindex(repo_path, store_dir, embedder_name: str, indexed: int, failed: int, below_floor: int) -> None:
    # Record the embedder we actually built the table with. Without this, a
    # repo indexed keyless keeps `embedder: mock` in config.yaml, and the next
    # `repowise update` builds a mock store, writes 8-wide vectors into the
    # 1536-wide store this run just built, and the store resolves the mismatch
    # by rebuilding at the new width: every page and decision vector gone,
    # silently. The reindex undone by a routine update.
    #
    # Only when something was actually written: the pin describes the table, so
    # a run where every item failed has nothing to describe, and claiming
    # otherwise would point later writers at a width the table does not have.
    if indexed:
        _record_embedder(Path(repo_path), embedder_name, clean=not failed)

    console.print(
        f"\n[bold green]Done![/bold green] Indexed {indexed} items"
        + (f" ({failed} failed)" if failed else "")
        # Named separately from failures, and only when it happened: a count
        # folded into "failed" would read as an embedder losing rows, and a
        # standing "0 held back" would read as a problem on every run that
        # never had one.
        + (f" ({below_floor} held back as too thin to index)" if below_floor else "")
        + f" -> {store_dir}"
    )

    # A reindex that indexed nothing but failed on every item is a failed
    # build, not a success: an automated pipeline (or an agent) must not treat
    # an empty vector index as a successful reindex. Exit non-zero so the
    # failure is visible in the exit status, not just in the printed count.
    if indexed == 0 and failed > 0:
        console.print(
            "[red]Nothing was re-embedded:[/red] every item failed (see the warnings above)."
        )
        raise failed_exit("embed_failed")


def _refuse_mock_over_semantic_store(store_dir, embedder_impl: object) -> None:
    """Stop before mock vectors replace a store a real embedder built.

    The store's writer refuses that write itself (``MockWouldReplaceStoreError``);
    asked here first, through the guard ``build_vector_store`` uses, the run
    stops before it reads a page, with one message instead of a failure per
    batch, and names the one step that replaces the store on purpose.
    """
    from repowise.cli.providers.vector_store import _mock_would_clobber, existing_vector_dim

    if not _mock_would_clobber(store_dir, embedder_impl):
        return
    raise reasoned_error(
        f"The search index at {store_dir} holds {existing_vector_dim(store_dir)}-wide "
        "vectors from a real embedder, and mock test vectors would replace every one "
        "of them, so its vectors were kept. To refresh it, name the embedder that "
        "built it: repowise reindex --embedder <name>. To replace it with test "
        "vectors anyway, delete that folder and run this reindex again.",
        reason="mock_would_replace_store",
    )


def _circuit_error(error: Exception) -> click.ClickException:
    """Why the reindex stopped early: a missing model says its own fix."""
    from repowise.core.providers.embedding.ollama import OllamaModelMissingError

    if isinstance(error, OllamaModelMissingError):
        return reasoned_error(str(error), reason="embedder_failed")
    return reasoned_error(
        "Embedding provider failed in two consecutive batches; stopped the reindex "
        "so the same failure is not repeated across the corpus. "
        f"Last error: {error}. Check the embedder's key, quota and network.",
        reason="embedder_failed",
        next_step="repowise reindex",
    )


def _missing_model(
    terminal: list[tuple[tuple[str, str, dict], str, Exception]],
) -> Exception | None:
    """The first failure that says the local model server lacks the model, if any."""
    from repowise.core.providers.embedding.ollama import OllamaModelMissingError

    return next((exc for _i, _s, exc in terminal if isinstance(exc, OllamaModelMissingError)), None)


def _record_embedder(repo_path, embedder_name: str, *, clean: bool) -> None:
    """Make config.yaml and state.json describe the embedder the table now holds."""
    from repowise.cli.helpers import load_config_for_write, save_config_partial
    from repowise.core.repo_config import (
        carry_config_fingerprints,
        config_dependency_fingerprints,
        config_fingerprint,
    )

    # Read as a write reads it: a file broken during the embed stops here.
    config = load_config_for_write(repo_path)
    pinned = str(config.get("embedder") or "").strip().lower()
    before = (config_fingerprint(repo_path), config_dependency_fingerprints(repo_path))
    used = _model_used(repo_path, embedder_name)
    save_config_partial(
        repo_path,
        embedder=embedder_name,
        **_model_pin_update(used, changed=pinned != embedder_name),
    )
    _warn_model_pin_change(
        str(config.get("embedding_model") or "").strip(), used, pinned, embedder_name
    )
    # The embed this config change asks `update` for has just been done, but
    # only in full on a clean run. After a partial switch the stale fingerprint
    # makes `update` rebuild; a partial run with the same embedder changes no
    # config, so it leaves `update` no signal.
    if clean:
        carry_config_fingerprints(repo_path, before)
    _stamp_scope(repo_path, embedder_name, clean=clean)


def _model_used(repo_path, embedder_name: str) -> str | None:
    """The model the embed used; ``None`` for the mock or the embedder's default."""
    from repowise.core.providers.embedding.resolve import embedding_model_for

    if embedder_name == "mock":
        return None
    return embedding_model_for(embedder_name, repo_path)


def _model_pin_update(used: str | None, *, changed: bool) -> dict:
    """The ``embedding_model`` change for config.yaml.

    The model the embed used is pinned so the MCP server and `update` embed with
    it too: a model set only in this shell (OLLAMA_EMBEDDING_MODEL=...) was
    otherwise lost, and every later query embedded with the default. With none,
    a pin left from another embedder is cleared, since it would be read as the
    new one's; the same embedder keeps its pin (#2627).
    """
    if used:
        return {"embedding_model": used}
    return {"embedding_model": None} if changed else {}


def _warn_model_pin_change(old: str, used: str | None, pinned: str, embedder_name: str) -> None:
    """One line when the run replaced or removed a model pin that was there."""
    if not old or old == used:
        return
    if pinned != embedder_name:
        # A pin binds to the embedder named beside it, so the embed never read it.
        warn(
            f"Removed embedding_model: {old} from config.yaml: it was pinned for "
            f"{pinned or 'no embedder'}, so this run did not use it."
        )
    elif used:
        # The environment outranks the pin, so the embed used another model.
        warn(
            f"embedding_model in config.yaml changed from {old} to {used}: "
            "this run embedded with the model the environment names."
        )


def _reconcile_empty_store(repo_path, store_dir) -> None:
    from repowise.core.persistence.vector_store.numpy_store import read_vector_manifest

    manifest = read_vector_manifest(store_dir)
    if not manifest or not manifest.get("rows"):
        _stamp_scope(repo_path, None, clean=False)


def _stamp_scope(repo_path, embedder_name: str | None, *, clean: bool) -> None:
    """Name the embedder in the index scope, and what it leaves of semantic search."""
    from repowise.cli.helpers import load_config, load_state, save_state
    from repowise.cli.providers import semantic_search_command
    from repowise.core.index_scope import stamp_index_scope

    state = load_state(repo_path)
    if "index_scope" not in state:
        return
    # The stored embedder outranks the config in the scope, so name it here.
    updates: dict = {}
    if embedder_name is not None:
        updates["provider"] = {"embedder": embedder_name}
    if embedder_name is None or embedder_name == "mock":
        updates["search"] = {
            "semantic": "unavailable",
            "next_command": semantic_search_command(repo_path),
        }
    elif clean:
        # The run that clears a failed embed must say so: init and update mark the
        # semantic leg unavailable and point here, and nothing else flips it back.
        updates["search"] = {"semantic": "available", "next_command": None}
    stamp_index_scope(state, load_config(repo_path), **updates)
    save_state(repo_path, state)


def _embedder_for(repo_path, embedder_name: str) -> tuple[str, object]:
    """Resolve, build and announce the embedder; exit when auto finds none."""
    from repowise.cli.providers.embedders import build_embedder, semantic_search_setup_hint
    from repowise.core.providers.embedding.resolve import (
        embedder_reason,
        resolve_reindex_embedder,
    )

    reason = "--embedder"
    if embedder_name == "auto":
        # Through the repo, not only the environment: the pin names the backend
        # that wrote the table, so a key for another provider must not rewrite
        # it. A mock pin is the exception (see resolve_reindex_embedder).
        embedder_name, source = resolve_reindex_embedder(repo_path)
        reason = embedder_reason(embedder_name, source, repo_path=repo_path)
        # Mock vectors carry no meaning, so rebuilding them adds nothing. Only
        # an explicit REPOWISE_EMBEDDER=mock (or the flag) still means mock.
        if embedder_name == "mock" and source in ("config.yaml", "default"):
            console.print(
                "[yellow]No embedder found, so semantic search stays off.[/yellow] "
                f"{semantic_search_setup_hint()}"
            )
            raise failed_exit("no_embedder")

    # A named backend that cannot be built is an error, not a run to finish
    # with test vectors. build_embedder has said why; exit 1 the way the
    # nothing-found case above does.
    embedder_impl = build_embedder(embedder_name, repo_path, fallback=False)
    if embedder_impl is None:
        console.print(
            "[red]Nothing was re-embedded.[/red] Fix what is named above, then run "
            f"[bold]repowise reindex --embedder {embedder_name}[/bold] again."
        )
        raise failed_exit("embedder_unavailable")
    if embedder_name == "mock":
        console.print(
            f"Embedder: [yellow]mock[/yellow] ({reason}). Test vectors, no semantic search."
        )
    else:
        console.print(f"Embedder: [green]{embedder_name}[/green] ({reason}).")
    return embedder_name, embedder_impl


def _batch_recovery_plan(
    exc: Exception,
    items: list[tuple[str, str, dict]],
) -> tuple[
    int,
    list[tuple[str, str, dict]],
    list[tuple[tuple[str, str, dict], str, Exception]],
]:
    """Return successful, individually retryable, and terminal batch items."""

    from repowise.core.persistence.vector_store import BatchEmbeddingError

    if isinstance(exc, BatchEmbeddingError):
        retry_items: list[tuple[str, str, dict]] = []
        terminal: list[tuple[tuple[str, str, dict], str, Exception]] = []
        for failure in exc.failures:
            if failure.stage == "embedding" and _is_input_specific_error(failure.cause):
                retry_items.extend(failure.items)
            else:
                terminal.extend((item, failure.stage, failure.cause) for item in failure.items)
        return exc.successful_count, retry_items, terminal

    if _is_input_specific_error(exc):
        return 0, items, []
    return 0, [], [(item, "embedding", exc) for item in items]


def _is_input_specific_error(exc: Exception) -> bool:
    """Whether splitting a failed provider request can plausibly isolate one input."""

    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if getattr(current, "status_code", None) in {400, 413, 422}:
            return True
        current = current.__cause__ or current.__context__
    return False


async def _embed_one_with_input_recovery(
    vector_store: object,
    item: tuple[str, str, dict],
) -> None:
    """Retry one confirmed oversized input with bounded adaptive truncation."""

    from repowise.core.persistence.vector_store import cap_embed_text

    page_id, text, metadata = item
    candidate = cap_embed_text(
        page_id,
        text,
        embedder=getattr(vector_store, "_embedder", None),
    )
    for attempt in range(_INPUT_TOO_LONG_RETRIES + 1):
        try:
            await vector_store.embed_and_upsert(page_id, candidate, metadata)  # type: ignore[attr-defined]
            return
        except Exception as exc:
            if (
                attempt >= _INPUT_TOO_LONG_RETRIES
                or len(candidate) <= 1
                or not _is_input_too_long_error(exc)
            ):
                raise
            candidate = candidate[: max(1, len(candidate) // 2)]


def _is_input_too_long_error(exc: Exception) -> bool:
    """Whether a provider explicitly rejected one input for token length."""

    markers = (
        "maximum input length",
        "maximum context length",
        "input is too long",
        "too many tokens",
        "token limit",
    )
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        status = getattr(current, "status_code", None)
        message = str(current).lower()
        if status in {400, 413, 422} and any(marker in message for marker in markers):
            return True
        current = current.__cause__ or current.__context__
    return False
