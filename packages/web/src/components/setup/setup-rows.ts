/**
 * The Setup page's rows, derived from one `SetupResponse`. Pure, so the page,
 * the sidebar pill and the settings groups all read the same answer.
 *
 * Copy is returned as message keys under `setup.row` (or as server text for
 * doctor checks); the agent prompt is English, since it is written for the
 * agent, not the reader.
 */

import {
  buildConnectEvidencePrompt,
  type SetupPromptRow,
} from "@repowise-dev/ui/health/ai-prompt-builder";
import { hasPlaceholder } from "@repowise-dev/ui/shared/command-line";
import type { ActionRule } from "@repowise-dev/types/actions";
import type { NextAction, SetupAgent } from "@repowise-dev/types/generated/http";
import type { SetupResponse } from "@/lib/api/setup";

export type SetupMsg =
  | { key: string; values?: Record<string, string | number> }
  | { text: string };

export type SetupTone = "done" | "waiting" | "attention" | "off" | "found" | "model" | "failed";

export type SetupHook = "post-commit" | "rewrite";

export type SetupAction =
  | { kind: "connect"; agentId: string; agentName: string }
  | { kind: "disconnect"; agentId: string; agentName: string }
  | { kind: "hook"; hook: SetupHook; enabled: boolean; unavailable?: boolean }
  | { kind: "coverage"; path: string }
  | { kind: "model"; hasModel: boolean }
  /** Needs attention: the prompt is the primary action. */
  | { kind: "prompt" };

export interface SetupRow {
  id: string;
  /** Neutral: a step that is ready, or optional; never a warning on its own. */
  tone: SetupTone;
  status: SetupMsg;
  title: SetupMsg;
  detail: SetupMsg;
  /** A second, quieter line under the detail. */
  note?: SetupMsg;
  action: SetupAction | null;
  command: string;
  prompt: SetupPromptRow;
  /** Paths the row can list on request, e.g. files that failed to parse. */
  files?: string[];
  /**
   * The setup rules this row answers, so `#<rule>` links (Do next,
   * `repowise next`) land on it as well as `#<id>`.
   */
  anchors?: ActionRule[];
  /** A prompt of its own, used instead of building one from `prompt`. */
  buildPrompt?: () => string;
  /** A plugin row's brand mark (the catalog's `mark`), drawn by `PluginMark`. */
  mark?: string;
  /**
   * A plugin row's steps in the order they are taken (install, settings, the
   * secret, the first sync), shown in place of `command`.
   */
  steps?: PluginStep[];
}

/**
 * One step a plugin row has left. `run` copies and runs as printed; `fill`
 * holds a placeholder such as `<value>` the person fills in; `secret` is
 * `repowise config set-secret`, which only the person runs, in their own
 * terminal, so the value never passes through the browser or an agent.
 */
export type PluginStep =
  | { kind: "run" | "fill"; command: string }
  | { kind: "secret"; command: string; key: string };

/** The ladder's rungs, by core's keys (`model.RUNGS`). */
export const RUNG_KEYS = {
  1: "map",
  2: "agent",
  3: "answers",
  4: "coverage",
  5: "running_system",
  6: "team",
  7: "depth",
} as const;

export type RungKey = (typeof RUNG_KEYS)[keyof typeof RUNG_KEYS];

/** The rungs a person completes here, in order. Team is hosted; depth is tuning, never "done". */
export const LADDER_RUNGS = [1, 2, 3, 4, 5] as const;

export interface RungGroup {
  rung: number;
  key: RungKey;
  /** Null when the server could not say (setup steps unreadable). */
  done: boolean | null;
  rows: SetupRow[];
}

export interface SetupView {
  /** Rungs 1 to 5, then depth when it has rows, each with its rows in order. */
  rungs: RungGroup[];
  /** Doctor checks on the index itself (vector store, orphans, plugin versions): kept below the ladder. */
  maintenance: SetupRow[];
  /** Doctor could not run, so an empty maintenance list proves nothing. */
  checksUnreadable: boolean;
  /** Rows usage has unlocked (Claude Code calls, synced commits). */
  depth: SetupRow[];
  /** Rungs done of the ladder's rungs; null when setup steps could not be read. */
  progress: LadderProgress | null;
  allDone: boolean;
}

/** Every row of a view, ladder first. */
export function allRows(view: SetupView): SetupRow[] {
  return [...view.rungs.flatMap((r) => r.rows), ...view.maintenance];
}

export interface DeriveOptions {
  repoName: string;
  /** Epoch ms; injected so the 24h rule is testable. */
  now: number;
  /** "4 minutes ago" for an ISO time, in the reader's locale. */
  relative: (iso: string) => string;
  /** When this browser first saw each agent connected, by agent id. */
  agentSeenAt?: Record<string, string>;
  /**
   * The evidence status (`/evidence/status`: `measured`, `no_runtime_data`,
   * `stale`, ...); null or absent when it could not be read. Feeds the
   * running-system row.
   */
  evidenceStatus?: string | null;
}

const DAY_MS = 24 * 60 * 60 * 1000;

/**
 * Doctor rows another Setup row already shows. `index-freshness` is the index
 * row's own comparison, which the page reads from the database on every load
 * rather than from the cached doctor run; it carries the same missing-commit
 * check, so a rebased-away index still gets the `--since` command here.
 */
