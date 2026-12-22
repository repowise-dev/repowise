"""One resolved capture policy for the decisions layer.

Everything that decides whether a capture source runs, or whether it may call a
model, reads a :class:`DecisionPolicy` built here. CLI, server, the index
pipeline and the session miner share this module so a source cannot be enabled
in one surface and invisible in another, which is how the three hand-copied
source lists in ``provenance`` already drifted.

Resolution is pure: dict in, frozen dataclass out, no I/O and no provider
knowledge. Provider availability enters only at :meth:`DecisionPolicy.runtime`,
because the same policy resolves identically on a machine with no API key.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Literal

from repowise.core.analysis.decisions.provenance import RETIRED_SOURCES

__all__ = [
    "CAPTURE_SOURCE_KEYS",
    "DISCOVERY_BOUNDS",
    "INDEX_SOURCE_KEYS",
    "MODES",
    "MODE_DEFAULTS",
    "PRESETS",
    "PRESET_NAMES",
    "SOURCE_SPECS",
    "UNREADABLE_AS_ON",
    "DecisionPolicy",
    "DiscoveryBudget",
    "PolicyResolution",
    "SourceRuntime",
    "SourceSetting",
    "SourceSpec",
    "preset_policy",
    "resolve_policy",
]

Authority = Literal["machine", "human"]
Mode = Literal["off", "read_only", "full"]
SourceStatus = Literal[
    "enabled",
    "disabled",
    "deterministic_only",
    "skipped_no_provider",
    "always_on",
]


@dataclass(frozen=True, slots=True)
class SourceSpec:
    """Static capability metadata for one capture source.

    ``key`` is the wire name, and it is the name already stored on every
    ``decision_records`` row and already accepted by ``decisions.sources`` in
    ``.repowise/config.yaml``. Renaming it would orphan stored rows, most
    sharply for ``comment``: ``code_comment`` is a *retired* source at rank 2
    with legacy rows still carrying it.
    """

    key: str
    label: str
    description: str
    #: Produces something with no provider configured.
    deterministic: bool
    #: Has a stage that calls a model.
    llm: bool
    authority: Authority
    default_enabled: bool
    #: False for authority-bearing entry routes, which are not machine capture
    #: and so have nothing to switch off.
    togglable: bool = True


SOURCE_SPECS: tuple[SourceSpec, ...] = (
    SourceSpec(
        key="inline_marker",
        label="Inline markers",
        description="WHY:/DECISION:/TRADEOFF: comment markers in source files.",
        deterministic=True,
        llm=True,
        authority="machine",
        default_enabled=True,
    ),
    SourceSpec(
        key="git_archaeology",
        label="Git archaeology",
        description="Commit messages carrying one of the decision verbs.",
        deterministic=False,
        llm=True,
        authority="machine",
        default_enabled=True,
    ),
    SourceSpec(
        key="adr",
        label="ADR files",
        description="Nygard and MADR architecture decision records.",
        deterministic=True,
        llm=True,
        authority="machine",
        default_enabled=True,
    ),
    SourceSpec(
        key="pr",
        label="Pull request bodies",
        description="Squash-merge and PR bodies that read as a description.",
        deterministic=False,
        llm=True,
        authority="machine",
        default_enabled=True,
    ),
    SourceSpec(
        key="comment",
        label="Comment archaeology",
        description="Rationale prose in comments on high-centrality files.",
        deterministic=False,
        llm=True,
        authority="machine",
        default_enabled=True,
    ),
    SourceSpec(
        key="session",
        label="Agent sessions",
        description="Durable choices mined from local coding-agent transcripts.",
        deterministic=True,
        llm=True,
        authority="machine",
        # Off by default. Measured over this repo's own 626-record store: the
        # lane produced 139 records (22%), all 139 with no context and 115 with
        # neither context nor rationale — the shape the acceptance gate now
        # blocks outright. It was tolerated while it looked like the only lane
        # still producing, and that reading came from the provider-reporting bug
        # PR #2279 fixed: `pr`, `comment` and `git_archaeology` were running all
        # along. Still switchable with `decision source set session --on`, and
        # `local_only` keeps it, being the preset for a machine with no key.
        default_enabled=False,
    ),
    SourceSpec(
        key="session_discovery",
        label="Session discovery",
        description="One broad model pass over new transcript prose each update.",
        deterministic=False,
        llm=True,
        authority="machine",
        default_enabled=False,
    ),
    SourceSpec(
        key="conventions",
        label="Conventions",
        description="Import patterns the graph proves: a wrapper most files reach a library through.",
        deterministic=True,
        llm=False,
        authority="machine",
        default_enabled=False,
    ),
    SourceSpec(
        key="cli",
        label="Manual entry",
        description="Decisions you recorded yourself. Always available.",
        deterministic=True,
        llm=False,
        authority="human",
        default_enabled=True,
        togglable=False,
    ),
    SourceSpec(
        key="agent",
        label="Agent entry",
        description="Decisions a coding agent recorded with `repowise decision add --agent`.",
        deterministic=True,
        llm=False,
        # An entry route like ``cli``, not machine capture: the record is what
        # the agent stated, and acceptance still gates it.
        authority="human",
        default_enabled=True,
        togglable=False,
    ),
)

_SPECS_BY_KEY: dict[str, SourceSpec] = {spec.key: spec for spec in SOURCE_SPECS}

#: Machine capture sources, in extraction order. ``cli`` is excluded: manual
#: entry is an authority route, not something a capture run performs.
CAPTURE_SOURCE_KEYS: tuple[str, ...] = tuple(
    spec.key for spec in SOURCE_SPECS if spec.authority == "machine"
)

#: Sources that did not exist when the presets did. Only these are treated as
#: absent-because-new when a config names a preset *and* enumerates its sources;
#: see the note at that check in :func:`resolve_policy`. Deliberately a list of
#: names rather than ``not default_enabled``: a source that shipped on and was
#: later turned off by default — ``session`` — is missing from such an
#: enumeration because it predates it, not because it is new, and reading it the
#: other way would switch it off under ``local_only`` and ``full``, which both
#: name it explicitly.
_POST_PRESET_SOURCES: frozenset[str] = frozenset({"session_discovery", "conventions"})

#: Index-time sources, in the order ``DecisionExtractor.extract_all`` runs them.
#: ``session`` is mined separately by the transcript miner.
INDEX_SOURCE_KEYS: tuple[str, ...] = (
    "inline_marker",
    "git_archaeology",
    "adr",
    "pr",
    "comment",
    "conventions",
)


#: Inclusive ``(min, max, default)`` for each broad-discovery budget knob.
#: The upper bounds are what the probe actually measured at: roughly 8-12
#: session deltas and about 30,000 input tokens for one call. Bounds are
#: enforced on resolution so a typo'd config costs a warning, not a bill.
DISCOVERY_BOUNDS: dict[str, tuple[int, int, int]] = {
    "max_sessions": (1, 24, 12),
    "max_input_tokens": (2_000, 60_000, 30_000),
}


@dataclass(frozen=True, slots=True)
class DiscoveryBudget:
    """Per-update ceiling on the one broad session-discovery call."""

    max_sessions: int = DISCOVERY_BOUNDS["max_sessions"][2]
    max_input_tokens: int = DISCOVERY_BOUNDS["max_input_tokens"][2]

    def to_dict(self) -> dict[str, int]:
        return {
            "max_sessions": self.max_sessions,
            "max_input_tokens": self.max_input_tokens,
        }


_DEFAULT_DISCOVERY = DiscoveryBudget()

#: Harnesses whose transcripts the session lane reads. One name per registered
#: transcript adapter. Only Claude Code by default: a harness added to the
#: registry is a reader this repository has not asked for, and switching one on
#: makes a machine's whole history for that agent eligible on the next update.
DEFAULT_HARNESSES: tuple[str, ...] = ("claude_code",)


@dataclass(frozen=True, slots=True)
class SourceSetting:
    """Per-source configuration, already merged with defaults."""

    enabled: bool
    llm: bool


def _preset(**overrides: SourceSetting) -> dict[str, SourceSetting]:
    base = {
        spec.key: SourceSetting(enabled=spec.default_enabled, llm=spec.llm)
        for spec in SOURCE_SPECS
    }
    base.update(overrides)
    return base


_ON = SourceSetting(enabled=True, llm=True)
_LOCAL = SourceSetting(enabled=True, llm=False)
_OFF = SourceSetting(enabled=False, llm=False)

#: Named conveniences over the same policy. A preset is only a way to write
#: several settings at once; nothing downstream branches on the preset name.
PRESETS: dict[str, dict[str, Any]] = {
    "default": {
        "enabled": True,
        "llm": True,
        "sources": _preset(),
    },
    "off": {
        "enabled": False,
        "llm": True,
        "sources": _preset(**dict.fromkeys(CAPTURE_SOURCE_KEYS, _OFF)),
    },
    "local_only": {
        "enabled": True,
        "llm": False,
        "sources": _preset(
            inline_marker=_LOCAL,
            adr=_LOCAL,
            session=_LOCAL,
            git_archaeology=_OFF,
            pr=_OFF,
            comment=_OFF,
        ),
    },
    "balanced": {
        "enabled": True,
        "llm": True,
        # ``session`` is named explicitly although it used to come from the
        # spec default: ``session_discovery``'s queue is filled by the span
        # collector inside the transcript miner, so discovery without the
        # session lane is a switch that can never produce. The maintainer's
        # call was that only the *default* preset drops the lane.
        "sources": _preset(comment=_OFF, session=_ON, session_discovery=_ON),
    },
    "full": {
        "enabled": True,
        "llm": True,
        "sources": _preset(**dict.fromkeys(CAPTURE_SOURCE_KEYS, _ON)),
    },
}

PRESET_NAMES: tuple[str, ...] = tuple(PRESETS)

#: What an absent ``decisions:`` block resolves to: every source whose spec
#: says it shipped on, with the model enabled, because that is what a repo
#: indexed before this module existed already did, so a config-less repo does
#: not change behavior on upgrade — except where a spec default is deliberately
#: flipped, as ``session`` was on the evidence recorded beside it, which is the
#: one way this default is allowed to move. Deliberately *not* ``full``: ``full`` means
#: every source there is, so a source added later joins it, and reusing it here
#: would switch that source on for every repository that never asked for it.
#: New repos pick a preset explicitly instead of inheriting a hidden default.
_LEGACY_DEFAULT = PRESETS["default"]


@dataclass(frozen=True, slots=True)
class SourceRuntime:
    """A source's resolved state, with provider availability folded in."""

    key: str
    label: str
    description: str
    authority: Authority
    deterministic: bool
    supports_llm: bool
    togglable: bool
    enabled: bool
    llm_enabled: bool
    status: SourceStatus
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "description": self.description,
            "authority": self.authority,
            "deterministic": self.deterministic,
            "supports_llm": self.supports_llm,
            "togglable": self.togglable,
            "enabled": self.enabled,
            "llm_enabled": self.llm_enabled,
            "status": self.status,
            "reason": self.reason,
        }


