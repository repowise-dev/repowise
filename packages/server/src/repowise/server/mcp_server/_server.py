"""FastMCP server instance, lifespan, and entry points."""

from __future__ import annotations

import asyncio
import contextlib
import os
import sqlite3
import weakref
from collections.abc import Callable, Iterable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, NoReturn

import anyio
from mcp import types as mcp_types
from mcp.server.fastmcp import FastMCP
from mcp.server.lowlevel import server as _lowlevel
from mcp.server.session import ServerSession
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from repowise.core.damaged_index import damaged_index
from repowise.core.persistence.database import (
    create_engine,
    get_configured_db_url,
    get_repo_db_path,
    init_db,
    resolve_db_url,
)
from repowise.core.persistence.page_key import PageKeyError
from repowise.core.persistence.search import FullTextSearch
from repowise.core.persistence.vector_store import InMemoryVectorStore
from repowise.core.platform.telemetry import GROUP_LEAF_TYPES_ATTR
from repowise.core.providers.embedding.base import (
    KeylessEmbedder,
    is_semantic_embedder,
    warm_query_embedder,
)
from repowise.core.providers.embedding.caching import CachingEmbedder
from repowise.core.providers.embedding.registry import install_spec
from repowise.core.registry.instructions import server_instructions
from repowise.core.repo_config import has_repo_index, is_user_config_dir
from repowise.server import __version__
from repowise.server.mcp_server import _caller_repo, _code_drift, _state
from repowise.server.mcp_server._checkout import close_own_index_contexts
from repowise.server.mcp_server._transport import (
    CLIENT_CLOSED,
    SERVER_FAULT,
    classify_termination,
    client_closure_types,
    guard_stdout,
    is_client_closure,
    log_outcome,
)
from repowise.server.mcp_server._why_pointer import decisions_line

_log = __import__("logging").getLogger("repowise.mcp")


class StoreUnavailableError(RuntimeError):
    """The repo-local index store cannot be created or opened.

    The message names the path and the fix. The lifespan serves it as every
    tool's answer over an empty store (:func:`_serve_no_index`), because an MCP
    host respawns a server that dies at startup, so an unwritable .repowise
    became a crash loop. Raised only when even that store cannot open.
    Click-free because the server does not depend on the CLI; the mcp command
    turns it into a clean non-zero exit.

    ``reason`` is a fixed slug for anonymous telemetry, never message text:
    ``store_open_failed``, ``db_url_unreachable`` or
    ``workspace_default_failed``.
    """

    def __init__(self, message: str, *, reason: str = "store_open_failed") -> None:
        super().__init__(message)
        self.reason = reason


#: Store served for a directory with no ``.repowise/``: empty, so tools report
#: "not indexed", and never written to disk.
_NO_INDEX_DB_URL = "sqlite+aiosqlite:///:memory:"


#: What opening a store raises when it cannot be served as it stands.
STORE_OPEN_ERRORS = (OSError, OperationalError, PageKeyError)


def _store_unavailable(
    where: str | None,
    repo_path: str | None,
    exc: BaseException,
    *,
    reason: str = "store_open_failed",
) -> StoreUnavailableError:
    """``where`` is the repo-local directory, or None when an env URL is in use;
    a configured database gets its own remedy, not the directory one."""
    if isinstance(exc, PageKeyError):  # its message holds the remedy
        return StoreUnavailableError(f"repowise MCP: {exc}", reason=reason)
    if where is None:
        return StoreUnavailableError(
            f"repowise MCP: cannot open the configured database: {exc}. "
            "Check REPOWISE_DB_URL and that the database server is reachable.",
            reason="db_url_unreachable",
        )
    repo = repo_path or "the repository"
    return StoreUnavailableError(
        f"repowise MCP: cannot open the index store at {where}: {exc}. "
        f"Run 'repowise init' in {repo} to create it, or fix the permissions "
        "on that directory.",
        reason=reason,
    )


# Per-embedder remediation hints, appended to the ERROR log and the `_meta`
# warning so a misconfiguration is actionable without grepping SDK tracebacks.
# Keyed by built-in embedder name; unknown/custom embedders fall back to the
# generic exception message alone.
_EMBEDDER_REMEDIATION: dict[str, str] = {
    "openai": "set OPENAI_API_KEY in the MCP server's environment (and `pip install openai`)",
    "gemini": (
        "set GEMINI_API_KEY (or GOOGLE_API_KEY) in the MCP server's environment "
        "(and `pip install google-genai`)"
    ),
    "ollama": "start Ollama, pull an embedding model, and set OLLAMA_BASE_URL if not local",
    # The same install line build_embedder and the setup hint print.
    "fastembed": (
        f"run `pip install {install_spec('fastembed')}` in the environment the MCP server "
        "runs from"
    ),
    "openrouter": "set OPENROUTER_API_KEY in the MCP server's environment (and `pip install openai`)",
    "litellm": (
        "set LITELLM_EMBEDDING_MODEL and the cloud's credentials (AWS_*, AZURE_API_*) in the "
        f"MCP server's environment (and `pip install {install_spec('litellm')}`)"
    ),
}


def _configured_embedder_name() -> str:
    """The configured embedder: ``REPOWISE_EMBEDDER``, then the repo's pin.

    Returns a lowercased name, or ``""`` when nothing is explicitly configured
    (in which case MockEmbedder is the intended default, not a degradation).
    No key detection: the server must query with the backend that wrote the
    index, not one guessed from the environment.
    """
    from repowise.core.providers.embedding.resolve import resolve_embedder_name

    name, source = resolve_embedder_name(repo_path=_state._repo_path or None, detect=False)
    return "" if source == "default" else name


def _is_keyless_name(name: str) -> bool:
    """Whether the configured embedder *name* resolves to :class:`KeylessEmbedder`."""
    return not name or name == "mock"


def _embedder_lacks_key(name: str) -> bool:
    """Whether *name* needs an API key and none is set: it builds as keyless."""
    from repowise.core.providers.embedding.resolve import EMBEDDER_KEY_ENVS

    return bool(EMBEDDER_KEY_ENVS.get(name)) and _persisted_embedder_key(name) is None


def _persisted_embedder_key(name: str) -> str | None:
    """The configured embedder's API key: env > repo ``.env`` > global config.

    ``repowise mcp`` loads ``<repo>/.repowise/.env`` before starting, but a
    workspace serves sibling repos whose ``.env`` is never read, and embedded
    callers reach :func:`run_mcp` without the CLI at all. Without the
    fallbacks the server builds a ``MockEmbedder`` and queries a real index
    with vectors that cannot match it. ``None`` when the embedder needs no key
    or none is persisted.
    """
    from repowise.core.providers.embedding.resolve import resolve_embedder_key

    return resolve_embedder_key(name, _state._repo_path or None).key


def _embedder_kwargs(name: str) -> dict[str, Any]:
    """Constructor kwargs for *name*, from the resolver the CLI shares."""
    from repowise.core.providers.embedding.resolve import embedder_kwargs

    return embedder_kwargs(name, _state._repo_path or None)


