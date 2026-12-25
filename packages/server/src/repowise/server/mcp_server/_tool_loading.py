"""Import the code that answers the declared tools, after the handshake on stdio.

``_declared`` lists the default tools cheaply; the code that answers them takes
seconds to import. A stdio server answers ``initialize`` first, then loads that
code in one worker thread (:func:`start`) while it lists the tools. A call waits
for the load (:func:`ready`) without holding the event loop. Every other host
loads it before it serves, as ``ensure_surface`` does unless told to defer.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import logging
import threading
from collections.abc import Callable
from typing import Any

_log = logging.getLogger("repowise.mcp")

#: Tools whose code is still to import, in order; empty when nothing was deferred.
_deferred: list[str] = []
#: Why a tool's code cannot be imported. Kept, because a second attempt can fail
#: with another message: the modules that did load stay loaded.
_failed: dict[str, str] = {}
_loading: asyncio.Future[None] | None = None
_stopping = threading.Event()
#: Held by the loader. A session opened while a stopped one is still inside an
#: import waits for it here, not on the event loop.
_one_loader = threading.Lock()


class ToolImportError(Exception):
    """The code that answers a listed tool cannot be imported."""


def answering(tool: str) -> Callable[..., Any]:
    """The function that answers *tool*, imported on first use.

    Raises :class:`ToolImportError`, with the same message on every call.
    """
    from repowise.server.mcp_server import _TOOL_MODULES

    if tool not in _failed:
        try:
            return getattr(importlib.import_module(f"{__package__}.{_TOOL_MODULES[tool]}"), tool)
        except Exception as exc:
            _log.warning("repowise MCP: cannot import the code for %s", tool, exc_info=True)
            what = getattr(exc, "name", None) or type(exc).__name__
            _failed[tool] = (
                f"{tool} cannot load {what}: {exc}; restart the MCP server after the repair"
            )
    raise ToolImportError(_failed[tool])


def defer(tool: str) -> None:
    """Leave the code for *tool* to :func:`start`."""
    _deferred.append(tool)


def _load() -> None:
    with _one_loader:
        while _deferred and not _stopping.is_set():
            with contextlib.suppress(ToolImportError):  # logged, and raised by each call
                answering(_deferred.pop(0))


def start() -> None:
    """Start loading what was deferred, once, in a worker thread."""
    global _loading
    if _loading is None and _deferred:
        _stopping.clear()
        _loading = asyncio.get_running_loop().run_in_executor(None, _load)


async def ready() -> None:
    """Wait until every deferred import has been tried."""
    start()
    if _loading is not None:
        # Shielded: a cancelled call must not cancel the load others wait for.
        await asyncio.shield(_loading)


def stop() -> None:
    """End the load after the module in flight, so a closed server can exit."""
    global _loading
    _stopping.set()
    _loading = None