#: The one switch over the whole layer, and the default each finer switch
#: takes under it. ``full`` captures and delivers; ``read_only`` delivers what
#: the repository already holds and captures nothing (no mining, no prompt to
#: record, no agent granting, nothing sent to repowise.dev); ``off`` does
#: neither. A switch the config states explicitly wins over its mode default,
#: except under ``off``, which silences every delivery whatever they say.
#: Switches are written to the config only when they differ from the mode's
#: default, so an untouched config stays as short as the user left it.
MODE_DEFAULTS: dict[str, dict[str, bool]] = {
    "full": {
        "agent_acceptance": True,
        "capture_prompt": True,
        "require_approval": False,
        "sync": False,
        "session_start": False,
        "upkeep_prompt": False,
        "stop_prompt": False,
    },
    "read_only": {
        "agent_acceptance": False,
        "capture_prompt": False,
        "require_approval": False,
        "sync": False,
        "session_start": False,
        "upkeep_prompt": False,
        "stop_prompt": False,
    },
}
MODE_DEFAULTS["off"] = MODE_DEFAULTS["read_only"]
_MODE_DEFAULTS = MODE_DEFAULTS

MODES: tuple[str, ...] = ("off", "read_only", "full")

#: The plain switches :meth:`DecisionPolicy.with_setting` sets by name.
_SETTABLE_SWITCHES: frozenset[str] = frozenset(
    {"enabled", "llm", "update_mining", *_MODE_DEFAULTS["full"]}
)

