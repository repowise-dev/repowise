"""Run an MCP tool function from a CLI command, against a local repo.

``mcp_tool_registry.register`` returns the decorated function unchanged — it
only records it, and the FastMCP binding happens later at ``apply()``. So every
tool is a plain ``async def f(...) -> dict`` that a command can await directly,
and ``ask`` / ``context`` / ``symbol`` / ``why`` need no second implementation
of anything the MCP server already does.

The one thing a tool cannot supply itself is its resources: it reads a session
factory, a full-text index and a vector store out of ``mcp_server._state``,
which the MCP server's lifespan normally publishes.
:func:`repowise.server.mcp_server._state.init_tool_state` is the existing publisher for
exactly that, and this module is the CLI's caller of it — the same wiring the
HTTP server's chat router already does, built from the same pieces
``search_cmd`` builds its own store from.

Deliberately *not* set: ``_vector_store_ready`` and ``_converter_import_ready``. Those
are the MCP server's signals that a background load has finished, and a command
here loads synchronously before it calls anything, so there is nothing to wait
for. ``tool_search._wait_for_vector_state`` skips the wait when they are
``None``, which is the state a fresh process is already in.

Single-repo by default: ``--repo`` on these commands picks *which repo's*
resources get wired. A caller passing ``workspace_root`` gets the MCP server's
workspace registry instead, defaulting to that repo, so a tool reading the
other members (``get_answer``'s document leg) sees them. A tool that needs
cross-repo fan-out (``repo="all"``) is still MCP-only.
"""

from __future__ import annotations

import contextlib
import inspect
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from repowise.cli.helpers import run_async


class ToolReply(dict):
    """A tool's reply, plus the reason it noted when the reply is an error.

    Over MCP the reason a tool notes with ``error_reply`` (or the failure
    shield notes for an exception) becomes the ``mcp_tool_call`` event's
    ``error_reason``. A bridged call has no such event, so the reason rides out
    on the reply as an attribute: the dict itself, and so every JSON document
    built from it, is unchanged. ``_tool_adapters`` ends the command with it as
    the run's ``failure_reason``.
    """

    error_reason: str | None = None


async def _acall_tool(
    repo_path: Path,
    factory: Callable[[], Awaitable[dict]],
    tool_name: str,
    workspace_root: Path | None = None,
    reads_vectors: bool | None = None,
    arguments: Mapping[str, Any] | None = None,
) -> dict:
    """Await the tool inside an MCP invocation, so the reason it notes is kept.

    Only the invocation's context is opened. The layers that turn it into an
    ``mcp_tool_call`` event and savings rows wrap the tool at ``apply()``, and
    a bridged call awaits the undecorated function, so none of them run here.
    """
    from repowise.server.mcp_server._savings import interaction

    with interaction.begin(tool_name) as live:
        result = await _acall_wired(
            repo_path, factory, tool_name, workspace_root, reads_vectors, arguments
        )
    if not isinstance(result, dict):
        return result
    reply = ToolReply(result)
    reply.error_reason = live.error_reason
    return reply


