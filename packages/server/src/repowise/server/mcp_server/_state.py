"""Shared mutable state for the MCP server — set during lifespan."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from repowise.core.persistence.crud.host_authority import DecisionAuthority

# Deferred deliberately: this module is the one submodule the package imports
# eagerly (every other module reads its globals), and pulling sqlalchemy in for
# an annotation alone accounted for ~340ms of the ~345ms it used to cost. The
# annotations are strings under `from __future__ import annotations` and are
# never evaluated at runtime.
_session_factory: async_sessionmaker[AsyncSession] | None = None
_vector_store: Any = None
_decision_store: Any = None
_fts: Any = None
_repo_path: str | None = None
# Id of the served checkout's row: the only one its own store holds, or the one
# stored at its path in a configured database (set by publish_served_repo_id).
# Only that row's live reads follow ``_repo_path`` when its stored local_path
# differs; see _meta.served_root.
_served_repo_id: str | None = None
# When set, the server skips workspace auto-detection even if the path is
# inside a workspace root. This backs the CLI's `--no-workspace` escape hatch.
_force_single_repo: bool = False
# Set by _lifespan when the directory has no .repowise/, or its store cannot
# open, and the server is serving the empty in-memory store. Read by the mcp
# command for telemetry.
_serving_no_index: bool = False
# The StoreUnavailableError the server is serving in place of a store that
# would not open, or ``None``. Every tool answers with its message.
_store_error: Any = None
# Set to an asyncio.Event by _lifespan; signals that vector stores are loaded.
# tool_search awaits this before searching to avoid racing a background load.
_vector_store_ready: asyncio.Event | None = None

# Workspace mode — set by _lifespan when a workspace is detected.
_registry: Any = None          # RepoRegistry | None
_workspace_root: str | None = None
_cross_repo_enricher: Any = None  # CrossRepoEnricher | None

# Consumer repo indexes held open for the cross-repo test-impact join, keyed by
# alias. Opening one costs a full symbol-table load, so a repo is opened once
# and reused across tool calls; ``None`` records a repo that has no index. Each
# holds one database session, and a session is not concurrent-safe, so the lock
# below serializes the joins that read them. Both are cleared by
# ``_test_impact.close_test_impact_indexes()`` where the enricher is dropped.
_test_impact_indexes: dict[str, Any] = {}
# The loop the lock was created on, paired with the lock: an asyncio.Lock is
# bound to one event loop, and a test or an embedded server can run a second.
_test_impact_lock: tuple[Any, asyncio.Lock] | None = None

# Embedder health — set by _resolve_embedder() in _server.py. ``None`` until an
# embedder is resolved. When an explicitly-configured embedder fails to
# initialise we still fall back to MockEmbedder (so non-RAG tools stay up) but
# record the degradation here so build_meta() can surface it in every tool's
# `_meta` envelope — otherwise broken semantic search looks perfectly healthy
# (issue #306). Shape: {"active": str, "requested": str | None,
# "degraded": bool, "reason": str (only when degraded)}.
_embedder_status: dict[str, Any] | None = None

# Semantic indexes that exist on disk but would not open, keyed by repo alias
# ("" for the single-repo server), valued with the reason. Kept apart from
# ``_embedder_status`` because resolving the embedder again (every workspace
# repo load) rewrites that, and must not clear a store failure.
_vector_store_errors: dict[str, str] = {}

# Release currency. The stdio server is the longest-lived process the product
# runs and was the one path that never checked PyPI, so a client could sit on
# an old release for weeks with no signal. ``_release_check`` is the latest
# ``ReleaseCheck`` from the lifespan's poller (``None`` until the first pass);
# ``_release_announced`` is the newest version ``_meta`` has already named, so
# each newer release is surfaced once per process rather than on every call.
_release_check: Any = None
_release_announced: str | None = None
# Whether a search reply already said its rows are keyword matches only.
_keyless_search_noted = False


# The repo context one request is served from, set by a caller that embeds the
# tools (see :func:`serving`). Unset on the stdio and HTTP servers, which serve
# the globals above. A ContextVar, so concurrent requests on one loop never see
# each other's repo.
_request_context: ContextVar[Any] = ContextVar("repowise_mcp_request_context", default=None)
# Whether a call in this request may send the anonymous ``mcp_tool_call``
# event. Cleared by ``serving(ctx, telemetry=False)`` for a host that embeds
# the tools and counts usage itself; the local savings ledger is unaffected.
_request_telemetry: ContextVar[bool] = ContextVar("repowise_mcp_request_telemetry", default=True)
# The LLM provider get_answer synthesises with in this request, set by a host
# that brings its own (``serving(ctx, answer_provider=...)``). ``None`` resolves
# the repo's configured provider as the stdio server does.
_request_answer_provider: ContextVar[Any] = ContextVar(
    "repowise_mcp_request_answer_provider", default=None
)
# Called with each synthesis call's token usage in place of the local cost
# ledger write, for a host that bills the call itself. ``None`` writes the ledger.
_request_on_usage: ContextVar[Callable[[dict[str, Any]], Any] | None] = ContextVar(
    "repowise_mcp_request_on_usage", default=None
)
# The served repository's own contracts, set by a host that stores them itself.
# ``None`` reads ``.repowise/contracts.json`` of the served checkout.
_request_contracts: ContextVar[Mapping[str, Any] | None] = ContextVar(
    "repowise_mcp_request_contracts", default=None
)


def request_context() -> Any:
    """The ``RepoContext`` this request is served from, or ``None`` for the globals."""
    return _request_context.get()


@contextmanager
def serving(
    ctx: Any,
    *,
    telemetry: bool | None = None,
    answer_provider: Any = None,
    on_usage: Callable[[dict[str, Any]], Any] | None = None,
    finding_status: Mapping[str, Mapping[str, str]] | None = None,
    decision_authority: DecisionAuthority | None = None,
    contracts: Mapping[str, Any] | None = None,
) -> Iterator[Any]:
    """Serve every tool call inside the block from *ctx*, a ``RepoContext``.

    ``telemetry=False`` stops those calls sending the anonymous usage event.
    ``answer_provider`` is the LLM provider get_answer synthesises with, in
    place of the one the repo's config resolves. ``on_usage``, sync or async,
    receives ``{input_tokens, output_tokens, cached_tokens, model, provider}``
    once per synthesis call that reported usage, and the local cost ledger is
    not written. ``finding_status`` is the host's triage, ``{table: {key:
    status}}``: every read in the block judges a finding by the host's status
    where it names one, else the stored status
    (``repowise.core.persistence.finding_status`` lists the tables and key
    columns; ``current_overlay()`` reads it back). Needs a SQLite store, and
    ``{}`` reads the stored statuses. ``decision_authority`` is the host's
    decision log for the served repository (see
    :class:`~repowise.core.persistence.crud.host_authority.DecisionAuthority`):
    the calls read decision authority, pins and status from it instead of the
    store's own log, so a nested block serving another repository passes its
    own; its statuses reach the reads through the same overlay as
    ``finding_status``. ``contracts`` is the served repository's own contracts,
    parsed, in the shape of ``.repowise/contracts.json`` (``repo_provenance``
    too, which says the rows were read with an index): get_execution_flows
    reads its requests and messages from them instead of that file. A nested
    block serving another repository passes its own here too, ``{}`` for none.
    For each, ``None`` keeps whatever an enclosing
    ``serving`` block set.
    """
    token = _request_context.set(ctx)
    telemetry_token = _request_telemetry.set(
        _request_telemetry.get() if telemetry is None else telemetry
    )
    provider_token = _request_answer_provider.set(
        _request_answer_provider.get() if answer_provider is None else answer_provider
    )
    contracts_token = _request_contracts.set(
        _request_contracts.get() if contracts is None else contracts
    )
    usage_token = _request_on_usage.set(_request_on_usage.get() if on_usage is None else on_usage)
    try:
        with ExitStack() as stack:
            if finding_status is not None:
                from repowise.core.persistence.finding_status import status_overlay

                stack.enter_context(status_overlay(finding_status))
            if decision_authority is not None:
                from repowise.core.persistence.crud.host_authority import using_authority

                stack.enter_context(using_authority(decision_authority))
            yield ctx
    finally:
        _request_on_usage.reset(usage_token)
        _request_contracts.reset(contracts_token)
        _request_answer_provider.reset(provider_token)
        _request_telemetry.reset(telemetry_token)
        _request_context.reset(token)


def answer_provider() -> Any:
    """The provider a host injected for get_answer in this request, or ``None``."""
    return _request_answer_provider.get()


def usage_hook() -> Callable[[dict[str, Any]], Any] | None:
    """The host's synthesis usage callback for this request, or ``None``."""
    return _request_on_usage.get()


