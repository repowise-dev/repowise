"""Stable names for a host that serves the MCP tools inside its own process.

Open a published store read-only with :func:`open_store` (check it first with
:func:`publishable`) and build its context with ``store.context(alias)``, or
build one over an engine you opened with :func:`embedded_context`. Wrap a tool
with :func:`tool_middleware`, then call it inside ``with serving(ctx):``. Pass
``telemetry=False`` when the host does its own usage accounting,
``finding_status={table: {key: status}}`` when it keeps finding triage itself,
and ``decision_authority=DecisionAuthority(...)`` when it keeps people's
decision actions itself: the tools then read authority, pins and status from
the host's log instead of the store's. ``contracts={...}``, in the shape of
``.repowise/contracts.json``, is for a host that stores a repository's own
contracts itself.

A host that pays for get_answer itself passes ``answer_provider=`` (an LLM
provider object with the ``generate`` shape of ``repowise.core.providers.llm``)
so synthesis uses it rather than the repo's config, and ``on_usage=``, a
function (sync or async) that gets ``{input_tokens, output_tokens,
cached_tokens, model, provider}`` once per synthesis call (a reply cut at the
token cap is asked once more, so sum them). With ``on_usage`` set the local
cost ledger is not written.

The engine keeps whole-repository projections in process-wide caches.
:func:`release` drops one repository's entries when the host stops serving it,
and :func:`set_repo_cap` bounds how many repositories those caches hold.
"""

from __future__ import annotations

from repowise.core.persistence.crud.analysis.fix_first import drop_fix_first_repo
from repowise.core.persistence.crud.host_authority import DecisionAuthority
from repowise.core.persistence.index_cache import drop_repo_everywhere
from repowise.core.workspace.registry import embedded_context, open_store, publishable
from repowise.server.mcp_server import _basis, _components, _graph_files, tool_middleware
from repowise.server.mcp_server._state import request_context, serving
from repowise.server.mcp_server.tool_answer.cache import drop_keyless_replies
from repowise.server.mcp_server.tool_change_risk.health import drop_dependents
from repowise.server.mcp_server.tool_overview import graph as _overview_graph

__all__ = [
    "DecisionAuthority",
    "embedded_context",
    "open_store",
    "publishable",
    "release",
    "request_context",
    "serving",
    "set_repo_cap",
    "tool_middleware",
]

# The caches that hold whole-repository projections, each bounded by its own limit.
_REPO_CACHES = (_graph_files, _overview_graph, _components, _basis)


def release(repo_id: str) -> None:
    """Drop every entry the engine's in-process caches hold for *repo_id*.

    Other repositories' entries stay, and so do sealed copies on disk. Call it on the serving event loop: the
    caches are loop-confined, so it runs between other calls' steps and never
    inside one. A call already in flight for *repo_id* may add its entry back.
    """
    for cache in _REPO_CACHES:
        cache.drop_repo(repo_id)
    drop_repo_everywhere(repo_id)
    drop_fix_first_repo(repo_id)
    drop_keyless_replies(repo_id)
    drop_dependents(repo_id)


def set_repo_cap(repos: int) -> None:
    """Hold at most *repos* entries in each whole-repository cache.

    An entry is one repository at one index state (a component or dependency
    entry also varies with exclusion rules), so the cap bounds repositories
    held. Each cache keeps its own eviction (least recently used, oldest
    first, or clear when full) and trims to the cap now. Call it on the
    serving event loop, like :func:`release`. Without a call the limits stay
    as shipped: 8, 16, 16 and 32 entries.
    """
    if repos < 1:
        raise ValueError("repos must be at least 1")
    for cache in _REPO_CACHES:
        cache.set_limit(repos)