async def _acall_wired(
    repo_path: Path,
    factory: Callable[[], Awaitable[dict]],
    tool_name: str,
    workspace_root: Path | None,
    reads_vectors: bool | None,
    arguments: Mapping[str, Any] | None,
) -> dict:
    """Wire tool state for *repo_path*, await ``factory()``, then tear down."""
    if reads_vectors is None:
        reads_vectors = tool_name in _VECTOR_TOOLS
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from repowise.cli.helpers import get_db_url_for_repo, reconcile_schema_best_effort
    from repowise.core.persistence import FullTextSearch, create_engine
    from repowise.server.mcp_server._failure_shield import _shape_exception

    # Not via ``chat_tools``: that module imports the HTTP auth stack.
    from repowise.server.mcp_server._state import init_tool_state, publish_served_repo_id

    engine = None
    store = None
    registry = None
    # The MCP surface composes every tool as
    # ``_savings_instrument(_failure_shield(fn))`` at ``apply()`` time, so an
    # MCP client never sees a raw exception: a repo with a ``.repowise/``
    # directory but no built database comes back as a shaped "no index yet,
    # run repowise init" dict. A CLI command awaiting the tool function
    # directly gets the undecorated one, and would print a traceback with an
    # **empty stdout** — the state a caller cannot distinguish from a crash,
    # which is what every early return in these commands exists to avoid.
    #
    # The shield covers the setup as well as the call. Resolving the DB URL,
    # opening the store and building the embedder all touch config and disk,
    # and a failure there is the same condition from the caller's side.
    try:
        registry = await _open_workspace(repo_path, workspace_root) if workspace_root else None
        if registry is None:
            db_url = get_db_url_for_repo(repo_path)
            # Mirrors the MCP server's lifespan (``_server.py``), which every
            # tool reached through MCP already gets. Every tool's first query
            # is ``select(Repository)``, so without this the whole CLI tool
            # surface — ask, context, symbol, why, search, risk — fails on a
            # raw ``no such column`` before it reads a single page.
            await reconcile_schema_best_effort(db_url)
            engine = create_engine(db_url)
            session_factory = async_sessionmaker(
                engine, expire_on_commit=False, class_=AsyncSession
            )
            store = await _open_vector_store(repo_path)
            if reads_vectors:
                store = await _connect_or_degrade(store)
            init_tool_state(
                session_factory,
                FullTextSearch(engine),
                store,
                # The server points both at one store: decisions live in the
                # same table under a "decision:" namespace, not a separate one.
                decision_store=store,
                repo_path=str(repo_path),
            )
            # Live reads (lines, references) follow this checkout, not the
            # path a copied or moved index was built at, as through MCP.
            await publish_served_repo_id(session_factory)
            with contextlib.suppress(Exception):
                from repowise.core.persistence import get_session as _get_db_session
                from repowise.server.mcp_server._helpers import active_repo_id

                async with _get_db_session(session_factory) as _session:
                    repo_id = await active_repo_id(_session)
                if repo_id is not None:
                    from repowise.server.mcp_server import _state as _mcp_state

                    if _mcp_state._fts is not None:
                        _mcp_state._fts._repository_id = repo_id
        return _budgeted(tool_name, await factory(), arguments)
    except Exception as exc:
        return _shape_exception(tool_name, exc, long_running=False)
    finally:
        if registry is not None:
            with contextlib.suppress(Exception):
                await registry.close()
            _close_workspace()
        close = getattr(store, "close", None)
        if close is not None:
            # Teardown of a store the tool already answered from must not turn
            # a good result into a traceback.
            with contextlib.suppress(Exception):
                await close()
        if engine is not None:
            with contextlib.suppress(Exception):
                await engine.dispose()


async def _open_workspace(repo_path: Path, ws_root: Path) -> Any:
    """Serve the workspace at *ws_root* the way the MCP server does, or ``None``.

    The registry defaults to *repo_path*, so the tool answers about that repo
    and reads the other members where it reads across a workspace. ``None``
    when *repo_path* is not a member, and when its store cannot open, where
    the single-repo wiring reports why as it always has.
    """
    from sqlalchemy.exc import OperationalError

    from repowise.core.persistence.database import get_configured_db_url
    from repowise.core.workspace import WorkspaceConfig
    from repowise.server.mcp_server import _state
    from repowise.server.mcp_server._server import publish_workspace_state, workspace_registry

    ws_config = WorkspaceConfig.load(ws_root)
    here = repo_path.resolve()
    alias = next(
        (e.alias for e in ws_config.repos if (ws_root / e.path).resolve() == here), None
    )
    if alias is None:
        return None
    # The registry's embedder resolves its configuration from this repo.
    _state._repo_path = str(repo_path)
    registry = workspace_registry(ws_root, ws_config, alias, get_configured_db_url())
    try:
        default_ctx = await registry.get_default()
    except BaseException as exc:
        with contextlib.suppress(Exception):
            await registry.close()
        # The lifespan's "store cannot open" set: served without the workspace.
        if isinstance(exc, (OSError, OperationalError, LookupError)):
            return None
        raise
    publish_workspace_state(registry, default_ctx, ws_root)
    return registry


def _close_workspace() -> None:
    """Back to single-repo state, which is what the next call in a process expects."""
    from repowise.server.mcp_server import _state

    _state._registry = None
    _state._workspace_root = None
    _state._vector_store_ready = None


def _budgeted(tool_name: str, result: dict, arguments: Mapping[str, Any] | None) -> dict:
    """Apply the tool's response budget, which the MCP middleware would have.

    A CLI command awaits the undecorated tool function, so none of the
    middleware runs. Budgeting is the one layer that has to: ``repowise search
    --format json`` is read by agents, and an unbounded response is the failure
    the shared contract exists to prevent.

    *arguments* are the ones the command passed the tool. They pick the
    expansion tier and the requested projections, so ``context --include``
    gets the budget the same call gets over MCP. The signature stays empty:
    that is how the budget tells a bridged call from an MCP one, whose
    commands print the omission marker and skip the hooks that reshape an
    MCP answer, and the budget then reads the arguments as keywords.
    """
    from repowise.server.mcp_server._budget import enforce_response_budget

    def _call() -> None:
        pass

    return enforce_response_budget(
        tool_name,
        result,
        signature=inspect.signature(_call),
        args=(),
        kwargs=dict(arguments or {}),
    )


#: Tools whose answer reads the vector store. Only these open it up front:
#: loading it reads the whole matrix, which every other tool skips.
_VECTOR_TOOLS = frozenset({"search_codebase", "get_answer"})


