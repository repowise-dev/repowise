"""Setup steps: what this machine and checkout could add to the index, read live.

The stored rules read the index; these read the checkout and the machine (the
git hooks, report files on disk, the savings ledger, the settings), which
change without an index write. So their facts are gathered on every read
(``persistence.crud.analysis.setup_facts``) and their rules (``rules.setup``)
run after the stored snapshot, in the same ``improve_signal`` tier and the
same ranking.

The finish-setup pass is offered from the first agent call until no
``improve_signal`` action is left or the person dismisses it
(``repowise next --dismiss setup``), at most once per repository: once the
steps first reach zero it never comes back, and rows unlocked later by usage
appear quietly in the lists only. Surfaces that cannot afford the read
(the SessionStart hook, the MCP handshake) read the last answer from
``.repowise/setup.json`` (:mod:`repowise.core.setup_state`), which every
full read rewrites.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from repowise.core.setup_state import FINISH_SETUP_OFFER

#: Usage that unlocks the depth rows, never a calendar: Claude Code calls to
#: this index (always-load, distill), and commits the index synced after it
#: was first built (suggested settings).
AGENT_CALLS_UNLOCK = 20
SYNCED_COMMITS_UNLOCK = 10

#: Files a step names one by one; past this it counts them and names the first.
NAMED_FILES = 10

#: The ``action_states`` id that records the person's answer to the pass.
SETUP_STATE_ID = "setup"


@dataclass(frozen=True, slots=True)
class FoundFile:
    """A file on disk a setup step would read: repo-relative path, age, format."""

    path: str
    age_days: int
    kind: str = ""


@dataclass(frozen=True, slots=True)
class SetupFacts:
    """The live facts the setup rules read. ``None`` is "could not tell", never "no"."""

    #: The checkout these facts describe; where ``.repowise/setup.json`` lives.
    root: str = ""
    sync_hook: bool | None = None
    sync_hook_shadowed: str | None = None
    #: Commits between the index's commit and HEAD.
    unsynced_commits: int | None = None
    coverage_ingested: bool | None = None
    coverage_reports: tuple[FoundFile, ...] = ()
    runtime_stored: bool | None = None
    evidence_files: tuple[FoundFile, ...] = ()
    #: ``(source, manifest)`` of each error tracker production code reports to,
    #: while no production error run is stored (``evidence.runtime_setup.error_reporters``).
    error_reporters: tuple[tuple[str, str], ...] = ()
    #: Plugin sources whose settings are all set but that never synced, by name.
    unsynced_sources: tuple[str, ...] | None = None
    background_records: int | None = None
    #: Settings ``config list --suggested`` names, by key; read once unlocked.
    suggested_settings: tuple[str, ...] | None = None
    #: ``(provider, source line, command)`` when a key, a local model or a
    #: signed-in agent CLI on a paid plan could write the docs and none has.
    model_source: tuple[str, str, str] | None = None
    #: ``(provider, cli_name, quota_note)`` when no provider is configured and a
    #: signed-in agent CLI on a paid plan is available.
    free_route: tuple[str, str, str] | None = None
    #: Calls to this index from every agent, and from Claude Code alone.
    agent_calls: int | None = None
    claude_code_calls: int = 0
    first_call_at: str | None = None
    #: Indexed commits made after the index was first built.
    synced_commits: int | None = None
    always_load: bool | None = None
    rewrite_hook: bool | None = None
    #: The repo's config turns distill off (``distill.commands.enabled: false``,
    #: which ``init`` writes when the person declines the rewrite hook).
    distill_declined: bool = False
    #: Setup reached zero steps once (``.repowise/setup.json``): the pass is
    #: never offered again, and rows unlocked later appear quietly.
    completed: bool = False
    #: What a step saw when its command last ran (``setup_state.steps_ran``).
    ran: Mapping[str, Any] = field(default_factory=dict)
    unavailable: Mapping[str, str] = field(default_factory=dict)

    @property
    def readable(self) -> bool:
        """Every fact behind the setup steps was read on this pass.

        Only then can zero steps mean done: a step whose fact could not be
        read has no row, and must not switch the offer off for good. The
        rewrite hook is left out, since only the CLI reads it and its step
        unlocks later.
        """
        facts = (self.coverage_ingested, self.runtime_stored, self.background_records)
        return not self.unavailable and None not in facts and self.synced_commits is not None

    def unlocks(self) -> dict[str, bool]:
        """Which depth rows usage has unlocked."""
        calls = self.claude_code_calls >= AGENT_CALLS_UNLOCK
        commits = (self.synced_commits or 0) >= SYNCED_COMMITS_UNLOCK
        return {
            "always_load": calls,
            "distill": calls,
            "suggested_settings": commits,
        }


def setup_block(
    horizons: Mapping[str, Any], setup: SetupFacts, dismissed: bool, *, snoozed: int = 0
) -> dict[str, Any]:
    """The view's ``setup``: steps left, and whether the agent pass is offered.

    A step is any visible ``improve_signal`` action, stored or live: the pass
    works through exactly those. *snoozed* counts the steps hidden only by a
    snooze: they come back, so they keep setup from counting as complete.
    """
    week = horizons.get("week") or {}
    left = int((week.get("by_tier") or {}).get("improve_signal", 0))
    completed = setup.completed or (left == 0 and snoozed == 0 and setup.readable)
    offered = left > 0 and not dismissed and not completed and (setup.agent_calls or 0) > 0
    return {
        "open": left,
        "offer": FINISH_SETUP_OFFER if offered else None,
        "dismissed": dismissed,
        "completed": completed,
        "agent_calls": setup.agent_calls,
        "claude_code_calls": setup.claude_code_calls,
        "first_call_at": setup.first_call_at,
        "synced_commits": setup.synced_commits,
        "unlocks": setup.unlocks(),
    }


@dataclass(frozen=True, slots=True)
class OnboardingStep:
    """The one step a person takes next, in the order the layers open.

    The setup ladder is index, agent, sync, docs, coverage, settings. This
    step covers connecting the agent and the docs a person decides on; sync
    and the rungs after docs are ranked rows (``model.ACTION_RULES`` holds
    their order). ``init``'s finish panel and ``repowise next`` both lead
    with it.
    """

    #: ``connect_agent``, ``build_docs``, ``write_docs`` or ``explore``.
    stage: str
    title: str
    impact: str
    #: Empty when the step is not a command (ask an agent that is connected).
    command: str


#: Wires the coding agents installed on this machine to the index.
CONNECT_COMMAND = "repowise agents add"
#: Prices the model-written documentation; nothing runs and nothing is spent.
WRITE_DOCS_COMMAND = "repowise generate --dry-run"


def onboarding_step(
    scope: Mapping[str, Any] | None,
    agent_calls: int | None,
    *,
    docs_priced: bool = False,
    connected: Sequence[str] = (),
    sync_missing: bool = False,
) -> OnboardingStep:
    """The next layer for an index of *scope* that agents have called *agent_calls* times.

    No call yet means no agent reads the index, so connecting one comes
    first; when agents are already *connected* (by name) and have not called
    yet, the step is to restart one and ask it, as ``init``'s finish panel
    says. Then documentation a model writes, priced before anything runs
    (an Index only repo builds its pages from code first, with no key). Once
    the plan was shown (*docs_priced*), writing them is the person's call
    and the step moves on: the ranked list. Sync comes before docs on the
    ladder, so while the post-commit hook is missing (*sync_missing*) the
    step is the ranked list, which opens with it.
    """
    from repowise.core.index_scope import model_free, upgrade_command

    if not agent_calls and connected:
        them = "it" if len(connected) == 1 else "them"
        return OnboardingStep(
            "connect_agent",
            "Ask your agent about this repo",
            f"Connected: {', '.join(connected)}. No agent has called this index yet. "
            f"Restart {them} to load the repowise tools, then ask about this repo.",
            "",
        )
    if not agent_calls:
        return OnboardingStep(
            "connect_agent",
            "Connect your coding agent",
            "No agent has called this index yet. Connect one, then ask it about this repo.",
            CONNECT_COMMAND,
        )
    if sync_missing:
        return _EXPLORE
    build = upgrade_command(scope)
    if build is not None:
        return OnboardingStep(
            "build_docs",
            "Build the documentation",
            "This index has no pages yet. Building them from code needs no key.",
            build,
        )
    if model_free(scope) and not docs_priced:
        return OnboardingStep(
            "write_docs",
            "Write the docs with a model",
            "The pages are built from code. A model adds how and why to each; "
            "the dry run shows the pages and the cost first and spends nothing.",
            WRITE_DOCS_COMMAND,
        )
    return _EXPLORE


_EXPLORE = OnboardingStep(
    "explore",
    "See what is worth doing",
    "The few things worth doing, ranked from the index.",
    "repowise next",
)


def onboarding_step_at(root: str | Path) -> OnboardingStep:
    """:func:`onboarding_step` for the checkout at *root*, from its stamped scope and call ledger."""
    from repowise.core.git_hooks import sync_hook_installed
    from repowise.core.index_scope import load_index_scope
    from repowise.core.savings.service import load_agent_usage
    from repowise.core.setup_state import docs_priced

    usage = load_agent_usage(root) or {}
    calls = sum(u.calls for u in usage.values())
    return onboarding_step(
        load_index_scope(root),
        calls,
        docs_priced=docs_priced(root),
        sync_missing=sync_hook_installed(Path(root)) is False,
    )


__all__ = [
    "AGENT_CALLS_UNLOCK",
    "CONNECT_COMMAND",
    "NAMED_FILES",
    "SETUP_STATE_ID",
    "SYNCED_COMMITS_UNLOCK",
    "WRITE_DOCS_COMMAND",
    "FoundFile",
    "OnboardingStep",
    "SetupFacts",
    "onboarding_step",
    "onboarding_step_at",
    "setup_block",
]