def _resolve_embedder():
    """Resolve the embedder from ``REPOWISE_EMBEDDER`` / ``.repowise/config.yaml``.

    Goes through the shared embedder registry (``get_embedder``) so *every*
    backend is honoured — openai, gemini, openrouter, and any custom embedder
    registered via ``register_embedder`` — not just a hardcoded subset.

    When an embedder is **explicitly configured** but fails to initialise (most
    often a missing API key, but also a missing SDK or an unknown name), we
    still fall back to ``MockEmbedder`` so the server keeps serving non-RAG
    tools — but we record the degradation in ``_state._embedder_status`` and log
    at ``ERROR`` with the missing key and remediation. ``build_meta`` then
    surfaces ``embedder_degraded`` in every tool's ``_meta`` envelope so callers
    can detect that semantic search is running on mock vectors instead of the
    real index, rather than the broken server masquerading as healthy (#306).

    When nothing is configured (or ``mock`` is requested explicitly),
    MockEmbedder is the intended default and is **not** flagged as degraded.
    """
    from repowise.core.providers.embedding import get_embedder
    from repowise.core.providers.llm.resolve import UntrustedBaseUrlError

    name = _configured_embedder_name()

    if _is_keyless_name(name):
        _state._embedder_status = {
            "active": "mock",
            "requested": name or None,
            "degraded": False,
        }
        return KeylessEmbedder()

    try:
        embedder = get_embedder(name, **_embedder_kwargs(name))
        _state._embedder_status = {"active": name, "requested": name, "degraded": False}
        return embedder
    except Exception as exc:
        detail = str(exc).strip() or type(exc).__name__
        reason = (
            f"Configured embedder '{name}' failed to initialise ({detail}). "
            "Semantic search (search_codebase, get_answer) is running on mock "
            "vectors and CANNOT match the real index — results will be empty or "
            "irrelevant."
        )
        remediation = _EMBEDDER_REMEDIATION.get(name)
        if isinstance(exc, UntrustedBaseUrlError):  # its message names the command to run
            reason += " Then restart the MCP server."
        elif remediation:
            reason += f" To fix: {remediation}, then restart the MCP server."
        _log.error(reason, exc_info=True)
        _state._embedder_status = {
            "active": "mock",
            "requested": name,
            "degraded": True,
            "reason": reason,
        }
        return KeylessEmbedder()


def _query_embedder():
    """The embedder this server answers queries with.

    Wrapped so a repeated query does not pay the provider round trip again.

    Only this process wraps: a CLI invocation is one-shot and serves a single
    query, so a per-process cache could never hit there. The HTTP server
    (``server/app.py``) is long-lived and would benefit, and is left unwrapped
    only to keep this change to the surface the cost was measured on.

    Keyless is left bare — :func:`is_semantic_embedder` identifies it by type
    to switch the vector leg off, and a wrapper would defeat that.
    """
    embedder = _resolve_embedder()
    return CachingEmbedder(embedder) if is_semantic_embedder(embedder) else embedder


#: How often the running server re-reads release currency. The PyPI fetch
#: itself is TTL-cached on disk for a day and shared with the CLI advisory, so
#: this bounds only the in-process refresh, never the network.
_RELEASE_RECHECK_S = 6 * 3600


def _share_lifespan(server: Any) -> None:
    """Keep process-scoped MCP resources alive while any session is active.

    Streamable HTTP enters the low-level server lifespan once per session,
    while the state it publishes is process-wide. Share one underlying
    lifespan per event loop so one session cannot tear down another's state.
    """
    from repowise.server.mcp_server import _tool_loading

    original = server.lifespan
    managers: weakref.WeakKeyDictionary[Any, dict[str, Any]] = weakref.WeakKeyDictionary()

    @asynccontextmanager
    async def shared(app: Any):
        loop = asyncio.get_running_loop()
        manager = managers.get(loop)
        if manager is None:
            manager = {"lock": asyncio.Lock(), "active": 0, "context": None, "state": None}
            managers[loop] = manager

        async with manager["lock"]:
            if manager["active"] == 0:
                context = original(app)
                try:
                    state = await context.__aenter__()
                except BaseException:
                    manager["context"] = None
                    manager["state"] = None
                    raise
                manager["context"] = context
                manager["state"] = state
            manager["active"] += 1
            state = manager["state"]

        error: BaseException | None = None
        try:
            yield state
        except BaseException as exc:
            error = exc
            raise
        finally:
            # A session ends by cancelling its anyio task group, and that
            # cancellation lands on every await below: unshielded, the teardown
            # was cut short and left the engine, the store and the background
            # tasks open past the session.
            with anyio.CancelScope(shield=True):
                async with manager["lock"]:
                    manager["active"] -= 1
                    if manager["active"] == 0:
                        # Here, not in the lifespan: that skips its own
                        # teardown when a broken pipe ends the session.
                        _tool_loading.stop()
                        context = manager["context"]
                        manager["context"] = None
                        manager["state"] = None
                        if context is not None:
                            teardown_error = (
                                None if isinstance(error, asyncio.CancelledError) else error
                            )
                            await context.__aexit__(
                                type(teardown_error) if teardown_error is not None else None,
                                teardown_error,
                                teardown_error.__traceback__
                                if teardown_error is not None
                                else None,
                            )

    server.lifespan = shared


