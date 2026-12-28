"""The closed vocabularies cross a language boundary, so pin both ends.

``ResolutionOrigin``, ``FlowTermination``, ``UnmatchedReason``,
``AttentionItemType`` and the workspace link vocabularies (``LinkStrategy``,
``ContractOrigin``, edge kind, match type) are declared in Python and copied
into ``packages/types`` (and ``packages/ui``) for the web surfaces. Nothing else
makes the copies agree: a word added on one side renders as "unrecognised"
forever on the other, silently, because both sides degrade rather than throw.

Ceiling: a regex read of the two TypeScript unions. It proves the *member sets*
match, not that the TS file parses.
"""

from __future__ import annotations

import pathlib
import re

from repowise.core.analysis.attention import AREA_ORDER, ATTENTION_ITEM_TYPES
from repowise.core.analysis.execution_flows import FLOW_TERMINATION_VALUES
from repowise.core.ingestion.models import HERITAGE_KIND_VALUES, RESOLUTION_ORIGIN_VALUES
from repowise.core.workspace.diagnostics import ROUTE_CALLER_USAGE_VALUES, UNMATCHED_REASON_VALUES
from repowise.core.workspace.origins import ContractOrigin, LinkStrategy
from repowise.core.workspace.part_kinds import PART_KINDS
from repowise.core.workspace.system_graph import _MATCH_TYPE_RANK, EDGE_KINDS
from repowise.server.routers.workspace import _missing_route_uses_said

_PACKAGES = pathlib.Path(__file__).resolve().parents[3] / "packages"
_TYPES_SRC = _PACKAGES / "types/src"


def _union_members(alias: str, module: str = "graph.ts", src: pathlib.Path = _TYPES_SRC) -> set[str]:
    """The string members of `export type <alias> = "a" | "b" | ...;`."""
    path = src / module
    match = re.search(rf"export type {alias} =(.*?);", path.read_text(encoding="utf-8"), re.DOTALL)
    assert match, f"{alias} is not declared in {path.name}"
    return set(re.findall(r'"([a-z_]+)"', match.group(1)))


def test_resolution_origin_union_matches_python() -> None:
    assert _union_members("ResolutionOrigin") == set(RESOLUTION_ORIGIN_VALUES)


def test_flow_termination_union_matches_python() -> None:
    assert _union_members("FlowTermination") == set(FLOW_TERMINATION_VALUES)


def test_unmatched_reason_union_matches_python() -> None:
    assert _union_members("UnmatchedReason", "workspace.ts") == set(UNMATCHED_REASON_VALUES)


def test_route_caller_usage_union_matches_python() -> None:
    assert _union_members("RouteCallerUsage", "workspace.ts") == set(ROUTE_CALLER_USAGE_VALUES)


def test_do_next_and_the_contract_page_judge_a_call_with_no_route_alike() -> None:
    """The step counts calls and the page names one, so each has its own sentence."""
    source = (_PACKAGES / "ui/src/workspace/contract-facts.ts").read_text(encoding="utf-8")
    prose = source.partition("export function missingRouteProse")[2].partition("\n}\n")[0]
    shown = dict(re.findall(r'case "(\w+)":\s+return `(.*)`;', prose))
    verdicts = {"unused": "it is probably a leftover.", "used": "it may fail for users."}
    for usage in ROUTE_CALLER_USAGE_VALUES:
        said = " ".join(_missing_route_uses_said([{"missing_route": {"usage": usage}}]))
        for case, verdict in verdicts.items():
            assert (verdict in said) == (verdict in shown.get(usage, "")) == (usage == case)


def _assert_mirror(declared: set[str], owned: set[str], what: str, edit: str) -> None:
    """Equal sets, or a message naming each stray value and the file to edit."""
    missing, extra = sorted(owned - declared), sorted(declared - owned)
    assert not missing, f"{what} lacks {missing}: add them to {edit}"
    assert not extra, f"{what} has {extra}, which core no longer declares: remove them from {edit}"


