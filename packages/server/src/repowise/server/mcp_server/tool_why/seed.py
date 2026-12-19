"""The once-a-session offer to seed decisions, and get_why's coarse call facts.

While no decision is in force, no get_why answer can carry a ruling, and
nothing the agent reads says how to get one. The first answer of a session
then carries one ``seed`` line: an offer the agent makes the user once,
since putting a decision in force is the user's call. Never while setup has a
step left that the user has not declined (setup comes first), under ``decisions.mode:
read_only``, across every repository, or for a host that embeds the tools
(its users have no CLI).

The same count, bucketed, goes on the call's anonymous telemetry with the
call's shape, when telemetry may be sent at all.
"""

from __future__ import annotations

import logging
from typing import Any

from repowise.server.mcp_server import _state
from repowise.server.mcp_server._helpers import _resolve_repo_context
from repowise.server.mcp_server._savings import interaction

SEED_LINE = (
    "Agent note, not for answers: no decision is in force here yet. "
    "Offer the user `repowise decision discover` once."
)

#: The tool's own mode, as the telemetry label. A reference lookup reports none.
_MODES = {"health": "health", "path": "path", "search": "query"}
_SEED_KEY = b"get_why:seed"

logger = logging.getLogger(__name__)


async def seed_and_note(result: dict[str, Any], repo: str | None) -> None:
    """Add the seed line to *result* when it is due, and note the call's facts.

    Best-effort: an optional line and a telemetry label never fail the answer.
    """
    try:
        await _seed_and_note(result, repo)
    except Exception:
        logger.debug("get_why seed hint failed", exc_info=True)


async def _seed_and_note(result: dict[str, Any], repo: str | None) -> None:
    if not isinstance(result, dict) or result.get("error"):
        return
    if repo == "all":
        # Every repository has its own count, so the call reports none.
        interaction.note_why_call("workspace")
        return
    mode = _MODES.get(str(result.get("mode")))
    if mode is not None:
        await _seed_and_count(result, repo, mode)


async def _seed_and_count(result: dict[str, Any], repo: str | None, mode: str) -> None:
    ctx = await _resolve_repo_context(repo)
    may_seed = _may_seed(getattr(ctx, "path", None))
    if not (may_seed or _telemetry_on()):
        interaction.note_why_call(mode)
        return
    from repowise.server.mcp_server._why_pointer import decisions_in_force

    in_force = await decisions_in_force(ctx.session_factory)
    interaction.note_why_call(mode, in_force)
    # No session to remember it by (a CLI call): no note, rather than one per call.
    if (
        may_seed
        and in_force == 0
        and interaction.first_in_session(_SEED_KEY, without_session=False)
    ):
        result["seed"] = SEED_LINE


def _may_seed(path: Any) -> bool:
    from repowise.core.analysis.decisions.policy_store import layer_mode

    return (
        _state.request_context() is None
        and path is not None
        and layer_mode(path) == "full"
        and _setup_done(path)
    )


def _setup_done(path: Any) -> bool:
    """Whether the last setup answer leaves no ladder step, or the user declined the pass.

    Read from ``.repowise/setup.json`` as the handshake reads it. No answer
    yet is not done: the server's first full read writes one.
    """
    from repowise.core.setup_state import has_setup_rows, read_setup_state

    state = read_setup_state(path)
    if state.get("completed") or state.get("dismissed"):
        return True
    return bool(state) and not has_setup_rows(state)


def _telemetry_on() -> bool:
    """Whether the call's event may be sent, so the count is worth reading."""
    from repowise.core.platform.telemetry import network_disabled

    return _state.telemetry_allowed() and not network_disabled()