async def _poll_release_check() -> None:
    """Keep ``_state._release_check`` current for the life of the server.

    Runs off the event loop thread because the miss path does a network
    fetch; a tool call never waits on it. Never raises: a failed check is
    recorded as unknown and retried on the next pass.
    """
    from repowise.core.upgrade.release import check_latest_version_cached
    from repowise.server import __version__

    while True:
        try:
            _state._release_check = await asyncio.to_thread(
                check_latest_version_cached, __version__
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            _log.debug("repowise MCP: release check failed", exc_info=True)
        await asyncio.sleep(_RELEASE_RECHECK_S)


async def _watch_server_currency() -> None:
    """Both lifespan watches on this server's own code: a newer release, and
    the install changing under the running process."""
    # return_exceptions: one watch failing must not leave the other uncancelled.
    await asyncio.gather(_poll_release_check(), _code_drift.watch(), return_exceptions=True)


async def _cancel_task(task: asyncio.Task) -> None:
    """Cancel a lifespan background task and swallow its unwind."""
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await task


async def _stop_index_warmup() -> None:
    """Cancel the idle cache warmup before the store it reads closes."""
    from repowise.server.mcp_server import _warmup

    await _warmup.stop()


async def _abort_startup(*tasks: asyncio.Task) -> None:
    """Undo the startup a lifespan raised out of, before it reached its teardown.

    The success paths cancel the background tasks on the way out; a startup
    failure has to leave the same state behind, or they outlive the loop.
    """
    for task in tasks:
        await _cancel_task(task)


async def _open_store(db_url: str) -> Any:
    """An engine on *db_url* with its schema in place."""
    _log.info("repowise MCP: initialising database…")
    engine = create_engine(db_url, short_lived=False)
    try:
        await init_db(engine)
    except STORE_OPEN_ERRORS:
        await engine.dispose()
        raise
    return engine


async def _open_single_repo_store(
    configured_db_url: str | None,
) -> tuple[Any, StoreUnavailableError | None]:
    """``(engine, None)`` on the served repo's store, or ``(None, error)`` when it
    cannot open. A directory with no ``.repowise/`` gets the empty store."""
    # When repo path is set and no env override, prefer repo-local DB.
    store_location: str | None = None
    db_url: str | None = None
    try:
        if _state._repo_path and configured_db_url is None:
            db_path = get_repo_db_path(_state._repo_path)
            repowise_dir = db_path.parent
            store_location = str(repowise_dir)
            if not repowise_dir.exists() or is_user_config_dir(repowise_dir):
                # An unindexed directory, often just wherever a globally
                # installed plugin was launched. Exiting here made the host
                # respawn the server in a loop and the agent never saw why.
                # Serve an empty in-memory store instead, so every tool returns
                # the "no index, run repowise init" notice, without leaving a
                # stray .repowise/ on disk (#3163). The user config dir, met
                # when the server starts in home, is no index either.
                _log.warning(
                    "No %s in %s; run 'repowise init'", repowise_dir.name, repowise_dir.parent
                )
                db_url = _NO_INDEX_DB_URL
                _state._serving_no_index = True
            elif not db_path.exists():
                _log.warning(
                    "No wiki.db in %s — run 'repowise init' to generate the wiki",
                    repowise_dir,
                )
        return await _open_store(db_url or resolve_db_url(_state._repo_path)), None
    except STORE_OPEN_ERRORS as exc:
        # A read-only or missing directory, or a .repowise that is a file.
        return None, _store_unavailable(store_location, _state._repo_path, exc)


async def _serve_no_index(store_error: StoreUnavailableError, *tasks: asyncio.Task) -> Any:
    """Serve the empty in-memory store in place of one that cannot open.

    Exiting made the host respawn the server in a loop, and the agent never
    saw why. Served, every tool answers with *store_error*'s cause and fix
    (``_failure_shield``). Raises *store_error* only when even the in-memory
    store cannot open.
    """
    _log.error("%s", store_error)
    try:
        engine = await _open_store(_NO_INDEX_DB_URL)
    except BaseException as exc:
        await _abort_startup(*tasks)
        raise store_error from exc
    _state._store_error = store_error
    _state._serving_no_index = True
    return engine


def _mark_vector_store_unreadable(exc: BaseException, alias: str | None = None) -> None:
    """Flag semantic search degraded: the index exists but cannot be opened.

    Recorded in ``_state._vector_store_errors``, which ``build_meta`` reads
    beside the embedder status, so ``embedder_degraded`` and
    ``embedder_warning`` carry it and a later embedder resolve cannot erase it.
    Without this an unreadable store served an empty in-memory store with
    ``embedder_degraded: false``.
    """
    from repowise.core.persistence.vector_store.numpy_store import store_open_fix_hint

    where = f" for '{alias}'" if alias else ""
    reason = (
        f"The semantic index{where} exists but could not be opened "
        f"({type(exc).__name__}: {exc}). Semantic search (search_codebase, "
        "get_answer) is off; full-text search still works. To fix: "
        f"{store_open_fix_hint(exc)}, then restart the MCP server."
    )
    _log.error(reason)
    _state._vector_store_errors[alias or ""] = reason


async def _load_vector_stores(repo_path: str | None) -> None:
    """Load embedder + vector stores in the background.

    Runs as an asyncio.Task started from _lifespan so the MCP server
    starts accepting connections immediately.  tool_search awaits
    _state._vector_store_ready before performing a search.

    The store is opened (loaded into memory) here, so the first search() is
    a matrix product. It rereads its manifest on every search, so an
    ``update`` run meanwhile is picked up without a restart.
    """
    try:
        embedder = _query_embedder()
        vector_store: Any = InMemoryVectorStore(embedder=embedder)

        from repowise.core.persistence.vector_store.numpy_store import (
            NumpyVectorStore,
            store_on_disk,
            vectors_dir,
        )

        # A keyless store is never searched (``store_has_semantic_vectors``),
        # so it is not worth opening.
        store_dir = (
            vectors_dir(repo_path) if repo_path and is_semantic_embedder(embedder) else None
        )
        has_index = store_dir is not None and store_on_disk(store_dir)
        # Overlaps the open below; awaited before ready is set.
        warmup = asyncio.ensure_future(warm_query_embedder(embedder if has_index else None))
        try:
            if has_index:
                vs = NumpyVectorStore(store_dir, embedder=embedder)
                await vs.open()
                # A warm embedder, so the first vector leg fits the grace.
                await warmup
                vector_store = vs
                _state._vector_store_errors.pop("", None)
        except Exception as exc:
            # With an index on disk, a store that will not open (or only a
            # LanceDB store from before 0.63) degrades semantic search.
            _mark_vector_store_unreadable(exc)
        finally:
            warmup.cancel()  # a no-op once awaited; stops it on a failed open

        # decision_store is repointed to the shared page store — decisions are
        # now embedded under the "decision:" namespace within the same table.
        _state._vector_store = vector_store
        _state._decision_store = vector_store
    except Exception:
        _log.exception("Failed to load vector stores — falling back to MockEmbedder")
        _fallback = InMemoryVectorStore(embedder=KeylessEmbedder())
        _state._vector_store = _fallback
        _state._decision_store = _fallback
    finally:
        if _state._vector_store_ready is not None:
            _state._vector_store_ready.set()


def _detect_workspace(repo_path: str | None):
    """Check if ``repo_path`` is inside a workspace.

    Returns ``(workspace_root, ws_config, repo_alias)`` or ``(None, None, None)``.
    """
    if not repo_path:
        return None, None, None
    try:
        from pathlib import Path as _Path

        from repowise.core.workspace import WorkspaceConfig, find_workspace_root

        ws_root = find_workspace_root(_Path(repo_path))
        if ws_root is None:
            return None, None, None

        ws_config = WorkspaceConfig.load(ws_root)
        if not ws_config.repos:
            return None, None, None

        # Determine which repo the given path belongs to
        resolved = _Path(repo_path).resolve()
        repo_alias = None
        best_match_depth = -1
        best_match_abs = None
        for entry in ws_config.repos:
            entry_abs = (ws_root / entry.path).resolve()
            try:
                resolved.relative_to(entry_abs)
            except ValueError:
                continue

            match_depth = len(entry_abs.parts)
            if match_depth > best_match_depth:
                repo_alias = entry.alias
                best_match_depth = match_depth
                best_match_abs = entry_abs

        if (
            resolved not in (best_match_abs, ws_root)
            and (resolved / ".repowise" / "state.json").exists()
        ):
            # resolved is its own indexed repo but not a registered member:
            # either nested in a member's directory (containment matched the
            # enclosing entry) or a sibling no member contains. Serving the
            # enclosing repo or the primary is wrong for it — drop to
            # single-repo mode.
            return None, None, None
        if repo_alias is None:
            # Path is inside workspace but doesn't match a repo — use default
            primary = ws_config.get_primary()
            repo_alias = primary.alias if primary else ws_config.repos[0].alias

        return ws_root, ws_config, repo_alias
    except Exception:
        _log.debug("Workspace detection failed", exc_info=True)
        return None, None, None


def workspace_registry(ws_root: Any, ws_config: Any, default_alias: str | None, db_url: str | None):
    """The registry a workspace is served from, defaulting to *default_alias*.

    With *db_url* (``REPOWISE_DB_URL``) every member is read from that one
    store. Shared with the CLI's tool commands, so both answer the same way.
    """
    from repowise.core.workspace.registry import RepoRegistry

    if default_alias and ws_config.get_repo(default_alias):
        ws_config.default_repo = default_alias
    return RepoRegistry(
        workspace_root=ws_root,
        ws_config=ws_config,
        embedder_factory=_query_embedder,
        on_vector_store_error=lambda alias, exc: _mark_vector_store_unreadable(exc, alias),
        db_url=db_url,
    )


def publish_workspace_state(registry: Any, default_ctx: Any, ws_root: Any) -> None:
    """Serve *registry*, with its default repo's resources as the ``_state`` globals."""
    _state._registry = registry
    _state._workspace_root = str(ws_root)
    _state._session_factory = default_ctx.session_factory
    _state._fts = default_ctx.fts
    _state._vector_store = default_ctx.vector_store
    _state._decision_store = default_ctx.decision_store
    _state._vector_store_ready = default_ctx.vector_store_ready


def _warm_savings_pricing(repo_path: str | None) -> None:
    """Price the first calls' savings: starts a daemon thread, never awaited."""
    from repowise.core.savings.pricing import warm_pricing_snapshot

    warm_pricing_snapshot(repo_path)


@asynccontextmanager
async def _lifespan(server: FastMCP):
    """Initialize DB engine, session factory, and FTS synchronously on startup.

    Vector store loading is deferred to a background asyncio task so the
    server starts accepting tool calls immediately.  search_codebase awaits
    _state._vector_store_ready before querying the vector store.
    """

    # --- Workspace detection ------------------------------------------------
    if _state._force_single_repo:
        ws_root, ws_config, ws_repo_alias = None, None, None
    else:
        ws_root, ws_config, ws_repo_alias = _detect_workspace(_state._repo_path)

    _release_task = asyncio.create_task(_watch_server_currency(), name="server-currency")
    store_error: StoreUnavailableError | None = None
    _state._serving_no_index = False
    _state._store_error = None

    if ws_root is not None and ws_config is not None:
        # Workspace mode — use RepoRegistry for multi-repo serving
        shared_db_url = get_configured_db_url()
        registry = workspace_registry(ws_root, ws_config, ws_repo_alias, shared_db_url)

        # Eagerly load the default repo so tools work immediately. A store
        # that cannot open is served below as no index; any other failure
        # leaves the lifespan before its teardown, so the background tasks are
        # cancelled by hand or they outlive the loop.
        try:
            default_ctx = await registry.get_default()
        except (*STORE_OPEN_ERRORS, LookupError) as exc:
            # LookupError: the shared store has no row for the default repo.
            store_error = _store_unavailable(
                None if shared_db_url else str(ws_root),
                str(ws_root),
                exc,
                reason="workspace_default_failed",
            )
            with contextlib.suppress(Exception):
                await registry.close()
        except BaseException:
            await _abort_startup(_release_task)
            raise

    if ws_root is not None and ws_config is not None and store_error is None:
        publish_workspace_state(registry, default_ctx, ws_root)

        # Load cross-repo enricher (Phase 3 + 4)
        try:
            from repowise.server.mcp_server._enrichment import CrossRepoEnricher

            enricher = CrossRepoEnricher.for_workspace(ws_root)
            if enricher.has_data or enricher.has_contract_data or enricher.has_system_graph:
                _state._cross_repo_enricher = enricher
                _log.info(
                    "Cross-repo enricher loaded: %d co-change edges, %d package deps, %d contract links",
                    len(enricher._co_changes),
                    len(enricher._package_deps),
                    len(enricher._contract_links),
                )
        except Exception:
            _log.debug("Cross-repo enricher not available", exc_info=True)

        _log.info(
            "repowise MCP: workspace mode — %d repos, default='%s'",
            len(ws_config.repos),
            registry.get_default_alias(),
        )

        yield

        await _stop_index_warmup()
        await _cancel_task(_release_task)
        _state._cross_repo_enricher = None
        # The test-impact join holds its own session per consumer repo.
        from repowise.server.mcp_server._test_impact import close_test_impact_indexes

        await close_test_impact_indexes()
        await registry.close()
        await close_own_index_contexts()
        _state._registry = None
        _state._workspace_root = None
        return

    # --- Single-repo mode, or a workspace whose default store cannot open -----
    configured_db_url = get_configured_db_url()

    if store_error is None:
        engine, store_error = await _open_single_repo_store(configured_db_url)
    if store_error is not None:
        engine = await _serve_no_index(store_error, _release_task)

    _state._session_factory = async_sessionmaker(
        engine, expire_on_commit=False, class_=AsyncSession
    )

    await _state.publish_served_repo_id(_state._session_factory)

    _state._fts = FullTextSearch(engine)
    try:
        await _state._fts.ensure_index()
    except Exception:
        # Every tool this server exposes was unreachable when this raised
        # (issue #1309), including the ones that never touch the index. The
        # instance is kept: its search still runs against whatever shape the
        # index is in, and the vector arm answers alongside it.
        _log.warning("repowise MCP: full-text index unavailable", exc_info=True)

    # Seed InMemory placeholder so tools that don't need vector search
    # can start immediately, before the background load completes.
    # decision_store is repointed to the same store — no separate table.
    _placeholder = InMemoryVectorStore(embedder=KeylessEmbedder())
    _state._vector_store = _placeholder
    _state._decision_store = _placeholder

    # Defer embedder resolution + the store open to a background task so
    # the server starts accepting connections without blocking on disk I/O.
    _state._vector_store_ready = asyncio.Event()
    _bg_task = asyncio.create_task(_load_vector_stores(_state._repo_path))
    _warm_savings_pricing(_state._repo_path)
    _log.info("repowise MCP: ready (vector stores loading in background)")

    yield

    await _stop_index_warmup()
    await _cancel_task(_release_task)
    await _cancel_task(_bg_task)
    _state._served_repo_id = None

    await close_own_index_contexts()
    await engine.dispose()
    # _decision_store is an alias for _vector_store — close only once.
    await _state._vector_store.close()


# ---------------------------------------------------------------------------
# Create the MCP server
# ---------------------------------------------------------------------------


class _RepowiseMCP(FastMCP):
    """FastMCP plus the HTTP bearer gate and per-call principal scope.

    Both are inert without an authenticated HTTP principal, so stdio and an
    unconfigured HTTP server behave exactly like plain FastMCP.
    """

    def streamable_http_app(self):  # type: ignore[override]
        from repowise.server.mcp_server._http_auth import gate

        return gate(super().streamable_http_app(), self.settings.streamable_http_path)

    def sse_app(self, mount_path: str | None = None):  # type: ignore[override]
        from repowise.server.mcp_server._http_auth import gate

        return gate(super().sse_app(mount_path), self.settings.sse_path)

    async def run_sse_async(self, mount_path: str | None = None) -> None:  # type: ignore[override]
        await self._serve_http(self.sse_app(mount_path))

    async def run_streamable_http_async(self) -> None:  # type: ignore[override]
        await self._serve_http(self.streamable_http_app())

    async def _serve_http(self, app: Any) -> None:
        """The SDK's uvicorn run, with proxy headers off: the keyless gate
        decides from the socket peer (``deps.client_is_local``), and uvicorn's
        default rewrites a loopback peer from ``X-Forwarded-For``."""
        import uvicorn

        config = uvicorn.Config(
            app,
            host=self.settings.host,
            port=self.settings.port,
            log_level=self.settings.log_level.lower(),
            proxy_headers=False,
        )
        await uvicorn.Server(config).serve()

    def _request_principal(self) -> Any:
        try:
            request = self._mcp_server.request_context.request
        except LookupError:
            return None
        state = getattr(request, "scope", {}).get("state") or {}
        return state.get("principal")

    def _client_slug(self) -> str | None:
        """The agent slug of the client in this request, or None outside one."""
        try:
            session = self._mcp_server.request_context.session
        except LookupError:
            return None
        from repowise.core.agents.identity import resolve_client_identity

        info = getattr(getattr(session, "client_params", None), "clientInfo", None)
        return resolve_client_identity(getattr(info, "name", None))

    def _listing(self, principal: Any) -> Callable[[str], bool]:
        """Whether this request's session lists a tool: its client's profile
        (:func:`session_tool_names`), then *principal*'s tool scope.

        One test for ``tools/list`` and for the tools a response may name
        (``_tool_selection.tool_listed``). The profile resolves on first use.
        """
        from repowise.server.mcp_server._tool_selection import session_tool_names

        client = self._client_slug()
        resolved: list[frozenset[str] | None] = []
        authorizer = None
        if principal is not None:
            from repowise.server.auth import get_authorizer

            authorizer = get_authorizer()

        def listed(name: str) -> bool:
            if client is not None:
                if not resolved:
                    resolved.append(session_tool_names(client))
                if resolved[0] is not None and name not in resolved[0]:
                    return False
            if principal is None:
                return True
            from repowise.server.mcp_server._http_auth import tool_allowed

            return tool_allowed(principal, name, authorizer)

        return listed

    async def list_tools(self):  # type: ignore[override]
        from repowise.server.mcp_server._tool_selection import (
            mark_always_loaded,
            single_repo_schemas,
        )

        tools = single_repo_schemas(mark_always_loaded(await super().list_tools()))
        listed = self._listing(self._request_principal())
        return [t for t in tools if listed(t.name)]

    async def call_tool(self, name: str, arguments: dict[str, Any]):  # type: ignore[override]
        from repowise.server.mcp_server import _tool_loading, _warmup

        _warmup.call_started()
        # Before the imports below: one the worker is running would hold this thread.
        await _tool_loading.ready()

        from repowise.server.mcp_server import _argument_shapes, _tool_selection
        from repowise.server.mcp_server._enrichment import reload_if_changed

        tool = self._tool_manager.get_tool(name)
        if tool is not None and isinstance(arguments, dict):
            arguments = _argument_shapes.normalize(
                arguments, tool.fn_metadata.arg_model, list(tool.parameters.get("properties", {}))
            )
        else:
            _argument_shapes.clear()  # no earlier call's unknown keys on this one
        # Before the access check, which reads the members the data names.
        await reload_if_changed(_state._cross_repo_enricher, _state._registry)
        principal = self._request_principal()
        if principal is not None and _state._registry is not None:
            # Repo checks read ids synchronously; a shared store's are read
            # here. Unreadable, an id stays unknown and its check refuses.
            try:
                await _state._registry.ensure_repo_ids()
            except STORE_OPEN_ERRORS:
                _log.warning("repowise MCP: could not read repository ids", exc_info=True)
        binding = None
        if "repo" in arguments and not arguments["repo"]:
            # An empty repo is a call without one, here as in the auth check.
            arguments = {k: v for k, v in arguments.items() if k != "repo"}
        if _state._registry is not None:
            with contextlib.suppress(LookupError):  # no request in flight
                binding = await _caller_repo.caller_binding(
                    self._mcp_server.request_context, _state._registry, _readable(principal)
                )
            if arguments.get("repo") and binding is not None:
                # A named repo (or "all") answers itself and is auth-checked itself:
                # the binding only says which repo is this session's default
                # (default_repo, is_default), with no worktree and no note.
                binding = _caller_repo.Binding(binding.alias)
        # Bound before the auth check, so a repo-less call is checked against the repo it reads.
        tokens = _caller_repo.bind(binding)
        # Hints in the response name only tools this session is listed (tool_listed).
        listing = _tool_selection.call_listing.set(self._listing(principal))
        try:
            return await self._authorized_call(principal, name, arguments, tool)
        finally:
            _tool_selection.call_listing.reset(listing)
            _caller_repo.unbind(tokens)
            _argument_shapes.clear()

    async def _authorized_call(
        self, principal: Any, name: str, arguments: dict[str, Any], tool: Any
    ):
        from repowise.server.mcp_server import _argument_shapes

        if principal is not None:
            from mcp.server.fastmcp.exceptions import ToolError

            from repowise.server.mcp_server._http_auth import call_denial

            denial = call_denial(principal, name, arguments)
            if denial is not None:
                raise ToolError(denial)
        from repowise.server.auth import current_principal

        reset = current_principal.set(principal)
        try:
            if tool is not None and isinstance(arguments, dict):
                rejected = _argument_shapes.validation_errors(tool, arguments)
                if rejected:
                    # FastMCP would raise before any layer of ours ran: no
                    # telemetry, and pydantic's text as an isError result.
                    # Run the layers instead; the failure shield answers with
                    # the invalid_args reply in place of the tool body. With
                    # no arguments, the layers file it under the default repo.
                    _argument_shapes.reject(name, rejected, tool.parameters)
                    return tool.fn_metadata.convert_result(await tool.fn())
            return await super().call_tool(name, arguments)
        finally:
            current_principal.reset(reset)


def _readable(principal: Any) -> Callable[[str], bool] | None:
    """Whether a repo-checked *principal* may read an alias, else None (no check).

    The caller's binding applies it whatever the tool, so even list_repos, which
    skips the repo check, cannot tell which repos a refused ?repo= or root names.
    """
    from repowise.server.auth import authorize_repo, checks_repo_access

    if principal is None or not checks_repo_access(principal):
        return None
    registry = _state._registry
    return lambda alias: authorize_repo(principal, (registry.repo_id(alias), alias))


mcp = _RepowiseMCP(
    "repowise",
    instructions=server_instructions(None),
    lifespan=_lifespan,
)
mcp._mcp_server.notification_handlers[mcp_types.RootsListChangedNotification] = (
    _caller_repo.roots_changed
)

#: The instructions one session's client reads, by its agent slug. Set with
#: the boot selection; None (no selection yet) sends the boot text to all.
_client_instructions: Callable[[str], str] | None = None

#: Clients that repeat the instructions under every tool they list (Codex
#: appends them to each tool it discovers), so a full text is paid once per
#: tool. They get the brief text: the first line alone, since a line repeated
#: under every tool reads as tool output and agents relay it.
_PER_TOOL_INSTRUCTION_CLIENTS = frozenset({"codex"})


def _select_surface(
    repo_path: str | None, tools: str | list[str] | None, *, defer: bool = False
) -> set[str]:
    """Trim *mcp* to the selected surface and set the instructions it sends.

    The boot text names the boot surface. A session's own text names only the
    tools its client is listed (:func:`session_tool_names`), so a client given
    the core profile is not told to call a tool it never sees. *defer* is
    ``ensure_surface``'s.
    """
    global _client_instructions
    from repowise.server.mcp_server import _tool_selection

    enabled = _tool_selection.apply_tool_selection(
        mcp, repo_path=repo_path, override=tools, defer=defer
    )
    workspace = bool(_tool_selection._selected_surface and _tool_selection._selected_surface[0])
    repo_line = decisions_line(repo_path)
    indexed = _has_index(repo_path, workspace=workspace)
    root = None if workspace else _root_outside_cwd(repo_path)
    member_roots = _member_roots_outside_cwd(repo_path) if workspace else ()

    def text(served: Iterable[str], *, brief: bool = False) -> str:
        return server_instructions(
            served,
            repo_line=repo_line,
            workspace=workspace,
            extra=_setup_extra(repo_path),
            brief=brief,
            indexed=indexed,
            root=root,
            member_roots=member_roots,
        )

    mcp._mcp_server.instructions = text(enabled)

    def for_client(client: str) -> str:
        listed = _tool_selection.session_tool_names(client)
        return text(
            enabled if listed is None else listed,
            brief=client in _PER_TOOL_INSTRUCTION_CLIENTS,
        )

    _client_instructions = for_client
    return enabled


def _has_index(repo_path: str | None, *, workspace: bool) -> bool | None:
    """Whether the served repo (in a workspace, any member) holds an indexed
    repository; ``None`` when that cannot be read, which keeps the no-index line.

    Any repository row counts: a store whose one row names another path (an
    index built elsewhere and moved here) is still served (``_default_repo``).
    A read-only stdlib read, so the handshake never writes or waits on a lock.
    """
    if not repo_path or get_configured_db_url() is not None:
        return None  # a configured store is not this directory's to judge
    paths = [repo_path]
    if workspace:
        ws_root, ws_config, _alias = _detect_workspace(repo_path)
        if ws_config is None:
            return None
        paths = [str(ws_root / entry.path) for entry in ws_config.repos]
    # One read per member until one is indexed; a workspace has a handful.
    # An unreadable member does not hide an indexed one after it.
    unknown = False
    for path in paths:
        found = has_repo_index(path) and _store_has_repository(get_repo_db_path(path))
        if found:
            return True
        unknown = unknown or found is None
    return None if unknown else False


def _store_has_repository(db: Path) -> bool | None:
    """Whether the store at *db* has a repository row; ``None`` when unreadable."""
    if not db.is_file():
        return False
    try:
        with contextlib.closing(
            sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=0.5)
        ) as conn:
            return conn.execute("SELECT 1 FROM repositories LIMIT 1").fetchone() is not None
    except sqlite3.Error:
        return None


