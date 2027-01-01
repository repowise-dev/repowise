"""The last setup answer, in ``.repowise/setup.json``: stdlib only.

``analysis.actions`` computes whether setup is unfinished; every full read
(``repowise next``, ``status``, Do next, ``get_overview``, and the MCP
server's background refresh after the first call of a session, which runs
again in each session while the pass is offered) stores the answer here,
and the readers that cannot afford that read (the SessionStart hook, the
MCP handshake) take it from here. It is the last answer, not a live one:
a step done since shows until the next full read. Next to the answer it
keeps the setup rungs reached so far (``rungs_reached``) and done now
(``rungs_done``), whether an agent has
called the index (``agent``) and which depth rows usage unlocked (``unlocks``).
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

#: ``setup.offer`` while the finish-setup pass is offered.
FINISH_SETUP_OFFER = "finish_setup"

#: The last answer, under the checkout root.
STATE_FILE = Path(".repowise") / "setup.json"

#: The MCP instruction line while the pass is offered; dropped once it is not.
#: Addressed to the agent: an agent told to "offer" at the end of a one-shot
#: answer pastes the offer into the answer, so it waits for a live session.
MCP_SETUP_LINE = (
    "Agent note, not for answers: setup unfinished. If the user is still chatting, offer "
    "`repowise next --prompt setup` once; declined: `repowise next --dismiss setup`."
)


#: The agent runbook every first-run surface points at when it cannot finish
#: setup itself: the README, init's panel on a box with no agent, the MCP
#: server's no-index reply.
SETUP_RUNBOOK_URL = "https://docs.repowise.dev/setup.md"

#: Set once a person has seen the plan for model-written documentation
#: (``repowise generate --dry-run``, priced or, with no model, unpriced; or a
#: cost prompt they answered): the onboarding step moves past writing the docs
#: whether or not they ran it.
DOCS_PRICED = "docs_priced"

#: Setup steps whose command ran, with what the step saw then. A step whose
#: end state cannot be observed ("left as background", "left as it is") is
#: done once its command ran, until it finds more than it saw.
STEPS_RAN = "ran"


def docs_priced(root: str | Path) -> bool:
    """Whether the cost of model-written docs was shown for the checkout at *root*."""
    return bool(read_setup_state(root).get(DOCS_PRICED))


def record_docs_priced(root: str | Path) -> None:
    """Remember that the docs were priced; best-effort, like every write here."""
    write_setup_state(root, **{DOCS_PRICED: True})


def record_step_ran(root: str | Path, rule: str, seen: Any) -> None:
    """Remember that *rule*'s command ran over *seen*; best-effort, like every write here."""
    ran = read_setup_state(root).get(STEPS_RAN)
    write_setup_state(root, **{STEPS_RAN: {**(ran if isinstance(ran, dict) else {}), rule: seen}})


def steps_ran(root: str | Path) -> dict[str, Any]:
    """What each step saw when its command last ran, by rule."""
    ran = read_setup_state(root).get(STEPS_RAN)
    return ran if isinstance(ran, dict) else {}


def session_setup_line(steps: int) -> str:
    """The SessionStart line while the pass is offered."""
    noun = "step" if steps == 1 else "steps"
    return (
        f"Repowise setup is not finished: {steps} {noun}. `repowise next --prompt setup` "
        "prints how to finish it; offer once at a natural pause."
    )


