"""Refresh ``.repowise/setup.json`` after an agent's first call in a session.

The handshake's setup line (``_server._setup_extra``) reads only that file,
and only a full read writes it: ``repowise next``, ``repowise status``, Do
next, and ``get_overview`` / ``get_health``, which the core profile does not
list. So an agent on the core profile never saw the finish-setup offer. Its
first successful call now runs the same full read in the background, and the
offer reaches the handshake of its next session.

The first session of a fresh install carries no offer: its handshake comes
before any call, and the pass is offered only once an agent has called. Its
first call stores that call on the last answer at once (``_mark_called``),
so the second session's handshake offers the pass even when the first ended
before the background read finished.

The refresh never touches the response: it runs as its own task after the
call returns and swallows every failure. It runs at most once per session,
and never while another refresh of the same checkout is running.
While the last answer offers the pass it runs again in each later session, so
the step count the handshake and the SessionStart hooks read follows steps
done with single commands, and the offer drops once setup is done. A served
checkout is settled for the server process once the last answer cannot change
(dismissed, or completed with every rung that has steps done), or once a
refresh succeeds with no offer to keep fresh. Failed refreshes in a row are
capped at :data:`MAX_ATTEMPTS` per process, so a broken store cannot start a
task on every session.

The answer is stored only if the person's dismissal still reads as the view
saw it: a dismissal, or its undo, made while the refresh ran is left for the
next full read instead of being overwritten by a stale answer.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import os
from pathlib import Path
from typing import Any

from repowise.core.repo_config import has_repo_index

logger = logging.getLogger(__name__)

#: Failed refreshes in a row one checkout may start in a process before it gives up.
MAX_ATTEMPTS = 3

#: Checkouts whose refresh succeeded or was not needed: one set lookup per call.
_settled: set[str] = set()

#: Per checkout, refreshes started since the last success.
_attempts: dict[str, int] = {}

#: Per checkout, the sessions that already started a refresh.
_sessions: dict[str, set[str]] = {}

#: Checkouts with a refresh running, so two never race on one setup.json.
_running: set[str] = set()

#: Strong references to running refreshes, so none is collected mid-run.
_tasks: set[asyncio.Task[None]] = set()


def _key(root: str) -> str:
    return os.path.normcase(str(Path(root).resolve()))


def _needed(root: str) -> bool:
    """Whether the last answer can still change.

    Dismissed never offers again. Completed offers again only while a rung
    with steps is not done yet (an answer written before setup completed per
    rung counts the running system as not done), so a refresh either offers
    the pass or marks the rung done. An answer that offers the pass is
    refreshed too, so its step count and the offer itself follow what was
    done since.
    """
    from repowise.core.analysis.actions.setup import RUNGS_WITH_ROWS, stored_rungs_done
    from repowise.core.setup_state import read_setup_state

    state = read_setup_state(root)
    if state.get("dismissed"):
        return False
    if state.get("completed"):
        return not stored_rungs_done(state) >= RUNGS_WITH_ROWS
    return True


def _mark_called(root: str) -> None:
    """Store the call on the last answer before the refresh starts.

    A one-shot session (``claude -p``) can end before the background read
    lands, and its next session's handshake would then never carry the
    offer. Marking the call is one small file write, so it is done here, in
    the call's own turn.
    """
    from datetime import UTC, datetime

    from repowise.core.savings.contracts import utc_text
    from repowise.core.setup_state import record_agent_call

    try:
        record_agent_call(root, utc_text(datetime.now(UTC)))
    except Exception:  # best-effort: the call already answered
        logger.debug("setup call mark failed", exc_info=True)


def _offering(root: str) -> bool:
    """Whether the last answer offers the pass, which each later session refreshes."""
    from repowise.core.setup_state import FINISH_SETUP_OFFER, read_setup_state

    return read_setup_state(root).get("offer") == FINISH_SETUP_OFFER


def schedule_setup_refresh(result: Any) -> None:
    """Start the background refresh after a successful agent call, if needed.

    An agent's call is one that arrived over an MCP session; a direct call
    (tests, embedders) has none and is left alone. One attempt per session:
    the refreshed answer only reaches a later handshake anyway.
    """
    if not isinstance(result, dict) or result.get("error"):
        return
    from repowise.server.mcp_server import _state
    from repowise.server.mcp_server._savings import interaction

    live = interaction.current()
    if live is None or live.session_id is None:
        return
    root = _state.served_path()
    # Checked before any file read, so later calls pay a set and a dict lookup.
    if not root or root in _settled or root in _running:
        return
    seen = _sessions.setdefault(root, set())
    tried = _attempts.get(root, 0)
    if tried >= MAX_ATTEMPTS or live.session_id in seen:
        return
    seen.add(live.session_id)
    _attempts[root] = tried + 1
    if not has_repo_index(root) or not _needed(root):
        _settled.add(root)
        return
    _mark_called(root)
    # The task must not write into the finished call's interaction, nor read
    # the calling session's repo: it refreshes the served root's setup.
    from repowise.server.mcp_server import _caller_repo

    context = contextvars.copy_context()
    context.run(interaction._CURRENT.set, None)
    context.run(_caller_repo.bind, None)
    task = asyncio.get_running_loop().create_task(_refresh(root), context=context)
    # Marked after the task exists (it cannot start before this returns), so a
    # failed start never leaves the checkout marked running.
    _running.add(root)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _refresh(root: str) -> None:
    """Gather the setup facts and the actions view, and store the answer.

    A write from every fact, or a dismissal that changed meanwhile, is a
    success: it clears the failure count, and settles *root* unless the answer
    still offers the pass. A default repo elsewhere than *root* settles it: no
    refresh here writes its setup.json. A failure, or setup facts read only in
    part, leaves it to a later session's attempt.
    """
    try:
        done = await _read_and_record(root)
    except Exception:  # best-effort: the handshake keeps the last answer
        logger.debug("setup refresh failed", exc_info=True)
        return
    finally:
        _running.discard(root)
    if not done:
        return
    _attempts[root] = 0
    if not _offering(root):
        _settled.add(root)


async def _read_and_record(root: str) -> bool:
    from repowise.core.analysis.actions.setup import SETUP_STATE_ID
    from repowise.core.persistence.crud.analysis.actions import (
        get_action_states,
        load_actions_view,
    )
    from repowise.core.persistence.database import get_session
    from repowise.core.setup_state import read_setup_state, record_setup
    from repowise.server.mcp_server._helpers import (
        _cross_repo_cut,
        _get_repo,
        _resolve_repo_context,
    )
    from repowise.server.mcp_server.tool_overview.actions import setup_facts

    ctx = await _resolve_repo_context(None)
    # In a workspace the default repo may live elsewhere than the served
    # root, whose setup.json is the one the handshake reads.
    if ctx.path is None or _key(str(ctx.path)) != _key(root):
        _settled.add(root)
        return True
    async with get_session(ctx.session_factory) as session:
        repository = await _get_repo(session)
        repo_id = repository.id
        setup = await setup_facts(session, repository)
        if setup is None:
            # setup_facts logs and swallows a failed read: retry it later.
            raise RuntimeError("setup facts unavailable")
        view = await load_actions_view(
            session, repo_id, setup=setup, record=False, **_cross_repo_cut(ctx.alias)
        )
    block = view.get("setup")
    if block is None:
        raise RuntimeError("actions view carried no setup block")
    # A fresh session sees a dismissal (or its undo) committed while the view
    # was built; the "setup" action state is the source of truth for both.
    # The CLI writes setup.json right after its commit, so a file that moves
    # past the re-read closes the gap between that read and the write.
    last = read_setup_state(setup.root)
    async with get_session(ctx.session_factory) as session:
        answer = (await get_action_states(session, repo_id)).get(SETUP_STATE_ID)
    if (answer is not None and answer.state == "dismissed") != bool(block.get("dismissed")):
        return True
    if read_setup_state(setup.root) != last:
        return True
    record_setup(setup.root, block)
    # The write is best-effort and silent: an answer that did not land is a
    # failure, retried like one.
    if read_setup_state(setup.root).get("open") != block.get("open", 0):
        return False
    # A fact that could not be read still yields an answer worth storing, but
    # a later session reads them all again.
    return not setup.unavailable


__all__ = ["MAX_ATTEMPTS", "schedule_setup_refresh"]