const CHECKS_SHOWN_AS_ROWS = new Set(["post-commit-hook", "index-freshness"]);

const msg = (key: string, values?: Record<string, string | number>): SetupMsg =>
  values ? { key, values } : { key };

/** A section the server could not read: say so, never show its empty state. */
const unreadable = (command: string): Pick<SetupRow, "tone" | "status" | "detail"> => ({
  tone: "off",
  status: msg("unreadable.status"),
  detail: msg("unreadable.detail", { command }),
});

const shortSha = (sha: string | null | undefined) => (sha ? sha.slice(0, 7) : "?");

/** The visible setup step a rule raised, from the payload's setup block. */
function setupStep(s: SetupResponse, rule: ActionRule): NextAction | null {
  return (s.setup?.actions ?? []).find((a) => a.rule === rule) ?? null;
}

/** A `why` fact's value by label, e.g. "commits since last sync". */
function whyValue(action: NextAction | null, label: string): string | null {
  return action?.why.find((w) => w.label === label)?.value ?? null;
}

/** An action title without the backticks core wraps paths in. */
const plainTitle = (title: string) => title.replace(/`/g, "");

// -- index -------------------------------------------------------------------

/**
 * The indexed commit was rebased or reset away: the next `update` rebuilds the
 * index, as doctor's `index-freshness` row says.
 */
function indexMissingRow(s: SetupResponse, o: DeriveOptions): SetupRow {
  const indexed = shortSha(s.index.indexed_commit);
  const command = "repowise update";
  return {
    id: "index-behind",
    tone: "attention",
    status: msg("index.statusBehind"),
    title: msg("index.title"),
    detail: msg("index.detailMissing", { indexed }),
    action: { kind: "prompt" },
    command,
    prompt: {
      repoName: o.repoName,
      title: "Index is behind",
      state: `The index is at commit ${indexed}, which is no longer in this repository's history (a rebase or reset), so the next update rebuilds the index from the current files.`,
      command,
      verify: "status",
      fix: true,
    },
  };
}

function indexBehindRow(s: SetupResponse, o: DeriveOptions): SetupRow {
  if (s.index.indexed_commit_missing) return indexMissingRow(s, o);
  const values = { indexed: shortSha(s.index.indexed_commit), live: shortSha(s.index.live_head) };
  return {
    id: "index-behind",
    tone: "attention",
    status: msg("index.statusBehind"),
    title: msg("index.title"),
    detail: msg("index.detailBehind", values),
    action: { kind: "prompt" },
    command: "repowise update",
    prompt: {
      repoName: o.repoName,
      title: "Index is behind",
      state: `The index is at commit ${values.indexed}, and HEAD has moved on to ${values.live}.`,
      command: "repowise update",
      verify: "status",
      fix: true,
    },
  };
}

function indexParseRow(s: SetupResponse, o: DeriveOptions): SetupRow {
  const count = s.index.parse_error_count ?? 0;
  const files = s.index.parse_error_files ?? [];
  return {
    id: "index-parse",
    tone: "attention",
    status: msg("index.statusSkipped", { count }),
    title: msg("index.title"),
    detail: msg("index.detailSkipped", { count }),
    action: { kind: "prompt" },
    command: "repowise doctor --format json",
    files,
    prompt: {
      repoName: o.repoName,
      title: "Files that could not be parsed",
      state: `repowise could not parse ${count} file${count === 1 ? "" : "s"} while indexing, so their symbols are missing from the graph. For each file, tell me whether it should be excluded (exclude_patterns in .repowise/config.yaml) or whether its syntax needs a fix.`,
      verify: "doctor",
      fix: true,
      items: files,
    },
  };
}

function indexRow(s: SetupResponse, o: DeriveOptions): SetupRow {
  const incomplete = s.index.state === "incomplete";
  const command = incomplete ? "repowise init" : "repowise status";
  return {
    id: "index",
    tone: incomplete ? "off" : "done",
    status: msg(incomplete ? "index.statusIncomplete" : "index.statusUpToDate"),
    title: msg("index.title"),
    detail: incomplete
      ? msg("index.detailIncomplete")
      : msg("index.detailUpToDate", {
          files: s.index.file_count ?? 0,
          commit: shortSha(s.index.indexed_commit),
        }),
    action: null,
    command,
    prompt: {
      repoName: o.repoName,
      title: "Index",
      state: incomplete
        ? "There is no complete index for this repository yet."
        : `The index is up to date at commit ${shortSha(s.index.indexed_commit)}.`,
      command,
      verify: "status",
      fix: incomplete,
    },
  };
}

// -- agent -------------------------------------------------------------------

/** The agent that called first, or null when no call names one. */
function firstCaller(agents: SetupAgent[]): SetupAgent | null {
  const called = agents.filter((a) => a.first_call_at);
  called.sort((a, b) => String(a.first_call_at).localeCompare(String(b.first_call_at)));
  return called[0] ?? null;
}

function connectCommand(agentId: string | null): string {
  return agentId ? `repowise agents add --target=${agentId}` : "repowise agents add";
}

