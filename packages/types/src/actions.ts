/**
 * Next actions: the short list of things worth doing, built from the index.
 *
 * Mirrors `repowise.core.analysis.actions.model` and the server's
 * `schemas/actions.py`. `test_wire_vocabulary_parity.py` fails when the unions
 * below and their Python twins disagree.
 */

import type { SetupAgentFact } from "./generated/http";

export type ActionRule =
  | "live_secret"
  | "fresh_regressions"
  | "fragile_file"
  | "fix_concentration"
  | "fix_first"
  | "stale_decision"
  | "knowledge_loss"
  | "broken_doc_refs"
  | "dead_code_batch"
  | "sync_hook_missing"
  | "coverage_found"
  | "evidence_found"
  | "plugin_suggested"
  | "sources_unsynced"
  | "decisions_unchecked"
  | "docs_model_ready"
  | "provider_missing"
  | "provider_unkeyed"
  | "provider_none"
  | "settings_suggested"
  | "always_load_suggested"
  | "distill_suggested"
  | "coverage_missing"
  | "coverage_stale"
  | "runtime_missing"
  | "runtime_stale";

export type ActionHorizonKey = "week" | "quarter";

/** `act_now` is wrong or got worse; `plan` is worth scheduling; `improve_signal` sharpens the other two. */
export type ActionTier = "act_now" | "plan" | "improve_signal";

/** The heading each tier is listed under; core's `TIER_LABELS`, pinned by the parity test. */
export const ACTION_TIER_LABELS: Record<ActionTier, string> = {
  act_now: "Now",
  plan: "Worth planning",
  improve_signal: "Improve what Repowise can see",
};

/** The order tiers are listed in: core's `TIER_LABELS` order, pinned by the parity test. */
export const ACTION_TIER_ORDER: readonly ActionTier[] = ["act_now", "plan", "improve_signal"];

/** `unknown` is printed as a fact, never read as zero. */
export type ActionFactBasis = "measured" | "inferred" | "unknown";

export type ActionSurface =
  | "file"
  | "findings"
  | "performance"
  | "security"
  | "doc_drift"
  | "dead_code"
  | "decisions"
  | "commits"
  | "coverage"
  | "setup";

export type ActionTargetKind = "file" | "symbol" | "folder" | "document" | "decision" | "repo";

export type ActionRuleStatus = "evaluated" | "not_applicable" | "unavailable";

export type ActionStateValue = "dismissed" | "snoozed" | "done";

export type ActionSeverity = "critical" | "high" | "medium" | "low";

export interface ActionWhy {
  label: string;
  value: string;
  basis: ActionFactBasis;
}

/** One piece of evidence: a finding, a site, a reference. */
export interface ActionDetail {
  path: string;
  line: number | null;
  symbol: string | null;
  marker: string | null;
  severity: string | null;
  reason: string;
  /** The commit or stored id that produced it. */
  ref: string | null;
}

/**
 * A way to see more: the MCP call for an agent, the CLI line for a person.
 * `tool` and `arguments` are the structured call `mcp` renders, when one exists.
 */
export interface ActionCommand {
  purpose: string;
  mcp: string | null;
  cli: string | null;
  tool?: string | null;
  arguments?: Record<string, unknown> | null;
}

export interface NextAction {
  /** Stable across re-index: derived from the rule and its target. */
  id: string;
  rule: ActionRule;
  tier: ActionTier;
  horizons: ActionHorizonKey[];
  severity: ActionSeverity;
  /** Verb first. Paths and symbols are wrapped in backticks for a mono renderer. */
  title: string;
  impact: string;
  why: ActionWhy[];
  target: { kind: ActionTargetKind; path: string; symbol: string | null };
  surface: ActionSurface;
  effort: "S" | "M" | "L";
  confidence: "high" | "medium";
  /** 0 to 4: the Fix first value band, or what the severity says. */
  value: number;
  /** Value x confidence / effort: the order inside a tier. */
  priority: number;
  done_when: string;
  command: string | null;
  /** The biomarker behind the action, for the glossary label. */
  marker: string | null;
  evidence_ids: string[];
  evidence_total: number;
  /** Files a folder-level or roll-up action speaks for. */
  includes: string[];
  /** Sent back with a dismissal; the action returns when it changes. */
  fingerprint: string;
  /** The evidence itself, capped; `details_total` is how many there were. */
  details: ActionDetail[];
  details_total: number;
  commands: ActionCommand[];
  /** The setup ladder rung (1 map to 7 depth) a setup step stands on; null off the ladder. */
  rung?: number | null;
  /** The web view a setup step's payoff shows on (e.g. `repo.tests`). */
  view?: string | null;
  /** The plugin catalog entry a setup step connects, by id (`sentry`, `postgres`). */
  plugin?: string | null;
}