#: Why a source does not run when capture is off, by mode.
_CAPTURE_OFF_REASON: dict[str, str] = {
    "off": "Decisions are off for this repository.",
    "read_only": "Decisions are read-only for this repository.",
    "full": "Decision capture is off for this repository.",
}


@dataclass(frozen=True, slots=True)
class DecisionPolicy:
    """The resolved capture policy for one repository."""

    enabled: bool
    llm: bool
    sources: dict[str, SourceSetting]
    discovery: DiscoveryBudget = _DEFAULT_DISCOVERY
    harnesses: tuple[str, ...] = DEFAULT_HARNESSES
    #: Whether an agent may grant authority, not merely withdraw it. On by
    #: default: agents do most of the reviewing, and every grant is signed
    #: as the agent's, never a person's. ``--off`` restores a person-only gate.
    agent_acceptance: bool = True
    #: Whether the commit hook asks the agent to record a decision. On by
    #: default: it fires at most once a session, only on a commit that states
    #: a choice, and what it records comes into force when that commit merges.
    capture_prompt: bool = True
    #: Whether a new decision waits for a person. Off by default: an agent's
    #: decision governs once its commit lands on the default branch. On, the
    #: landing grants nothing and an agent's own acceptance is refused, so only
    #: a person puts a new decision in force.
    require_approval: bool = False
    #: Whether this repo's decisions travel to and from its copy on
    #: repowise.dev during ``update``. Off by default, and inert unless the
    #: repository is also signed in and has a GitHub origin.
    sync: bool = False
    #: Whether ``update`` may call a model for decisions: mining the PR bodies
    #: and commit messages of new history, structuring inline markers, and
    #: judging whether a change supersedes a decision it touches. Off by
    #: default: init mines history once as background, and an update keeps the
    #: store current without a model. See :func:`_resolve_update_mining` for
    #: the rule that keeps an existing configuration's behaviour on upgrade.
    update_mining: bool = False
    #: Whether a new agent session opens with the decisions relevant to what it
    #: is about to touch. Off by default: every session paid for it whether or
    #: not it touched governed code, and an edit to governed code names its
    #: decision at that moment anyway.
    session_start: bool = False
    #: Whether the commit hook names the decisions in force over the files a
    #: commit changed and asks the agent to settle each one. Off by default:
    #: it asks something of the agent, and stays off until its firings show
    #: agents act on it.
    upkeep_prompt: bool = False
    #: Whether the Stop hook asks the agent, once a session, to record a
    #: decision it reasoned out. Off by default: it reaches the sessions that
    #: never commit, where most choices are made, but it asks something of the
    #: agent on every session that did real work, useful or not.
    stop_prompt: bool = False
    #: The layer's one switch; see :data:`_MODE_DEFAULTS`.
    mode: Mode = "full"

    # -- queries ---------------------------------------------------------

    def source_enabled(self, key: str) -> bool:
        """Whether *key* may capture at all."""
        spec = _SPECS_BY_KEY.get(key)
        if spec is None:
            return False
        if not spec.togglable:
            return True
        if not self.captures:
            return False
        setting = self.sources.get(key)
        return bool(setting and setting.enabled)

    def llm_allowed(self, key: str) -> bool:
        """Whether *key* may make a decision-extraction model call.

        The global switch wins over the per-source one, so ``llm: false`` is a
        single provable statement about the whole layer rather than a default
        several sources can each opt back out of.
        """
        if not self.llm or not self.source_enabled(key):
            return False
        spec = _SPECS_BY_KEY.get(key)
        if spec is None or not spec.llm:
            return False
        setting = self.sources.get(key)
        return bool(setting and setting.llm)

    def enabled_index_sources(self) -> tuple[str, ...]:
        """Enabled sources for ``DecisionExtractor.extract_all``, in run order.

        A source with no deterministic stage is dropped when the model is off:
        it would run, call nothing and return zero, which reads on screen as a
        repo with no PRs rather than a switch the user set.
        """
        return tuple(
            key
            for key in INDEX_SOURCE_KEYS
            if self.source_enabled(key)
            and (self.llm_allowed(key) or _SPECS_BY_KEY[key].deterministic)
        )

    def any_llm_allowed(self) -> bool:
        return any(self.llm_allowed(key) for key in CAPTURE_SOURCE_KEYS)

    @property
    def update_llm(self) -> bool:
        """Whether ``update`` may make any decision model call at all."""
        return self.update_mining and self.captures and self.llm

    @property
    def captures(self) -> bool:
        """Whether machine capture may run: ``enabled`` and the mode is ``full``.

        Read from the mode, not from ``enabled`` or ``sources`` alone: every
        write lists both, so a stored value cannot say whether a person meant it.
        """
        return self.enabled and self.mode == "full"

    @property
    def delivers(self) -> bool:
        """Whether any surface may show a decision to an agent or a person."""
        return self.mode != "off"

    @property
    def pulls(self) -> bool:
        """Whether ``update`` and ``decision pull`` may bring decisions down from repowise.dev."""
        return self.sync and self.delivers and self.enabled

    @property
    def sends(self) -> bool:
        """Whether ``update`` and ``decision push`` may send records to repowise.dev."""
        return self.sync and self.captures

    @property
    def commit_prompt(self) -> bool:
        """Whether the commit hook asks the agent to record the choice it states."""
        return self.delivers and self.enabled and self.capture_prompt

    @property
    def commit_upkeep(self) -> bool:
        """Whether the commit hook names the decisions a commit's files are under."""
        return self.delivers and self.upkeep_prompt

    @property
    def stop_capture(self) -> bool:
        """Whether the Stop hook asks the agent to record what it decided."""
        return self.delivers and self.enabled and self.stop_prompt

    @property
    def session_start_on(self) -> bool:
        """Whether a new agent session opens with the relevant decisions."""
        return self.delivers and self.session_start

    # -- projections -----------------------------------------------------

    def preset_name(self) -> str:
        """The preset this policy's *capture* equals, or ``custom``.

        ``agent_acceptance`` is not read: it is authority, not membership, and
        counting it would drop the stored ``preset:`` key and with it the
        pinning that keeps a later release's new source switched off. Nor is
        ``update_mining``: it says when capture runs, not which sources do.
        """
        for name, spec in PRESETS.items():
            if (
                self.enabled == spec["enabled"]
                and self.llm == spec["llm"]
                and self.sources == spec["sources"]
                and self.discovery == _DEFAULT_DISCOVERY
                and self.harnesses == DEFAULT_HARNESSES
            ):
                return name
        return "custom"

    def runtime(self, *, provider_available: bool) -> tuple[SourceRuntime, ...]:
        """Per-source state for reporting, with a reason for every non-run."""
        out: list[SourceRuntime] = []
        for spec in SOURCE_SPECS:
            enabled = self.source_enabled(spec.key)
            llm_enabled = self.llm_allowed(spec.key)
            status, reason = self._status_for(spec, enabled, llm_enabled, provider_available)
            out.append(
                SourceRuntime(
                    key=spec.key,
                    label=spec.label,
                    description=spec.description,
                    authority=spec.authority,
                    deterministic=spec.deterministic,
                    supports_llm=spec.llm,
                    togglable=spec.togglable,
                    enabled=enabled,
                    llm_enabled=llm_enabled and provider_available,
                    status=status,
                    reason=reason,
                )
            )
        return tuple(out)

    def _status_for(
        self,
        spec: SourceSpec,
        enabled: bool,
        llm_enabled: bool,
        provider_available: bool,
    ) -> tuple[SourceStatus, str]:
        if not spec.togglable:
            return "always_on", f"{spec.label} is always available."
        if not self.captures:
            return "disabled", _CAPTURE_OFF_REASON[self.mode]
        if not enabled:
            return "disabled", "This source is switched off."
        if not spec.llm:
            return "enabled", "Runs without a model."
        if not llm_enabled:
            if not self.llm:
                reason = "Decision LLM extraction is off."
            else:
                reason = "Model structuring is off for this source."
            if spec.deterministic:
                return "deterministic_only", f"{reason} The deterministic stage still runs."
            return "disabled", f"{reason} This source has no deterministic stage."
        if not provider_available:
            if spec.deterministic:
                return "deterministic_only", (
                    "No LLM provider is configured. The deterministic stage still runs."
                )
            return "skipped_no_provider", "No LLM provider is configured."
        return "enabled", "Runs with model structuring."

    def to_config_block(self) -> dict[str, Any]:
        """The ``decisions:`` mapping to write back to ``config.yaml``.

        A source whose setting equals its capability default is written as a
        bare bool, so an untouched config stays as short as the user left it.
        """
        sources: dict[str, Any] = {}
        for spec in SOURCE_SPECS:
            if not spec.togglable:
                continue
            setting = self.sources.get(spec.key, SourceSetting(spec.default_enabled, spec.llm))
            if setting.llm == spec.llm:
                sources[spec.key] = setting.enabled
            else:
                sources[spec.key] = {"enabled": setting.enabled, "llm": setting.llm}
        block: dict[str, Any] = {
            "enabled": self.enabled,
            "llm": self.llm,
            "sources": sources,
        }
        if self.discovery != _DEFAULT_DISCOVERY:
            block["discovery"] = self.discovery.to_dict()
        if self.harnesses != DEFAULT_HARNESSES:
            block["harnesses"] = list(self.harnesses)
        if self.mode != "full":
            block["mode"] = self.mode
        block.update(
            (key, getattr(self, key))
            for key, default in _MODE_DEFAULTS[self.mode].items()
            if getattr(self, key) != default
        )
        # Always written: this block always carries ``sources``, and a block
        # with ``sources`` and no key reads back as on (the upgrade rule), so
        # leaving it out would turn update mining on for a policy that has it off.
        block["update_mining"] = self.update_mining
        return block

    def to_dict(self, *, provider_available: bool = True) -> dict[str, Any]:
        """The JSON payload shared by ``decision config show`` and the API."""
        return {
            "mode": self.mode,
            "enabled": self.enabled,
            "llm": self.llm,
            "preset": self.preset_name(),
            "discovery": self.discovery.to_dict(),
            "harnesses": list(self.harnesses),
            "agent_acceptance": self.agent_acceptance,
            "capture_prompt": self.capture_prompt,
            "require_approval": self.require_approval,
            "sync": self.sync,
            "update_mining": self.update_mining,
            "session_start": self.session_start,
            "upkeep_prompt": self.upkeep_prompt,
            "stop_prompt": self.stop_prompt,
            "sources": [rt.to_dict() for rt in self.runtime(provider_available=provider_available)],
        }

    # -- mutations (all return a new policy) -----------------------------

    def with_source(self, key: str, *, enabled: bool | None = None, llm: bool | None = None):
        spec = _SPECS_BY_KEY.get(key)
        if spec is None:
            raise ValueError(f"Unknown decision source: {key}")
        if not spec.togglable:
            raise ValueError(f"{key} is an authority route and cannot be switched off")
        current = self.sources.get(key, SourceSetting(spec.default_enabled, spec.llm))
        merged = SourceSetting(
            enabled=current.enabled if enabled is None else enabled,
            llm=current.llm if llm is None else llm,
        )
        sources = dict(self.sources)
        sources[key] = merged
        return replace(self, sources=sources)

    def with_discovery(self, **fields: int) -> DecisionPolicy:
        """A copy with the named discovery budget fields replaced."""
        for name, value in fields.items():
            low, high, _ = DISCOVERY_BOUNDS[name]
            if not low <= value <= high:
                raise ValueError(f"decisions.discovery.{name} must be between {low} and {high}")
        return replace(self, discovery=replace(self.discovery, **fields))

    def with_llm(self, value: bool) -> DecisionPolicy:
        return replace(self, llm=value)

    def with_enabled(self, value: bool) -> DecisionPolicy:
        return replace(self, enabled=value)

    def with_agent_acceptance(self, value: bool) -> DecisionPolicy:
        return replace(self, agent_acceptance=value)

    def with_capture_prompt(self, value: bool) -> DecisionPolicy:
        return replace(self, capture_prompt=value)

    def with_require_approval(self, value: bool) -> DecisionPolicy:
        return replace(self, require_approval=value)

    def with_sync(self, value: bool) -> DecisionPolicy:
        return replace(self, sync=value)

    def with_update_mining(self, value: bool) -> DecisionPolicy:
        return replace(self, update_mining=value)

    def with_session_start(self, value: bool) -> DecisionPolicy:
        return replace(self, session_start=value)

    def with_upkeep_prompt(self, value: bool) -> DecisionPolicy:
        return replace(self, upkeep_prompt=value)

    def with_mode(self, mode: str) -> DecisionPolicy:
        """A copy at *mode*, every switch it governs reset to that mode's default.

        Setting the position is the point of the one switch, so a finer switch
        set under the old mode does not survive it. Capture membership
        (``sources``, ``llm``, ``enabled``) does: it says what ``full`` mines.
        """
        if mode not in MODES:
            raise ValueError(f"Unknown mode: {mode}. Choose one of {', '.join(MODES)}.")
        return replace(self, mode=mode, **_MODE_DEFAULTS[mode])

    def with_preset(self, name: str) -> DecisionPolicy:
        """The policy preset *name* resolves to, keeping what is not membership.

        A preset names source membership. The mode, the harness list, the
        switches and update mining are not membership, so they stay as set.
        """
        return replace(
            preset_policy(name),
            mode=self.mode,
            harnesses=self.harnesses,
            update_mining=self.update_mining,
            **{key: getattr(self, key) for key in _MODE_DEFAULTS["full"]},
        )

    def with_setting(self, name: str, value: Any) -> DecisionPolicy:
        """A copy with ``decisions.<name>`` set to *value*; ``None`` is its default here.

        The one mapping from a setting name to the change it makes, shared by
        ``repowise config set`` and every ``decision config`` command. A
        switch's default depends on the mode, and a source's on the preset.
        """
        parts = name.split(".")
        if value is None:
            value = self._default_for(parts)
        head = parts[0]
        if head == "mode":
            return self.with_mode(value)
        if head == "preset":
            return self.with_preset(value)
        if head == "discovery" and len(parts) == 2 and parts[1] in DISCOVERY_BOUNDS:
            return self.with_discovery(**{parts[1]: value})
        if head == "harnesses" and len(parts) == 1:
            warnings: list[str] = []
            harnesses = _resolve_harnesses(list(value), warnings)
            if warnings:
                raise ValueError(warnings[0].replace("`", ""))
            return replace(self, harnesses=harnesses)
        if head == "sources" and len(parts) == 3 and parts[2] in ("enabled", "llm"):
            return self.with_source(parts[1], **{parts[2]: bool(value)})
        if head in _SETTABLE_SWITCHES and len(parts) == 1:
            return replace(self, **{head: bool(value)})
        raise ValueError(f"decisions.{name} cannot be set here")

    def _default_for(self, parts: list[str]) -> Any:
        """What ``decisions.<parts>`` reads as when the config does not say."""
        preset = PRESETS.get(self.preset_name(), PRESETS["default"])
        head = parts[0]
        if head in _MODE_DEFAULTS[self.mode]:
            return _MODE_DEFAULTS[self.mode][head]
        if head in ("enabled", "llm"):
            return bool(preset[head])
        if head == "sources" and len(parts) == 3 and parts[1] in _SPECS_BY_KEY:
            spec = _SPECS_BY_KEY[parts[1]]
            stated = preset["sources"].get(spec.key, SourceSetting(spec.default_enabled, spec.llm))
            return getattr(stated, parts[2], None)
        if head == "discovery" and len(parts) == 2 and parts[1] in DISCOVERY_BOUNDS:
            return DISCOVERY_BOUNDS[parts[1]][2]
        return {
            "mode": "full",
            "preset": "default",
            "update_mining": False,
            "harnesses": list(DEFAULT_HARNESSES),
        }.get(head)

    @property
    def agent_may_accept(self) -> bool:
        """``agent_acceptance``, and nothing at all under mode ``off``."""
        return self.agent_acceptance and self.delivers

    @property
    def agent_grants(self) -> bool:
        """Whether an agent's acceptance may put a decision in force."""
        return self.agent_may_accept and not self.require_approval


