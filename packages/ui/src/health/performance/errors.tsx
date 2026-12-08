"use client";

import { useState } from "react";
import type { ErrorGroup, ErrorRun, ErrorsResponse } from "@repowise-dev/types/runtime-evidence";

import { formatDate, formatDateWith, formatNumber } from "../../lib/format";
import { FilePath } from "../../shared/file-path";
import type { AiPromptRequest } from "../ai-prompt-action";
import { AiPromptButton } from "../ai-prompt-button";
import { buildErrorGroupPrompt, errorGroupQuestion, errorRoute } from "../ai-prompts/error-group-prompt";
import { buildConnectEvidencePrompt } from "../ai-prompts/setup-prompt";
import { RowPromptAction } from "../row-prompt-action";
import type { PerformanceViewAdapter } from "./adapter";
import { humanizeToken, symbolSubject } from "./presentation";
import { QUIET_LINK_CLS } from "./queue";

/**
 * Production errors on the Performance tab: each error workload's newest run,
 * then its groups, most users first. A group's events and users are the
 * window's totals; its route, release and the function it was raised in are
 * one sample event's, and the row says so. Nothing here is a message, a user
 * or a request: the store keeps none.
 */

/** Rows the list shows before "Show all". */
export const ERRORS_PREVIEW = 10;
/** Run lines shown before "N more workloads" (a repository may keep up to 20). */
export const RUN_LINES = 3;
/**
 * Tests a group's function lists at most (core's `_MEASURED_TESTS`, the
 * measured row's cap). A list this long may have more, so it reads "3+".
 * Ceiling: a mirrored constant; the upgrade is the server sending a flag.
 */
export const ROW_TESTS_CAP = 3;

/** Why a group names no function, in the words a developer would use. */
const REASONS: Record<string, string> = {
  release_unknown: "release not set",
  release_unreadable: "release not in this clone",
  index_commit_unknown: "index has no commit",
  no_app_frame: "no repo frame on the stack",
  library: "library frame",
  outside_repo: "outside the repository",
  outside_root: "outside the repository",
  generated: "generated code",
  vendored: "vendored code",
  changed_since_release: "changed since this release",
  dirty_file: "file has uncommitted changes",
  no_function: "frame names no function",
  line_mismatch: "line does not match the index",
  not_indexed: "file not indexed",
  no_span: "no indexed function at that line",
  ambiguous: "several functions fit",
  unknown: "unknown",
};

/** The reasons fixed by setting the SDK's release to the deployed commit. */
const RELEASE_REASONS = new Set(["release_unknown", "release_unreadable"]);

/** Every word the section shows, English by default; a host passes its translation. */
export interface ErrorsCopy {
  title: string;
  lede: string;
  /** A stored run whose window recorded no error. */
  noErrors: string;
  /** Under the list when a group names no function for want of a release. */
  releaseNote: string;
  unhandled: string;
  raisedIn: string;
  noFunction: string;
  releaseNotSet: string;
  sampleAt: (sha: string) => string;
  handler: string;
  onStack: (count: number) => string;
  events: (count: number) => string;
  users: (count: number) => string;
  /** "41 groups, 33 placed on a function". */
  groups: (groups: number, placed: number) => string;
  window: (start: string, end: string) => string;
  /** `capped`: the list is at its cap, so there may be more. */
  tests: (count: number, capped: boolean) => string;
  testsNone: string;
  testsUnknown: string;
  showing: (shown: number, total: number) => string;
  showAll: (count: number) => string;
  /** The control that lists the run lines past the first few. */
  moreRuns: (count: number) => string;
  /** Plain words per `raised_reason` token; a token not listed is humanized. */
  reasons: Record<string, string>;
  /** The line shown, with no error run stored, when the code reports to an error tracker. */
  connect: (tracker: string) => string;
  /** Its prompt button. */
  connectButton: string;
}

const plural = (n: number, word: string) => `${formatNumber(n)} ${word}${n === 1 ? "" : "s"}`;