def served_contracts() -> Mapping[str, Any] | None:
    """The served repository's contracts as the host passed them, or ``None``."""
    return _request_contracts.get()


def telemetry_allowed() -> bool:
    """Whether this request may send usage telemetry; ``False`` only inside ``serving(..., telemetry=False)``."""
    return _request_telemetry.get()


def served_path() -> str | None:
    """The served checkout's path: the request context's, else :data:`_repo_path`."""
    ctx = _request_context.get()
    if ctx is None:
        return _repo_path
    return str(ctx.path) if ctx.path is not None else None


def git_available() -> bool:
    """Whether this request may read git history; ``False`` only when its context says so."""
    ctx = _request_context.get()
    return ctx is None or bool(ctx.git)


def init_tool_state(
    session_factory: Any,
    fts: Any,
    vector_store: Any,
    decision_store: Any | None = None,
    repo_path: str | None = None,
) -> None:
    """Publish the resources every tool reads; ``None`` keeps the stored value.

    Lives here, not in ``chat_tools``, so a CLI command can wire a tool
    without importing the HTTP auth stack (about 0.5 s of FastAPI imports).
    """
    global _session_factory, _fts, _vector_store, _decision_store, _repo_path
    _session_factory = session_factory
    _fts = fts
    _vector_store = vector_store
    if decision_store is not None:
        _decision_store = decision_store
    if repo_path is not None:
        _repo_path = repo_path