def read_setup_state(root: str | Path) -> dict[str, Any]:
    """``.repowise/setup.json`` under *root*, or ``{}`` when absent or unreadable."""
    try:
        data = json.loads((Path(root) / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def write_setup_state(root: str | Path, **changes: Any) -> None:
    """Merge *changes* into ``.repowise/setup.json``; best-effort, atomic, never raises.

    Only an existing ``.repowise`` is written to, so a read never creates one.
    """
    folder = Path(root) / STATE_FILE.parent
    if not folder.is_dir():
        return
    import tempfile  # only writers pay for it; the hook only reads

    state = {**read_setup_state(root), **changes, "written_at": datetime.now(UTC).isoformat()}
    tmp: str | None = None
    try:
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".setup-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle)
        os.replace(tmp, folder / STATE_FILE.name)
    except (OSError, TypeError, ValueError):
        if tmp is not None:
            Path(tmp).unlink(missing_ok=True)


def record_setup(root: str | Path, block: Mapping[str, Any]) -> None:
    """Store what the hook and the handshake read from a full ``setup`` block.

    Written only when the answer changed, so a read that finds the same steps
    touches no file. ``rungs_reached`` is sticky: a rung once done stays
    reached, and ``completed`` goes false again only while a rung not reached
    yet has a step (``rungs_open``), which re-offers the pass. ``rungs_done``
    is the count every surface reads: reached, less any rung with an open step
    and the agent rung before the first call. Checked against the done
    rungs stored here too, so a slower read cannot reopen what a newer one
    closed. ``agent`` is the agent fact the block carries (called,
    configured or none), ``unlocks`` the depth rows usage has unlocked.
    """
    if not root:
        return
    last = read_setup_state(root)
    rungs, completed = _rungs(block, last)
    answer = {
        "open": block.get("open", 0),
        "offer": None if completed else block.get("offer"),
        "dismissed": bool(block.get("dismissed")),
        "completed": completed,
        **rungs,
    }
    for key in ("agent", "unlocks"):
        if block.get(key) is not None:
            answer[key] = block[key]
    if any(last.get(k) != v for k, v in answer.items()) or not last:
        write_setup_state(root, **answer)


def _rungs(block: Mapping[str, Any], last: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    """``rungs_done``, ``rungs_open`` and ``rungs_reached`` to store, and ``completed``.

    Reached is the block's merged with the stored one, so a slower read
    cannot reopen what a newer one closed.
    """
    from repowise.core.analysis.actions.setup import rungs_done_now, stored_rungs_done

    block_reached = block.get("rungs_reached", block.get("rungs_done")) or ()
    done = {r for r in [*block_reached, *stored_rungs_done(last)] if isinstance(r, int)}
    opened = block.get("rungs_open")
    completed = bool(block.get("completed")) or (
        isinstance(opened, list) and bool(done) and set(opened) <= done
    )
    opened = opened if isinstance(opened, list) else []
    agent = block.get("agent") or last.get("agent")
    called = isinstance(agent, Mapping) and agent.get("state") == "called"
    rungs = {
        "rungs_done": rungs_done_now(done, opened, called),
        "rungs_open": opened,
        "rungs_reached": sorted(done),
    }
    return rungs, completed


def record_agent_call(root: str | Path, at: str) -> None:
    """Store that an agent called the index at *at*, on the last answer, at once.

    The answer ``init`` stored was read before any call, so it neither says
    called nor offers the pass, and the full read that would (the MCP
    server's background refresh) can be cut short when a one-shot session
    ends right after its call. This applies the agent's half of the offer
    rule (``analysis.actions.setup.setup_block``) to that answer with no index
    read: the agent rung is done (it was counted in ``open``), and the pass is
    offered while a rung has a row left, unless dismissed or completed. The
    next full read rewrites all of it. Best-effort, like every write here.
    """
    state = read_setup_state(root)
    agent = state.get("agent")
    # An answer with no agent fact predates it: its count may not hold the
    # agent rung, so the next full read rewrites it instead.
    if not isinstance(agent, dict) or agent.get("state") == "called":
        return
    changes: dict[str, Any] = {
        "agent": {
            **agent,
            "state": "called",
            "first_call_at": at,
        }
    }
    left = state.get("open")
    left = left - 1 if isinstance(left, int) and left > 0 else 0
    changes["open"] = left
    # Never an offer with no step to count (a rung held open by a snooze only).
    if left and has_setup_rows(state) and not state.get("dismissed") and not state.get("completed"):
        changes["offer"] = FINISH_SETUP_OFFER
    write_setup_state(root, **changes)


def has_setup_rows(state: Mapping[str, Any]) -> bool:
    """Whether the last answer has a row on a ladder rung (1-5).

    Depth rows alone are tuning, not a setup step, as in ``setup_block``.
    """
    opened = state.get("rungs_open")
    return isinstance(opened, list) and any(r in range(1, 6) for r in opened)


def suggestions_unlocked(root: str | Path, view: Mapping[str, Any] | None = None) -> bool:
    """Whether enough commits synced for suggested settings (``SetupFacts.unlocks``).

    From *view*'s ``setup`` block when a caller has a full read, else from the
    last answer stored here; no answer yet is not unlocked.
    """
    setup = (view or {}).get("setup") or read_setup_state(root)
    unlocks = setup.get("unlocks") if isinstance(setup, Mapping) else None
    return bool(isinstance(unlocks, Mapping) and unlocks.get("suggested_settings"))


def offered_steps(root: str | Path | None) -> int:
    """Steps left while the pass is offered, from the last answer; 0 otherwise."""
    if not root:
        return 0
    state = read_setup_state(root)
    if state.get("offer") != FINISH_SETUP_OFFER or state.get("dismissed") or state.get("completed"):
        return 0
    left = state.get("open")
    return left if isinstance(left, int) and left > 0 else 0


__all__ = [
    "DOCS_PRICED",
    "FINISH_SETUP_OFFER",
    "MCP_SETUP_LINE",
    "SETUP_RUNBOOK_URL",
    "STATE_FILE",
    "STEPS_RAN",
    "docs_priced",
    "has_setup_rows",
    "offered_steps",
    "read_setup_state",
    "record_agent_call",
    "record_docs_priced",
    "record_setup",
    "record_step_ran",
    "session_setup_line",
    "steps_ran",
    "suggestions_unlocked",
    "write_setup_state",
]