export const ERRORS_COPY: ErrorsCopy = {
  title: "Production errors",
  lede:
    "Each error tracker workload's newest window, most users first. Events and users are the " +
    "window's totals; the route, the release and the function it was raised in come from one " +
    "sample event. These rows do not reorder the queue.",
  noErrors: "No errors recorded in this window.",
  releaseNote:
    "Some groups name no function because their sample has no readable release: set the error " +
    "SDK's release to the deployed commit SHA.",
  unhandled: "unhandled",
  raisedIn: "raised in",
  noFunction: "no function named:",
  releaseNotSet: "release not set",
  sampleAt: (sha) => `sample at ${sha}`,
  handler: "handler",
  onStack: (n) => `${formatNumber(n)} more on the stack`,
  events: (n) => plural(n, "event"),
  users: (n) => plural(n, "user"),
  groups: (groups, placed) => `${plural(groups, "group")}, ${formatNumber(placed)} placed on a function`,
  window: (start, end) => `${start} to ${end}`,
  tests: (n, capped) => (capped ? `${formatNumber(n)}+ tests` : plural(n, "test")),
  testsNone: "no tests found",
  testsUnknown: "tests unknown",
  showing: (shown, total) => `Showing ${formatNumber(shown)} of ${plural(total, "group")}.`,
  showAll: (n) => `Show all ${formatNumber(n)}`,
  moreRuns: (n) => `${plural(n, "more workload")}`,
  reasons: REASONS,
  connect: (tracker) =>
    `The code reports errors to ${tracker}, and no production error is stored. Connected, ` +
    "each error group names the function it was raised in.",
  connectButton: "Copy prompt for your agent",
};

const sha7 = (sha: string) => sha.slice(0, 7);

/** Why *group* names no function, in plain words; null when it names one. */
export function unplacedText(group: ErrorGroup, copy: ErrorsCopy = ERRORS_COPY): string | null {
  if (group.raised_in) return null;
  const token = group.raised_reason;
  if (!token) return null;
  return copy.reasons[token] ?? REASONS[token] ?? humanizeToken(token).toLowerCase();
}

/** "3 tests", "3+ tests" at the cap, "no tests found", "tests unknown"; null without a function. */
export function errorTestsText(group: ErrorGroup, copy: ErrorsCopy = ERRORS_COPY): string | null {
  if (!group.raised_in) return null;
  const tests = group.tests;
  if (tests == null) return copy.testsUnknown;
  if (tests.length === 0) return copy.testsNone;
  return copy.tests(tests.length, tests.length >= ROW_TESTS_CAP);
}

/** "Dec 5 to Dec 6, 2026" for the run's window; null when either end is missing. */
function windowText(run: ErrorRun, copy: ErrorsCopy): string | null {
  const { start, end } = run.window;
  if (!start || !end) return null;
  // A window inside one day names the day once.
  if (formatDate(start) === formatDate(end)) return formatDate(end);
  return copy.window(formatDateWith(start, { month: "short", day: "numeric" }), formatDate(end));
}

/** "sentry:acme/api · production · Dec 5 to Dec 6, 2026 · 41 groups, 33 placed on a function". */
export function errorRunLine(run: ErrorRun, copy: ErrorsCopy = ERRORS_COPY): string {
  return [run.workload, run.environment, windowText(run, copy), copy.groups(run.groups, run.placed)]
    .filter(Boolean)
    .join(" · ");
}

/** "sample at 1a2b3c4"; "release not set" unless the reason already says so. */
function sampleText(group: ErrorGroup, copy: ErrorsCopy): string | null {
  if (group.sample_commit) return copy.sampleAt(sha7(group.sample_commit));
  return group.raised_reason === "release_unknown" ? null : copy.releaseNotSet;
}

/**
 * The run a row belongs to, when several are listed: its workload, with its
 * environment when another listed run shares the workload (the store keeps
 * one run per workload and environment).
 */
function runLabel(run: ErrorRun, shared: Set<string>): string {
  return shared.has(run.workload) ? `${run.workload} (${run.environment})` : run.workload;
}

/** The row's machine facts: sample release, tests, handler, the rest of the stack, workload. */
function rowFacts(
  group: ErrorGroup,
  run: ErrorRun | undefined,
  several: Set<string> | null,
  copy: ErrorsCopy,
) {
  return [
    group.handled === false ? copy.unhandled : null,
    sampleText(group, copy),
    errorTestsText(group, copy),
    group.handler && group.handler !== group.raised_in
      ? `${copy.handler} ${symbolSubject(group.handler)}`
      : null,
    group.on_stack.length > 0 ? copy.onStack(group.on_stack.length) : null,
    several && run ? runLabel(run, several) : null,
  ].filter((part): part is string => part != null);
}