@dataclass(frozen=True, slots=True)
class PolicyResolution:
    """A resolved policy plus everything the user should be told about it."""

    policy: DecisionPolicy
    #: Recoverable problems: unknown keys, wrong types. Never discarded
    #: silently, because a typo'd source name reads as a working switch.
    warnings: tuple[str, ...] = ()
    #: Keys carried through from the legacy shape, for the migration notice.
    legacy_keys: tuple[str, ...] = ()


def _resolve_discovery(raw: Any, warnings: list[str]) -> DiscoveryBudget:
    """Bounds-checked discovery budget from the ``decisions.discovery`` block."""
    if raw is None:
        return _DEFAULT_DISCOVERY
    if not isinstance(raw, dict):
        warnings.append("`decisions.discovery:` is not a mapping; ignoring it.")
        return _DEFAULT_DISCOVERY
    fields: dict[str, int] = {}
    for name, (low, high, default) in DISCOVERY_BOUNDS.items():
        value = raw.get(name, default)
        if isinstance(value, bool) or not isinstance(value, int):
            warnings.append(f"`decisions.discovery.{name}` must be an integer; using {default}.")
            value = default
        elif not low <= value <= high:
            warnings.append(
                f"`decisions.discovery.{name}` must be between {low} and {high}; using {default}."
            )
            value = default
        fields[name] = value
    for field in set(raw) - set(DISCOVERY_BOUNDS):
        warnings.append(f"Unknown key `decisions.discovery.{field}`; ignoring it.")
    return DiscoveryBudget(**fields)


