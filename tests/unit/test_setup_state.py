"""``.repowise/setup.json``, the sync-hook read, and the readers that use them.

The hook and the MCP handshake read the last full answer instead of the
index, so the line they add is on exactly while the pass is offered.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from repowise.core.git_hooks import sync_hook_installed
from repowise.core.setup_state import (
    MCP_SETUP_LINE,
    offered_steps,
    read_setup_state,
    record_agent_call,
    record_setup,
    write_setup_state,
)


def _offered(root: Path, *, open_: int = 4, offer: str | None = "finish_setup", dismissed=False):
    record_setup(root, {"open": open_, "offer": offer, "dismissed": dismissed})


def test_the_last_answer_round_trips_and_merges(tmp_path: Path) -> None:
    (tmp_path / ".repowise").mkdir()
    _offered(tmp_path)
    write_setup_state(tmp_path, status_tail_shown=True)
    state = read_setup_state(tmp_path)
    assert state["open"] == 4 and state["offer"] == "finish_setup"
    assert state["status_tail_shown"] is True and state["written_at"]
    assert offered_steps(tmp_path) == 4


def test_a_read_never_creates_the_folder(tmp_path: Path) -> None:
    _offered(tmp_path)
    assert not (tmp_path / ".repowise").exists()
    assert read_setup_state(tmp_path) == {} and offered_steps(tmp_path) == 0


@pytest.mark.parametrize(
    "answer", [{"offer": None}, {"dismissed": True}, {"open_": 0}]
)
def test_no_steps_are_offered_once_done_declined_or_not_yet_offered(
    tmp_path: Path, answer: dict
) -> None:
    (tmp_path / ".repowise").mkdir()
    _offered(tmp_path, **answer)
    assert offered_steps(tmp_path) == 0


def test_rungs_done_never_shrink_and_completed_follows_the_last_read(tmp_path: Path) -> None:
    (tmp_path / ".repowise").mkdir()
    agent = {"state": "called", "first_call_at": "2026-12-01T10:00:00Z", "configured": []}
    record_setup(tmp_path, {"open": 0, "completed": True, "rungs_done": [1, 2, 3], "agent": agent})
    # A later read that lists fewer rungs (a fact unread) keeps the stored ones.
    record_setup(
        tmp_path, {"open": 2, "offer": "finish_setup", "completed": False, "rungs_done": [4]}
    )
    state = read_setup_state(tmp_path)
    assert state["rungs_reached"] == [1, 2, 3, 4] == state["rungs_done"]
    assert state["completed"] is False and offered_steps(tmp_path) == 2
    # A block without the agent fact leaves the stored one.
    assert state["agent"] == agent


def test_a_slower_read_cannot_reopen_a_rung_a_newer_one_closed(tmp_path: Path) -> None:
    (tmp_path / ".repowise").mkdir()
    record_setup(tmp_path, {"open": 0, "completed": True, "rungs_done": [1, 2, 3, 4, 5, 6, 7]})
    # Read before rung 5 was done, written after.
    stale = {
        "open": 1,
        "offer": "finish_setup",
        "completed": False,
        "rungs_done": [1, 2, 3, 4, 6, 7],
        "rungs_open": [5],
    }
    record_setup(tmp_path, stale)
    state = read_setup_state(tmp_path)
    assert state["completed"] is True and state["offer"] is None
    assert offered_steps(tmp_path) == 0


def test_the_sync_hook_read(tmp_path: Path) -> None:
    from repowise.cli.hooks import install

    assert sync_hook_installed(tmp_path) is None  # not a git repository
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    assert sync_hook_installed(tmp_path) is False
    install(tmp_path)
    assert sync_hook_installed(tmp_path) is True


def test_the_session_start_block_carries_the_line_only_while_offered(tmp_path: Path) -> None:
    from repowise.cli.commands.augment_cmd import session_start

    (tmp_path / ".repowise").mkdir()
    assert session_start._setup_line(tmp_path) is None
    _offered(tmp_path, open_=1)
    line = session_start._setup_line(tmp_path)
    assert line is not None
    assert "1 step." in line and "`repowise next --prompt setup`" in line
    _offered(tmp_path, dismissed=True)
    assert session_start._setup_line(tmp_path) is None


def test_the_mcp_instructions_carry_the_line_only_while_offered(tmp_path: Path) -> None:
    from repowise.core.registry.instructions import server_instructions
    from repowise.server.mcp_server._server import _setup_extra

    (tmp_path / ".repowise").mkdir()
    assert _setup_extra(str(tmp_path)) == []
    assert _setup_extra(None) == []
    _offered(tmp_path)
    assert _setup_extra(str(tmp_path)) == [MCP_SETUP_LINE]
    text = server_instructions(None, extra=_setup_extra(str(tmp_path)))
    assert text.endswith(MCP_SETUP_LINE)
    # About 25 tokens: the per-repo cap the instructions tests hold is 1500 chars.
    assert len(MCP_SETUP_LINE) < 200 and len(text) < 1500
    # Addressed to the agent, so it is not pasted into an answer.
    assert MCP_SETUP_LINE.startswith("Agent note, not for answers")
    # A host that prints the instructions under every tool never gets it.
    brief = server_instructions(None, extra=_setup_extra(str(tmp_path)), brief=True)
    assert "setup" not in brief
    _offered(tmp_path, offer=None)
    assert _setup_extra(str(tmp_path)) == []


def test_suggestions_unlock_from_the_view_else_the_last_answer(tmp_path) -> None:
    from repowise.core.setup_state import suggestions_unlocked

    (tmp_path / ".repowise").mkdir()
    assert suggestions_unlocked(tmp_path) is False
    record_setup(tmp_path, {"open": 0, "unlocks": {"suggested_settings": True}})
    assert suggestions_unlocked(tmp_path) is True
    locked = {"setup": {"unlocks": {"suggested_settings": False}}}
    assert suggestions_unlocked(tmp_path, locked) is False


def test_a_rung_with_a_step_open_is_stored_reached_not_done(tmp_path: Path) -> None:
    (tmp_path / ".repowise").mkdir()
    record_setup(tmp_path, {"open": 0, "completed": True, "rungs_done": [1, 3, 4, 6, 7]})
    # Coverage opens rung 4 again (its files crossed the floor); no agent has called.
    record_setup(
        tmp_path,
        {"open": 1, "completed": True, "rungs_reached": [1, 3, 4, 6, 7], "rungs_open": [4],
         "agent": {"state": "none", "first_call_at": None, "configured": []}},
    )
    state = read_setup_state(tmp_path)
    assert state["rungs_reached"] == [1, 3, 4, 6, 7]
    assert state["rungs_done"] == [1, 3, 6, 7] and state["rungs_open"] == [4]
    from repowise.core.analysis.actions.setup import stored_rungs_done

    # The sticky set is what the next read starts from, so the step stays quiet.
    assert stored_rungs_done(state) == {1, 3, 4, 6, 7}


def _fresh(root: Path, **extra) -> None:
    """The answer ``init`` stores: read before any agent called."""
    agent = {"state": "none", "first_call_at": None, "configured": []}
    record_setup(
        root,
        {"open": 3, "offer": None, "rungs_open": [1, 3], "agent": agent, **extra},
    )


def test_an_agent_call_offers_the_pass_on_the_last_answer_at_once(tmp_path: Path) -> None:
    (tmp_path / ".repowise").mkdir()
    _fresh(tmp_path)
    assert offered_steps(tmp_path) == 0

    record_agent_call(tmp_path, "2026-12-09T10:00:00.000000Z")

    state = read_setup_state(tmp_path)
    assert state["agent"]["state"] == "called"
    assert state["agent"]["first_call_at"] == "2026-12-09T10:00:00.000000Z"
    # The agent rung is done: two rungs left, and the pass is offered.
    assert state["open"] == 2 and offered_steps(tmp_path) == 2

    # A later call changes nothing: the next full read owns the answer.
    record_agent_call(tmp_path, "2026-12-09T11:00:00.000000Z")
    assert read_setup_state(tmp_path)["agent"]["first_call_at"] == "2026-12-09T10:00:00.000000Z"


@pytest.mark.parametrize("extra", [{"dismissed": True}, {"rungs_open": []}])
def test_an_agent_call_offers_nothing_once_dismissed_or_with_no_row_left(
    tmp_path: Path, extra: dict
) -> None:
    (tmp_path / ".repowise").mkdir()
    _fresh(tmp_path, **extra)

    record_agent_call(tmp_path, "2026-12-09T10:00:00.000000Z")

    assert read_setup_state(tmp_path)["agent"]["state"] == "called"
    assert offered_steps(tmp_path) == 0


def test_an_agent_call_with_no_answer_writes_nothing(tmp_path: Path) -> None:
    (tmp_path / ".repowise").mkdir()
    record_agent_call(tmp_path, "2026-12-09T10:00:00.000000Z")
    assert read_setup_state(tmp_path) == {}


def test_an_agent_call_never_stores_an_offer_with_no_step_to_count(tmp_path: Path) -> None:
    # Rung 4 is held open only by a snooze: the agent rung was the one step counted.
    (tmp_path / ".repowise").mkdir()
    _fresh(tmp_path, open=1, rungs_open=[4])

    record_agent_call(tmp_path, "2026-12-09T10:00:00.000000Z")

    state = read_setup_state(tmp_path)
    assert state["open"] == 0 and state["offer"] is None