function RaisedIn({
  group,
  adapter,
  copy,
}: {
  group: ErrorGroup;
  adapter: PerformanceViewAdapter;
  copy: ErrorsCopy;
}) {
  const raised = group.raised_in;
  if (!raised) {
    const why = unplacedText(group, copy);
    return (
      <p className="mt-1 text-xs text-[var(--color-text-tertiary)]">
        {copy.noFunction} {why ?? copy.reasons.unknown}
      </p>
    );
  }
  const file = raised.split("::")[0] ?? raised;
  const href = adapter.symbolHref?.(raised) ?? adapter.fileHref(file);
  return (
    <p className="mt-1 flex min-w-0 flex-wrap items-baseline gap-x-1.5 text-xs text-[var(--color-text-tertiary)]">
      <span>{copy.raisedIn}</span>
      <a href={href} className={`font-mono text-[var(--color-text-primary)] ${QUIET_LINK_CLS}`}>
        {symbolSubject(raised)}
      </a>
      <span className="flex min-w-0 font-mono">
        <FilePath
          path={group.raised_line ? `${file}:${group.raised_line}` : file}
          fold
          className="text-xs"
        />
      </span>
    </p>
  );
}

function ErrorRowItem({
  group,
  run,
  several,
  adapter,
  copy,
  onPrompt,
}: {
  group: ErrorGroup;
  run: ErrorRun | undefined;
  /**
   * More than one run is listed, so the row names its run: the workloads
   * listed more than once (once per environment). Null for a single run.
   */
  several: Set<string> | null;
  adapter: PerformanceViewAdapter;
  copy: ErrorsCopy;
  onPrompt: () => void;
}) {
  const route = errorRoute(group);
  const facts = rowFacts(group, run, several, copy);
  return (
    <li className="group/row grid grid-cols-[minmax(0,1fr)] gap-x-3 gap-y-2 px-1 py-3.5 hover:bg-[var(--color-bg-elevated)] lg:grid-cols-[minmax(0,1fr)_160px_auto] lg:items-start">
      <div className="min-w-0">
        <p className="font-mono text-[13px] font-medium text-[var(--color-text-primary)] [overflow-wrap:anywhere]">
          {group.type}
        </p>
        {route ? (
          <p className="mt-0.5 font-mono text-xs text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">
            {route}
          </p>
        ) : null}
        <RaisedIn group={group} adapter={adapter} copy={copy} />
        <p className="mt-1.5 flex flex-wrap gap-x-1.5 gap-y-0.5 font-mono text-[11px] tabular-nums text-[var(--color-text-tertiary)]">
          {facts.map((part, i) => (
            <span key={i} className="inline-flex min-w-0 gap-x-1.5 [overflow-wrap:anywhere]">
              {i > 0 ? <span aria-hidden="true">·</span> : null}
              {part}
            </span>
          ))}
        </p>
      </div>
      <div className="min-w-0 lg:text-right">
        <span className="font-mono text-[13px] font-medium tabular-nums text-[var(--color-text-primary)]">
          {copy.events(group.count)}
        </span>
        {group.users != null ? (
          <span className="block font-mono text-[11px] tabular-nums text-[var(--color-text-tertiary)]">
            {copy.users(group.users)}
          </span>
        ) : null}
      </div>
      <div className="flex items-center lg:justify-end">
        <RowPromptAction onClick={onPrompt} subject={route ?? group.type} />
      </div>
    </li>
  );
}

/**
 * Null for a single run; else the workloads listed more than once (once per
 * environment), so a row names its environment too.
 */
function sharedWorkloads(runs: ErrorRun[]): Set<string> | null {
  if (runs.length < 2) return null;
  const seen = new Set<string>();
  const shared = new Set<string>();
  for (const r of runs) (seen.has(r.workload) ? shared : seen).add(r.workload);
  return shared;
}

/** Whether a listed group names no function for want of a readable release. */
const wantsRelease = (groups: ErrorGroup[]) =>
  groups.some((g) => !g.raised_in && RELEASE_REASONS.has(g.raised_reason ?? ""));

/** One group handed to the agent: the question, its file, and the prompt. */
function errorPromptRequest(group: ErrorGroup, run: ErrorRun | undefined, copy: ErrorsCopy): AiPromptRequest {
  return {
    title: "Prompt for your agent",
    description: errorGroupQuestion(group, run).replaceAll("`", ""),
    filePath: group.raised_in ? (group.raised_in.split("::")[0] ?? null) : null,
    getPrompt: (flavor) =>
      buildErrorGroupPrompt({ group, run, reason: unplacedText(group, copy), flavor }),
  };
}