def _member_roots_outside_cwd(repo_path: str | None) -> list[tuple[str, str]]:
    """Each workspace repo's (alias, root) whose root does not hold the cwd.

    Workspace replies give paths relative to their repo (the call's ``repo``,
    or a row's ``repo`` on ``repo="all"``); an agent can join the two into a
    file only when it knows each root.
    """
    if not repo_path:
        return []
    ws_root, ws_config, _alias = _detect_workspace(repo_path)
    if ws_config is None:
        return []
    try:
        cwd = Path.cwd().resolve()
        roots = [(e.alias, (ws_root / e.path).resolve()) for e in ws_config.repos]
    except OSError:
        return []
    return [(alias, str(root)) for alias, root in roots if not cwd.is_relative_to(root)]


def _root_outside_cwd(repo_path: str | None) -> str | None:
    """The served root when the server runs outside it, else ``None``.

    Replies give repo-relative paths. An agent whose working directory is the
    root (how hosts launch a project's servers) resolves them as they are; one
    working from elsewhere needs the root named. A worktree served from its
    main checkout's index answers for the worktree, so that is the root.
    """
    if not repo_path:
        return None
    from repowise.server.mcp_server import _checkout

    caller = _checkout._server_caller
    try:
        root = Path(caller.caller if caller else repo_path).resolve()
        cwd = Path.cwd().resolve()
    except OSError:
        return None
    return None if cwd.is_relative_to(root) else str(root)