def _resolve_harnesses(raw: Any, warnings: list[str]) -> tuple[str, ...]:
    """Transcript adapters named by ``decisions.harnesses``, validated.

    Validated against the registry rather than a list here, so adding an
    adapter stays one registration. An unknown name is dropped with a warning
    instead of failing the run: a config written against a newer repowise must
    not stop this one from indexing.
    """
    if raw is None:
        return DEFAULT_HARNESSES
    if not isinstance(raw, list):
        warnings.append("`decisions.harnesses:` is not a list; ignoring it.")
        return DEFAULT_HARNESSES
    from repowise.core.sessions.adapters.registry import registered_adapters

    known = set(registered_adapters())
    names: list[str] = []
    for value in raw:
        if not isinstance(value, str) or value not in known:
            warnings.append(f"Unknown harness `{value}` in `decisions.harnesses`; ignoring it.")
            continue
        if value not in names:
            names.append(value)
    if not names:
        warnings.append("`decisions.harnesses` named no known harness; using the default.")
        return DEFAULT_HARNESSES
    return tuple(names)


#: Every key under ``decisions:`` this module owns, live and legacy. A write
#: replaces all of them: ``to_config_block`` omits a setting that equals its
#: default, so merging leaves a stale value and switching one off does nothing.
POLICY_CONFIG_KEYS: frozenset[str] = frozenset(
    {
        "preset",
        "enabled",
        "llm",
        "sources",
        "session_mining",
        "discovery",
        "harnesses",
        "agent_acceptance",
        "capture_prompt",
        "require_approval",
        "sync",
        "update_mining",
        "session_start",
        "upkeep_prompt",
        "stop_prompt",
        "mode",
    }
)