/** Each newest run's line: its workload, environment, window and how many groups place a function. */
function RunLines({ runs, copy }: { runs: ErrorRun[]; copy: ErrorsCopy }) {
  const [all, setAll] = useState(false);
  const shown = all ? runs : runs.slice(0, RUN_LINES);
  const line = "font-mono text-xs text-[var(--color-text-secondary)] [overflow-wrap:anywhere]";
  return (
    <div className="mb-1.5 space-y-0.5">
      {shown.map((run) => (
        <p key={run.run_id} className={line}>
          {errorRunLine(run, copy)}
        </p>
      ))}
      {runs.length > shown.length ? (
        <button type="button" onClick={() => setAll(true)} className={`text-xs ${QUIET_LINK_CLS}`}>
          {copy.moreRuns(runs.length - shown.length)}
        </button>
      ) : null}
    </div>
  );
}

/** What the list leaves out, "Show all" past the preview, and the release note. */
function ErrorsFooter({
  caption,
  showAll,
  releaseNote,
}: {
  caption: string | null;
  showAll: { label: string; onClick: () => void } | null;
  releaseNote: string | null;
}) {
  if (!caption && !releaseNote) return null;
  return (
    <p className="mt-2.5 text-xs text-[var(--color-text-tertiary)]">
      {caption}{" "}
      {showAll ? (
        <button type="button" onClick={showAll.onClick} className={QUIET_LINK_CLS}>
          {showAll.label}
        </button>
      ) : null}
      {releaseNote ? <span className="mt-1 block">{releaseNote}</span> : null}
    </p>
  );
}

/** One quiet line and the connect-evidence prompt, for a tracker with no error run stored. */
function ErrorsConnectLine({
  tracker,
  copy,
  prompt,
}: {
  tracker: string;
  copy: ErrorsCopy;
  prompt: () => string;
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-5 gap-y-2">
      <p className="max-w-[70ch] text-xs text-[var(--color-text-secondary)]">{copy.connect(tracker)}</p>
      <AiPromptButton label={copy.connectButton} copyText={() => prompt()} />
    </div>
  );
}

/**
 * The Errors section: each newest run's line, then one list of groups across
 * them in the server's order (most users, then most events), with "Show all"
 * past the preview. Without a stored error run it renders nothing, or one
 * line asking to connect the *tracker* the code reports to, when the host
 * names one.
 */
export function ErrorsGroup({
  errors,
  adapter,
  onPrompt,
  copy = ERRORS_COPY,
  tracker = null,
  connectPrompt = buildConnectEvidencePrompt,
}: {
  errors: ErrorsResponse | null;
  adapter: PerformanceViewAdapter;
  onPrompt: (request: AiPromptRequest) => void;
  copy?: ErrorsCopy | undefined;
  /** The error tracker the code reports to with no error run stored (a setup step's). */
  tracker?: string | null | undefined;
  /** The connect-evidence prompt its line copies; omitted, `repowise evidence setup`'s. */
  connectPrompt?: (() => string) | undefined;
}) {
  const [all, setAll] = useState(false);
  if (!errors || errors.runs.length === 0) {
    return tracker ? <ErrorsConnectLine tracker={tracker} copy={copy} prompt={connectPrompt} /> : null;
  }
  const runs = new Map(errors.runs.map((r) => [r.run_id, r]));
  const several = sharedWorkloads(errors.runs);
  const listed = errors.groups;
  const shown = all ? listed : listed.slice(0, ERRORS_PREVIEW);
  return (
    <div>
      <h3 className="text-lg font-semibold text-[var(--color-text-primary)]">{copy.title}</h3>
      <p className="mb-3 mt-1 max-w-[70ch] text-xs text-[var(--color-text-secondary)]">{copy.lede}</p>
      <RunLines runs={errors.runs} copy={copy} />
      {listed.length === 0 ? (
        <p className="text-xs text-[var(--color-text-tertiary)]">{copy.noErrors}</p>
      ) : (
        <>
          <ul
            aria-label={copy.title}
            className="divide-y divide-[var(--color-border-default)] border-y border-[var(--color-border-default)]"
          >
            {shown.map((group) => (
              <ErrorRowItem
                key={`${group.run_id}:${group.group_key}`}
                group={group}
                run={runs.get(group.run_id)}
                several={several}
                adapter={adapter}
                copy={copy}
                onPrompt={() => onPrompt(errorPromptRequest(group, runs.get(group.run_id), copy))}
              />
            ))}
          </ul>
          <ErrorsFooter
            caption={errors.total > shown.length ? copy.showing(shown.length, errors.total) : null}
            showAll={
              listed.length > shown.length
                ? { label: copy.showAll(listed.length), onClick: () => setAll(true) }
                : null
            }
            releaseNote={wantsRelease(listed) ? copy.releaseNote : null}
          />
        </>
      )}
    </div>
  );
}
