"""Failure shield — no recoverable state ever reaches the agent as isError.

One or two protocol-level error results early in a session teach an agent to
stop calling the server for the rest of that session, so every expected
condition (repo not indexed, unknown alias, even an unexpected internal crash)
must come back as a normal success-shaped response that explains what happened
and what to do next. FastMCP converts any exception that escapes a tool into
``isError: true``; this wrapper is the last line of defense that keeps that
from ever happening.

Composed around every tool at registration time (see ``__init__.py``):
``instrument(shield(fn))`` — the shield sits innermost so the savings layer
still sees (and dead-end-debits) the shaped error response.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
import logging
from collections.abc import Callable
from typing import Any

from repowise.core.damaged_index import damaged_index
from repowise.server.mcp_server import _code_drift, _state
from repowise.server.mcp_server._tool_loading import ToolImportError

logger = logging.getLogger(__name__)

# _get_repo raises LookupError with these message shapes, and a workspace
# member's store with no row for its repository says "No repository ...";
# matching on the message keeps _helpers.py free of any import back-reference
# to this module. Any other LookupError (a KeyError or IndexError inside a
# tool) is a bug, not an unknown repo, and is shaped as one.
_NOT_INDEXED_MARKER = "No repositories found"
_NO_REPOSITORY_ROW_PREFIX = "No repository "
_UNKNOWN_REPO_PREFIX = "Repository not found"

# SQLite's wording when the ORM selects a column or table the store does not
# have. Matched on the message rather than on an exception class so this module
# keeps importing nothing from SQLAlchemy, the way it always has.
_STALE_INDEX_MARKERS = ("no such column", "no such table")


def _shape_not_indexed() -> dict[str, Any]:
    """Success-shaped response for a repo that has never been indexed, or
    whose index store would not open."""
    if _state._store_error is not None:
        return _shape_store_unavailable(_state._store_error)
    from repowise.core.setup_state import SETUP_RUNBOOK_URL

    return {
        "error": "This repository has no repowise index yet.",
        "remedy": (
            "The user can build one by running 'repowise init --yes --no-prose' "
            "in the repo root. It needs no API key and makes no model calls: "
            "the documentation is built from code. Suggest --no-editor-setup "
            "too if this is a scratch clone, fixture, or worktree, so init "
            "leaves their global MCP config pointed where it is. Indexing is "
            "the user's decision: suggest it once, do not run it yourself. "
            f"For the whole setup, follow {SETUP_RUNBOOK_URL} with them."
        ),
        "guidance": (
            "Until an index exists, every repowise tool will return this "
            "notice: answer questions about this repo with your own "
            "file-reading and searching tools, whatever they are called. "
            "Once the user has run init and restarted the repowise MCP server "
            "(in Claude Code, /mcp reconnects it), call repowise again in "
            "this session."
        ),
    }


def _no_index_in_the_shell() -> dict[str, Any]:
    """:func:`_shape_not_indexed` for a person at a terminal."""
    return {
        "error": "This repository has no repowise index yet.",
        "remedy": "Run `repowise init` in the repo root. With --no-prose it needs no API key.",
    }


def _shape_store_unavailable(exc: Exception) -> dict[str, Any]:
    """Success-shaped response for an index store that would not open at start."""
    return {
        "error": str(exc),
        "remedy": (
            "Fixing it is the user's step: tell them once, then restart the "
            "MCP server so it opens the store."
        ),
        "guidance": (
            "Until then every repowise tool will return this notice. Answer "
            "questions about this repo with your own file-reading and "
            "searching tools, whatever they are called, for the rest of the "
            "session."
        ),
    }


def _shape_unknown_repo(exc: Exception) -> dict[str, Any]:
    """Success-shaped response for an unknown repo alias/path/id."""
    from repowise.server.mcp_server._tool_selection import tool_listed

    omit = "the 'repo' argument to use the default repository."
    return {
        "error": str(exc),
        # A single-repo server never lists list_repos.
        "remedy": (
            f"Call list_repos to see the valid repo aliases, or omit {omit}"
            if tool_listed("list_repos")
            else f"Omit {omit}"
        ),
    }


def _driver_message(exc: Exception) -> str:
    """The DBAPI error's own message, without SQLAlchemy's appended context.

    ``str()`` on a SQLAlchemy ``OperationalError`` appends the compiled
    statement and its bound parameters. For ``get_answer`` those parameters
    include the user's question, so matching on the full string lets a caller
    who merely *asks about* "no such column" be told their index is stale.
    ``exc.orig`` is the driver exception alone.
    """
    orig = getattr(exc, "orig", None)
    return str(exc if orig is None else orig).lower()


def _is_stale_index_error(exc: Exception) -> bool:
    """True for the ORM failure a store older than the models produces."""
    if type(exc).__name__ != "OperationalError":
        return False
    return any(marker in _driver_message(exc) for marker in _STALE_INDEX_MARKERS)


def _shape_stale_index(exc: Exception, long_running: bool = True) -> dict[str, Any]:
    """Success-shaped response for a store whose schema predates this repowise.

    ``init_db`` back-fills *additive* drift on every read path, so reaching
    here has two causes, not one:

      * the drift is the kind ``_reconcile_schema`` deliberately does not touch
        (a removed or renamed column, a changed type: see ``database.py``);
      * or the reconcile ran and one of its statements failed, leaving this
        column still missing. The reconciler continues past a failure and
        converges over repeated calls, so this cause can clear on its own.

    Which one it is cannot be told apart from here, and that is why the remedy
    leads with a retry rather than with ``repowise update``: telling a caller
    to re-index a store whose reconcile is failing sends them somewhere that
    fails the same way. The generic internal-error shape is still the wrong
    answer for either cause, because it tells the caller to stop using the tool
    for the whole session when the store is very likely repairable.
    """
    # The driver's own message: SQLAlchemy appends the whole compiled statement
    # and its parameters, which is pages of SQL nobody can act on, and which
    # carries the caller's own question back to them.
    error = (
        "This repository's repowise index predates the installed "
        f"repowise: {_driver_message(exc).splitlines()[0].strip()}"
    )
    if not long_running:
        return {
            "error": error,
            "remedy": (
                "Run the command once more, since each read repairs what it can. If it says "
                "this again, run `repowise update`, or `repowise init --force` if update "
                "reports the same error."
            ),
        }
    return {
        "error": error,
        "remedy": (
            "Retry this call once: the schema repair runs on every read and "
            "makes progress each time, so a partial repair can finish on the "
            "next call. If it returns this notice again, the user can rebuild "
            "the index with 'repowise update' in the repo root, or "
            "'repowise init --force' if update reports the same error. "
            "Re-indexing is the user's decision: suggest it once, do not run "
            "it yourself."
        ),
        "guidance": (
            "If the retry returns this notice too, every repowise tool will "
            "keep returning it until the index is rebuilt. Answer questions "
            "about this repo with your own file-reading and searching tools, "
            "whatever they are called, for the rest of the session."
        ),
    }


def is_stale_server_error(exc: BaseException, *, rescan: bool = True) -> bool:
    """True when the failure comes from old code loaded beside new code.

    A long-running server keeps the modules it loaded at start. When the
    install moves under it, a module imported later comes from the new code
    and can ask for a name the old in-memory module lacks (``ImportError``),
    the old code can ask for a module the new code removed
    (``ModuleNotFoundError``), or one side reads an attribute the other never
    defined (``AttributeError``). A failed import of repowise's own code is
    always this. Any other ``AttributeError``, ``NameError`` or ``ImportError``
    counts only once the server has seen its code change on disk; otherwise
    it is a bug or a missing dependency and keeps the generic shape.

    *rescan* stats every loaded module file (tens of ms), so it is for worker
    threads; on the event loop pass False and read the last poll's result.
    """
    name = getattr(exc, "name", None) or ""
    if isinstance(exc, ImportError) and (name == "repowise" or name.startswith("repowise.")):
        return True
    if not isinstance(exc, _code_drift.MIXED_CODE_ERRORS):
        return False
    return _code_drift.check_now() if rescan else _code_drift.stale_line() is not None


def stale_server_notice(exc: BaseException) -> str:
    """Plain explanation and next step for :func:`is_stale_server_error`."""
    return f"{_code_drift.stale_line() or _code_drift.SERVER_STALE_LINE} ({exc})"


def _shape_stale_server(exc: Exception) -> dict[str, Any]:
    """Success-shaped response for a server whose loaded code predates the checkout."""
    return {
        "error": stale_server_notice(exc),
        "remedy": (
            "Restarting the MCP server is the user's step: ask them once. "
            "The index itself is fine and needs no rebuild."
        ),
    }


def _shape_broken_install(exc: Exception) -> dict[str, Any]:
    """The same failure in a process that imported fresh: the install itself is broken."""
    return {
        "error": f"This repowise install is incomplete or mixed ({exc}).",
        "remedy": (
            "Reinstall repowise, or repair the environment it runs from, and "
            "retry. That is the user's step: ask them once."
        ),
    }


def _shape_internal_error(tool: str, exc: Exception, long_running: bool) -> dict[str, Any]:
    """Success-shaped response for an unexpected internal failure."""
    if damage := damaged_index(exc):
        return {
            "error": damage[0],
            "remedy": f"Fixing it is the user's step: tell them once. {damage[1]}",
            "guidance": (
                "A call that reads the damaged part fails the same way until then: answer "
                "that question with your own file-reading and searching tools."
            ),
        }
    # The driver's own words: SQLAlchemy appends the statement and its parameters.
    cause = getattr(exc, "orig", None) or exc
    return {
        "error": f"{tool} hit an internal error: {type(exc).__name__}: {cause}",
        "guidance": (
            "Retry this call once. If it fails again, stop using this tool "
            "for the rest of the session and mention the error to the user "
            "— the other repowise tools are unaffected."
        )
        if long_running
        else "Run the command once more. If it fails again, `repowise doctor` checks the index.",
    }


def _exception_reason(exc: Exception) -> str:
    """The coarse telemetry reason for a shielded exception: a fixed slug."""
    if isinstance(exc, LookupError):
        if _NOT_INDEXED_MARKER in str(exc) or str(exc).startswith(_NO_REPOSITORY_ROW_PREFIX):
            return "no_index"
        if str(exc).startswith(_UNKNOWN_REPO_PREFIX):
            return "not_found"
    # Workspace mode raises ValueError("Unknown repo '<alias>'. Available:
    # [...]") from the registry — same expected condition, different type.
    if isinstance(exc, ValueError) and str(exc).startswith("Unknown repo"):
        return "not_found"
    if _is_stale_index_error(exc):
        return "index_behind"
    if isinstance(exc, ToolImportError) or is_stale_server_error(exc, rescan=False):
        return "server_stale"
    return "internal"


_SHAPES: dict[str, Callable[[str, Exception, bool], dict[str, Any]]] = {
    "no_index": lambda tool, exc, long_running: (
        _shape_not_indexed() if long_running else _no_index_in_the_shell()
    ),
    "not_found": lambda tool, exc, long_running: _shape_unknown_repo(exc),
    "index_behind": lambda tool, exc, long_running: _shape_stale_index(exc, long_running),
    "server_stale": lambda tool, exc, long_running: (
        _shape_stale_server(exc)
        if long_running and not isinstance(exc, ToolImportError)
        else _shape_broken_install(exc)
    ),
    "internal": _shape_internal_error,
}


def _shape_exception(tool: str, exc: Exception, *, long_running: bool = True) -> dict[str, Any]:
    """*long_running* is False for a process that imports fresh on every run (the CLI).

    Also notes the reason on the call in flight, so the ``mcp_tool_call`` event
    can say why the call failed without reading the message.
    """
    from repowise.server.mcp_server._savings.interaction import note_error_reason

    reason = _exception_reason(exc)
    note_error_reason(reason, source="exception")
    return _SHAPES[reason](tool, exc, long_running)


def shield(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap an async MCP tool so no exception escapes to FastMCP.

    Signature-preserving for the same reason as the savings wrapper: FastMCP
    introspects the wrapped function to build the tool's input schema.
    """
    if not inspect.iscoroutinefunction(fn):
        return fn

    tool = getattr(fn, "__name__", "tool")

    @functools.wraps(fn)
    async def _wrapped(*args: Any, **kwargs: Any) -> Any:
        from repowise.server.mcp_server._argument_shapes import rejected_reply

        # Arguments that failed validation never reach the tool body: the
        # reply says which argument takes what (see _RepowiseMCP.call_tool).
        rejected = rejected_reply()
        if rejected is not None:
            return rejected
        try:
            return await fn(*args, **kwargs)
        except Exception as exc:
            logger.warning("mcp tool %s shielded exception: %s", tool, exc, exc_info=True)
            if isinstance(exc, _code_drift.MIXED_CODE_ERRORS):
                # Off the loop: the shaping below reads the result.
                await asyncio.to_thread(_code_drift.check_now)
            return _shape_exception(tool, exc)

    with contextlib.suppress(ValueError, TypeError):  # pragma: no cover - exotic callables
        _wrapped.__signature__ = inspect.signature(fn)  # type: ignore[attr-defined]
    return _wrapped