def preset_policy(name: str) -> DecisionPolicy:
    """The policy a named preset resolves to."""
    spec = PRESETS.get(name)
    if spec is None:
        raise ValueError(f"Unknown preset: {name}. Choose one of {', '.join(PRESET_NAMES)}.")
    return DecisionPolicy(
        enabled=bool(spec["enabled"]),
        llm=bool(spec["llm"]),
        sources=dict(spec["sources"]),
    )


def _as_bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


#: How a present but non-boolean switch reads (a quoted "no"): on for a gate,
#: the reading that holds more back; off for every other switch, since each
#: grants authority, spends an agent's tokens or sends data somewhere.
UNREADABLE_AS_ON: frozenset[str] = frozenset({"require_approval"})
_UNREADABLE_AS_ON = UNREADABLE_AS_ON


def _switch(raw: dict, key: str, default: bool, warnings: list[str]) -> bool:
    """A switch as stated, or its mode default when absent."""
    value = _as_bool(raw.get(key))
    if value is not None:
        return value
    if key not in raw:
        return default
    unreadable = key in _UNREADABLE_AS_ON
    warnings.append(
        f"`decisions.{key}` is not a boolean; treating it as {str(unreadable).lower()}."
    )
    return unreadable


def _resolve_mode(raw: dict, warnings: list[str]) -> Mode:
    """``decisions.mode``; ``full`` when absent, ``read-only`` read as ``read_only``."""
    value = raw.get("mode", "full")
    if value is False:
        # YAML reads a bare `mode: off` as the boolean false.
        return "off"
    if isinstance(value, str) and value.replace("-", "_") in MODES:
        return value.replace("-", "_")  # type: ignore[return-value]
    # Unreadable reads as read_only: it shows what is there and mines, asks and
    # sends nothing, so a typo neither spends nor silences the layer.
    warnings.append(f"Unknown `decisions.mode` {value!r}; treating it as read_only.")
    return "read_only"


