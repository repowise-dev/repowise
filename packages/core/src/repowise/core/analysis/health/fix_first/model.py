"""What one Fix-first item is, and the closed vocabularies it is written in.

Mirrored by ``packages/types/src/fix-first.ts``; ``test_wire_vocabulary_parity``
fails when the two disagree.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Literal, get_args

from repowise.core.analysis.health.queue.counts import QueueCounts, counts_of
from repowise.core.analysis.health.queue.order import DUE_TIERS, Tier
from repowise.core.analysis.next_call import ActionCommand

#: Bumped when ranking, eligibility or the item shape changes meaning.
#:
#: 4: a measured hotspot carries its function's measured row (next step, why,
#: self share as gain, drivers, tests, one verify command) and leads the queue
#: when its run is an entry point, load test or production run and a rule named
#: its next step (the largest self share leads); without a next step it is
#: listed, never first.
#:
#: 5 (0.64): every measured hotspot with a next step lifts by its measured share
#: (#6946), a production statement row's N+1 step leads through the loop it
#: confirms (#6912), a measured hotspot with no next step is labelled and counted
#: ``investigate``, not ``now`` (#6951, #6954), and a measured item carries its
#: database time (#7012).
#:
#: 6: a finding item is sized from the lines its fix touches (a share of the
#: function's code lines, or a condition's terms), not a default ``M``. Later
#: items waiting on a function's size rank by that size, not by the file's
#: health gain; a size the shape makes inherent counts none.
FIX_FIRST_MODEL_VERSION = 6

#: The tier a measured hotspot with no next step is labelled (``perf_units._perf_unit``):
#: no rule names what its time is, so a person reads the function before
#: acting; on the 297-row labelled corpus half of them had no fix to make. It
#: ranks where its value tier puts it (``queue.order`` reads the unit's tier,
#: never this label), is never due, and is the item ``get_health`` leaves out
#: (``crud.agent_hidden``).
INVESTIGATE_TIER = "investigate"
FixTier = Literal[Tier, "investigate"]
FIX_TIERS: tuple[str, ...] = get_args(FixTier)

FixKind = Literal["refactor", "perf_fix", "finding"]
FIX_KINDS: tuple[str, ...] = get_args(FixKind)

FixImproves = Literal["defect", "maintainability", "performance"]
FIX_IMPROVES: tuple[str, ...] = get_args(FixImproves)

FixGainKind = Literal["health_points", "performance"]
FIX_GAIN_KINDS: tuple[str, ...] = get_args(FixGainKind)

FixEffort = Literal["S", "M", "L", "XL"]
FIX_EFFORTS: tuple[str, ...] = get_args(FixEffort)

FixLevel = Literal["high", "medium", "low"]
FIX_LEVELS: tuple[str, ...] = get_args(FixLevel)

FixFactBasis = Literal["measured", "inferred", "unknown"]
FIX_FACT_BASES: tuple[str, ...] = get_args(FixFactBasis)

# The reasons Fix first's ladders produce, from the one vocabulary in
# ``queue.eligibility.Reason``. ``unknown``, ``gated_off``, ``cold_path``,
# ``expected`` and ``no_strategy`` come from the performance ladder, with the
# queue's ``unmeasured_cost``, ``cold_role``, ``background_unproven`` and
# ``unconfirmed_cost``; ``gated_off`` also keeps out any other unit in a
# function a constant-false flag switches off. ``unreachable``: an open
# dead-code finding covers the target.
# ``terminal_flow``: a print or prompt flow; ``moderate_quiet``: a function
# under the large-size bar with no churn or bug-fix history.
FixExclusion = Literal[
    "test",
    "tooling",
    "unknown",
    "generated",
    "expected",
    "no_strategy",
    "no_plan",
    "below_min_worth",
    "history_only",
    "vendored",
    "docs_example",
    "data",
    "deprecated",
    "gated_off",
    "cold_path",
    "unreachable",
    "inherent_dispatch",
    "small_function",
    "no_concrete_step",
    "low_value_kind",
    "kind_unaudited",
    "terminal_flow",
    "moderate_quiet",
    "unmeasured_cost",
    "cold_role",
    "background_unproven",
    "unconfirmed_cost",
]
FIX_EXCLUSIONS: tuple[str, ...] = get_args(FixExclusion)

FixScope = Literal["production", "all"]
FIX_SCOPES: tuple[str, ...] = get_args(FixScope)

#: The two lists every surface reads a queue as. ``queue`` is the due work
#: (:data:`DUE_TIERS`), in rank order: Fix first itself. ``backlog`` is the
#: rest (``later``, and ``investigate``, which is never due), listed apart and
#: never mixed into the queue. On a 15-repo blind re-grade two graders called
#: due items worth doing far more often than later ones (Python 11/11, Go 4/4,
#: TypeScript 7/10 against 30% for later items), so a later item no longer
#: fills a slot the queue has room for.
FixPart = Literal["queue", "backlog"]
FIX_PARTS: tuple[str, ...] = get_args(FixPart)


def in_part(tier: str, part: str) -> bool:
    """Whether an item of ``tier`` belongs to ``part`` (:data:`FixPart`)."""
    return (tier in DUE_TIERS) == (part == "queue")


_ID_PREFIX = "fix1_"


def fix_id(kind: str, source_id: str) -> str:
    """Stable while the source id is: the item's kind and what it was built from."""
    return _ID_PREFIX + hashlib.sha256(f"{kind}:{source_id}".encode()).hexdigest()[:20]


