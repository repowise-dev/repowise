"""What an action is, and the closed vocabularies it is written in.

Mirrored by ``packages/types/src/actions.ts``; ``test_wire_vocabulary_parity``
fails when the two disagree.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal, get_args

from repowise.core.analysis.next_call import ActionCommand

#: Bumped when a rule's output changes meaning or shape; stored views built
#: under another version are rebuilt.
#:
#: 4 (0.63): a hard-coded secret matched by keyword is a plan-tier check
#: before any rotation; a provider key format is the act-now rotation.
#:
#: 5: a Fix first finding's action carries its measured effort, and an ``XL``
#: one is ordered as ``XL``.
#:
#: 6: Fix first's head is read from its due items alone, so a backlog item
#: (``later``) that ranked into the first places no longer hides a due one.
#:
#: 7 (0.66): the file bug fixes land in hardest leads its tier, ahead of the
#: Fix first lead. A list stored before holds no strengths to rank it by.
ACTIONS_MODEL_VERSION = 7

#: The places every surface shows first: the overview's next actions.
NEXT_ACTIONS_HEAD = 3

ActionRule = Literal[
    "live_secret",
    "fresh_regressions",
    "fragile_file",
    "fix_concentration",
    "fix_first",
    "stale_decision",
    "knowledge_loss",
    "broken_doc_refs",
    "dead_code_batch",
    # The ``improve_signal`` tier, in setup ladder order (:data:`RULE_RUNG`,
    # a test holds it): every row there has the same priority, so this order
    # is the order ``repowise next``, Do next, the Setup page and the agent's
    # setup pass list them in. The map (sync), written answers, coverage (a
    # found report ahead of "add a report"), the running system, then depth.
    # On the running system, runs already on disk or stored lead, then the
    # plugins (error tracker, database, issue tracker, as the catalog lists
    # them) and their sources, and the generic "profile a real run" last.
    # The agent rung has no row: ``setup.onboarding_step`` leads with it.
    "sync_hook_missing",
    "coverage_found",
    "coverage_missing",
    "coverage_stale",
    "evidence_found",
    "runtime_stale",
    "plugin_suggested",
    "sources_unsynced",
    "runtime_missing",
    "settings_suggested",
    "always_load_suggested",
    "distill_suggested",
    "decisions_unchecked",
    "docs_model_ready",
    "provider_missing",
    "provider_unkeyed",
    "provider_none",
]
ACTION_RULES: tuple[str, ...] = get_args(ActionRule)

#: The setup ladder, by key: what each rung gives the person and their agent.
#: Team has no OSS rows; the agent rung is the onboarding step, not a row.
RUNGS: dict[str, int] = {
    "map": 1,
    "agent": 2,
    "answers": 3,
    "coverage": 4,
    "running_system": 5,
    "team": 6,
    "depth": 7,
}

#: Each rung in plain words, by key: the headings ``repowise next`` groups
#: setup rows under, in the words the web Setup page uses for them.
RUNG_LABELS: dict[str, str] = {
    "map": "Map the code",
    "agent": "Connect your agent",
    "answers": "Written answers",
    "coverage": "Test coverage",
    "running_system": "Connect the running system",
    "team": "Team",
    "depth": "Tune",
}

#: The rung each ``improve_signal`` rule's rows belong to. Setup completes per
#: rung (``.repowise/setup.json`` ``rungs_done``), so a row on a rung not done
#: yet offers the finish-setup pass again.
RULE_RUNG: dict[str, int] = {
    "sync_hook_missing": RUNGS["map"],
    # Keyless is a complete setup: written answers from a model are an
    # optional upgrade on the tuning rung, never a step the ladder waits on.
    # The three model rows (a model found but not writing the docs, a
    # signed-in agent CLI found but not set as the provider, nothing found)
    # never show together. The answers rung keeps its onboarding stage: an
    # index with no pages yet builds them from code, with no key.
    "docs_model_ready": RUNGS["depth"],
    "provider_missing": RUNGS["depth"],
    "provider_unkeyed": RUNGS["depth"],
    "provider_none": RUNGS["depth"],
    "coverage_found": RUNGS["coverage"],
    "coverage_missing": RUNGS["coverage"],
    "coverage_stale": RUNGS["coverage"],
    "evidence_found": RUNGS["running_system"],
    "runtime_missing": RUNGS["running_system"],
    "runtime_stale": RUNGS["running_system"],
    "plugin_suggested": RUNGS["running_system"],
    "sources_unsynced": RUNGS["running_system"],
    "settings_suggested": RUNGS["depth"],
    "always_load_suggested": RUNGS["depth"],
    "distill_suggested": RUNGS["depth"],
    "decisions_unchecked": RUNGS["depth"],
}

#: The web view each ``improve_signal`` rule's payoff shows on, by view id
#: (the telemetry ``properties.view`` vocabulary); ``None`` when no one view
#: shows it. Every rule in :data:`RULE_RUNG` has an entry (a test holds it).
RULE_VIEW: dict[str, str | None] = {
    "sync_hook_missing": None,
    "docs_model_ready": "repo.docs",
    "provider_missing": "repo.chat",
    "provider_unkeyed": "repo.chat",
    "provider_none": "repo.chat",
    "coverage_found": "repo.tests",
    "coverage_missing": "repo.tests",
    "coverage_stale": "repo.tests",
    "evidence_found": "repo.production",
    "runtime_missing": "repo.production",
    "runtime_stale": "repo.production",
    # A plugin row's own entry overrides both (``engine._landing``): issue
    # history lands on Commits.
    "plugin_suggested": "repo.production",
    "sources_unsynced": "repo.production",
    "settings_suggested": "repo.settings",
    "always_load_suggested": None,
    "distill_suggested": None,
    "decisions_unchecked": "repo.decisions",
}

#: One short line per rule with a view: what the person gets, said on that
#: page's step band. The row's ``impact`` keeps the full account (and any cost
#: or ask-first warning) for Setup, ``repowise next`` and the agent's prompt.
#: Every rule with a view has one (a test holds it).
RULE_PAYOFF: dict[str, str] = {
    "docs_model_ready": "Add a model to write how and why into every page.",
    "provider_missing": "Set a provider to get written answers, not only code.",
    "provider_unkeyed": "Add a key for the configured provider to get written answers.",
    "provider_none": "Set up a model to get answers that explain how and why.",
    "coverage_found": "Add the report on disk to see what is tested, not guessed.",
    "coverage_missing": "Add a coverage report to see what is tested, not guessed.",
    "coverage_stale": "This coverage is from an older commit. Measure again to update it.",
    "evidence_found": "Add the runs on disk to rank code by measured time.",
    "runtime_missing": "Connect a real run to rank code by measured time.",
    "runtime_stale": "These times are from an older commit. Measure again to update them.",
    "plugin_suggested": "Connect your production tool to see its data beside the code.",
    "sources_unsynced": "Sync your sources to see production data beside the code.",
    "settings_suggested": "Apply the settings suggested for how this repository is used.",
    "decisions_unchecked": "Check the decisions found in history so agents follow them.",
}

Horizon = Literal["week", "quarter"]
HORIZONS: tuple[str, ...] = get_args(Horizon)

#: ``act_now`` is something wrong that got worse or is live; ``plan`` is work
#: worth scheduling; ``improve_signal`` makes the other two more accurate.
ActionTier = Literal["act_now", "plan", "improve_signal"]
ACTION_TIERS: tuple[str, ...] = get_args(ActionTier)

#: The heading each tier is listed under, on every surface.
TIER_LABELS: dict[str, str] = {
    "act_now": "Now",
    "plan": "Worth planning",
    "improve_signal": "Improve what Repowise can see",
}

#: Where a fact came from. ``unknown`` is a fact too: "coverage unknown" is
#: printed, never read as zero.
FactBasis = Literal["measured", "inferred", "unknown"]
FACT_BASES: tuple[str, ...] = get_args(FactBasis)

ActionSurface = Literal[
    "file",
    "findings",
    "performance",
    "security",
    "doc_drift",
    "dead_code",
    "decisions",
    "commits",
    "coverage",
    "setup",
]
ACTION_SURFACES: tuple[str, ...] = get_args(ActionSurface)

TargetKind = Literal["file", "symbol", "folder", "document", "decision", "repo"]
TARGET_KINDS: tuple[str, ...] = get_args(TargetKind)

Effort = Literal["S", "M", "L"]

RuleStatus = Literal["evaluated", "not_applicable", "unavailable"]
RULE_STATUSES: tuple[str, ...] = get_args(RuleStatus)

ActionStateValue = Literal["dismissed", "snoozed", "done"]
ACTION_STATES: tuple[str, ...] = get_args(ActionStateValue)

TIER_RANK: dict[str, int] = {"act_now": 0, "plan": 1, "improve_signal": 2}

#: Tie-break between rules inside one tier: a claim that code is wrong or got
#: worse outranks a claim that it is costly, which outranks tidiness.
RULE_RANK: dict[str, int] = {rule: i for i, rule in enumerate(ACTION_RULES)}

#: An action's value (0-4, as the Fix first queue values work) when its rule
#: has none of its own: what its severity says.
SEVERITY_VALUE: dict[str, int] = {"critical": 4, "high": 3, "medium": 2, "low": 1}


def evidence_severity(severities: Iterable[str | None], default: str) -> str:
    """An action's severity from the findings it rests on: the worst of them,
    held at high (critical is a live credential's, see :attr:`Action.severity`).
    ``default`` when it rests on none, so a row and its evidence never disagree."""
    known = [s for s in severities if s in SEVERITY_VALUE]
    if not known:
        return default
    worst = max(known, key=SEVERITY_VALUE.__getitem__)
    return "high" if worst == "critical" else worst


def effective_value(value: int | None, severity: str) -> int:
    """An action's value: its own, else its severity's (also for a view
    stored before actions carried one)."""
    return value if value is not None else SEVERITY_VALUE.get(severity, 1)


def shared_priority(value: int | None, severity: str, confidence: str, effort: str) -> float:
    """The number Do next orders a tier on: the queue's ``value x confidence /
    effort`` (``queue.order.priority``)."""
    # Imported here: the queue chain is heavy, and the overview reads this
    # module for its vocabulary alone.
    from repowise.core.analysis.health.queue.order import priority as queue_priority

    return queue_priority(effective_value(value, severity), confidence, effort)


@dataclass(frozen=True, slots=True)
class WhyFact:
    label: str
    value: str
    basis: FactBasis = "measured"

    def as_dict(self) -> dict[str, str]:
        return {"label": self.label, "value": self.value, "basis": self.basis}


@dataclass(frozen=True, slots=True)
class ActionDetail:
    """One piece of evidence behind an action: a finding, a site, a reference.

    What an agent needs to start without re-deriving the list: where, what,
    and why. ``ref`` is the commit or stored id that produced it.
    """

    path: str
    line: int | None = None
    symbol: str | None = None
    marker: str | None = None
    severity: str | None = None
    reason: str = ""
    ref: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "line": self.line,
            "symbol": self.symbol,
            "marker": self.marker,
            "severity": self.severity,
            "reason": self.reason,
            "ref": self.ref,
        }


#: Evidence rows carried per action. The total says how many there were.
DETAILS_CAP = 40


def action_id(rule: str, identity: str) -> str:
    """The id of *rule*'s action on *identity* (:attr:`Action.identity`)."""
    key = f"{rule}:{identity}"
    return "act_" + hashlib.sha1(key.encode("utf-8"), usedforsecurity=False).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class Action:
    rule: ActionRule
    tier: ActionTier
    horizons: tuple[Horizon, ...]
    #: Critical is for work that is both urgent and certain enough to drop
    #: other work for: a credential in the working tree. Code-health work tops
    #: out at high however many of its findings a detector tags critical.
    severity: str
    #: Verb first. Paths and symbols are wrapped in backticks, which every
    #: renderer sets in mono: "Raise test coverage on `a/b.py` from 62%".
    title: str
    impact: str
    why: tuple[WhyFact, ...]
    target_kind: TargetKind
    target_path: str
    surface: ActionSurface
    effort: Effort
    confidence: Literal["high", "medium"]
    done_when: str
    #: Rule-local ordering weight, comparable only within its rule.
    weight: float = 0.0
    #: The shared value every rule ranks on; ``None`` reads :data:`SEVERITY_VALUE`.
    value: int | None = None
    #: The number Do next orders the tier on; ``None`` reads :func:`shared_priority`.
    #: Set by a rule whose own queue already orders its actions (Fix first).
    priority: float | None = None
    #: How strongly bug fixes keep landing in the file the action works on
    #: (``rules.code.fix_pressure``); ``None`` when it is no such file. The
    #: strongest leads its tier. The engine's input, not part of the wire shape.
    hotspot: float | None = None
    target_symbol: str | None = None
    #: What makes this action the same action next time, when the target alone
    #: does not: two performance opportunities can share a symbol, and a
    #: fragile file's lead function can change without the file's story
    #: changing. Defaults to ``target_path:target_symbol``.
    identity: str | None = None
    evidence_ids: tuple[str, ...] = ()
    evidence_total: int = 0
    #: Files a folder-level action absorbed, so their own rows do not repeat.
    includes: tuple[str, ...] = ()
    command: str | None = None
    #: The biomarker behind the action, when one names it; renderers label it
    #: through their own glossary.
    marker: str | None = None
    #: Changes when the facts behind the action change materially. A dismissal
    #: records it, and a dismissed action returns when it no longer matches.
    fingerprint: str = ""
    details: tuple[ActionDetail, ...] = ()
    details_total: int = 0
    commands: tuple[ActionCommand, ...] = ()
    #: The plugin catalog entry a setup step connects (``plugins.catalog``), by id;
    #: None for any other step.
    plugin: str | None = None

    @property
    def effective_value(self) -> int:
        return effective_value(self.value, self.severity)

    @property
    def effective_priority(self) -> float:
        if self.priority is not None:
            return self.priority
        return shared_priority(self.value, self.severity, self.confidence, self.effort)

    @property
    def action_id(self) -> str:
        return action_id(
            self.rule, self.identity or f"{self.target_path}:{self.target_symbol or ''}"
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.action_id,
            "rule": self.rule,
            "tier": self.tier,
            "horizons": list(self.horizons),
            "severity": self.severity,
            "title": self.title,
            "impact": self.impact,
            "why": [w.as_dict() for w in self.why],
            "target": {
                "kind": self.target_kind,
                "path": self.target_path,
                "symbol": self.target_symbol,
            },
            "surface": self.surface,
            "effort": self.effort,
            "confidence": self.confidence,
            "value": self.effective_value,
            "priority": round(self.effective_priority, 4),
            "done_when": self.done_when,
            "command": self.command,
            "marker": self.marker,
            "evidence_ids": list(self.evidence_ids),
            "evidence_total": self.evidence_total,
            "includes": list(self.includes),
            "fingerprint": self.fingerprint,
            "details": [d.as_dict() for d in self.details[:DETAILS_CAP]],
            "details_total": max(self.details_total, len(self.details)),
            "commands": [c.as_dict() for c in self.commands],
            "plugin": self.plugin,
        }


@dataclass(frozen=True, slots=True)
class RuleOutcome:
    rule: ActionRule
    status: RuleStatus
    reason: str = ""
    actions: tuple[Action, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "rule": self.rule,
            "status": self.status,
            "reason": self.reason,
            "emitted": len(self.actions),
        }


def fingerprint(*parts: object) -> str:
    raw = "|".join(str(p) for p in parts)
    return hashlib.sha1(raw.encode("utf-8"), usedforsecurity=False).hexdigest()[:12]