/** Registered agents that have not called for a day since they connected. */
function silentAgents(s: SetupResponse, o: DeriveOptions): SetupAgent[] {
  if (!s.calls_available || s.calls.first_call_at || s.calls.unattributed) return [];
  // The API has no connect time, so "since" is when this browser first saw
  // the agent connected, else when the repo was indexed (init registers
  // agents then). Upgrade path: a registration time in the setup payload.
  return (s.agents ?? []).filter((a) => {
    if (!a.connected || a.first_call_at) return false;
    const since = o.agentSeenAt?.[a.id] ?? s.index.indexed_at;
    return since ? o.now - Date.parse(since) >= DAY_MS : false;
  });
}

function agentSilentRow(agent: SetupAgent, o: DeriveOptions): SetupRow {
  const command = "repowise doctor --format json";
  return {
    id: `agent-silent-${agent.id}`,
    tone: "attention",
    status: msg("agent.statusNoCalls"),
    title: msg("agent.title"),
    detail: msg("agent.detailNoCalls", { agent: agent.display_name, repo: o.repoName }),
    action: { kind: "prompt" },
    command,
    prompt: {
      repoName: o.repoName,
      title: "Coding agent has not reached the index",
      state: `${agent.display_name} is registered but has not called this repository's index in the day since it connected. It may have opened a different folder: if so, open ${o.repoName} in it, or run \`repowise init\` in the folder it opened.`,
      verify: "doctor",
      fix: true,
    },
  };
}

/** At connect time: the agents here that are listed the core tools unless
 *  Settings turns on more (every client that loads tool schemas up front). */
function coreToolsNote(agents: SetupAgent[]): { note?: SetupMsg } {
  const names = agents.filter((a) => a.default_profile === "core").map((a) => a.display_name);
  return names.length ? { note: msg("agent.coreTools", { agents: names.join(", "), count: names.length }) } : {};
}

/** What every agent row state shares: its id, title, command and prompt shape. */
interface AgentCtx {
  agents: SetupAgent[];
  offer: SetupAgent | null;
  connectAction: SetupAction | null;
  base: Pick<SetupRow, "id" | "title" | "command">;
  prompt: (state: string, fix?: boolean) => SetupPromptRow;
}

function agentCtx(agents: SetupAgent[], repoName: string): AgentCtx {
  const offer = agents.find((a) => a.installed && !a.connected) ?? null;
  const command = connectCommand(offer?.id ?? null);
  return {
    agents,
    offer,
    connectAction: offer ? { kind: "connect", agentId: offer.id, agentName: offer.display_name } : null,
    base: { id: "agent", title: msg("agent.title"), command },
    prompt: (state, fix = false) => ({ repoName, title: "Coding agent", state, command, verify: "doctor", fix }),
  };
}

/** An agent has called (the ledger, or the server's agent fact). */
function agentCalledRow(c: AgentCtx, firstCall: string | null, o: DeriveOptions): SetupRow {
  const caller = firstCaller(c.agents);
  const when = firstCall ? o.relative(firstCall) : null;
  let detail = msg("agent.detailCalledSome");
  if (when) detail = caller ? msg("agent.detailCalled", { agent: caller.display_name, when }) : msg("agent.detailCalledAnon", { when });
  return {
    ...c.base,
    command: "repowise status",
    tone: "done",
    status: msg("agent.statusConnected"),
    detail,
    action: null,
    prompt: { ...c.prompt("An agent has called this repository's index."), command: "repowise status", verify: "status" },
  };
}

/** Configured, not called: restart it and ask it one question. */
function agentWaitingRow(c: AgentCtx, configured: SetupAgent[]): SetupRow {
  const names = configured.map((a) => a.display_name).join(", ");
  const { offer } = c;
  return {
    ...c.base,
    tone: "waiting",
    status: msg("agent.statusWaiting"),
    detail: offer
      ? msg("agent.detailWaitingOther", { agents: names, count: configured.length, other: offer.display_name })
      : msg("agent.detailWaiting", { agents: names, count: configured.length }),
    ...coreToolsNote(offer ? [...configured, offer] : configured),
    action: c.connectAction,
    prompt: c.prompt(
      `${names} is registered and has not called the index yet. Restart it so it loads the repowise tools, then ask it one question about this repository.`,
    ),
  };
}

function agentOffRow(c: AgentCtx): SetupRow {
  const { offer } = c;
  return {
    ...c.base,
    tone: "off",
    status: msg("agent.statusOff"),
    detail: offer ? msg("agent.detailInstalled", { agent: offer.display_name }) : msg("agent.detailNone"),
    ...coreToolsNote(offer ? [offer] : []),
    action: c.connectAction,
    prompt: c.prompt(
      offer ? `${offer.display_name} is installed but not connected to repowise.` : "No coding agent is connected to repowise.",
    ),
  };
}

/** The prompt that connects an agent, naming the one installed here. Null *agents* are not read
 *  yet: the prompt then says nothing about them, and the command finds the installed ones itself. */
export function connectAgentPrompt(agents: SetupAgent[] | null, repoName: string): SetupPromptRow {
  if (agents) return agentOffRow(agentCtx(agents, repoName)).prompt;
  return agentCtx([], repoName).prompt("No agent has called this index yet.");
}

/** Whether the sync step is among the open setup steps. */
export function syncStepOpen(steps: readonly { rule: string }[]): boolean {
  return steps.some((s) => s.rule === "sync_hook_missing");
}

