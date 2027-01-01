"""Setup steps: what this machine and checkout could add to the index, read live.

The stored rules read the index; these read the checkout and the machine (the
git hooks, report files on disk, the savings ledger, the settings), which
change without an index write. So their facts are gathered on every read
(``persistence.crud.analysis.setup_facts``) and their rules (``rules.setup``)
run after the stored snapshot, in the same ``improve_signal`` tier and the
same ranking.

Every row belongs to a rung of the setup ladder (``model.RULE_RUNG``), and
setup completes per rung: a rung is done once a read that saw every fact
shows no open and no snoozed row on it (the running system also needs an
evidence run or a synced source stored), and stays reached
(``.repowise/setup.json`` ``rungs_reached``); it counts as done while no
step is open on it (``rungs_done``). The finish-setup pass is offered
from the first agent call while a rung not done yet has a row, until the
person dismisses it (``repowise next --dismiss setup``), which holds until
they take it back. A row that appears later on a done rung (a depth row usage unlocked)
shows quietly in the lists only; one on a rung not done yet (a plugin for
the running system) offers the pass once more. Surfaces that cannot afford
the read (the SessionStart hook, the MCP handshake) read the last answer
from ``.repowise/setup.json`` (:mod:`repowise.core.setup_state`), which
every full read rewrites.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from repowise.core.setup_state import FINISH_SETUP_OFFER

from .model import RULE_RUNG, RUNGS

#: Usage that unlocks the depth rows, never a calendar: Claude Code calls to
#: this index (always-load, distill), and commits the index synced after it
#: was first built (suggested settings).
AGENT_CALLS_UNLOCK = 20
SYNCED_COMMITS_UNLOCK = 10

#: Files a step names one by one; past this it counts them and names the first.
NAMED_FILES = 10

#: The ``action_states`` id that records the person's answer to the pass.
SETUP_STATE_ID = "setup"

#: The ``action_states`` id that records a declined offer to seed decisions
#: (``repowise next --dismiss decisions``); ``setup_facts.decisions_seed_declined`` reads it.
DECISIONS_SEED_STATE_ID = "decisions_seed"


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
    #: A production error run is stored (``evidence.runtime_setup.errors_stored``).
    errors_stored: bool | None = None
    #: Why this repository suggests each catalog entry, by id
    #: (``plugins.catalog.load_signals``); read from the index.
    plugin_signals: Mapping[str, Any] | None = None
    #: The catalog rows a signal suggests, in catalog order, each with the first
    #: step it has left (``plugins.catalog.catalog_rows``). ``None``: not read.
    plugins: tuple[Any, ...] | None = None
    #: Plugin sources whose settings are all set but that never synced, by name.
    unsynced_sources: tuple[str, ...] | None = None
    #: A configured plugin source has stored a sync.
    source_synced: bool | None = None
    background_records: int | None = None
    #: Settings ``config list --suggested`` names, by key; read once unlocked.
    suggested_settings: tuple[str, ...] | None = None
    #: ``(provider, source line, command)`` when a key, a local model or a
    #: signed-in agent CLI on a paid plan could write the docs and none has.
    model_source: tuple[str, str, str] | None = None
    #: ``(provider, cli_name, quota_note)`` when no provider is configured and a
    #: signed-in agent CLI on a paid plan is available.
    free_route: tuple[str, str, str] | None = None
    #: The provider named in config has no key (nor is a local/keyless model):
    #: ``resolve_llm(root, autodetect=False).provider`` when ``provider_ready`` is false.
    provider_unkeyed: str | None = None
    #: No provider is configured and no key, local model or signed-in agent CLI
    #: on a paid plan is found: nothing here can write an answer.
    provider_none: bool = False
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
    #: Rungs done so far (``.repowise/setup.json``, see :func:`stored_rungs_done`):
    #: a row that appears later on one of them shows quietly, without the pass.
    rungs_done: frozenset[int] = frozenset()
    #: Agents whose config names the repowise server, by name; read only while
    #: none has called (the probe reads every agent's config). ``None``: not read.
    configured_agents: tuple[str, ...] | None = None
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


#: What a ``setup.json`` written before per-rung completion counts as done when
#: it says ``completed``: every rung but the running system, so a person who
#: finished setup then is offered the pass once more when a row appears there.
LEGACY_RUNGS_DONE = frozenset(RUNGS.values()) - {RUNGS["running_system"]}

#: The rungs that have rows: every one of them done is the whole ladder.
RUNGS_WITH_ROWS = frozenset(RULE_RUNG.values())


def stored_rungs_done(state: Mapping[str, Any]) -> frozenset[int]:
    """The rungs a ``.repowise/setup.json`` answer has reached (see :data:`LEGACY_RUNGS_DONE`).

    Sticky: ``rungs_reached``, else ``rungs_done`` from an answer written
    before the two were split (it was the sticky set then).
    """
    for key in ("rungs_reached", "rungs_done"):
        done = state.get(key)
        if isinstance(done, list):
            return frozenset(r for r in done if isinstance(r, int))
    return LEGACY_RUNGS_DONE if state.get("completed") else frozenset()


def rungs_done_now(
    reached: Collection[int], rungs_open: Collection[int], agent_called: bool
) -> list[int]:
    """The rungs done as of this read, for every surface that counts them.

    *reached* is sticky, so a row that appears later on a reached rung shows
    quietly; but a rung with an open step now (coverage once it applies) is
    not done, and the agent rung is done only once an agent has called.
    """
    left = set(rungs_open) | (set() if agent_called else {RUNGS["agent"]})
    return sorted(set(reached) - left)


def agent_usage(root: str | Path) -> dict[str, Any]:
    """Calls to the index at *root* from every agent and from Claude Code, and the first.

    The one definition of a connected agent: one that has called (the savings
    ledger records every MCP call). No ledger yet is no calls yet; an
    unreadable one the service already folds into none as well.
    """
    from repowise.core.agents.identity import CLAUDE_CODE
    from repowise.core.savings.service import load_agent_usage

    usage = load_agent_usage(root)
    if usage is None:
        return {"agent_calls": 0, "claude_code_calls": 0, "first_call_at": None}
    claude = usage.get(CLAUDE_CODE.slug)
    return {
        "agent_calls": sum(u.calls for u in usage.values()),
        "claude_code_calls": claude.calls if claude else 0,
        "first_call_at": min((u.first for u in usage.values()), default=None),
    }


def agent_fact(setup: SetupFacts) -> dict[str, Any]:
    """Whether an agent reaches the index: ``called`` (the ledger has a call),
    ``configured`` (an agent's config names the server, no call yet) or ``none``."""
    configured = list(setup.configured_agents or ())
    state = "called" if setup.agent_calls else "configured" if configured else "none"
    return {"state": state, "first_call_at": setup.first_call_at, "configured": configured}


#: The rungs the setup count reads: the ladder up to the running system. Team
#: is hosted and depth is tuning, not finishing setup, so neither is counted.
LADDER_RUNGS = tuple(r for r in sorted(RUNGS.values()) if r <= RUNGS["running_system"])


def ladder_left(shown: Collection[int], *, agent_called: bool) -> list[int]:
    """The ladder rungs with a step to take now: the one setup count, rungs not rows.

    A rung counts while a visible row stands on it (*shown*), and the agent
    rung, which has no row, until an agent has called. ``repowise next``, its
    JSON, the SessionStart line and ``get_overview`` all print this count, so
    a list whose rows sit under four rung headings says four steps, however
    many rows each holds. The web Setup page counts the same rungs as "done
    of 5" (``ladderProgress`` in ``packages/web/src/components/setup/setup-rows.ts``);
    it also holds open a rung with nothing to take now (a snoozed row, an
    index behind, a running system not yet connected), which no list here
    could name a step for.
    """
    agent = RUNGS["agent"]
    return [r for r in LADDER_RUNGS if (not agent_called if r == agent else r in shown)]


def setup_block(
    horizons: Mapping[str, Any],
    setup: SetupFacts,
    dismissed: bool,
    *,
    pending_rungs: Collection[int] = (),
    unread_rungs: Collection[int] = (),
    shown_rungs: Collection[int] = (),
) -> dict[str, Any]:
    """The view's ``setup``: steps left, rungs done, and whether the agent pass is offered.

    ``open`` counts the rungs with a visible row, *shown_rungs*, and the
    agent rung until an agent called (:func:`ladder_left`). The pass is
    offered while a ladder rung has a visible ``improve_signal`` row, stored
    or live, and works through every such row, depth rows included. *pending_rungs* are the rungs with a visible
    step or one hidden only by a snooze (it comes back): no other rung is
    left, so a read that saw every fact adds them to the done ones, less
    *unread_rungs*, where a rule could not tell this time, and less the
    running system until an evidence run or a synced source is stored. Setup is complete
    while every pending rung is done; a step on a rung not done yet opens it
    again. ``rungs_open`` names the pending rungs, so a stale answer written
    after a newer one cannot reopen a rung that answer closed
    (``setup_state.record_setup``). ``rungs_reached`` is that sticky set;
    ``rungs_done`` is what every surface counts (:func:`rungs_done_now`).
    """
    done = set(setup.rungs_done)
    if setup.readable:
        done |= set(RUNGS.values()) - set(pending_rungs) - set(unread_rungs)
        if not (setup.runtime_stored or setup.source_synced):
            # The running system is done when it is connected, not when no row
            # asks yet: a plugin step that shows up later offers the pass once.
            done -= {RUNGS["running_system"]} - set(setup.rungs_done)
    # Complete once every ladder rung with a step is done: depth rows are
    # tuning (a model for a keyless index among them), never unfinished setup.
    completed = bool(done) and set(pending_rungs) & set(LADDER_RUNGS) <= done
    called = (setup.agent_calls or 0) > 0
    # Offered while a ladder rung has a row: depth rows are tuning, so they
    # neither count as a step nor offer the pass on their own.
    rows_left = bool(set(shown_rungs) & set(LADDER_RUNGS))
    offered = rows_left and not dismissed and not completed and called
    return {
        # The count every surface shows; the pass itself works through the rows.
        "open": len(ladder_left(shown_rungs, agent_called=called)),
        "offer": FINISH_SETUP_OFFER if offered else None,
        "dismissed": dismissed,
        "completed": completed,
        "rungs_done": rungs_done_now(done, pending_rungs, bool(setup.agent_calls)),
        "rungs_open": sorted(pending_rungs),
        "rungs_reached": sorted(done),
        "agent": agent_fact(setup),
        "agent_calls": setup.agent_calls,
        "claude_code_calls": setup.claude_code_calls,
        "first_call_at": setup.first_call_at,
        "synced_commits": setup.synced_commits,
        "unlocks": setup.unlocks(),
    }


@dataclass(frozen=True, slots=True)
class OnboardingStep:
    """The one step a person takes next, in the order the layers open.

    The setup ladder (``model.RUNGS``) is the map (index and sync), the
    agent, written answers, coverage, the running system, team, then depth.
    This step covers connecting the agent and the docs a person decides on;
    sync and the rungs after docs are ranked rows (``model.ACTION_RULES``
    holds their order). ``init``'s finish panel and ``repowise next`` both
    lead with it.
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


def onboarding_step_at(
    root: str | Path, *, configured: Callable[[], Sequence[str]] | None = None
) -> OnboardingStep:
    """:func:`onboarding_step` for the checkout at *root*, from its stamped scope and call ledger.

    *configured* names the agents whose config loads the server; it is asked
    only while none has called, so a configured agent reads as "restart it".
    """
    from repowise.core.git_hooks import sync_hook_installed
    from repowise.core.index_scope import load_index_scope
    from repowise.core.setup_state import docs_priced

    calls = agent_usage(root)["agent_calls"]
    return onboarding_step(
        load_index_scope(root),
        calls,
        docs_priced=docs_priced(root),
        connected=tuple(configured()) if configured is not None and not calls else (),
        sync_missing=sync_hook_installed(Path(root)) is False,
    )


#: The rung each onboarding stage stands on. Writing the docs with a model is
#: an optional upgrade over the pages built from code, so it stands on the
#: tuning rung and never holds the ladder open: a keyless index is set up.
STAGE_RUNG = {
    "connect_agent": RUNGS["agent"],
    "build_docs": RUNGS["answers"],
    "write_docs": RUNGS["depth"],
}


def view_onboarding(view: Mapping[str, Any], root: str | Path) -> dict[str, Any] | None:
    """The onboarding step for an actions *view* of the checkout at *root*; ``None`` once past it.

    What ``repowise next --format json`` carries as ``onboarding`` and the
    Setup payload as ``onboarding_step``, so a person, the page and an agent
    read the same first step. The agents a config names come from the view's
    ``setup.agent`` fact, read only while none has called.
    """
    from repowise.core.index_scope import load_index_scope
    from repowise.core.setup_state import docs_priced

    setup = view.get("setup") or {}
    calls = setup.get("agent_calls")
    connected = () if calls else tuple((setup.get("agent") or {}).get("configured") or ())
    # Sync comes before docs on the ladder: while its row is listed, the list leads.
    sync_missing = any(
        a["rule"] == "sync_hook_missing"
        for h in (view.get("horizons") or {}).values()
        for a in h.get("actions") or ()
    )
    step = onboarding_step(
        load_index_scope(root),
        calls,
        docs_priced=docs_priced(root),
        connected=connected,
        sync_missing=sync_missing,
    )
    # A stage on the tuning rung (writing the docs with a model) is an optional
    # upgrade, not a setup step to lead with: a keyless index is set up.
    return None if not counted_stage(step.stage) else step_fields(step)


def counted_stage(stage: str) -> bool:
    """Whether an onboarding *stage* is a setup step: on a ladder rung, so not ``explore`` or tuning."""
    return STAGE_RUNG.get(stage) in LADDER_RUNGS


def step_fields(step: OnboardingStep) -> dict[str, Any]:
    """An onboarding step as ``next --format json`` and ``init --progress json`` serve it.

    ``rung`` is ``None`` for ``explore``, which stands on no rung (the ranked list).
    """
    return {
        "stage": step.stage,
        "rung": STAGE_RUNG.get(step.stage),
        "title": step.title,
        "impact": step.impact,
        "command": step.command or None,
    }


__all__ = [
    "AGENT_CALLS_UNLOCK",
    "CONNECT_COMMAND",
    "DECISIONS_SEED_STATE_ID",
    "LADDER_RUNGS",
    "LEGACY_RUNGS_DONE",
    "NAMED_FILES",
    "RUNGS_WITH_ROWS",
    "SETUP_STATE_ID",
    "STAGE_RUNG",
    "SYNCED_COMMITS_UNLOCK",
    "WRITE_DOCS_COMMAND",
    "FoundFile",
    "OnboardingStep",
    "SetupFacts",
    "agent_fact",
    "agent_usage",
    "counted_stage",
    "ladder_left",
    "onboarding_step",
    "onboarding_step_at",
    "rungs_done_now",
    "setup_block",
    "step_fields",
    "stored_rungs_done",
    "view_onboarding",
]