def test_workspace_link_vocabularies_match_python() -> None:
    """Strategy, origin, edge kind, match type and part kind: core owns each closed set."""
    pairs = (
        ("LinkStrategy", {s.value for s in LinkStrategy}),
        ("ContractOrigin", {o.value for o in ContractOrigin}),
        ("SystemEdgeKind", set(EDGE_KINDS)),
        ("SystemEdgeMatchType", set(_MATCH_TYPE_RANK)),
        ("PartKind", set(PART_KINDS)),
    )
    for alias, owned in pairs:
        _assert_mirror(
            _union_members(alias, "workspace.ts"), owned, alias, "packages/types/src/workspace.ts"
        )


def test_every_link_strategy_and_origin_has_a_label() -> None:
    """An unlabelled value renders as a humanised token with "does not describe"."""
    text = (_PACKAGES / "ui/src/workspace/link-provenance.ts").read_text(encoding="utf-8")
    for table, enum in (("STRATEGIES", LinkStrategy), ("ORIGINS", ContractOrigin)):
        match = re.search(rf"const {table} = \{{(.*?)\n\}} as const", text, re.DOTALL)
        assert match, f"{table} is not declared in link-provenance.ts"
        labelled = set(re.findall(r"^  ([a-z_]+): \{", match.group(1), re.MULTILINE))
        _assert_mirror(
            labelled,
            {v.value for v in enum},
            f"{table} labels",
            "packages/ui/src/workspace/link-provenance.ts",
        )


def test_heritage_kind_differs_from_python_only_where_documented() -> None:
    """Not a mirror: TS types a different payload, so a new member on either
    side must be placed on purpose."""
    ts = _union_members("HeritageKind", "symbols.ts")
    assert ts - set(HERITAGE_KIND_VALUES) == {"method_implements", "method_overrides"}
    assert set(HERITAGE_KIND_VALUES) - ts == {"derive"}


def test_attention_vocabularies_match_python() -> None:
    ui = _union_members("AttentionItemType", "dashboard/attention-href.ts", _PACKAGES / "ui/src")
    assert ui == set(ATTENTION_ITEM_TYPES)
    assert _union_members("OverviewAttentionType", "overview.ts") == set(ATTENTION_ITEM_TYPES)
    assert _union_members("OverviewAttentionArea", "overview.ts") == set(AREA_ORDER)


def test_action_vocabularies_match_python() -> None:
    from repowise.core.analysis.actions import (
        ACTION_RULES,
        ACTION_STATES,
        ACTION_SURFACES,
        ACTION_TIERS,
        FACT_BASES,
        HORIZONS,
        RULE_STATUSES,
        TARGET_KINDS,
    )

    pairs = {
        "ActionRule": ACTION_RULES,
        "ActionTier": ACTION_TIERS,
        "ActionFactBasis": FACT_BASES,
        "ActionSurface": ACTION_SURFACES,
        "ActionTargetKind": TARGET_KINDS,
        "ActionRuleStatus": RULE_STATUSES,
        "ActionStateValue": ACTION_STATES,
        "ActionHorizonKey": HORIZONS,
    }
    for alias, values in pairs.items():
        assert _union_members(alias, "actions.ts") == set(values), alias


def test_action_tier_labels_match_python() -> None:
    from repowise.core.analysis.actions import TIER_LABELS

    text = (_TYPES_SRC / "actions.ts").read_text(encoding="utf-8")
    match = re.search(r"export const ACTION_TIER_LABELS[^=]*= \{(.*?)\};", text, re.DOTALL)
    assert match, "ACTION_TIER_LABELS is not declared in actions.ts"
    assert dict(re.findall(r'(\w+): "([^"]+)"', match.group(1))) == TIER_LABELS
    order = re.search(r"export const ACTION_TIER_ORDER[^=]*= \[(.*?)\];", text, re.DOTALL)
    assert order, "ACTION_TIER_ORDER is not declared in actions.ts"
    assert re.findall(r'"(\w+)"', order.group(1)) == list(TIER_LABELS)