function agentRow(s: SetupResponse, o: DeriveOptions): SetupRow {
  const c = agentCtx(s.agents ?? [], o.repoName);
  const connected = c.agents.filter((a) => a.connected);
  if (!s.agents_available) {
    return {
      ...c.base,
      ...unreadable("repowise agents"),
      action: null,
      prompt: c.prompt("repowise could not list the coding agents on this machine.", true),
    };
  }
  if (!s.calls_available && connected.length) {
    // Calls unreadable: a registered agent is not counted as failing.
    return {
      ...c.base,
      command: "repowise status",
      tone: "done",
      status: msg("agent.statusConnected"),
      detail: msg("unreadable.detail", { command: "repowise status" }),
      action: null,
      prompt: { ...c.prompt("An agent is registered; its calls could not be read here."), command: "repowise status", verify: "status" },
    };
  }
  const fact = s.setup?.agent ?? null;
  const firstCall = s.calls.first_call_at ?? fact?.first_call_at ?? null;
  if (firstCall || fact?.state === "called") return agentCalledRow(c, firstCall, o);
  // The server's agent fact names the agents whose config reaches the index,
  // which a registration read here may miss.
  const configured = connected.length
    ? connected
    : c.agents.filter((a) => fact?.state === "configured" && (fact.configured ?? []).includes(a.id));
  return configured.length ? agentWaitingRow(c, configured) : agentOffRow(c);
}

// -- sync, model, coverage, rewrite -------------------------------------------

function syncRow(s: SetupResponse, o: DeriveOptions): SetupRow {
  const installed = s.sync.installed;
  const word = installed === true ? "On" : installed === false ? "Off" : "Unknown";
  const behind = Number((whyValue(setupStep(s, "sync_hook_missing"), "commits since last sync") ?? "").replace(/,/g, ""));
  return {
    id: "sync",
    anchors: ["sync_hook_missing"],
    tone: installed ? "done" : "off",
    status: msg(`sync.status${word}`),
    title: msg("sync.title"),
    detail: msg(`sync.detail${word}`),
    ...(!installed && behind > 0 ? { note: msg("sync.behind", { count: behind }) } : {}),
    action: { kind: "hook", hook: "post-commit", enabled: installed === true },
    command: "repowise hook install",
    prompt: {
      repoName: o.repoName,
      title: "Keep the index in sync",
      state: installed
        ? "The post-commit hook is installed, so the index updates after each commit."
        : "The post-commit hook is not installed, so the index updates only when `repowise update` runs.",
      command: "repowise hook install",
      verify: "doctor",
    },
  };
}

function modelRow(s: SetupResponse, o: DeriveOptions): SetupRow {
  const llm = s.model.docs_mode === "llm";
  const detail = modelDetail(s);
  let status = msg(llm ? "model.statusLlm" : "model.statusBuilt");
  // Provider settings unreadable: only a written-by-model state still holds.
  if (!s.model_available && !llm) status = msg("unreadable.status");
  const ready = whyValue(setupStep(s, "docs_model_ready"), "model found");
  // The found source says what "ready on this machine" would, more exactly, so
  // it takes the detail line; it is a note only beside a provider in use.
  const readyLine = ready ? msg("model.ready", { source: ready }) : null;
  const readyAsDetail = readyLine !== null && s.model_available && !s.model.active_provider;
  // The rung's served step names the command `repowise next` gives for it
  // (set a provider when nothing here can write); generate is the fallback.
  const step = (["docs_model_ready", "provider_missing", "provider_unkeyed", "provider_none"] as const)
    .map((rule) => setupStep(s, rule))
    .find((a) => a?.command);
  const command = step?.command ?? "repowise generate";
  return {
    id: "model",
    anchors: ["docs_model_ready", "provider_missing", "provider_unkeyed", "provider_none"],
    tone: "model",
    status,
    title: msg("model.title"),
    detail: readyAsDetail ? readyLine : detail,
    ...(readyLine && !readyAsDetail ? { note: readyLine } : {}),
    action: { kind: "model", hasModel: llm },
    command,
    prompt: {
      repoName: o.repoName,
      title: "A model for docs, chat and answers",
      state: modelPromptState(s, llm),
      command,
      verify: "status",
    },
  };
}

/** The model row's detail line: the provider in use, the ones ready, or none. */
function modelDetail(s: SetupResponse): SetupMsg {
  if (!s.model_available) return msg("unreadable.detail", { command: "repowise status" });
  if (s.model.active_provider) return msg("model.detailActive", { provider: s.model.active_provider });
  const providers = s.model.configured_providers ?? [];
  if (providers.length) return msg("model.detailReady", { providers: providers.join(", ") });
  return msg("model.detailNone");
}

/** What the agent prompt says about the docs' model today. */
function modelPromptState(s: SetupResponse, llm: boolean): string {
  if (llm) return `The docs are written by a model${s.model.active_provider ? ` (${s.model.active_provider})` : ""}.`;
  const noModelNote =
    s.model_available && !s.model.active_provider
      ? " Until a model is set up, get_answer returns ranked evidence instead of a written answer."
      : "";
  return `The docs are built from the index, without a model.${noModelNote} Pick a model source available on this machine (a signed-in agent CLI, an API key or a local model) and write the docs with it.`;
}