async def _connect_or_degrade(store: Any) -> Any:
    """Open the vector store now, or fall back and say so in ``_meta``.

    The store loads lazily, so an unreadable one (or a LanceDB store that
    cannot be converted) only fails on first use. A vector tool makes that
    use, so it is made here, where a failure can still be reported instead of
    passing for healthy.
    """
    from repowise.core.persistence.vector_store import InMemoryVectorStore, NumpyVectorStore

    if not isinstance(store, NumpyVectorStore):
        return store
    try:
        await store.open()
        return store
    except Exception as exc:
        # The tool still answers from full-text search.
        from repowise.server.mcp_server._server import _mark_vector_store_unreadable

        _mark_vector_store_unreadable(exc)
        return InMemoryVectorStore(embedder=store._embedder)


async def _open_vector_store(repo_path: Path) -> Any:
    """The repo's vector store, or an in-memory one when there is none.

    Mirrors the MCP server's ``_load_vector_stores`` rather than
    ``search_cmd._search_semantic``: the difference is that ``search`` decides
    for itself whether a keyless store is worth ranking on, while the tools
    make that judgement internally. Building the store the way the server does
    is what keeps a CLI answer and an MCP answer the same answer.
    """
    from repowise.cli.providers.embedders import build_embedder, resolve_embedder_for_repo
    from repowise.core.persistence.vector_store import InMemoryVectorStore

    # Both halves read ``<repo>/.repowise/.env`` themselves rather than the
    # process environment, which is why this path needs no ``load_dotenv``:
    # the tools serve one repo per call, and merging a repo's keys into
    # ``os.environ`` is first-writer-wins for the life of the process.
    requested = resolve_embedder_for_repo(repo_path)
    embedder = build_embedder(requested, repo_path)
    _publish_embedder_status(requested, embedder)
    from repowise.server.mcp_server import _state

    _state._vector_store_errors.pop("", None)
    from repowise.core.persistence.vector_store.numpy_store import (
        NumpyVectorStore,
        store_on_disk,
        vectors_dir,
    )

    store_dir = vectors_dir(repo_path)
    if store_on_disk(store_dir):
        # Not opened here: see ``_connect_or_degrade``.
        return NumpyVectorStore(store_dir, embedder=embedder)
    return InMemoryVectorStore(embedder=embedder)


def _publish_embedder_status(requested: str, embedder: Any) -> None:
    """Record whether the embedder we got is the one the repo asked for.

    ``build_meta`` reads ``_state._embedder_status`` to put ``embedder_degraded``
    into every tool's ``_meta``, and only the MCP server's own
    ``_resolve_embedder`` ever set it. Without this, a repo pinned to an
    embedder whose key has gone away answers off keyless vectors and the
    payload looks identical to a healthy one — the exact condition #306 added
    the field for, and (per the keyless-embedder work) the common case rather
    than the rare one.
    """
    from repowise.core.providers.embedding import KeylessEmbedder
    from repowise.server.mcp_server import _state

    wanted_mock = not requested or requested == "mock"
    degraded = not wanted_mock and isinstance(embedder, KeylessEmbedder)
    status: dict[str, Any] = {
        "active": "mock" if isinstance(embedder, KeylessEmbedder) else requested,
        "requested": requested or None,
        "degraded": degraded,
    }
    if degraded:
        status["reason"] = (
            f"Configured embedder {requested!r} could not be built, so this "
            "answer used keyless vectors and no semantic retrieval."
        )
    _state._embedder_status = status


def call_tool(
    repo_path: Path,
    factory: Callable[[], Awaitable[dict]],
    tool_name: str,
    *,
    workspace_root: Path | None = None,
    reads_vectors: bool | None = None,
    arguments: Mapping[str, Any] | None = None,
) -> dict:
    """Run one MCP tool coroutine against *repo_path* and return its dict.

    *factory* is called (not awaited) inside the event loop after the tool
    state is published, so it must be a zero-argument callable returning the
    coroutine — building the coroutine eagerly at the call site would be
    harmless today but would run any future eager work before the wiring.

    *tool_name* names the tool in a shaped internal-error response, matching
    what the MCP failure shield would have said.

    *workspace_root* serves the tool with that workspace, defaulting to
    *repo_path*, as the MCP server would, so a tool that reads across members
    sees them all.

    *reads_vectors* overrides whether the call opens the vector store up front,
    which by default follows *tool_name*: a ``search_codebase`` call in symbol
    or path mode never reads it, and opening it costs about two seconds.

    *arguments* are the keyword arguments *factory* passes the tool, which the
    response budget reads as the MCP middleware would. Without them the call
    is budgeted at the default tier with nothing requested.
    """
    return run_async(
        _acall_tool(repo_path, factory, tool_name, workspace_root, reads_vectors, arguments)
    )


__all__ = ["ToolReply", "call_tool"]