def test_fix_first_vocabularies_match_python() -> None:
    from repowise.core.analysis.health.fix_first import (
        FIX_EFFORTS,
        FIX_EXCLUSIONS,
        FIX_FACT_BASES,
        FIX_GAIN_KINDS,
        FIX_IMPROVES,
        FIX_KINDS,
        FIX_LEVELS,
        FIX_PARTS,
        FIX_SCOPES,
        FIX_TIERS,
    )

    pairs = {
        "FixTier": FIX_TIERS,
        "FixKind": FIX_KINDS,
        "FixImproves": FIX_IMPROVES,
        "FixGainKind": FIX_GAIN_KINDS,
        "FixLevel": FIX_LEVELS,
        "FixFactBasis": FIX_FACT_BASES,
        "FixExclusion": FIX_EXCLUSIONS,
        "FixScope": FIX_SCOPES,
        "FixPart": FIX_PARTS,
    }
    for alias, values in pairs.items():
        assert _union_members(alias, "fix-first.ts") == set(values), alias
    # Upper-case members fall outside the lower-case member regex.
    match = re.search(r'export type FixEffort =(.*?);', (_TYPES_SRC / "fix-first.ts").read_text(encoding="utf-8"))
    assert match and set(re.findall(r'"([A-Z]+)"', match.group(1))) == set(FIX_EFFORTS)


def test_performance_queue_exclusions_match_python() -> None:
    from repowise.core.analysis.health.queue.eligibility import DEFAULT_QUEUE_EXCLUSIONS

    assert _union_members("PerformanceQueueExclusion", "health.ts") == set(DEFAULT_QUEUE_EXCLUSIONS)


def test_every_surface_counts_in_the_one_reason_vocabulary() -> None:
    from repowise.core.analysis.health.fix_first import FIX_EXCLUSIONS
    from repowise.core.analysis.health.queue.eligibility import (
        DEFAULT_QUEUE_EXCLUSIONS,
        REASONS,
    )

    assert set(FIX_EXCLUSIONS) | set(DEFAULT_QUEUE_EXCLUSIONS) == set(REASONS)


def test_performance_evidence_states_match_python() -> None:
    from repowise.core.analysis.health.perf.serving import EVIDENCE_STATES

    assert _union_members("PerformanceEvidenceState", "health.ts") == set(EVIDENCE_STATES)


def test_performance_cost_proofs_match_python() -> None:
    from repowise.core.analysis.health.queue.eligibility import QUEUE_PROOFS

    assert _union_members("PerformanceCostProof", "health.ts") == set(QUEUE_PROOFS)


def test_performance_static_costs_match_python() -> None:
    from repowise.core.analysis.health.worth import STATIC_COSTS

    assert _union_members("PerformanceStaticCost", "health.ts") == set(STATIC_COSTS)


def test_performance_execution_roles_match_python() -> None:
    from repowise.core.analysis.execution_roles import EXECUTION_ROLES

    text = (_TYPES_SRC / "health.ts").read_text(encoding="utf-8")
    match = re.search(r"export const PERFORMANCE_EXECUTION_ROLES = \[(.*?)\] as const;", text, re.S)
    assert match, "PERFORMANCE_EXECUTION_ROLES is not declared in health.ts"
    assert re.findall(r'"([a-z_]+)"', match.group(1)) == list(EXECUTION_ROLES)


def test_agent_prompt_flavors_match_python() -> None:
    from repowise.core.agent_prompts import FLAVORS

    for src, module, alias in (
        (_PACKAGES / "ui/src", "health/ai-prompts/shared.ts", "AiPromptFlavor"),
        (_TYPES_SRC, "agent-prompts.ts", "AgentPromptFlavor"),
    ):
        text = (src / module).read_text(encoding="utf-8")
        match = re.search(rf"export type {alias} =(.*?);", text, re.DOTALL)
        assert match, f"{alias} is not declared in {module}"
        assert set(re.findall(r'"([a-z-]+)"', match.group(1))) == set(FLAVORS), alias