def _setup_extra(repo_path: str | None) -> list[str]:
    """The temporary setup line while the agent pass is offered, else nothing.

    Read at each handshake from the last full read (``core.setup_state``), so
    the line drops the session after setup is done or dismissed.
    """
    from repowise.core.setup_state import MCP_SETUP_LINE, offered_steps

    try:
        return [MCP_SETUP_LINE] if offered_steps(repo_path) else []
    except Exception:  # an optional line must never stop a handshake
        return []


class _ClientSession(ServerSession):
    """A session that answers ``initialize`` with its own client's instructions.

    The initialize reply carries the instructions and is the first moment the
    server knows the client, so the text is chosen there. Other servers in the
    process, and this one before any selection, keep the SDK's behaviour.
    """

    async def _received_request(self, responder: Any) -> None:
        request = responder.request.root
        if (
            isinstance(request, mcp_types.InitializeRequest)
            and _client_instructions is not None
            and self._init_options.server_name == mcp.name
        ):
            from repowise.core.agents.identity import resolve_client_identity

            # This leans on SDK internals; if they move, the boot text goes out
            # rather than the handshake failing.
            try:
                client = resolve_client_identity(request.params.clientInfo.name)
                self._init_options = self._init_options.model_copy(
                    update={"instructions": _client_instructions(client)}
                )
            except Exception:
                _log.warning("repowise MCP: sending the boot instructions", exc_info=True)
        await super()._received_request(responder)

    async def _received_notification(self, notification: Any) -> None:
        await super()._received_notification(notification)
        # The client has the initialize reply: build the index caches while it
        # reads the tool list and its model plans the first call.
        if (
            isinstance(notification.root, mcp_types.InitializedNotification)
            and self._init_options.server_name == mcp.name
        ):
            from repowise.server.mcp_server import _tool_loading, _warmup

            _warmup.start()
            _tool_loading.start()


