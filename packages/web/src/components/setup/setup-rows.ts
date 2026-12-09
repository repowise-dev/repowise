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
  type AiPromptFlavor,
  type SetupPromptRow,
} from "@repowise-dev/ui/health/ai-prompt-builder";
import type { ActionRule } from "@repowise-dev/types/actions";
import type { NextAction, SetupAgent } from "@repowise-dev/types/generated/http";
import type { SetupResponse } from "@/lib/api/setup";

export type SetupMsg =
  | { key: string; values?: Record<string, string | number> }
  | { text: string };

export type SetupTone = "done" | "waiting" | "attention" | "off" | "found" | "model";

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
  buildPrompt?: (flavor?: AiPromptFlavor) => string;
}

export interface SetupView {
  attention: SetupRow[];
  /** Doctor could not run, so an empty "Needs attention" proves nothing. */
  checksUnreadable: boolean;
  essentials: SetupRow[];
  optional: SetupRow[];
  /** Rows usage has unlocked (Claude Code calls, synced commits). */
  depth: SetupRow[];
  /** Index up to date, an agent has called, sync on. */
  doneCount: number;
  allDone: boolean;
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
   * Whether runtime evidence is stored; null or absent when it could not be
   * read. Feeds the performance evidence row.
   */
  evidenceConnected?: boolean | null;
}

export const ESSENTIALS_TOTAL = 3;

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
 * The indexed commit was rebased or reset away: plain `update` has no base to
 * diff from and refuses, so name a commit the index covers with `--since`, as
 * doctor's `index-freshness` row does.
 */