def test_refactoring_recipe_vocabularies_match_python() -> None:
    from repowise.core.analysis.health.refactoring.recipe import (
        PRECONDITION_KINDS,
        RECIPE_ACTIONS,
    )

    assert _union_members("RecipeAction", "refactoring.ts") == set(RECIPE_ACTIONS)
    assert _union_members("RecipePreconditionKind", "refactoring.ts") == set(PRECONDITION_KINDS)


def test_anchor_scopes_match_python() -> None:
    from repowise.core.analysis.health.refactoring.anchors import ANCHOR_SCOPES

    assert _union_members("AnchorScope", "refactoring.ts") == set(ANCHOR_SCOPES)


def test_refactoring_payoff_outcomes_match_python() -> None:
    from repowise.core.analysis.health.refactoring.payoff import PAYOFF_OUTCOMES

    assert _union_members("RefactoringPayoffOutcome", "refactoring.ts") == set(PAYOFF_OUTCOMES)


def test_reuse_site_actions_match_python() -> None:
    from repowise.core.analysis.health.refactoring.reuse import REUSE_SITE_ACTIONS

    assert _union_members("ReuseSiteAction", "refactoring.ts") == set(REUSE_SITE_ACTIONS)


def _interface_body(name: str, module: str) -> str:
    """The text between `export interface <name> {` and its closing brace."""
    text = (_TYPES_SRC / module).read_text(encoding="utf-8")
    match = re.search(rf"export interface {name} \{{\n(.*?)\n\}}", text, re.DOTALL)
    assert match, f"{name} is not declared in {module}"
    return match.group(1)


def _interface_fields(name: str, module: str) -> set[str]:
    return set(re.findall(r"^  (\w+)\??:", _interface_body(name, module), re.MULTILINE))


def test_next_call_shapes_match_python() -> None:
    """One "what to call next" shape: actions, Fix first, get_health pillars and
    the get_risk directive all carry it, so its fields are pinned on both ends."""
    from dataclasses import fields

    from repowise.core.analysis.actions.model import WhyFact
    from repowise.core.analysis.health.fix_first.model import FixItem
    from repowise.core.analysis.next_call import ActionCommand

    assert _interface_fields("ActionCommand", "actions.ts") == {f.name for f in fields(ActionCommand)}
    assert _interface_fields("ActionWhy", "actions.ts") == {f.name for f in fields(WhyFact)}
    assert {f.name: f.type for f in fields(FixItem)}["next_call"] == "ActionCommand"
    for name in ("FixItem", "FixItemCompact"):
        body = _interface_body(name, "fix-first.ts")
        assert re.search(r"^  next_call: ActionCommand;", body, re.MULTILINE), name


def test_queue_count_vocabulary_matches_python() -> None:
    """The count object every queue unit carries, and the reasons it counts."""
    from dataclasses import fields

    from repowise.core.analysis.health.queue.counts import STORED_REASONS, QueueCounts
    from repowise.core.analysis.health.queue.eligibility import REASONS
    from repowise.core.persistence.crud.analysis.queue_counts import UNITS

    assert _union_members("QueueReason", "queue.ts") == {*REASONS, *STORED_REASONS}
    assert _union_members("QueueUnit", "queue.ts") == set(UNITS)
    assert _interface_fields("QueueCounts", "queue.ts") == {f.name for f in fields(QueueCounts)}