def _resolve_update_mining(raw: dict, warnings: list[str]) -> bool:
    """Whether ``update`` mines with a model; the stated value when there is one.

    With no ``update_mining`` key, a block that names a ``preset`` or lists
    ``sources`` was written by someone who chose their capture while update
    still mined, so it keeps mining: every write through this layer lists
    every source, which makes a deliberate choice and an unrelated one look
    the same, and neither may be switched off silently. A repository that
    never configured capture gets the new default, off.
    """
    value = _as_bool(raw.get("update_mining"))
    if value is not None:
        return value
    if "update_mining" in raw:
        warnings.append("`decisions.update_mining` is not a boolean; ignoring it.")
    return "preset" in raw or "sources" in raw


def _states_enabled(raw_source: Any) -> bool:
    """Does a raw ``sources.<key>`` entry state an on/off of its own?

    ``{"llm": false}`` configures the source without saying whether it runs, so
    it must not count as an opinion the legacy ``session_mining`` key defers to.
    """
    if isinstance(raw_source, bool):
        return True
    return isinstance(raw_source, dict) and isinstance(raw_source.get("enabled"), bool)


def _resolve_base(
    raw: dict[str, Any], warnings: list[str]
) -> tuple[str | None, dict[str, SourceSetting], bool, bool]:
    """Preset, master switches and the preset's source baseline from ``decisions``."""
    preset_name = raw.get("preset")
    if preset_name is not None and preset_name not in PRESETS:
        warnings.append(f"Unknown preset {preset_name!r}; ignoring it.")
        preset_name = None
    base = PRESETS[preset_name] if preset_name else _LEGACY_DEFAULT

    enabled = _as_bool(raw.get("enabled"))
    if enabled is None:
        if "enabled" in raw:
            warnings.append("`decisions.enabled` is not a boolean; ignoring it.")
        enabled = bool(base["enabled"])

    llm = _as_bool(raw.get("llm"))
    if llm is None:
        if "llm" in raw:
            warnings.append("`decisions.llm` is not a boolean; ignoring it.")
        llm = bool(base["llm"])
    return preset_name, base["sources"], enabled, llm


def _resolve_sources(
    raw_sources: dict[str, Any],
    enumerated: bool,
    preset_name: str | None,
    base_sources: dict[str, SourceSetting],
    warnings: list[str],
) -> dict[str, SourceSetting]:
    """Per-source settings from a preset baseline and the ``decisions.sources`` block."""
    sources: dict[str, SourceSetting] = dict(base_sources)

    # A `sources:` block written next to a preset is the authoritative list of
    # the sources that preset covered when it was written, because every write
    # through this layer enumerates all of them. So a source missing from a
    # present enumeration is one that did not exist yet, and it stays off: a
    # stored `preset: balanced` must not silently acquire a model call the day
    # a new source joins that preset. A bare `preset:` with no enumeration is a
    # live declaration and does get the preset's current membership.
    if preset_name and enumerated:
        for spec in SOURCE_SPECS:
            if spec.togglable and spec.key in _POST_PRESET_SOURCES and spec.key not in raw_sources:
                sources[spec.key] = SourceSetting(enabled=False, llm=spec.llm)

    for key, value in raw_sources.items():
        _apply_source_setting(sources, key, value, warnings)
    return sources