function indexMissingRow(s: SetupResponse, o: DeriveOptions): SetupRow {
  const indexed = shortSha(s.index.indexed_commit);
  const command = "repowise update --since <ref>";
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
      state: `The index is at commit ${indexed}, which is no longer in this repository's history (a rebase or reset), so a plain update has no base to diff from. Pick the newest commit the index still covers and pass it with --since.`,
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

function agentRow(s: SetupResponse, o: DeriveOptions): SetupRow {
  const agents = s.agents ?? [];
  const connected = agents.filter((a) => a.connected);
  const offer = agents.find((a) => a.installed && !a.connected) ?? null;
  const connectAction: SetupAction | null = offer
    ? { kind: "connect", agentId: offer.id, agentName: offer.display_name }
    : null;
  const base = { id: "agent", title: msg("agent.title"), command: connectCommand(offer?.id ?? null) };
  const prompt = (state: string, fix = false): SetupPromptRow => ({
    repoName: o.repoName,
    title: "Coding agent",
    state,
    command: base.command,
    verify: "doctor",
    fix,
  });

  if (!s.agents_available) {
    return {
      ...base,
      ...unreadable("repowise agents"),
      action: null,
      prompt: prompt("repowise could not list the coding agents on this machine.", true),
    };
  }
  if (!s.calls_available && connected.length) {
    // Calls unreadable: a registered agent is not counted as failing.
    return {
      ...base,
      command: "repowise status",
      tone: "done",
      status: msg("agent.statusConnected"),
      detail: msg("unreadable.detail", { command: "repowise status" }),
      action: null,
      prompt: { ...prompt("An agent is registered; its calls could not be read here."), command: "repowise status", verify: "status" },
    };
  }
  if (s.calls.first_call_at) {
    const caller = firstCaller(agents);
    const when = o.relative(s.calls.first_call_at);
    return {
      ...base,
      command: "repowise status",
      tone: "done",
      status: msg("agent.statusConnected"),
      detail: caller
        ? msg("agent.detailCalled", { agent: caller.display_name, when })
        : msg("agent.detailCalledAnon", { when }),
      action: null,
      prompt: { ...prompt("An agent has called this repository's index."), command: "repowise status", verify: "status" },
    };
  }
  if (connected.length) {
    const names = connected.map((a) => a.display_name).join(", ");
    return {
      ...base,
      tone: "waiting",
      status: msg("agent.statusWaiting"),
      detail: offer
        ? msg("agent.detailWaitingOther", { agents: names, count: connected.length, other: offer.display_name })
        : msg("agent.detailWaiting", { agents: names, count: connected.length }),
      ...coreToolsNote(offer ? [...connected, offer] : connected),
      action: connectAction,
      prompt: prompt(`${names} is registered and has not called the index yet.`),
    };
  }
  let detail = msg("agent.detailNone");
  if (offer) detail = msg("agent.detailInstalled", { agent: offer.display_name });
  return {
    ...base,
    tone: "off",
    status: msg("agent.statusOff"),
    detail,
    ...coreToolsNote(offer ? [offer] : []),
    action: connectAction,
    prompt: prompt(
      offer
        ? `${offer.display_name} is installed but not connected to repowise.`
        : "No coding agent is connected to repowise.",
    ),
  };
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
  return {
    id: "model",
    anchors: ["docs_model_ready"],
    tone: "model",
    status,
    title: msg("model.title"),
    detail: readyAsDetail ? readyLine : detail,
    ...(readyLine && !readyAsDetail ? { note: readyLine } : {}),
    action: { kind: "model", hasModel: llm },
    command: "repowise generate",
    prompt: {
      repoName: o.repoName,
      title: "A model for docs, chat and answers",
      state: modelPromptState(s, llm),
      command: "repowise generate",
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
  return { ...coverageState(s, o), anchors: ["coverage_found"] };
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
 * Profiles and benchmark results. Found when the `evidence_found` step names
 * files on disk; on once a run is stored. Its prompt is the connect-evidence
 * pass, the same one the Performance page hands over.
 */
function evidenceRow(s: SetupResponse, o: DeriveOptions): SetupRow {
  const step = setupStep(s, "evidence_found");
  const base = {
    id: "evidence",
    anchors: ["evidence_found", "runtime_missing"] as ActionRule[],
    title: msg("evidence.title"),
    command: EVIDENCE_COMMAND,
    buildPrompt: (flavor?: AiPromptFlavor) => buildConnectEvidencePrompt(flavor),
    prompt: {
      repoName: o.repoName,
      title: "Performance evidence",
      state: "",
      command: EVIDENCE_COMMAND,
      verify: "status" as const,
    },
  };
  if (step) {
    // A step with no files is the error tracker the code reports to; core's impact says which.
    const files = (step.details ?? []).map((d) => d.path);
    return {
      ...base,
      tone: "found",
      status: msg("evidence.statusFound"),
      detail: files.length ? msg("evidence.detailFound") : { text: step.impact },
      action: { kind: "prompt" },
      files,
    };
  }
  // A stored run counts once the `runtime_missing` step is gone: while it is open, only
  // test or benchmark runs are stored, and no profile of a real run leads a speed answer.
  if (o.evidenceConnected && !setupStep(s, "runtime_missing")) {
    return { ...base, tone: "done", status: msg("evidence.statusOn"), detail: msg("evidence.detailOn"), action: null };
  }
  return { ...base, tone: "off", status: msg("evidence.statusOff"), detail: msg("evidence.detailNone"), action: null };
}

/** The depth rules a usage threshold unlocks, in the order they show. */
const DEPTH_RULES: { rule: ActionRule; id: string }[] = [
  { rule: "always_load_suggested", id: "always-load" },
  { rule: "settings_suggested", id: "settings" },
];

/**
 * Rows usage has unlocked: loading the read tools up front and the settings
 * that fit this repo. Each comes from its live setup step, so it leaves once
 * done; the title and impact are core's words.
 */
function depthRows(s: SetupResponse, o: DeriveOptions): SetupRow[] {
  return DEPTH_RULES.flatMap(({ rule, id }) => {
    const step = setupStep(s, rule);
    if (!step) return [];
    const title = plainTitle(step.title);
    const command = step.command ?? "repowise next";
    return [
      {
        id,
        anchors: [rule],
        tone: "found",
        status: msg("depth.statusSuggested"),
        title: { text: title },
        detail: { text: step.impact },
        action: { kind: "prompt" },
        command,
        prompt: { repoName: o.repoName, title, state: step.impact, command, verify: "status" },
      } satisfies SetupRow,
    ];
  });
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
    tone: "attention",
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
  if (!s.calls_available) return (s.agents ?? []).some((a) => a.connected);
  return Boolean(s.calls.first_call_at);
}

/**
 * Where this repo stands on the setup ladder (index, agent, sync, docs, ...)
 * for Overview, which offers the two essentials in its next-step card and the
 * optional docs step on the documentation figure: whether the agent rung is
 * done (null when neither calls nor agents could be read), whether an agent
 * is connected but has not called yet (the step then asks for a restart and
 * a question, as core's `onboarding_step` words it), whether sync is open
 * (the `sync_hook_missing` row, or the hook read as off), and whether the
 * `docs_model_ready` row is open.
 *
 * Mirrors core's `onboarding_step` from the Setup rows rather than reading
 * it. Upgrade path (0.64): serve `onboarding_step` in the Setup payload and
 * read the step from there, so this copy of the ladder's order goes.
 */
export function ladderPosition(s: SetupResponse): {
  agentDone: boolean | null;
  agentWaiting: boolean;
  syncOpen: boolean;
  docsOpen: boolean;
} {
  const open = new Set((s.setup?.actions ?? []).map((a) => a.rule));
  const done = !s.calls_available && !s.agents_available ? null : agentDone(s);
  return {
    agentDone: done,
    agentWaiting: done === false && (s.agents ?? []).some((a) => a.connected),
    syncOpen: open.has("sync_hook_missing") || s.sync.installed === false,
    docsOpen: open.has("docs_model_ready"),
  };
}

export function deriveSetup(s: SetupResponse, o: DeriveOptions): SetupView {
  const attention: SetupRow[] = [];
  const essentials: SetupRow[] = [];

  // An essential with a problem moves up into "Needs attention".
  const indexProblems = [
    s.index.state === "behind" ? indexBehindRow(s, o) : null,
    (s.index.parse_error_count ?? 0) > 0 ? indexParseRow(s, o) : null,
  ].filter((r): r is SetupRow => r !== null);
  attention.push(...indexProblems);
  if (!indexProblems.length || s.index.state === "incomplete") essentials.push(indexRow(s, o));

  const silent = silentAgents(s, o);
  if (silent.length) attention.push(...silent.map((a) => agentSilentRow(a, o)));
  else essentials.push(agentRow(s, o));

  essentials.push(syncRow(s, o));

  for (const check of s.checks ?? []) {
    if (check.level !== "ok" && !CHECKS_SHOWN_AS_ROWS.has(check.id)) {
      attention.push(checkRow(check, o));
    }
  }

  const done = [
    s.index.state === "up_to_date",
    agentDone(s),
    s.sync.installed === true,
  ].filter(Boolean).length;

  // Distill joins "Suggested from your usage" once usage suggests it, as on
  // Agents & editors; until then it is a quiet optional row.
  const rewrite = rewriteRow(s, o);
  const suggested = rewrite.tone === "found";
  return {
    attention,
    checksUnreadable: !s.checks_available,
    essentials,
    optional: [modelRow(s, o), coverageRow(s, o), evidenceRow(s, o), ...(suggested ? [] : [rewrite])],
    depth: [...depthRows(s, o), ...(suggested ? [rewrite] : [])],
    doneCount: done,
    allDone: done === ESSENTIALS_TOTAL,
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