def test_first_look_vocabularies_and_shapes_match_python() -> None:
    """The first-look report crosses as core's JSON: its closed sets, its item,
    section, stamp and staleness fields, and the section cap are pinned here."""
    from repowise.core.report.first_look import model
    from repowise.core.report.first_look.staleness import compare

    def unions(alias: str) -> set[str]:
        return _union_members(alias, "first-look.ts")

    assert unions("FirstLookSectionKey") == set(model.SECTIONS)
    assert unions("FirstLookBasis") == set(model.BASES)
    assert unions("FirstLookSeverity") == set(model.SEVERITIES)
    assert unions("FirstLookConfidence") == set(model.CONFIDENCES)
    assert unions("FirstLookRouteKey") == set(model.ROUTE_KEYS)
    assert unions("FirstLookPromptRenderer") == set(model.PROMPT_RENDERERS)
    efforts = re.search(r"export type FirstLookEffort =(.*?);", (_TYPES_SRC / "first-look.ts").read_text(encoding="utf-8"))
    assert efforts and set(re.findall(r'"(\w+)"', efforts.group(1))) == set(model.EFFORTS)

    item = model.Item(
        id="fl_x", section="hygiene", rule="r", title_facts={}, locations=(model.Location("a"),),
        confidence="high", basis="inferred", severity="plan", effort="S",
        link=model.file_link("a"), prompt=model.PromptRef("first_look_item"), fingerprint="f",
    )
    report = model.FirstLookReport(
        stamp=model.Stamp("c", None, "2026-11-20T00:00:00+00:00"), repo={},
        sections=(model.SectionBlock("hygiene", (item,)),),
        setup=(model.SetupStep("a", "r", "t"),),
    )
    shapes = {
        "FirstLookItem": item.to_json(),
        "FirstLookLocation": item.locations[0].to_json(),
        "FirstLookSection": report.sections[0].to_json(),
        "FirstLookSetupStep": report.setup[0].to_json(),
        "FirstLookStamp": report.stamp.to_json(),
        "FirstLookReport": report.to_json(),
        "FirstLookStaleness": compare(report, ()).to_json(),
    }
    for name, payload in shapes.items():
        assert _interface_fields(name, "first-look.ts") == set(payload), name
    cap = re.search(r"FIRST_LOOK_SECTION_CAP = (\d+);", (_TYPES_SRC / "first-look.ts").read_text(encoding="utf-8"))
    assert cap and int(cap.group(1)) == model.SECTION_CAP
    caps = re.search(r"FIRST_LOOK_SECTION_CAPS[^=]*= \{(.*?)\};", (_TYPES_SRC / "first-look.ts").read_text(encoding="utf-8"))
    assert caps and dict(re.findall(r"(\w+): (\d+)", caps.group(1))) == {
        k: str(v) for k, v in model.SECTION_CAPS.items()
    }


def test_living_first_look_shapes_match_python() -> None:
    """The living report's statuses, marks, member stores and the fields each item gains."""
    from repowise.core.report.first_look import marks, model
    from repowise.core.report.first_look.marks import ItemStatus

    def unions(alias: str) -> set[str]:
        return _union_members(alias, "first-look.ts")

    assert unions("FirstLookItemStatus") == set(marks.ITEM_STATUSES)
    assert unions("FirstLookMark") == set(marks.MARK_STATUSES)
    assert unions("FirstLookMemberStore") == set(model.MEMBER_STORES)
    assert _interface_fields("FirstLookMember", "first-look.ts") == set(model.Member("action", "a").to_json())
    assert _interface_fields("FirstLookLiving", "first-look.ts") == {*ItemStatus().to_json(), "change"}
    assert _interface_fields("FirstLookBaseline", "first-look.ts") == {"stamp", "resolved"}
    report = model.FirstLookReport(model.Stamp("c", None, "2026-11-20T00:00:00+00:00"), {}, ())
    assert _interface_fields("FirstLookProseSource", "first-look.ts") == set(report.prose_source())

    from typing import get_args

    from repowise.server.schemas.reports import FirstLookMarkRequest, FirstLookMarkResponse

    request = FirstLookMarkRequest.model_fields["status"].annotation
    response = FirstLookMarkResponse.model_fields["status"].annotation
    assert set(get_args(request)) == set(marks.MARK_STATUSES)
    assert set(get_args(response)) == set(marks.ITEM_STATUSES)
