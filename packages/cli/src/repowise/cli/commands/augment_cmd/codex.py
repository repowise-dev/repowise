"""Codex lifecycle hooks: SessionStart context + post-edit staleness.

SessionStart delivers a short MCP-usage context block, the same setup line
Claude Code's SessionStart carries while the finish-setup pass is offered, and
the same relevance-ranked standing-decisions block (see :mod:`.decision_inject`),
so setup and decisions follow the user across agents.

``UserPromptSubmit`` is still *answered* here but is no longer *registered* by
anything we install — see ``_RETIRED_EVENTS`` in the Codex target. Nothing that
ships routes this event any more, so the branch below exists for one population:
an install whose ``.codex/hooks.json`` predates the retirement and has not yet
been migrated. Handling it keeps that transition graceful rather than turning a
stale config into a silent hook error, and the migration removes the
registration the next time any repowise command touches the file.
"""

from __future__ import annotations

from pathlib import Path

from ._shared import _checkout_root, _find_repo_root, listed_tools
from .decision_inject import (
    _edit_decision_notice,
    _edit_fix_history_notice,
    _session_decision_block,
)
from .fast_lookup import index_locked
from .read_state import _load_session_state, _save_session_state
from .session_start import _setup_line

_MCP_CONTEXT = (
    "[repowise] This repository has a local codebase wiki and graph index. "
    "Use the repowise MCP tools{uses}. After meaningful edits or git operations, run "
    "`repowise update` when refreshed context is needed."
)

#: A worktree reading its main checkout's index: same tools, no update advice,
#: because updating here would build the worktree an index of its own.
_MCP_CONTEXT_WORKTREE = (
    "[repowise] This worktree reads its main checkout's codebase index. "
    "Use the repowise MCP tools{uses}. Facts about files this branch changed describe the "
    "main checkout's indexed version."
)

#: What each tool is used for, in the order the context names them. Only the
#: tools Codex is listed here are named (:func:`listed_tools`).
_TOOL_USES = {
    "get_overview": "architecture overview",
    "search_codebase": "semantic search",
    "get_context": "implementation context",
    "get_risk": "risk/hotspot checks",
    "get_why": "decision history",
    "get_dead_code": "dead-code analysis",
}


def _context(template: str, repo_path: Path) -> str:
    """*template* naming what the tools Codex is listed here are for."""
    listed = listed_tools(repo_path, "codex", _TOOL_USES)
    uses = [use for name, use in _TOOL_USES.items() if name in listed]
    if len(uses) > 2:
        uses = [", ".join(uses[:-1]) + ",", uses[-1]]
    return template.format(uses=f" for {' and '.join(uses)}" if uses else "")


def _handle_codex_context_event(event: str, cwd: str, session_id: str = "") -> str | None:
    """Return Codex developer context + standing decisions on SessionStart."""
    if event not in ("SessionStart", "UserPromptSubmit"):
        return None

    repo_path = _find_repo_root(Path(cwd))
    if repo_path is None:
        return None

    checkout = _checkout_root(Path(cwd), repo_path)
    context = _context(
        _MCP_CONTEXT if checkout == repo_path else _MCP_CONTEXT_WORKTREE, repo_path
    )
    if event == "UserPromptSubmit":
        return context

    # SessionStart: base context, the setup line while the pass is offered
    # (Codex's brief MCP handshake drops it), relevance-ranked standing decisions.
    decisions = None
    if not index_locked(repo_path):
        try:
            decisions = _session_decision_block(repo_path, session_id, checkout)
        except Exception:
            decisions = None
    return "\n".join(line for line in (context, _setup_line(repo_path), decisions) if line)


def _handle_post_edit_use(
    cwd: str,
    *,
    session_id: str = "",
    tool_input: dict | None = None,
) -> str | None:
    """After a Codex edit tool completes, flag that indexed context may be stale
    and surface the edited file's governing decision, if any.
    """
    repo_path = _find_repo_root(Path(cwd))
    if repo_path is None:
        return None

    state_path = repo_path / ".repowise" / "state.json"
    if not state_path.exists():
        return None

    checkout = _checkout_root(Path(cwd), repo_path)
    # A worktree reading its main checkout's index has nothing to update: the
    # index describes the main checkout, and `repowise update` here would
    # build this worktree an index of its own.
    staleness = (
        None
        if checkout != repo_path
        else (
            "[repowise] Files were edited after the last indexed snapshot. "
            "Run `repowise update` before relying on refreshed docs, graph context, "
            "risk checks, or dead-code results."
        )
    )

    # Governing-decision and bug-history notices, from the same builders Claude
    # Code's edit-time path uses, under the same per-session caps.
    notices: list[str] = []
    if tool_input is not None and session_id:
        file_path = tool_input.get("file_path") if isinstance(tool_input, dict) else None
        if isinstance(file_path, str) and file_path.strip():
            from repowise.core.fsutils import repo_relative

            rel = repo_relative(file_path, checkout, resolve=True)
            if rel is not None and not index_locked(repo_path):
                state = _load_session_state(repo_path, session_id)
                for emit in (
                    lambda: _edit_decision_notice(repo_path, rel, session_id, state),
                    lambda: _edit_fix_history_notice(repo_path, rel, session_id),
                ):
                    try:
                        line = emit()
                    except Exception:
                        line = None
                    if line:
                        notices.append(line)
                _save_session_state(repo_path, state)

    return "\n".join(line for line in (staleness, *notices) if line) or None