export interface ActionHorizon {
  actions: NextAction[];
  /** Every visible action in this horizon, not only those listed. */
  total: number;
  /** Actions the person dismissed, snoozed or marked done. */
  hidden: number;
  by_tier: Partial<Record<ActionTier, number>>;
}

export interface ActionRuleReport {
  rule: ActionRule;
  status: ActionRuleStatus;
  reason: string;
  emitted: number;
}

export interface ActionsResponse {
  status: "available";
  /** Newest indexed commit; the 7 and 90 days count back from here, not from today. */
  anchor: string | null;
  week_start: string | null;
  context: {
    production_files: number;
    active_authors_90d: number;
    fix_commits_90d: number;
    busy_threshold: number;
    coverage: "measured" | "stale" | "unknown";
    /** Too few commits indexed for history-driven rules to rank by. */
    history_too_short: boolean;
  };
  horizons: Record<ActionHorizonKey, ActionHorizon>;
  /**
   * Where things stand in each horizon, in one sentence, worded by core so
   * every surface says the same thing. Absent from a server that predates it.
   */
  summary?: Record<ActionHorizonKey, string>;
  rules: ActionRuleReport[];
  /** Store name to why it could not be read. */
  unavailable: Record<string, string>;
  /** Setup steps left and the agent-pass offer; absent where the setup facts were not read. */
  setup?: ActionsSetup | null;
}

/** Depth rows usage has unlocked: Claude Code calls for the first two, synced commits for the last. */
export interface SetupUnlocks {
  always_load: boolean;
  distill: boolean;
  suggested_settings: boolean;
}

export interface ActionsSetup {
  /** Visible `improve_signal` actions: what the finish-setup pass works through. */
  open: number;
  /** Set from the first agent call while steps are left and the pass is not dismissed. */
  offer: "finish_setup" | null;
  dismissed: boolean;
  /** Steps reached zero once; the pass is never offered again for this repo. */
  completed: boolean;
  /** Setup ladder rungs done now, and those with a step left. Absent from an older server. */
  rungs_done?: number[];
  rungs_open?: number[];
  /** Whether an agent has called this index, is only configured for it, or neither. */
  agent?: SetupAgentFact | null;
  agent_calls: number | null;
  claude_code_calls: number;
  first_call_at: string | null;
  /** Indexed commits made after the index was first built. */
  synced_commits: number | null;
  unlocks: SetupUnlocks;
}

export interface ActionStateRequest {
  /** `null` clears the person's answer. */
  state: ActionStateValue | null;
  fingerprint?: string;
  snooze_days?: number;
}

export interface ActionStateResponse {
  action_id: string;
  state: ActionStateValue | null;
  until: string | null;
}

export interface WorkspaceRepoActions {
  alias: string;
  repo_id: string | null;
  status: "available" | "unavailable";
  reason: string;
  /** The strongest work per horizon (act now and plan tiers), with totals. */
  horizons: Partial<Record<ActionHorizonKey, ActionHorizon>>;
  /** The primary owner of each listed action's file, by path. Absent from an older server. */
  owners?: Record<string, string>;
}

export interface WorkspaceCrossRepoAction {
  /** `changed_contract`: a change that may not break its consumers. */
  kind: "breaking_contract" | "changed_contract" | "missing_route";
  title: string;
  impact: string;
  count: number;
  repos: string[];
}

export interface WorkspaceActionsResponse {
  repos: WorkspaceRepoActions[];
  cross_repo: WorkspaceCrossRepoAction[];
}