# The low-level server builds each session from this module name; there is no
# session-class hook. Read at session creation, so every transport gets it.
_lowlevel.ServerSession = _ClientSession
_share_lifespan(mcp._mcp_server)
# FastMCP takes no version argument, and without one the handshake's
# serverInfo.version reports the installed ``mcp`` SDK's version.
mcp._mcp_server.version = __version__


# ---------------------------------------------------------------------------
# Server entry points
# ---------------------------------------------------------------------------


def create_mcp_server(
    repo_path: str | None = None,
    tools: str | list[str] | None = None,
    workspace_mode: bool = True,
) -> FastMCP:
    """Create and return the MCP server instance, optionally scoped to a repo.

    ``tools`` is an optional surface override (an explicit allowlist, ``+``/``-``
    deltas, or ``"all"``); when omitted the ``mcp.tools`` config block is used.
    """
    _state._repo_path = repo_path
    _state._force_single_repo = not workspace_mode
    from repowise.server.mcp_server import ensure_full_surface

    # Tool modules import lazily now, so a server has to ask for the full
    # surface before it can advertise (or trim) it.
    ensure_full_surface()
    _select_surface(repo_path, tools)
    return mcp


#: Depth bound when unwrapping nested task-group failures. Groups nest one or
#: two deep in practice; the cap only stops a pathological cycle from hanging.
_MAX_GROUP_DEPTH = 10