def _apply_source_setting(
    sources: dict[str, SourceSetting],
    key: Any,
    value: Any,
    warnings: list[str],
) -> None:
    """Merge one raw ``decisions.sources.<key>`` entry into *sources*."""
    spec = _SPECS_BY_KEY.get(str(key))
    if spec is None or not spec.togglable:
        if str(key) in RETIRED_SOURCES:
            # These were documented switches. Say they are gone rather than
            # implying the user typed something wrong.
            warnings.append(
                f"`decisions.sources.{key}` names a retired source that no "
                "longer extracts; it has no effect."
            )
        else:
            warnings.append(f"Unknown decision source {key!r} in config; ignoring it.")
        return
    current = sources.get(spec.key, SourceSetting(spec.default_enabled, spec.llm))
    if isinstance(value, bool):
        sources[spec.key] = SourceSetting(enabled=value, llm=current.llm)
    elif isinstance(value, dict):
        src_enabled = _as_bool(value.get("enabled"))
        src_llm = _as_bool(value.get("llm"))
        for field in set(value) - {"enabled", "llm"}:
            warnings.append(f"Unknown key `decisions.sources.{spec.key}.{field}`; ignoring it.")
        sources[spec.key] = SourceSetting(
            enabled=current.enabled if src_enabled is None else src_enabled,
            llm=current.llm if src_llm is None else src_llm,
        )
    else:
        warnings.append(
            f"`decisions.sources.{spec.key}` must be a boolean or a mapping; ignoring it."
        )


def _resolve_session_mining(
    raw: dict[str, Any],
    preset_name: str | None,
    raw_sources: dict[str, Any],
    sources: dict[str, SourceSetting],
    warnings: list[str],
) -> None:
    """Reconcile the legacy ``session_mining`` key onto ``sources["session"]``."""
    # Legacy: session_mining gated the whole transcript miner, and it is still
    # the statement the user wrote, in both directions. It replaces the *spec
    # default* for `session` — and only that. Anything newer is a stated
    # opinion the legacy key may narrow but never widen: an explicit
    # `sources.session`, and a `preset:`, which postdates this key entirely.
    # Letting `sources.session: true` win over `session_mining: false` would
    # start reading transcripts on a config that switched them off, which is the
    # one thing this resolver must never do — and, since `session` ships off,
    # dropping a legacy `true` on the floor would silently read a config that
    # says on as off, which is the same defect pointed the other way.
    session_mining = raw.get("session_mining")
    if isinstance(session_mining, bool):
        current = sources["session"]
        stated = bool(preset_name) or _states_enabled(raw_sources.get("session"))
        enabled_session = current.enabled and session_mining if stated else session_mining
        if session_mining and not enabled_session and preset_name:
            # Written `true` and resolved off. Say so: a discarded opt-in
            # that reads as a working switch is the defect P1f fixed.
            warnings.append(
                f"`decisions.session_mining: true` is overridden by "
                f"`preset: {preset_name}`, which switches this source off."
            )
        sources["session"] = SourceSetting(enabled=enabled_session, llm=current.llm)
    else:
        warnings.append("`decisions.session_mining` is not a boolean; ignoring it.")


def resolve_policy(repo_config: dict[str, Any] | None) -> PolicyResolution:
    """Resolve a loaded ``.repowise/config.yaml`` dict into one policy.

    Accepts both the legacy shape (``session_mining: bool`` and
    ``sources.<name>: bool``) and the current one, and resolves the legacy
    shape to exactly the behavior it had before this module existed.
    """
    warnings: list[str] = []
    legacy: list[str] = []

    raw = (repo_config or {}).get("decisions")
    if raw is None:
        raw = {}
    elif not isinstance(raw, dict):
        warnings.append("`decisions:` is not a mapping; ignoring it and using defaults.")
        raw = {}

    preset_name, base_sources, enabled, llm = _resolve_base(raw, warnings)

    raw_sources = raw.get("sources")
    enumerated = isinstance(raw_sources, dict)
    if raw_sources is None:
        raw_sources = {}
    elif not enumerated:
        warnings.append("`decisions.sources:` is not a mapping; ignoring it.")
        raw_sources = {}

    sources = _resolve_sources(raw_sources, enumerated, preset_name, base_sources, warnings)

    if raw.get("session_mining") is not None:
        legacy.append("session_mining")
        _resolve_session_mining(raw, preset_name, raw_sources, sources, warnings)

    discovery = _resolve_discovery(raw.get("discovery"), warnings)
    harnesses = _resolve_harnesses(raw.get("harnesses"), warnings)

    mode = _resolve_mode(raw, warnings)
    switches = {
        key: _switch(raw, key, default, warnings) for key, default in _MODE_DEFAULTS[mode].items()
    }
    update_mining = _resolve_update_mining(raw, warnings)

    for field in set(raw) - POLICY_CONFIG_KEYS:
        warnings.append(f"Unknown key `decisions.{field}`; ignoring it.")

    return PolicyResolution(
        policy=DecisionPolicy(
            enabled=enabled,
            llm=llm,
            sources=sources,
            discovery=discovery,
            harnesses=harnesses,
            update_mining=update_mining,
            mode=mode,
            **switches,
        ),
        warnings=tuple(warnings),
        legacy_keys=tuple(legacy),
    )
