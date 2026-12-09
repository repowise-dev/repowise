"""Setup prompts: the whole pass (FINISH_SETUP), its workspace form, and one step.

FINISH_SETUP hands an agent the ``repowise next`` loop, as CONNECT_EVIDENCE
hands it the ``evidence setup`` loop: the commands come from that output. It
names the onboarding stages that lead the ladder (connecting an agent, then
building the pages) and the two steps whose handling differs, a plugin
install (after the person's yes) and a secret (the person runs it). ``repowise next --prompt
setup`` prints it, the web's
Setup hero copies it, and ``packages/ui`` mirrors :data:`FINISH_SETUP` in
``health/ai-prompts/setup-prompt.ts``, held equal by a parity test.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .evidence import render_connect_evidence
from .preamble import ROLE, WORKSPACE_ROLE
from .sections import repo_suffix

FINISH_SETUP = (
    "Finish setting up Repowise for this repository. From the repository root, run "
    "`repowise next --format json`. If its `onboarding` has the `stage` `connect_agent`, start "
    "there: no agent has called Repowise here yet. Run its `command` when it has one, which wires "
    "the coding agents installed here. If that does not wire the client you run in, add the "
    "server in `.repowise/mcp.json` to that client's MCP config. Then ask me to restart the "
    "agent so it loads the Repowise tools. With no `command` the agents are wired already and "
    "only that restart is left. If its `onboarding` has the `stage` `build_docs` and "
    "no model is set up here (no configured provider and no provider API key in the "
    "environment), run that `command` first. It then builds the pages from code and spends "
    "nothing. With a model set up it writes them with that model, a spend to ask me about. "
    "Then work through the actions whose tier is `improve_signal`, in the order printed. "
    "Each one has a `command`, or a `next_call` with the directory (`cwd`) it runs in. Run "
    "it as printed, keeping its flags. When an action's `commands` has a `cli` ending in "
    "`--format json` (the coverage and runtime evidence setup actions), run that `cli` "
    "instead. It prints a `next_call`: run its steps, then run that `cli` again, until "
    "`next_call` is null or repeats. A step with `<args>` in it is yours to finish: replace "
    "`<args>` with arguments of a representative run, in the command and in its ingest "
    "line's workload. If the program cannot run here, run the steps of `next_call.fallback` "
    "instead, when it has one. If a step fails, read the error, fix the cause (a missing tool or "
    "dependency) and run it again once. After each action, run `repowise next --format "
    "json` again and continue with what it prints. Stop when no `improve_signal` action "
    "is left, or when it repeats one you already ran.\n"
    "An action with a `plugin` connects the running system, and its `commands` list every "
    "step it has left. `repowise plugins add <id>` installs the plugin once I agree, run "
    "with `--yes`. A `repowise config set-secret <VAR>` step is mine to run in my own "
    "terminal, so hand me the command and never ask for the token in chat. A placeholder "
    "such as `<value>` is filled in with what I give you, never run as printed.\n"
    "Do not spend money, install a plugin, or turn on anything that sends code to a model, "
    "without asking. If an action needs a model or would spend, installs a plugin, or a "
    "step asks for what only I have (a token, an account's names, a `<value>`), ask me one "
    "question, once, listing the options it prints (for example a signed-in Claude Code or "
    "a local Ollama), what the steps need and any `set-secret` command for me to run, and "
    "skip what I say no to or leave out. Never make up a token or a name. "
    "Ask me nothing else.\n"
    "When you are done, reply in at most six lines: what you turned on, what you skipped "
    "and why, anything I need to restart, and the one action from `repowise next` worth "
    "doing first.\n"
    "If I decline before you start, run `repowise next --dismiss setup` so Repowise stops "
    "offering this."
)

#: Ahead of :data:`FINISH_SETUP` in a workspace: the same loop, member by member.
WORKSPACE_LEAD = (
    "Setup is not finished in these repositories of this workspace: {names}. Go into "
    "each one's directory in turn and finish its setup as below. Ask your one question once "
    "for the whole workspace, and send one reply at the end."
)

#: The rules whose one step is the evidence loop.
EVIDENCE_RULES = frozenset({"evidence_found", "runtime_missing", "runtime_stale"})
#: Every rule whose row prompt is a setup step, not a code change: the live
#: setup rules (``analysis.actions.rules.setup``, a test holds the two equal)
#: and the evidence rules.
SETUP_STEP_RULES = EVIDENCE_RULES | {
    "sync_hook_missing",
    "coverage_found",
    "plugin_suggested",
    "sources_unsynced",
    "decisions_unchecked",
    "docs_model_ready",
    "provider_missing",
    "provider_none",
    "settings_suggested",
    "always_load_suggested",
    "distill_suggested",
}


def render_finish_setup(flavor: str = "generic") -> str:
    """The pass for one repository: who the agent is, then the ``repowise next`` loop."""
    return f"{ROLE[flavor]}\n\n{FINISH_SETUP}"


def render_finish_setup_workspace(paths: Sequence[str], flavor: str = "generic") -> str:
    """The pass across a workspace's indexed members, named by their directories."""
    names = ", ".join(f"`{p}`" for p in paths)
    lead = WORKSPACE_LEAD.format(names=names)
    return f"{WORKSPACE_ROLE[flavor]}\n\n{lead}\n\n{FINISH_SETUP}"


def render_setup_step(
    action: Mapping[str, Any], flavor: str = "generic", repo_name: str | None = None
) -> str:
    """One setup row as a prompt: what Repowise found, the command, how to check.

    Takes the action's wire dict. The evidence rules hand over the evidence
    loop itself (:data:`~.evidence.CONNECT_EVIDENCE`).
    """
    if action["rule"] in EVIDENCE_RULES:
        return render_connect_evidence(flavor)
    found = "; ".join(f"{w['label']}: {w['value']}" for w in action.get("why") or [])
    lines = [
        f"Repowise suggests this setup step{repo_suffix(repo_name)}: {action['title']}. "
        f"{action['impact']}" + (f" ({found}.)" if found else ""),
        _run_line(action),
        f"Done when: {action['done_when']} Then run `repowise next --format json` and "
        "tell me whether the step has left the list.",
    ]
    return "\n\n".join([ROLE[flavor], *lines])


def _run_line(action: Mapping[str, Any]) -> str:
    """What to run: the command, or for a plugin row every step it has left."""
    if action["rule"] == "plugin_suggested" and action.get("commands"):
        steps = "\n".join(f"- {c['purpose']}: `{c['cli']}`" for c in action["commands"])
        return (
            "From the repository root, run these steps in order:\n"
            f"{steps}\n"
            "A step with `<value>` needs what only I have: ask me once for every value, and "
            "never make one up. I save a secret in .repowise/.env myself."
        )
    return (
        f"From the repository root, run `{action['command']}`. If it prints a `next_call`, "
        "follow it as printed. If the step needs a model or would spend money, ask me "
        "first and skip it if I say no."
    )


__all__ = [
    "EVIDENCE_RULES",
    "FINISH_SETUP",
    "SETUP_STEP_RULES",
    "render_finish_setup",
    "render_finish_setup_workspace",
    "render_setup_step",
]