function coverageRow(s: SetupResponse, o: DeriveOptions): SetupRow {
  const row = { ...coverageState(s, o), anchors: ["coverage_found", "coverage_missing", "coverage_stale"] as ActionRule[] };
  const stale = setupStep(s, "coverage_stale");
  // Stored but measured long before the latest commit: it needs a look, not a green dot.
  if (!stale || row.tone !== "done") return row;
  return {
    ...row,
    tone: "attention",
    status: msg("coverage.statusStale"),
    detail: { text: stale.impact },
    command: stale.command ?? row.command,
    prompt: { ...row.prompt, state: stale.impact, command: stale.command ?? row.command, fix: true },
  };
}

function coverageState(s: SetupResponse, o: DeriveOptions): SetupRow {
  const stored = s.coverage.ingested_at;
  const report = (s.coverage.discovered ?? [])[0];
  // With no report on disk there is nothing to add yet: `coverage setup` prints the
  // test command that writes one here, and the `coverage add` line for it.
  const command = report ? `repowise coverage add ${report.path}` : "repowise coverage setup";
  const prompt: SetupPromptRow = {
    repoName: o.repoName,
    title: "Test coverage",
    state: "",
    command,
    verify: "status",
  };
  if (!s.coverage_available) {
    return {
      id: "coverage",
      ...unreadable("repowise coverage status"),
      title: msg("coverage.title"),
      action: null,
      command: "repowise coverage status",
      prompt: { ...prompt, command: "repowise coverage status", state: "repowise could not read the stored coverage or search for reports here." },
    };
  }
  if (stored) {
    return {
      id: "coverage",
      tone: "done",
      status: msg("coverage.statusOn"),
      title: msg("coverage.title"),
      detail: msg("coverage.detailOn", { when: o.relative(stored) }),
      action: report ? { kind: "coverage", path: report.path } : null,
      command,
      prompt: {
        ...prompt,
        state: report
          ? "Coverage is stored for this repository. Refresh it from the newest report."
          : "Coverage is stored for this repository, and no report is on disk to refresh it from. Collect a fresh one.",
      },
    };
  }
  if (report) {
    return {
      id: "coverage",
      tone: "found",
      status: msg("coverage.statusFound"),
      title: msg("coverage.title"),
      detail: msg("coverage.detailFound", { path: report.path, age: report.age_days }),
      action: { kind: "coverage", path: report.path },
      command,
      prompt: { ...prompt, state: `A coverage report was found at ${report.path}, ${report.age_days} days old.` },
    };
  }
  return {
    id: "coverage",
    tone: "off",
    status: msg("coverage.statusOff"),
    title: msg("coverage.title"),
    detail: msg("coverage.detailNone"),
    action: null,
    command,
    prompt: {
      ...prompt,
      state: "No coverage report was found. Run the test suite with coverage (lcov, Cobertura or coverage.py JSON), then add the report it writes.",
    },
  };
}

const REWRITE_WORD = {
  installed: "On",
  not_installed: "Off",
  not_applicable: "Na",
  unknown: "Unknown",
} as const;

function rewriteRow(s: SetupResponse, o: DeriveOptions): SetupRow {
  const state = s.rewrite_hook.state;
  const on = state === "installed";
  // Offered once usage unlocks it; before that it is a quiet optional row.
  const suggested = !on && setupStep(s, "distill_suggested") !== null;
  return {
    id: "rewrite",
    anchors: ["distill_suggested"],
    tone: on ? "done" : suggested ? "found" : "off",
    status: msg(suggested ? "rewrite.statusSuggested" : `rewrite.status${REWRITE_WORD[state]}`),
    title: msg("rewrite.title"),
    detail: msg(state === "not_applicable" ? "rewrite.detailNa" : "rewrite.detail"),
    action: { kind: "hook", hook: "rewrite", enabled: on, unavailable: state === "not_applicable" },
    command: "repowise hook rewrite install",
    prompt: {
      repoName: o.repoName,
      title: "Shorter command output",
      state: on
        ? "The distill rewrite hook is installed, so Claude Code reads test, build and git output through distill."
        : "The distill rewrite hook is not installed. With it, Claude Code reads test, build and git output through distill, which keeps errors and drops noise.",
      command: "repowise hook rewrite install",
      verify: "doctor",
    },
  };
}

const EVIDENCE_COMMAND = "repowise evidence setup";


/**
 * The running system: profiles, benchmarks and every stored run from
 * production. Stale when a run is stored but no longer counts (measured at
 * another commit, or the `runtime_stale` step), so it never reads green over
 * data that ranks nothing. Its prompt is the connect-evidence pass, the same
 * one the Production page hands over. The plugin rows sit under it.
 */