#: Host values FastMCP's own default construction already treats as local.
_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")

#: ``allowed_hosts``/``allowed_origins`` patterns for the loopback callers a
#: non-loopback bind should still accept (e.g. an SSH tunnel or a client
#: running on the same box as the server).
_LOOPBACK_ALLOWLIST_PATTERNS = ("127.0.0.1:*", "localhost:*", "[::1]:*")


def _bracket_if_ipv6(host: str) -> str:
    """Bracket a bare IPv6 literal to match the ``Host``/``Origin`` header shape a client sends.

    ``TransportSecurityMiddleware`` matches by ``host.startswith(base + ":")``
    (see ``mcp/server/transport_security.py``), so an allowlist entry has to
    be shaped exactly like the wire value. A client connecting to an IPv6
    literal sends a bracketed Host header (``[2001:db8::1]:7338``), which
    never starts with a bare ``2001:db8::1:`` — hostnames and IPv4 addresses
    never contain a colon, so any colon in ``host`` here means IPv6.
    """
    if ":" in host and not host.startswith("["):
        return f"[{host}]"
    return host


def _configure_transport_security(host: str) -> None:
    """Widen the DNS-rebinding ``Host`` allowlist to match ``--host``.

    ``FastMCP`` builds ``mcp.settings.transport_security`` at import time,
    before any CLI ``--host`` is known, so it bakes in an allowlist scoped to
    loopback only. ``run_mcp`` rebinds the socket via ``mcp.settings.host``
    later, but nothing updated the allowlist to match — so every request to a
    non-loopback ``--host`` failed ``Host`` header validation with
    ``421 Misdirected Request`` no matter what host was actually given.

    A loopback host needs no change (FastMCP's default already covers it).
    Anything else — including a concrete IPv6 literal, bracketed to match the
    header shape — gets an allowlist scoped to that host plus loopback.

    A wildcard bind (``0.0.0.0``/``::``) can't be matched by any single
    ``Host`` value, so the check is disabled rather than left permanently
    failing. That trades DNS-rebinding protection for reachability on a
    wildcard bind; the startup security warning logged elsewhere in
    ``run_mcp`` for an unauthenticated wide bind is, until #1400 lands, the
    only remaining gate on that surface — this fix is what makes it live
    traffic instead of traffic that already 421'd.
    """
    if host in _LOOPBACK_HOSTS:
        return
    if host in ("0.0.0.0", "::"):
        mcp.settings.transport_security = TransportSecuritySettings(
            enable_dns_rebinding_protection=False,
        )
        return
    base = _bracket_if_ipv6(host)
    # allowed_origins inherits the SDK's same startswith(base + ":") prefix
    # match as allowed_hosts (see _validate_origin), so e.g.
    # "http://172.21.12.48:*" also technically accepts an Origin like
    # "http://172.21.12.48:8080.evil.com". Pre-existing SDK behavior — the
    # loopback defaults FastMCP bakes in have the identical looseness — not
    # something introduced or worsened here.
    mcp.settings.transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[f"{base}:*", *_LOOPBACK_ALLOWLIST_PATTERNS],
        allowed_origins=[
            f"http://{base}:*",
            *(f"http://{p}" for p in _LOOPBACK_ALLOWLIST_PATTERNS),
        ],
    )


def group_leaves(exc: BaseException, *, _depth: int = 0) -> list[BaseException]:
    """Every non-group exception inside *exc*, outermost group flattened.

    ``mcp.run`` drives an anyio event loop, and anyio reports a child task's
    failure as an ``ExceptionGroup`` wrapping the real exception. Anything that
    reads the outermost class learns only that *a* task failed: a missing
    dependency, a permission problem and a closed pipe are indistinguishable
    after the fact.

    Returns the whole leaf set rather than the first one. The caller still
    *raises* the first, because an exception can only be one thing, but the
    siblings are what say whether a crash is one fault or several — a question
    the single-leaf unwrap could not be asked, since it discarded them before
    anything could look. A group that is empty, or nested past
    :data:`_MAX_GROUP_DEPTH`, yields itself: no leaf is a worse answer than an
    honest wrapper.
    """
    if not isinstance(exc, BaseExceptionGroup) or _depth >= _MAX_GROUP_DEPTH:
        return [exc]
    if not exc.exceptions:
        return [exc]
    return [leaf for child in exc.exceptions for leaf in group_leaves(child, _depth=_depth + 1)]


def _leaf_to_raise(leaves: list[BaseException]) -> BaseException:
    """The leaf that says what ended the run.

    An interrupt first, so Ctrl-C is still a stop whatever else failed beside
    it. Then a damaged index, the only error with recovery steps to show. Then
    the first error that is not a hang-up, then any error. A
    SystemExit, a cancellation or a broken pipe that rode along beside a real
    error is not the explanation: raised first, it filed the crash under the
    group's wrapper class, or as a closed pipe. A group with none of these
    raises its first leaf.
    """
    ranked = (
        lambda leaf: isinstance(leaf, KeyboardInterrupt),
        lambda leaf: damaged_index(leaf) is not None,
        lambda leaf: isinstance(leaf, Exception) and not is_client_closure(leaf),
        lambda leaf: isinstance(leaf, Exception),
    )
    for wanted in ranked:
        for leaf in leaves:
            if wanted(leaf):
                return leaf
    return leaves[0]


