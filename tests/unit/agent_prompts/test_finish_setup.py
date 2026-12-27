"""The finish-setup prompt: core is the source, the ui copy is held equal to it.

Read as text like ``test_connect_evidence.py``: the value is one string literal.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from repowise.core.agent_prompts import (
    FINISH_SETUP,
    FLAVORS,
    render_action,
    render_connect_evidence,
    render_finish_setup,
    render_finish_setup_workspace,
)
from repowise.core.agent_prompts.preamble import ROLE, WORKSPACE_ROLE
from repowise.core.analysis.actions.rules import setup as rules
from repowise.core.analysis.actions.setup import FoundFile, SetupFacts

_PROMPTS = Path(__file__).resolve().parents[3] / "packages" / "ui" / "src" / "health" / "ai-prompts"

#: Words the house style keeps out of anything a person or an agent reads.
_BANNED = ("say so", "rather", "tell me", "curious", "honestly", "—")


def test_the_ui_copy_is_the_core_text() -> None:
    text = (_PROMPTS / "setup-prompt.ts").read_text(encoding="utf-8")
    match = re.search(r'export const FINISH_SETUP =\s*"((?:[^"\\]|\\.)*)";', text)
    assert match, "FINISH_SETUP is not declared in setup-prompt.ts"
    assert json.loads(f'"{match.group(1)}"') == FINISH_SETUP


@pytest.mark.parametrize("flavor", FLAVORS)
def test_the_prompt_runs_the_next_loop_and_asks_at_most_once(flavor: str) -> None:
    prompt = render_finish_setup(flavor)
    assert prompt.startswith(ROLE[flavor] + "\n\n")
    assert "`repowise next --format json`" in prompt
    assert "`improve_signal`" in prompt
    assert "ask me one question, once" in prompt
    assert "at most six lines" in prompt
    assert "`repowise next --dismiss setup`" in prompt
    # The evidence and coverage rows print a plan as their `command`: the pass runs their
    # JSON form, follows its `next_call` and fills `<args>`, or it would stall on them.
    assert "has a `cli` ending in `--format json`" in prompt and "run that `cli` instead" in prompt
    assert "`<args>`" in prompt and "`next_call.fallback`" in prompt
    for stack_command in ("pytest", "npm", "--cov"):
        assert stack_command not in prompt


def test_the_pass_covers_the_running_system_and_the_free_docs_step() -> None:
    # The free docs build runs; spending steps wait for the one question.
    assert "`stage` `build_docs` and no model is set up here" in FINISH_SETUP
    assert "run that `command` first. It then builds the pages from code and spends" in FINISH_SETUP
    # With a model set up the same command writes with it: a spend, asked first.
    assert "With a model set up it writes them with that model, a spend to ask me about" in (
        FINISH_SETUP
    )
    # Plugins install after a yes; a secret is the person's to run, never asked for in chat.
    assert "`repowise plugins add <id>` installs the plugin once I agree" in FINISH_SETUP
    assert (
        "`repowise config set-secret <VAR>` step is mine to run in my own terminal" in FINISH_SETUP
    )
    assert "never ask for the token in chat" in FINISH_SETUP
    # A placeholder is filled by the person, not run as printed.
    assert "`<value>` is filled in with what I give you, never run as printed" in FINISH_SETUP
    assert "exactly as printed" not in FINISH_SETUP


def test_the_copy_keeps_the_house_style() -> None:
    from repowise.core.setup_state import MCP_SETUP_LINE, session_setup_line

    for text in (FINISH_SETUP, MCP_SETUP_LINE, session_setup_line(4)):
        for word in _BANNED:
            assert word not in text.lower(), word


def test_the_workspace_form_names_each_member_then_runs_the_same_loop() -> None:
    prompt = render_finish_setup_workspace(["services/payments-api", "web-checkout"])
    assert prompt.startswith(WORKSPACE_ROLE["generic"] + "\n\n")
    assert "senior engineer in this repository" not in prompt
    assert "this workspace: `services/payments-api`, `web-checkout`." in prompt
    assert prompt.endswith(FINISH_SETUP)


def test_a_setup_row_prompt_is_its_command_not_a_code_change() -> None:
    facts = SetupFacts(sync_hook=False, unsynced_commits=3)
    action = rules.sync_hook_missing(facts).actions[0].as_dict()
    prompt = render_action(action, "claude-code", "orbit-api")
    assert prompt.startswith(ROLE["claude-code"])
    assert "(`orbit-api`): Keep the index in sync on commit." in prompt
    assert "run `repowise hook install`" in prompt
    assert "commits since last sync: 3" in prompt
    assert "Confirm each item" not in prompt


@pytest.mark.parametrize("rule", ["evidence_found", "runtime_missing"])
def test_an_evidence_row_hands_over_the_evidence_loop(rule: str) -> None:
    facts = SetupFacts(
        runtime_stored=False, evidence_files=(FoundFile("a.speedscope.json", 0, "speedscope"),)
    )
    action = {**rules.evidence_found(facts).actions[0].as_dict(), "rule": rule}
    assert render_action(action, "cursor") == render_connect_evidence("cursor")


def test_the_pass_connects_an_agent_first_when_none_has_called() -> None:
    connect = FINISH_SETUP.index("`stage` `connect_agent`")
    assert connect < FINISH_SETUP.index("`stage` `build_docs`")
    assert "`.repowise/mcp.json`" in FINISH_SETUP
    assert "restart the agent so it loads them" in FINISH_SETUP