function evidenceRow(s: SetupResponse, o: DeriveOptions): SetupRow {
  const step = setupStep(s, "evidence_found");
  const stale = setupStep(s, "runtime_stale");
  const base = {
    id: "evidence",
    anchors: ["evidence_found", "runtime_missing", "runtime_stale", "plugin_suggested"] as ActionRule[],
    title: msg("evidence.title"),
    command: EVIDENCE_COMMAND,
    buildPrompt: () => buildConnectEvidencePrompt(),
    prompt: {
      repoName: o.repoName,
      title: "The running system",
      state: "",
      command: EVIDENCE_COMMAND,
      verify: "status" as const,
    },
  };
  // Only runs measured at another commit need a refresh; a run that ranks
  // nothing at this commit, or waits on the index, is a different fix.
  if (stale || o.evidenceStatus === "stale") {
    return {
      ...base,
      tone: "attention",
      status: msg("evidence.statusStale"),
      detail: stale ? { text: stale.impact } : msg("evidence.detailStale"),
      action: { kind: "prompt" },
      command: stale?.command ?? EVIDENCE_COMMAND,
    };
  }
  if (step) {
    const files = (step.details ?? []).map((d) => d.path);
    return {
      ...base,
      tone: "found",
      status: msg("evidence.statusFound"),
      detail: msg("evidence.detailFound"),
      action: { kind: "prompt" },
      files,
    };
  }
  // A stored run counts once the `runtime_missing` step is gone: while it is open, only
  // test or benchmark runs are stored, and no profile of a real run leads a speed answer.
  if (runningSystemConnected(s, o) && !setupStep(s, "runtime_missing")) {
    return { ...base, tone: "done", status: msg("evidence.statusOn"), detail: msg("evidence.detailOn"), action: null };
  }
  return { ...base, tone: "off", status: msg("evidence.statusOff"), detail: msg("evidence.detailNone"), action: null };
}

/**
 * Runs are stored, or the server counts the running system done (a synced
 * source such as an error tracker ranks no profile, so the status alone
 * would read "no runtime data").
 */
function runningSystemConnected(s: SetupResponse, o: DeriveOptions): boolean {
  if (o.evidenceStatus && o.evidenceStatus !== "no_runtime_data") return true;
  const facts = ladderFacts(s);
  return facts !== null && rungDone(facts, 5) === true;
}

/** `repowise config set-secret <VAR>`: the one step only the person can take. */
const SET_SECRET = /^repowise config set-secret (\S+)$/;

/** Core's steps for a plugin, in core's order, each marked by who takes it. */
function pluginSteps(commands: readonly string[]): PluginStep[] {
  return commands.map((command) => {
    const secret = SET_SECRET.exec(command);
    if (secret) return { kind: "secret", command, key: secret[1]! };
    return { kind: hasPlaceholder(command) ? "fill" : "run", command };
  });
}

/**
 * A plugin step's prompt, from core's ordered steps: the agent runs every step
 * but the secret, in order, asks once for a `<value>`, and waits for the
 * person to set the secret in their own terminal. The Setup row and the page
 * band (Production, Commits) both copy this, so the agent sees the whole list.
 */
export function pluginPrompt(
  repoName: string,
  step: { title: string; impact: string; command?: string | null },
  clis: readonly string[],
): { steps: PluginStep[]; command: string; prompt: SetupPromptRow } {
  // A server that sends only the lead command still gets the same treatment.
  const steps = pluginSteps(clis.length > 0 ? clis : step.command ? [step.command] : []);
  const secret = steps.find((s): s is Extract<PluginStep, { kind: "secret" }> => s.kind === "secret");
  // The secret is the person's to set: the agent runs the other steps and waits for it.
  const agentSteps = steps.filter((s) => s.kind !== "secret").map((s) => s.command);
  const command = agentSteps[0] ?? step.command ?? "repowise plugins";
  const waitLine = secret
    ? ` I set ${secret.key} myself, in my own terminal, so never run that step. Wait until I say it is set before the steps after it.`
    : "";
  return {
    steps,
    command,
    prompt: {
      repoName,
      title: plainTitle(step.title),
      state: `${step.impact} Run the steps below in order, from the repository root. A step with <value> needs a value only I have, so ask me once and never make one up.${waitLine}`,
      command,
      verify: "status",
      items: agentSteps,
    },
  };
}

/**
 * One row per plugin the repo gives a reason for (`plugin_suggested`), by
 * its structured `plugin` id: the catalog's title, payoff and mark from the
 * Setup payload, the reason it was suggested, and every step it has left in
 * its prompt. The row shows those steps in the order they are taken.
 */
function pluginRows(s: SetupResponse, o: DeriveOptions): SetupRow[] {
  const catalog = s.setup?.plugins ?? {};
  return (s.setup?.actions ?? []).flatMap((step) => {
    if (step.rule !== "plugin_suggested" || !step.plugin) return [];
    const item = catalog[step.plugin];
    const title = item?.title ?? plainTitle(step.title);
    const found = whyValue(step, "found");
    const clis = (step.commands ?? []).map((c) => c.cli).filter((c): c is string => Boolean(c));
    const { steps, command, prompt } = pluginPrompt(o.repoName, step, clis);
    return [
      {
        id: `plugin-${step.plugin}`,
        tone: "found",
        status: msg("plugin.status"),
        title: { text: title },
        // The catalog's full sentence; without it, core's short payoff, then its full account.
        detail: { text: item?.unlocks ?? step.payoff ?? step.impact },
        ...(found ? { note: msg("plugin.found", { found }) } : {}),
        action: { kind: "prompt" },
        command,
        ...(item ? { mark: item.mark } : {}),
        ...(steps.length > 0 ? { steps } : {}),
        prompt,
      } satisfies SetupRow,
    ];
  });
}

/**
 * Rows core words in full: the title and impact are its own, the command its
 * step's. `sources_unsynced` (rung 5) and the depth rules a usage threshold
 * unlocks, each from its live step, so it leaves once done.
 */