def _raise_group_leaf(
    group: BaseExceptionGroup, transport: str, leaves: list[BaseException] | None = None
) -> NoReturn:
    """Log every leaf of a failed task group and re-raise the first error.

    The first carries the class names of all of them in
    :data:`GROUP_LEAF_TYPES_ATTR`, which is what lets the layer recording the
    outcome say whether one fault or several killed the server without
    reaching back in here to re-derive it.
    """
    found = leaves if leaves is not None else group_leaves(group)
    for leaf in found:
        # A cancelled run is how a client-initiated shutdown looks, not a fault.
        if isinstance(leaf, Exception):
            # A damaged index is named with its way out by the caller: no traceback.
            trace = None if damaged_index(leaf) else leaf
            _log.error("MCP server (%s) stopped: %r", transport, leaf, exc_info=trace)
    first = _leaf_to_raise(found)
    log_outcome(SERVER_FAULT, transport, type(first).__name__)
    # Best effort: a leaf class with __slots__ refuses the attribute, and the
    # sibling names are not worth losing the exception over.
    with contextlib.suppress(AttributeError, TypeError):
        setattr(
            first,
            GROUP_LEAF_TYPES_ATTR,
            tuple(sorted({type(leaf).__name__ for leaf in found})),
        )
    raise first from group


def _warn_on_open_bind(transport: str, host: str) -> None:
    """One line when a network transport is reachable and unauthenticated."""
    if host in ("0.0.0.0", "::") and not os.environ.get("REPOWISE_API_KEY"):
        _log.warning(
            "SECURITY WARNING: MCP server (%s) is binding to %s without "
            "REPOWISE_API_KEY: requests from other machines will be refused. "
            "Set REPOWISE_API_KEY to allow them, or bind to 127.0.0.1.",
            transport,
            host,
        )


def _run_network_transport(transport: str, host: str, port: int) -> None:
    mcp.settings.host = host
    mcp.settings.port = port
    _configure_transport_security(host)
    _warn_on_open_bind(transport, host)
    mcp.run(transport=transport)


def _load_native_libraries() -> None:
    """Load numpy before the stdio transport starts reading stdin.

    On Windows, loading numpy's OpenBLAS DLL while a read is pending on the
    stdin pipe never returns: its start-up waits behind the read, the read
    waits for the client, the client waits for the reply. The SDK keeps a read
    pending all session, and tools first import numpy mid-call (networkx
    pagerank, the vector store), so that call hung. Any thread hangs; only
    loading it before a read is pending avoids it. numpy alone covers what
    tools load (pagerank, the vector store) in about 0.15 s. scipy's own
    Fortran modules (``scipy.linalg``, ``scipy.stats``) hang too; a tool that
    starts importing one adds it here.
    """
    from repowise.core.blas_threads import limit_blas_threads

    limit_blas_threads()  # before numpy, even when run_mcp is reached without the CLI
    # A broken install fails in the tool that needs it, not at startup.
    with contextlib.suppress(ImportError):
        import numpy  # noqa: F401


def _run_stdio_transport() -> int:
    """Run the stdio transport; returns how many stray stdout writes it saw."""
    # stdout is the JSON-RPC channel on stdio, so every log line written there
    # arrives at the client as a malformed protocol frame. Move the log sinks
    # to stderr before anything can log.
    from repowise.server.mcp_server._stdio_logging import route_logging_to_stderr

    route_logging_to_stderr()
    # stdio servers are spawned per-session by the MCP client; when the client
    # dies abnormally the stdio loop doesn't exit (and Windows never kills
    # children), leaking servers that hold wiki.db handles. The watchdog exits
    # this process once the client is gone.
    from repowise.server.mcp_server._watchdog import start_parent_watchdog

    start_parent_watchdog()
    _load_native_libraries()
    # The SDK writes frames through stdout's buffer, so anything arriving at
    # the text layer is a stray print. The guard moves it to stderr, counts it,
    # and the count is what names the session protocol_corrupted.
    with guard_stdout() as guard:
        mcp.run(transport="stdio")
    return guard.writes


def run_mcp(
    transport: str = "stdio",
    repo_path: str | None = None,
    host: str = "127.0.0.1",
    port: int = 7338,
    tools: str | list[str] | None = None,
    workspace_mode: bool = True,
) -> str:
    """Run the MCP server with the specified transport, and name how it ended.

    ``tools`` overrides which tools are advertised (see
    :func:`repowise.server.mcp_server._tool_selection.apply_tool_selection`);
    when omitted, the ``mcp.tools`` config block is honoured.

    Returns one of the outcomes in :mod:`._transport`. A client closing a
    transport it owns is one of them and returns normally: it is how a stdio
    session ends, and raising there made an ordinary hang-up look like the
    crash a host should respawn on. Only a genuine fault still raises.

    A task-group failure is unwrapped over the whole body, not around ``mcp.run``
    alone: surface construction and transport security run outside that call, and
    a group raised by either escaped with its wrapper class intact. See
    :func:`_raise_group_leaf` for what travels out of one.
    """
    stray_writes = 0
    # Startup and the transport run are caught separately. Both unwrap a task
    # group, but only the run may end in a closure: a corrupt index artifact
    # read during surface construction raises EOFError, which is a hang-up
    # class, and classifying it as one would have reported a broken index as a
    # clean session and exited 0.
    try:
        _state._repo_path = repo_path
        _state._force_single_repo = not workspace_mode
        # Selection imports and attaches only the tools it can enable. A stdio
        # client may not wait for a slow start, so there the code that answers
        # the default tools loads once the client is initialized.
        _select_surface(repo_path, tools, defer=transport not in ("sse", "streamable-http"))
    except BaseExceptionGroup as group:
        _raise_group_leaf(group, transport)

    try:
        if transport in ("sse", "streamable-http"):
            _run_network_transport(transport, host, port)
        else:
            stray_writes = _run_stdio_transport()
    except BaseExceptionGroup as group:
        leaves = group_leaves(group)
        if classify_termination(transport, group, leaves=group_leaves) == CLIENT_CLOSED:
            log_outcome(CLIENT_CLOSED, transport, type(leaves[0]).__name__)
            return CLIENT_CLOSED
        _raise_group_leaf(group, transport, leaves=leaves)
    except (*client_closure_types(), OSError, SystemExit) as exc:
        # An ungrouped hang-up: the pipe broke, or the run was cancelled under
        # us. The clause names those classes rather than catching broadly, so
        # an interrupt is never swallowed here. OSError and SystemExit are in
        # it only for Windows' form of a broken pipe and rich's exit on one;
        # any other is re-raised.
        if transport != "stdio" or not is_client_closure(exc):
            raise
        log_outcome(CLIENT_CLOSED, transport, type(exc).__name__)
        return CLIENT_CLOSED

    outcome = classify_termination(transport, None, stray_writes=stray_writes)
    log_outcome(outcome, transport)
    return outcome