def visible_enricher() -> Any:
    """The cross-repo data this call may use: all of it, or ``None``.

    Its rows join repositories, so a caller who may not read every member gets
    none of them. Ceiling: links between two members the caller may read go too;
    filtering row by row is the upgrade path.
    """
    if _cross_repo_enricher is None or caller_visibility() is not None:
        return None
    return _cross_repo_enricher


def caller_visibility() -> str | None:
    """``None`` for a caller who may read every repository served here, else a
    key naming what it may read, for a cache shared between callers."""
    from repowise.server.auth import current_principal
    from repowise.server.mcp_server._workspace_routing import allowed_aliases

    principal = current_principal.get()
    if principal is None:
        return None
    allowed = allowed_aliases()
    if allowed is None:
        return None if principal.repo_scope is None else "scoped"
    if allowed.issuperset(_registry.get_all_aliases()):
        return None
    return "scoped:" + ",".join(sorted(allowed))


async def publish_served_repo_id(session_factory: Any) -> None:
    """Set :data:`_served_repo_id` for the checkout at :data:`_repo_path`.

    The one row a repo-local store holds, else ``None``. Same rule as the CLI's
    moved-repo lookup: identity is inferred only from the served checkout's own
    store, and only when it holds one repository. A configured database can hold
    several, so there it is the row stored at exactly this path. Every caller
    that serves a checkout calls this, so live reads resolve its root the same way.
    """
    global _served_repo_id
    from sqlalchemy import select
    from sqlalchemy.exc import SQLAlchemyError

    from repowise.core.persistence.database import get_configured_db_url
    from repowise.core.persistence.models import Repository

    _served_repo_id = None
    if not _repo_path:
        return
    query = select(Repository.id).limit(2)
    if get_configured_db_url() is not None:
        paths = {_repo_path, str(Path(_repo_path).resolve())}
        query = query.where(Repository.local_path.in_(paths))
    try:
        async with session_factory() as session:
            rows = (await session.scalars(query)).all()
    except SQLAlchemyError:  # an optional identity never fails a read
        return
    _served_repo_id = rows[0] if len(rows) == 1 else None