function stepRow(s: SetupResponse, o: DeriveOptions, rule: ActionRule, id: string): SetupRow | null {
  const step = setupStep(s, rule);
  if (!step) return null;
  const title = plainTitle(step.title);
  const command = step.command ?? "repowise next";
  return {
    id,
    anchors: [rule],
    tone: "found",
    status: msg("depth.statusSuggested"),
    title: { text: title },
    detail: { text: step.impact },
    action: { kind: "prompt" },
    command,
    prompt: { repoName: o.repoName, title, state: step.impact, command, verify: "status" },
  };
}

/** The depth rules, in the order they show. */
const DEPTH_RULES: { rule: ActionRule; id: string }[] = [
  { rule: "always_load_suggested", id: "always-load" },
  { rule: "settings_suggested", id: "settings" },
  { rule: "decisions_unchecked", id: "decisions" },
];

function depthRows(s: SetupResponse, o: DeriveOptions): SetupRow[] {
  return DEPTH_RULES.map(({ rule, id }) => stepRow(s, o, rule, id)).filter((r): r is SetupRow => r !== null);
}

/** A trailing "(run X)" or "(run: X)" in doctor text, with X captured. */
const RUN_HINT = /\s*\(run:?\s+`?([^`)]+?)`?\)\s*\.?\s*$/;

/** Doctor text without a closing "(run X)" that repeats the row's command. */
export function withoutRunHint(detail: string, command: string): string {
  const hint = RUN_HINT.exec(detail);
  if (!hint || hint[1]?.trim() !== command.trim()) return detail;
  return detail.slice(0, hint.index).trimEnd();
}

function checkRow(check: NonNullable<SetupResponse["checks"]>[number], o: DeriveOptions): SetupRow {
  const command = check.fix ?? "repowise doctor --format json";
  const detail = withoutRunHint(check.detail ?? "", command);
  return {
    id: `check-${check.id}`,
    // The whole group is a list of things to fix, so only a failed check is marked.
    tone: check.level === "fail" ? "failed" : "off",
    status: msg(check.level === "fail" ? "check.statusFail" : "check.statusWarn"),
    title: { text: check.name },
    detail: { text: detail },
    action: { kind: "prompt" },
    command,
    prompt: {
      repoName: o.repoName,
      title: check.name,
      state: detail,
      ...(check.fix ? { command: check.fix } : {}),
      verify: "doctor",
      fix: true,
      fromDoctor: true,
    },
  };
}

// -- the view ------------------------------------------------------------------

/** An agent has called; with calls unreadable, one being registered is enough. */
function agentDone(s: SetupResponse): boolean {
  const fact = s.setup?.agent?.state;
  if (fact) return fact === "called";
  if (!s.calls_available) return (s.agents ?? []).some((a) => a.connected);
  return Boolean(s.calls.first_call_at);
}

/** What the ladder count reads, from one repo's Setup payload or a workspace member. */
export interface LadderFacts {
  indexUpToDate: boolean;
  /** Null when neither calls nor agents could be read. */
  agentCalled: boolean | null;
  rungsDone: readonly number[];
  rungsOpen: readonly number[];
}

export interface LadderProgress {
  done: number;
  total: number;
}

/**
 * Whether one rung is done. The map needs a current index as well as no
 * step left; the agent rung is done at the first call (the one meaning of
 * connected); the others follow core's `rungs_done`, less a rung a step has
 * opened again.
 */
export function rungDone(f: LadderFacts, rung: number): boolean | null {
  const open = f.rungsOpen.includes(rung);
  if (rung === 1) return f.indexUpToDate && !open;
  if (rung === 2) return f.agentCalled;
  return f.rungsDone.includes(rung) && !open;
}

/**
 * The one setup count every surface shows (sidebar, Setup, Overview,
 * workspace): rungs done of the ladder's rungs.
 */
export function ladderProgress(f: LadderFacts): LadderProgress {
  return { done: LADDER_RUNGS.filter((r) => rungDone(f, r) === true).length, total: LADDER_RUNGS.length };
}

/** The ladder facts of a repo's Setup payload; null while its steps could not be read. */
export function ladderFacts(s: SetupResponse): LadderFacts | null {
  if (!s.setup) return null;
  return {
    indexUpToDate: s.index.state === "up_to_date",
    agentCalled: !s.calls_available && !s.agents_available && !s.setup.agent ? null : agentDone(s),
    rungsDone: s.setup.rungs_done ?? [],
    // The onboarding step (connect an agent, build the docs) is not a ranked
    // row, so its rung is open while core leads with it.
    rungsOpen: [...(s.setup.rungs_open ?? []), ...(s.setup.onboarding_step ? [s.setup.onboarding_step.rung] : [])],
  };
}

/** Rung 1: the index (or what is wrong with it) and the sync hook that keeps it fresh. */
function mapRows(s: SetupResponse, o: DeriveOptions): SetupRow[] {
  const problems = [
    s.index.state === "behind" ? indexBehindRow(s, o) : null,
    (s.index.parse_error_count ?? 0) > 0 ? indexParseRow(s, o) : null,
  ].filter((r): r is SetupRow => r !== null);
  const index = !problems.length || s.index.state === "incomplete" ? [indexRow(s, o)] : [];
  return [...problems, ...index, syncRow(s, o)];
}

export function deriveSetup(s: SetupResponse, o: DeriveOptions): SetupView {
  const silent = silentAgents(s, o);
  // Distill joins "Suggested from your usage" once usage suggests it; until
  // then it is a quiet row at the end of the depth rung.
  const rewrite = rewriteRow(s, o);
  const suggested = rewrite.tone === "found";
  const unlocked = [...depthRows(s, o), ...(suggested ? [rewrite] : [])];
  const sources = stepRow(s, o, "sources_unsynced", "sources");
  const rows: Record<number, SetupRow[]> = {
    1: mapRows(s, o),
    2: silent.length ? silent.map((a) => agentSilentRow(a, o)) : [agentRow(s, o)],
    3: [modelRow(s, o)],
    4: [coverageRow(s, o)],
    5: [evidenceRow(s, o), ...pluginRows(s, o), ...(sources ? [sources] : [])],
    7: [...unlocked, ...(suggested ? [] : [rewrite])],
  };
  const facts = ladderFacts(s);
  const progress = facts ? ladderProgress(facts) : null;
  return {
    rungs: [...LADDER_RUNGS, 7].map((rung) => ({
      rung,
      key: RUNG_KEYS[rung as keyof typeof RUNG_KEYS],
      done: facts && rung !== 7 ? rungDone(facts, rung) : null,
      rows: rows[rung] ?? [],
    })),
    maintenance: (s.checks ?? [])
      .filter((check) => check.level !== "ok" && !CHECKS_SHOWN_AS_ROWS.has(check.id))
      .map((check) => checkRow(check, o)),
    checksUnreadable: !s.checks_available,
    depth: unlocked,
    progress,
    allDone: progress !== null && progress.done === progress.total,
  };
}

// -- agents & editors ----------------------------------------------------------

/** The file `repowise agents add` writes for an agent, the repo's own first. */
function configFile(agent: SetupAgent): string | null {
  const files = agent.config_files ?? {};
  return (files.project ?? Object.values(files)[0] ?? [])[0] ?? null;
}

function connectedAgentRow(a: SetupAgent, o: DeriveOptions & { callsReadable: boolean }): SetupRow {
  const path = a.registrations?.[0]?.config_path ?? configFile(a) ?? "";
  let detail = a.last_call_at
    ? msg("agents.detailLastCall", { when: o.relative(a.last_call_at), path })
    : msg("agents.detailNoCall", { path });
  if (!o.callsReadable) detail = msg("unreadable.detail", { command: "repowise status" });
  return {
    id: `agent-${a.id}`,
    tone: "done",
    status: msg("agents.statusConnected"),
    title: { text: a.display_name },
    detail,
    action: { kind: "disconnect", agentId: a.id, agentName: a.display_name },
    command: `repowise agents remove --target=${a.id}`,
    prompt: {
      repoName: o.repoName,
      title: `${a.display_name} and repowise`,
      state: `${a.display_name} is connected to repowise through ${path || "its MCP config"}.`,
      command: "repowise status",
      verify: "status",
    },
  };
}

function installedAgentRow(a: SetupAgent, o: DeriveOptions): SetupRow {
  const file = configFile(a);
  return {
    id: `agent-${a.id}`,
    tone: "off",
    status: msg("agents.statusNotConnected"),
    title: { text: a.display_name },
    detail: file ? msg("agents.detailInstalledWrites", { path: file }) : msg("agents.detailInstalled"),
    action: { kind: "connect", agentId: a.id, agentName: a.display_name },
    command: connectCommand(a.id),
    prompt: {
      repoName: o.repoName,
      title: `Connect ${a.display_name}`,
      state: `${a.display_name} is installed but not connected to repowise.`,
      command: connectCommand(a.id),
      verify: "doctor",
    },
  };
}

/**
 * Settings' "Agents & editors": one row per connected or installed agent,
 * then one row naming the agents that are not installed.
 */
export function agentListRows(s: SetupResponse, o: DeriveOptions): SetupRow[] {
  if (!s.agents_available) {
    return [
      {
        id: "agents-unreadable",
        ...unreadable("repowise agents"),
        title: msg("agent.title"),
        action: null,
        command: "repowise agents",
        prompt: {
          repoName: o.repoName,
          title: "Coding agents",
          state: "repowise could not list the coding agents on this machine. `repowise agents` shows why.",
          verify: "doctor",
          fix: true,
        },
      },
    ];
  }
  const agents = s.agents ?? [];
  const withCalls = { ...o, callsReadable: s.calls_available };
  const rows = [
    ...agents.filter((a) => a.connected).map((a) => connectedAgentRow(a, withCalls)),
    ...agents.filter((a) => a.installed && !a.connected).map((a) => installedAgentRow(a, o)),
  ];
  const absent = agents.filter((a) => !a.installed && !a.connected).map((a) => a.display_name);
  if (absent.length) {
    rows.push({
      id: "agents-absent",
      tone: "off",
      status: msg("agents.statusNotInstalled"),
      title: { text: absent.join(", ") },
      detail: msg("agents.detailNotInstalled"),
      action: null,
      command: "repowise agents add",
      prompt: {
        repoName: o.repoName,
        title: "Connect a coding agent",
        state: `These agents are not installed on this machine: ${absent.join(", ")}.`,
        command: "repowise agents add",
        verify: "doctor",
      },
    });
  }
  return rows;
}

/** The agent that called first, for the "You're set up" line. */
export function firstCallerName(s: SetupResponse): string | null {
  return firstCaller(s.agents ?? [])?.display_name ?? null;
}