@dataclass(frozen=True, slots=True)
class FixTarget:
    file_path: str
    symbol: str | None = None
    line_start: int | None = None
    line_end: int | None = None


@dataclass(frozen=True, slots=True)
class FixFact:
    label: str
    value: str
    basis: FixFactBasis = "measured"


@dataclass(frozen=True, slots=True)
class FixRankFact:
    factor: str
    value: str


@dataclass(frozen=True, slots=True)
class FixStep:
    order: int
    text: str
    file_path: str
    line: int | None = None
    mechanical: bool = False
    #: An Extract Method helper's header and the statement that replaces the
    #: span, in the file's language, when the plan wrote them.
    signature: str | None = None
    call: str | None = None
    #: The command that checks this step, when it differs from the item's.
    command: str | None = None
    #: What the helper's code cannot say, in the plan's words: a type a guard
    #: narrows, a parameter object to declare, the values read off it.
    notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FixAction:
    summary: str
    steps: tuple[FixStep, ...]
    steps_total: int
    mechanical: bool


@dataclass(frozen=True, slots=True)
class FixGain:
    kind: FixGainKind
    value: float | None
    text: str


@dataclass(frozen=True, slots=True)
class FixEffortEstimate:
    bucket: FixEffort
    basis: str
    #: The lines ``bucket`` was sized from (``worth.fix_lines``); ``None`` when
    #: a plan sized the item or nothing did.
    lines: int | None = None


@dataclass(frozen=True, slots=True)
class FixRisk:
    level: FixLevel
    dependents: int | None
    files_touched: int
    text: str


@dataclass(frozen=True, slots=True)
class FixConfidence:
    level: FixLevel
    reason: str


@dataclass(frozen=True, slots=True)
class FixTest:
    path: str
    reason: str


@dataclass(frozen=True, slots=True)
class FixVerify:
    tests: tuple[FixTest, ...]
    tests_total: int
    command: str | None
    basis: FixFactBasis
    #: What to do before the edit when no test reaches it.
    prerequisite: str | None = None
    #: How a performance item's change is timed (``perf_measure.verify_measure``);
    #: left out of the wire dict when there is none.
    measure: dict[str, Any] | None = None
    #: How many reaching tests ``command`` runs when capped below ``tests_total``;
    #: left out of the wire dict when ``None``.
    command_tests: int | None = None
    #: True when ``commands_for_tests`` widened function selectors to their
    #: containing files, so ``command`` runs at least ``command_tests`` tests.
    command_widened: bool = False


@dataclass(frozen=True, slots=True)
class FixContext:
    label: str
    value: str


@dataclass(frozen=True, slots=True)
class FixSource:
    opportunity_id: str | None = None
    plan_ids: tuple[str, ...] = ()
    finding_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FixItem:
    id: str
    rank: int
    tier: FixTier
    kind: FixKind
    improves: FixImproves
    title: str
    target: FixTarget
    why: str
    facts: tuple[FixFact, ...]
    action: FixAction
    gain: FixGain
    effort: FixEffortEstimate
    risk: FixRisk
    confidence: FixConfidence
    verify: FixVerify
    context: tuple[FixContext, ...]
    source: FixSource
    next_call: ActionCommand
    why_ranked: tuple[FixRankFact, ...] = ()
    #: The value band (``queue.value``) Do next ranks the item on; ``None`` on a
    #: snapshot stored before items carried it.
    value: int | None = None

    def as_dict(self) -> dict[str, Any]:
        out = asdict(self)
        if out["verify"]["measure"] is None:
            del out["verify"]["measure"]
        if out["verify"]["command_tests"] is None:
            del out["verify"]["command_tests"]
        if not out["verify"]["command_widened"]:
            del out["verify"]["command_widened"]
        return out

    def compact(self) -> dict[str, Any]:
        """The projection a list renders; the full item is one lookup away."""
        return {
            "id": self.id,
            "tier": self.tier,
            "kind": self.kind,
            "title": self.title,
            "target": asdict(self.target),
            "why": self.why,
            "gain": self.gain.text,
            "effort": self.effort.bucket,
            "confidence": self.confidence.level,
            **(self._inline_plan() if self.tier in DUE_TIERS else {}),
            "next_call": self.next_call.as_dict(),
        }

    def _inline_plan(self) -> dict[str, Any]:
        """A due item's first edit and how to check it, so it can be started
        without the lookup. ``file`` only when the step edits another file,
        ``line`` only when it names one. ``verify`` is the item's: a step's
        own, narrower command is on the step, in the full item."""
        out: dict[str, Any] = {}
        step = self.action.steps[0] if self.action.steps else None
        if step is not None:
            first: dict[str, Any] = {"action": step.text}
            if step.line is not None:
                first["line"] = step.line
            if step.file_path != self.target.file_path:
                first["file"] = step.file_path
            out["first_step"] = first
        if self.verify.command:
            out["verify"] = {"command": self.verify.command}
        elif self.verify.prerequisite:
            out["verify"] = {"prerequisite": self.verify.prerequisite}
        return out


def _exclusions() -> dict[str, int]:
    return dict.fromkeys(FIX_EXCLUSIONS, 0)


@dataclass(frozen=True, slots=True)
class FixTotals:
    candidates: int = 0
    eligible: int = 0
    shown: int = 0
    excluded: dict[str, int] = field(default_factory=_exclusions)
    #: Distinct functions with work kept out as ``gated_off``: dormant, not gone.
    dormant: int = 0


@dataclass(frozen=True, slots=True)
class FixFirstQueue:
    items: tuple[FixItem, ...] = ()
    totals: FixTotals = field(default_factory=FixTotals)
    by_improves: dict[str, int] = field(default_factory=lambda: dict.fromkeys(FIX_IMPROVES, 0))
    model_version: int = FIX_FIRST_MODEL_VERSION
    basis: dict[str, str | None] = field(
        default_factory=lambda: {"analyzed_commit": None, "health_analyzed_at": None}
    )

    @property
    def lead(self) -> FixItem | None:
        """The first due item: a backlog item never leads, even when nothing is due."""
        return next((i for i in self.items if i.tier in DUE_TIERS), None)

    def part(self, part: str | None) -> FixFirstQueue:
        """The items in ``part`` (:data:`FixPart`), ranks kept, ``shown``
        recounted; every item when ``part`` is ``None``."""
        if part is None:
            return self
        items = tuple(i for i in self.items if in_part(i.tier, part))
        return replace(self, items=items, totals=replace(self.totals, shown=len(items)))

    def find(self, item_id: str) -> FixItem | None:
        return next((i for i in self.items if i.id == item_id), None)

    def as_dict(self, *, compact: bool = False) -> dict[str, Any]:
        render = (lambda i: i.compact()) if compact else (lambda i: i.as_dict())
        return {
            "items": [render(i) for i in self.items],
            "lead": render(self.lead) if self.lead else None,
            "totals": asdict(self.totals),
            "by_improves": dict(self.by_improves),
            "model_version": self.model_version,
            "basis": dict(self.basis),
        }

    def counts(self, shown: int) -> QueueCounts:
        """The count vocabulary (``queue.counts``) on the full queue
        (``limit=None``): ``inventory`` every unit the builder considered,
        ``due`` the items in a :data:`DUE_TIERS` tier."""
        due = sum(1 for item in self.items if item.tier in DUE_TIERS)
        return counts_of(self.totals.eligible, due, self.totals.excluded, shown)


__all__ = [
    "FIX_EFFORTS",
    "FIX_EXCLUSIONS",
    "FIX_FACT_BASES",
    "FIX_FIRST_MODEL_VERSION",
    "FIX_GAIN_KINDS",
    "FIX_IMPROVES",
    "FIX_KINDS",
    "FIX_LEVELS",
    "FIX_PARTS",
    "FIX_SCOPES",
    "FIX_TIERS",
    "INVESTIGATE_TIER",
    "FixAction",
    "FixConfidence",
    "FixContext",
    "FixEffortEstimate",
    "FixFact",
    "FixFirstQueue",
    "FixGain",
    "FixItem",
    "FixPart",
    "FixRankFact",
    "FixRisk",
    "FixSource",
    "FixStep",
    "FixTarget",
    "FixTest",
    "FixTotals",
    "FixVerify",
    "fix_id",
    "in_part",
]
