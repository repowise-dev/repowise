"use client";

import { useState } from "react";
import type {
  BenchmarkRow,
  BenchmarkRun,
  EvidenceRunSummary,
  MeasuredRow,
  MeasuredRun,
  RouteRow,
  RouteRun,
  StatementRow,
  StatementRun,
} from "@repowise-dev/types/runtime-evidence";

import { formatNumber, formatPercent, formatRelativeTimeOrNull } from "../../lib/format";
import { CollapsibleSection } from "../../shared/collapsible-section";
import { FilePath } from "../../shared/file-path";
import { Segmented } from "../../shared/segmented";
import { Sparkline } from "../sparkline";
import { StatRibbon, type RibbonStat } from "../../stats/stat-ribbon";
import { Skeleton } from "../../ui/skeleton";
import type { AiPromptRequest } from "../ai-prompt-action";
import { buildMeasuredFunctionsPrompt } from "../ai-prompts/measured-functions-prompt";
import { PromptForRowsButton, RowPromptAction } from "../row-prompt-action";
import { MICRO } from "../tokens";
import type { PerformanceViewAdapter } from "./adapter";
import {
  closureText,
  constructedClass,
  databaseText,
  intervalText,
  perOpText,
  plural,
  rankedCost,
  rowLocation,
  rowSubject,
  shareText,
  testsText,
  verdictText,
  workloadClassLabel,
} from "./measured-format";
import { humanizeToken, symbolSubject } from "./presentation";
import { QUIET_LINK_CLS } from "./queue";
import {
  MEASURED_MAX,
  MEASURED_PREVIEW,
  useMeasuredRows,
  type RuntimeEvidenceView,
} from "./runtime";
import { RuntimeEvidenceNotices, noticesFor } from "./runtime-states";
import type { StepAsks } from "./states";
import {
  overviewRun,
  RunOverview,
  SplitBar,
  WindowClaim,
  type LowSignalPromptBuilder,
} from "./run-overview";
import {
  changeMark,
  changeText,
  commitPosition,
  POSITION_TAG,
  runHistory,
  runSeconds,
  runShares,
  secondsText,
  skippedText,
  truncatedCount,
  type RunHistory,
} from "./run-signal";
import { ErrorsGroup, type ErrorsCopy } from "./errors";
import { EvidenceWordTag } from "./tags";
import { TestsGroup } from "./test-costs";

/**
 * What stored profile runs measured, on the Performance tab: the run's status
 * strip, its ranked production functions, the unit-test runs apart, and every
 * stored run. A function with no row has no evidence, which is not the same
 * as cheap, so nothing here reads a missing value as zero.
 */

const sha7 = (sha: string | null) => (sha ? sha.slice(0, 7) : null);

/** Where the run spent its time: repo code, libraries, waits and the rest. Null without the split. */
export function RunSplit({ run }: { run: MeasuredRun | null }) {
  const shares = run ? runShares(run) : null;
  if (!run || !shares) return null;
  return (
    <div className="max-w-xs">
      <SplitBar shares={shares} legend label={`Where the ${run.workload_name} run spent its time`} />
    </div>
  );
}

/** The split for a lede's figure footer: null without a run that has one. */
export function runSplitFooter(run: MeasuredRun | null): React.ReactNode {
  return run?.repo_self_share != null ? <RunSplit run={run} /> : null;
}

/** The lede's sentence for the run: how much of it repo code can move. */
export function RunSplitSentence({ run }: { run: MeasuredRun | null }) {
  if (!run) return null;
  if (run.repo_self_share == null) return <ChangedSince run={run} />;
  return (
    <p className="mt-2.5">
      Repo code explains{" "}
      <strong className="font-semibold tabular-nums text-[var(--color-text-primary)]">
        {shareText(run.repo_self_share)}
        {run.samples != null ? ` of ${formatNumber(run.samples)} samples` : ""}
      </strong>{" "}
      in <code className="font-mono text-[0.9em]">{run.workload_name}</code>. The rest is libraries,
      waits and time outside indexed code; a fix in repo code moves that share and the library calls
      it makes.
      {run.note ? <span className="mt-1.5 block">{sentence(run.note)}</span> : null}
      <ChangedSince run={run} />
    </p>
  );
}

/** The function that holds the run's time through a shared helper: where to start. */
function CoveringLine({ run }: { run: MeasuredRun }) {
  if (!run.covering?.length) return null;
  return (
    <>
      {run.covering.map((c) => (
        <p key={c.symbol_id} className="mt-2 text-[var(--color-text-secondary)]">
          Start at <code className="font-mono text-[0.9em]">{symbolSubject(c.symbol_id)}</code>: it{" "}
          {c.reason}.
        </p>
      ))}
    </>
  );
}

/** The functions a run measured whose code changed since: no longer ranked. */
function ChangedSince({ run }: { run: MeasuredRun }) {
  if (!run.changed_since?.length) return null;
  return (
    <span className="mt-1.5 block">
      Changed since this run, so not ranked:{" "}
      {run.changed_since.map((c, i) => (
        <span key={c.symbol_id}>
          {i > 0 ? ", " : ""}
          <code className="font-mono text-[0.9em]">{symbolSubject(c.symbol_id)}</code> (
          {shareText(c.share)})
        </span>
      ))}
      . Run the workload again to measure them.
    </span>
  );
}

/** A run note as a sentence: capitalized, with a full stop. */
function sentence(text: string): string {
  const body = text.charAt(0).toUpperCase() + text.slice(1);
  return body.endsWith(".") ? body : `${body}.`;
}

function commitSub(run: MeasuredRun, summary: EvidenceRunSummary | undefined): string | undefined {
  const at = sha7(run.commit);
  if (!at) return undefined;
  if (summary?.freshness === "current") return `at ${at}, the indexed commit`;
  if (summary?.freshness === "stale") return `at ${at}, not the indexed commit`;
  return `at ${at}`;
}

function stripStats(run: MeasuredRun, runs: EvidenceRunSummary[] | undefined): RibbonStat[] {
  const summary = runs?.find((r) => r.run_id === run.run_id);
  const kinds = Array.from(new Set((runs ?? []).map((r) => humanizeToken(r.kind).toLowerCase())));
  return [
    {
      label: "Workload",
      value: run.workload_name,
      sub: [workloadClassLabel(run.workload_class), summary?.tool].filter(Boolean).join(" · "),
    },
    {
      label: "Repo code explains",
      value: run.repo_self_share != null ? shareText(run.repo_self_share) : "",
      sub: run.samples != null ? `of ${formatNumber(run.samples)} samples` : undefined,
    },
    {
      label: "Measured",
      value: formatRelativeTimeOrNull(run.measured_at, ""),
      sub: commitSub(run, summary),
    },
    {
      label: "Runs stored",
      value: runs ? plural(runs.length, "run") : "",
      sub: kinds.join(", ") || undefined,
    },
  ];
}

/** The meter: the share against one scale for the whole list, with its interval. */
function ShareMeter({
  row,
  scale,
}: {
  row: Pick<MeasuredRow, "share" | "share_low" | "share_high">;
  scale: number;
}) {
  if (row.share == null || scale <= 0) return null;
  const pct = (v: number) => `${Math.max(0, Math.min(100, (v / scale) * 100))}%`;
  return (
    <div className="relative mt-1.5 h-1 rounded-full bg-[var(--color-bg-inset)]" aria-hidden="true">
      <span
        className="absolute inset-y-0 left-0 rounded-full bg-[var(--color-text-secondary)]"
        style={{ width: pct(row.share) }}
      />
      {row.share_low != null && row.share_high != null ? (
        <span
          className="absolute -inset-y-0.5 border-x border-[var(--color-text-tertiary)]"
          style={{ left: pct(row.share_low), width: pct(row.share_high - row.share_low) }}
        />
      ) : null}
    </div>
  );
}

/** "build, serve construct Foo": the callers that reach a constructor through `Foo(...)`, as CLI and MCP mark them. */
function constructsPart(row: MeasuredRow): string | null {
  const built = constructedClass(row);
  if (!built) return null;
  const by = (row.constructed_by ?? []).map(symbolSubject);
  return `${by.join(", ")} ${by.length > 1 ? "construct" : "constructs"} ${built}`;
}

function RowMeta({ row, run }: { row: MeasuredRow; run: MeasuredRun }) {
  const parts: string[] = [];
  if (row.callers_total != null) parts.push(plural(row.callers_total, "caller"));
  const constructs = constructsPart(row);
  if (constructs) parts.push(constructs);
  if (row.owner) {
    parts.push(
      row.owner.line_pct != null
        ? `${row.owner.name} ${formatPercent(row.owner.line_pct)}`
        : row.owner.name,
    );
  }
  parts.push(testsText(row.tests));
  if (row.freshness === "body_unchanged" && run.commit) {
    parts.push(`body unchanged since ${sha7(run.commit)}`);
  }
  return (
    <p className="mt-1.5 flex flex-wrap gap-x-1.5 gap-y-0.5 font-mono text-[11px] tabular-nums text-[var(--color-text-tertiary)]">
      {parts.map((part, i) => (
        <span key={i} className="inline-flex min-w-0 gap-x-1.5 [overflow-wrap:anywhere]">
          {i > 0 ? <span aria-hidden="true">·</span> : null}
          {part}
        </span>
      ))}
    </p>
  );
}

/** "self with libraries 22.0 s · total 76.9 s" when the run's total is a time, else "total 6.8%". */
function timeText(
  row: MeasuredRow,
  cost: ReturnType<typeof rankedCost>,
  seconds: number | null,
): string | null {
  if (cost.share == null) return null;
  const total =
    row.inclusive != null
      ? `total ${seconds != null ? secondsText(row.inclusive * seconds) : shareText(row.inclusive)}`
      : null;
  const duration = seconds != null ? `${cost.label} ${secondsText(cost.share * seconds)}` : null;
  // No-break spaces inside each part: the narrow figures column wraps between
  // "self with libraries 1.8 s" and "total 1.8 s", never inside one.
  const parts = [duration, total].filter((part): part is string => part != null);
  return parts.map((part) => part.replace(/ /g, " ")).join(" · ") || null;
}

function MeasuredRowItem({
  row,
  run,
  scale,
  seconds,
  href,
  onOpenCause,
  onPrompt,
}: {
  row: MeasuredRow;
  run: MeasuredRun;
  scale: number;
  /** The run's total in seconds, when its unit is a time. */
  seconds: number | null;
  /** Where the location links: the host's symbol page, else its file. */
  href: string;
  onOpenCause?: ((opportunityId: string) => void) | undefined;
  onPrompt: (row: MeasuredRow) => void;
}) {
  const cost = rankedCost(row);
  const time = timeText(row, cost, seconds);
  const name = rowSubject(row);
  const closure = closureText(row);
  const findings = row.on_static_findings ?? [];
  const interval = intervalText(cost.share_low, cost.share_high);
  const verdict = verdictText(row);
  return (
    <li className="group/row grid grid-cols-[28px_minmax(0,1fr)] gap-x-3 gap-y-2 px-1 py-3.5 hover:bg-[var(--color-bg-elevated)] lg:grid-cols-[28px_minmax(0,1fr)_210px_auto] lg:items-start">
      <span className="pt-0.5 text-right font-mono text-xs tabular-nums text-[var(--color-text-tertiary)]">
        {formatNumber(row.rank)}
      </span>
      <div className="min-w-0">
        <p className="font-mono text-[13px] font-medium text-[var(--color-text-primary)] [overflow-wrap:anywhere]">
          {name}
        </p>
        <a href={href} className={`mt-0.5 flex min-w-0 font-mono text-xs ${QUIET_LINK_CLS}`}>
          <FilePath path={rowLocation(row)} fold className="text-xs" />
        </a>
        {closure ? (
          // Before the verdict, as the CLI orders them: "its own code" reads as the closure's.
          <p className="mt-1.5 max-w-[70ch] text-xs text-[var(--color-text-secondary)]">Closure: {closure}</p>
        ) : null}
        {verdict ? (
          <p className="mt-1.5 max-w-[70ch] text-xs text-[var(--color-text-secondary)]">{verdict}</p>
        ) : null}
        {row.database ? (
          <p className="mt-1 max-w-[70ch] text-xs text-[var(--color-text-secondary)]">
            Database: {databaseText(row.database)}
          </p>
        ) : null}
        <RowMeta row={row} run={run} />
        <p className="mt-1.5">
          {findings.length > 0 ? (
            <EvidenceWordTag
              ink
              onClick={onOpenCause ? () => onOpenCause(findings[0]!) : undefined}
              label={findings.length > 1 ? `Open the first of ${findings.length} findings` : undefined}
            >
              {plural(findings.length, "finding")}
            </EvidenceWordTag>
          ) : (
            <EvidenceWordTag>No static finding</EvidenceWordTag>
          )}
        </p>
      </div>
      <div className="col-start-2 min-w-0 lg:col-start-auto">
        {run.ordering_only || cost.share == null ? (
          <span className="font-mono text-xs text-[var(--color-text-tertiary)]">
            rank {formatNumber(row.rank)}
          </span>
        ) : (
          <>
            <span className="font-mono text-[13px] font-medium tabular-nums text-[var(--color-text-primary)]">
              {cost.prefix}
              {shareText(cost.share)}
            </span>{" "}
            <span className="font-mono text-[11px] tabular-nums text-[var(--color-text-tertiary)]">
              {[interval, cost.samples != null ? plural(cost.samples, "sample") : null]
                .filter(Boolean)
                .join(" · ")}
            </span>
            {time ? (
              <span className="block font-mono text-[11px] tabular-nums text-[var(--color-text-tertiary)]">
                {time}
              </span>
            ) : null}
            <ShareMeter row={cost} scale={scale} />
          </>
        )}
      </div>
      <div className="col-start-2 flex items-center lg:col-start-auto lg:justify-end">
        <RowPromptAction onClick={() => onPrompt(row)} subject={name} />
      </div>
    </li>
  );
}

/** The rows' heading and description, with the prompt for the rows shown. */
function RowsHead({
  heading,
  description,
  count,
  onPromptAll,
}: {
  heading: string | null;
  description: string;
  count: number;
  onPromptAll: () => void;
}) {
  return (
    <div className="mb-3 flex flex-wrap items-end justify-between gap-x-6 gap-y-2">
      <div className="min-w-0">
        {heading ? (
          <h3 className="text-lg font-semibold text-[var(--color-text-primary)]">{heading}</h3>
        ) : null}
        <p className="mt-1 max-w-[70ch] text-xs text-[var(--color-text-secondary)]">{description}</p>
      </div>
      <PromptForRowsButton
        count={count}
        label={(n) => (n === 1 ? "Copy prompt for this one" : `Copy prompt for the top ${formatNumber(n)}`)}
        onClick={onPromptAll}
      />
    </div>
  );
}

/** What the list leaves out and how its bars read, as one caption. */
function rowsCaption(run: MeasuredRun, shown: number, total: number): string {
  const outside = run.outside_production ?? 0;
  return [
    total > shown ? `Showing ${formatNumber(shown)} of ${plural(total, "ranked function")}.` : null,
    outside > 0
      ? `${plural(outside, "function")} measured in test and tooling code ${outside === 1 ? "is" : "are"} counted, not listed.`
      : null,
    !run.ordering_only ? "Bars are scaled to the costliest function." : null,
  ]
    .filter(Boolean)
    .join(" ");
}

function RowsFooter({
  caption,
  showAll,
}: {
  caption: string;
  /** "Show all N", when more rows are ranked than shown. */
  showAll: { count: number; onClick: () => void } | null;
}) {
  return (
    <p className="mt-2.5 pl-10 text-xs text-[var(--color-text-tertiary)]">
      {caption}{" "}
      {showAll ? (
        <button type="button" onClick={showAll.onClick} className={QUIET_LINK_CLS}>
          Show all {formatNumber(showAll.count)}
        </button>
      ) : null}
    </p>
  );
}

/** The list while it loads, when it could not be read, or nothing when it is empty. */
function RowsPending({ loading, what = "the ranked functions" }: { loading: boolean; what?: string }) {
  if (loading) {
    return (
      <div className="space-y-px" aria-busy="true">
        {[0, 1, 2].map((i) => (
          <Skeleton key={i} className="h-[72px] rounded-none" />
        ))}
      </div>
    );
  }
  return (
    <p role="status" className="text-sm text-[var(--color-text-tertiary)]">
      Could not read {what}. Reload to try again.
    </p>
  );
}

/**
 * One run's ranked functions with a "Show all" past the preview, under a
 * heading whose action is the agent prompt for the rows shown. Keyed by run
 * at the call site, so picking another workload starts at the preview again.
 */
function MeasuredRows({
  adapter,
  run,
  seconds,
  heading,
  description,
  onOpenCause,
  onPrompt,
}: {
  adapter: PerformanceViewAdapter;
  run: MeasuredRun;
  /** The run's total in seconds, when its unit is a time. */
  seconds: number | null;
  /** The heading, or null where a disclosure already names the rows. */
  heading: string | null;
  description: string;
  onOpenCause?: ((opportunityId: string) => void) | undefined;
  onPrompt: (request: AiPromptRequest) => void;
}) {
  const [all, setAll] = useState(false);
  const { data, error, isLoading } = useMeasuredRows(
    adapter,
    run.run_id,
    all ? MEASURED_MAX : MEASURED_PREVIEW,
  );
  const group = data?.measured ?? data?.measured_in_tests ?? null;
  const rows = group?.rows ?? [];
  const total = group?.total ?? 0;
  // Self intervals and wait shares use the same scale.
  const scale = Math.max(0, ...rows.map((row) => {
    const cost = rankedCost(row);
    return cost.share_high ?? cost.share ?? 0;
  }));
  const promptFor = (subset: MeasuredRow[]): AiPromptRequest => ({
    title: "Prompt for your agent",
    description: `${plural(subset.length, "function")} measured in ${run.workload_name}, in rank order.`,
    filePath: subset.length === 1 ? rowLocation(subset[0]!) : null,
    getPrompt: (flavor) => buildMeasuredFunctionsPrompt({ run, rows: subset, flavor }),
  });
  // An error wins over the rows kept from the last read: a failed "Show all"
  // must not leave the preview looking like the whole list.
  const pending = Boolean(error) || (!data && isLoading);
  if (!pending && rows.length === 0) return null;
  return (
    <div>
      <RowsHead
        heading={heading}
        description={description}
        count={rows.length}
        onPromptAll={() => onPrompt(promptFor(rows))}
      />
      {pending ? (
        <RowsPending loading={isLoading} />
      ) : (
        <>
          <ul
            aria-label={`Measured in ${run.workload_name}`}
            className="divide-y divide-[var(--color-border-default)] border-y border-[var(--color-border-default)]"
          >
            {rows.map((row) => (
              <MeasuredRowItem
                key={`${row.run_id}:${row.symbol_id}`}
                row={row}
                run={run}
                scale={scale}
                seconds={seconds}
                href={adapter.symbolHref?.(row.symbol_id) ?? adapter.fileHref(row.file_path)}
                onOpenCause={onOpenCause}
                onPrompt={(one) => onPrompt(promptFor([one]))}
              />
            ))}
          </ul>
          <RowsFooter
            caption={rowsCaption(run, rows.length, total)}
            showAll={
              total > rows.length && !all
                ? { count: Math.min(total, MEASURED_MAX), onClick: () => setAll(true) }
                : null
            }
          />
        </>
      )}
    </div>
  );
}

/** One benchmark: its name, the production function it measures when known, its figures per operation. */
function BenchmarkRowItem({ row, adapter }: { row: BenchmarkRow; adapter: PerformanceViewAdapter }) {
  const figures = perOpText(row);
  const measures = row.measures;
  return (
    <li className="grid grid-cols-[minmax(0,1fr)] gap-x-3 gap-y-1 px-1 py-3 hover:bg-[var(--color-bg-elevated)] lg:grid-cols-[minmax(0,1fr)_auto] lg:items-start">
      <div className="min-w-0">
        <p className="font-mono text-[13px] font-medium text-[var(--color-text-primary)] [overflow-wrap:anywhere]">
          {row.benchmark}
        </p>
        {measures ? (
          <p className="mt-0.5 text-xs text-[var(--color-text-tertiary)]">
            measures{" "}
            <a
              href={adapter.symbolHref?.(measures) ?? adapter.fileHref(measures.split("::")[0] ?? measures)}
              className={`font-mono ${QUIET_LINK_CLS}`}
            >
              {symbolSubject(measures)}
            </a>
          </p>
        ) : null}
      </div>
      {figures ? (
        <p className="font-mono text-[13px] tabular-nums text-[var(--color-text-primary)] lg:text-right">
          {figures}
        </p>
      ) : null}
    </li>
  );
}

/** One benchmark run's results under its workload and commit, with a "Show all" past the preview. */
function BenchmarkRunRows({ adapter, run }: { adapter: PerformanceViewAdapter; run: BenchmarkRun }) {
  const [all, setAll] = useState(false);
  const { data, error, isLoading } = useMeasuredRows(
    adapter,
    run.run_id,
    all ? MEASURED_MAX : MEASURED_PREVIEW,
  );
  const rows = data?.benchmarks?.rows ?? [];
  const total = data?.benchmarks?.total ?? 0;
  const pending = Boolean(error) || (!data && isLoading);
  if (!pending && rows.length === 0) return null;
  const at = sha7(run.commit);
  const label = [
    run.workload_name,
    at ? `at ${at}` : null,
    run.measured_at ? formatRelativeTimeOrNull(run.measured_at) : null,
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <div>
      <p className="mb-1.5 font-mono text-xs text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">
        {label}
      </p>
      {pending ? (
        <RowsPending loading={isLoading} what="the benchmark results" />
      ) : (
        <>
          <ul
            aria-label={`Benchmarks in ${run.workload_name}`}
            className="divide-y divide-[var(--color-border-default)] border-y border-[var(--color-border-default)]"
          >
            {rows.map((row) => (
              <BenchmarkRowItem key={`${row.run_id}:${row.benchmark_symbol_id ?? ""}:${row.benchmark}`} row={row} adapter={adapter} />
            ))}
          </ul>
          {total > rows.length ? (
            <RowsFooter
              caption={`Showing ${formatNumber(rows.length)} of ${plural(total, "benchmark")}.`}
              showAll={all ? null : { count: Math.min(total, MEASURED_MAX), onClick: () => setAll(true) }}
            />
          ) : null}
        </>
      )}
    </div>
  );
}

/**
 * Each workload's newest benchmark run: per benchmark, the function it
 * measures and its figures per operation. A benchmark times one piece of
 * work in isolation, so it never ranks functions or reorders the queue.
 */
function BenchmarksGroup({ view, adapter }: { view: RuntimeEvidenceView; adapter: PerformanceViewAdapter }) {
  if (view.benchmarkRuns.length === 0) return null;
  return (
    <div>
      <h3 className="text-lg font-semibold text-[var(--color-text-primary)]">Benchmarks</h3>
      <p className="mb-3 mt-1 max-w-[70ch] text-xs text-[var(--color-text-secondary)]">
        Each benchmark&apos;s time per operation and the production function it measures. A
        benchmark times one piece of work on its own, so it does not rank functions or reorder the
        queue.
      </p>
      <div className="space-y-6">
        {view.benchmarkRuns.map((run) => (
          <BenchmarkRunRows key={run.run_id} adapter={adapter} run={run} />
        ))}
      </div>
    </div>
  );
}

/** 102.44 reads "102 ms", 12.34 reads "12.3 ms", 0.04 reads "under 0.1 ms", 2,400,000 reads "2,400 s". */
function msText(ms: number): string {
  if (Math.abs(ms) >= 100_000) return secondsText(ms / 1000);
  if (ms > 0 && ms < 0.05) return "under 0.1 ms";
  return `${formatNumber(Math.abs(ms) >= 100 ? Math.round(ms) : Math.round(ms * 10) / 10)} ms`;
}

type WindowKind = "statements" | "routes";
type WindowRun = StatementRun | RouteRun;
type WindowRow = StatementRow | RouteRow;

/** What each production window group says: statements by the functions that issue them, routes by their handlers. */
const WINDOW_GROUPS: Record<
  WindowKind,
  { title: string; lede: string; noun: string; pending: string; label: string }
> = {
  statements: {
    title: "Production statements",
    lede:
      "The functions that issued the database statements a production window recorded, ranked by " +
      "statement time. A share is of the window's stored statement time. These rows do not " +
      "reorder the queue.",
    noun: "statement",
    pending: "the functions that issued these statements",
    label: "Statements in",
  },
  routes: {
    title: "Production routes",
    lede:
      "The handlers that served the requests a production window recorded, ranked by request " +
      "time. A share is of the window's stored request time. These rows do not reorder the queue.",
    noun: "route",
    pending: "the handlers that served these routes",
    label: "Routes in",
  },
};

/** "23.0% ambiguous · 6.0% unjoined": the window's statements or routes on no single function. */
function unattributedText(run: WindowRun, noun: string): string | null {
  const parts = Object.entries(run.unattributed ?? {})
    .map(([label, u]) => ({ label, n: "routes" in u ? u.routes : u.statements, ...u }))
    .filter((u) => u.n > 0)
    .sort((a, b) => b.total_ms - a.total_ms)
    .map((u) => {
      const name = humanizeToken(u.label).toLowerCase();
      return u.share != null ? `${shareText(u.share)} ${name}` : `${plural(u.n, noun)} ${name}`;
    });
  return parts.length > 0 ? parts.join(" · ") : null;
}

/** What the list leaves out: functions past the preview, and the time on no single function. */
function windowCaption(run: WindowRun, noun: string, shown: number, total: number): string {
  const elsewhere = unattributedText(run, noun);
  return [
    total > shown ? `Showing ${formatNumber(shown)} of ${plural(total, "function")}.` : null,
    elsewhere ? `On no single function: ${elsewhere}.` : null,
  ]
    .filter(Boolean)
    .join(" ");
}

/** "api · 1,200 requests · 12 routes · 9,876 ms stored": the window's run line. */
function windowRunLine(run: WindowRun): string {
  const counts =
    "requests" in run
      ? [plural(run.requests, "request"), plural(run.routes, "route")]
      : [plural(run.statements, "statement")];
  return [run.workload_name, ...counts, `${msText(run.total_ms)} stored`].join(" · ");
}

/** A row's figures: calls and mean for statements; requests, mean, p95 and errors for routes. */
function windowFigures(row: WindowRow): string {
  const parts: (string | null)[] =
    "routes" in row
      ? [
          plural(row.routes.requests, "request"),
          row.routes.mean_ms != null ? `mean ${msText(row.routes.mean_ms)}` : null,
          row.routes.p95_ms != null ? `p95 ${msText(row.routes.p95_ms)}` : null,
          row.routes.errors ? plural(row.routes.errors, "error") : null,
        ]
      : [
          plural(row.statements.calls, "call"),
          row.statements.mean_ms != null ? `mean ${msText(row.statements.mean_ms)}` : null,
        ];
  return parts.filter(Boolean).join(" · ");
}

/** One function's statements or one handler's requests in the window: its share and figures, and how to check a fix. */
function WindowRowItem({ row, scale, href }: { row: WindowRow; scale: number; href: string }) {
  const name = symbolSubject(row.symbol_id);
  return (
    <li className="grid grid-cols-[28px_minmax(0,1fr)] gap-x-3 gap-y-2 px-1 py-3.5 hover:bg-[var(--color-bg-elevated)] lg:grid-cols-[28px_minmax(0,1fr)_210px] lg:items-start">
      <span className="pt-0.5 text-right font-mono text-xs tabular-nums text-[var(--color-text-tertiary)]">
        {formatNumber(row.rank)}
      </span>
      <div className="min-w-0">
        <p className="font-mono text-[13px] font-medium text-[var(--color-text-primary)] [overflow-wrap:anywhere]">
          {name}
        </p>
        {"routes" in row ? (
          <p className="mt-0.5 font-mono text-xs text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">
            {row.routes.routes.join(", ")}
          </p>
        ) : null}
        <a href={href} className={`mt-0.5 flex min-w-0 font-mono text-xs ${QUIET_LINK_CLS}`}>
          <FilePath path={rowLocation(row)} fold className="text-xs" />
        </a>
        {row.verify ? (
          <p className="mt-1.5 whitespace-pre-line text-xs text-[var(--color-text-tertiary)]">
            Check a fix: {row.verify}
          </p>
        ) : null}
      </div>
      <div className="col-start-2 min-w-0 lg:col-start-auto">
        {row.share != null ? (
          <span className="font-mono text-[13px] font-medium tabular-nums text-[var(--color-text-primary)]">
            {shareText(row.share)}
          </span>
        ) : null}{" "}
        <span className="font-mono text-[11px] tabular-nums text-[var(--color-text-tertiary)]">
          {windowFigures(row)}
        </span>
        <ShareMeter row={row} scale={scale} />
      </div>
    </li>
  );
}

/** One production window's functions under its workload and window claim, with a "Show all" past the preview. */
function WindowRunRows({
  adapter,
  run,
  kind,
}: {
  adapter: PerformanceViewAdapter;
  run: WindowRun;
  kind: WindowKind;
}) {
  const [all, setAll] = useState(false);
  const { data, error, isLoading } = useMeasuredRows(
    adapter,
    run.run_id,
    all ? MEASURED_MAX : MEASURED_PREVIEW,
  );
  const group = data?.[kind];
  const rows: WindowRow[] = group?.rows ?? [];
  const total = group?.total ?? 0;
  const pending = Boolean(error) || (!data && isLoading);
  const words = WINDOW_GROUPS[kind];
  // A statement window that joined no function keeps its line and its
  // "On no single function" split, with no list; a route run lists handlers only.
  if (!pending && rows.length === 0 && kind !== "statements") return null;
  const scale = Math.max(0, ...rows.map((r) => r.share ?? 0));
  const caption = windowCaption(run, words.noun, rows.length, total);
  return (
    <div>
      <p className="font-mono text-xs text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">
        {windowRunLine(run)}
      </p>
      <WindowClaim claim={run.window.claim} className="mb-1.5 mt-0.5" />
      {pending ? (
        <RowsPending loading={isLoading} what={words.pending} />
      ) : rows.length === 0 ? (
        caption ? <p className="text-xs text-[var(--color-text-tertiary)]">{caption}</p> : null
      ) : (
        <>
          <ul
            aria-label={`${words.label} ${run.workload_name}`}
            className="divide-y divide-[var(--color-border-default)] border-y border-[var(--color-border-default)]"
          >
            {rows.map((row) => (
              <WindowRowItem
                key={`${row.run_id}:${row.symbol_id}`}
                row={row}
                scale={scale}
                href={adapter.symbolHref?.(row.symbol_id) ?? adapter.fileHref(row.file_path)}
              />
            ))}
          </ul>
          {caption ? (
            <RowsFooter
              caption={caption}
              showAll={
                total > rows.length && !all
                  ? { count: Math.min(total, MEASURED_MAX), onClick: () => setAll(true) }
                  : null
              }
            />
          ) : null}
        </>
      )}
    </div>
  );
}

/**
 * Each production statement or route workload's newest window: the functions
 * that issued its statements, or the handlers that served its routes, by time.
 * Listed apart: no rule reads a window's cost yet, so these rows never lead or
 * reorder the queue.
 */
function WindowGroup({
  runs,
  kind,
  adapter,
}: {
  runs: WindowRun[];
  kind: WindowKind;
  adapter: PerformanceViewAdapter;
}) {
  if (runs.length === 0) return null;
  const words = WINDOW_GROUPS[kind];
  return (
    <div>
      <h3 className="text-lg font-semibold text-[var(--color-text-primary)]">{words.title}</h3>
      <p className="mb-3 mt-1 max-w-[70ch] text-xs text-[var(--color-text-secondary)]">{words.lede}</p>
      <div className="space-y-6">
        {runs.map((run) => (
          <WindowRunRows key={run.run_id} adapter={adapter} run={run} kind={kind} />
        ))}
      </div>
    </div>
  );
}

function runResult(run: EvidenceRunSummary): string {
  const value =
    run.total_value != null
      ? `${formatNumber(Math.round(run.total_value * 100) / 100)}${run.unit ? ` ${run.unit}` : ""}`
      : null;
  const failed = run.tests_failed ? `${formatNumber(run.tests_failed)} failed` : null;
  return [value, failed].filter(Boolean).join(", ") || "—";
}

function runMapped(run: EvidenceRunSummary): string {
  const { matched, total } = run.units;
  if (matched == null || total == null) return "—";
  return `${formatNumber(matched)} of ${formatNumber(total)}`;
}

/** Why the rest did not map, "16 outside repo, 5 vendored", with the row cap named apart. */
function runUnmapped(run: EvidenceRunSummary): string | null {
  const cut = truncatedCount(run);
  const rest = Object.fromEntries(
    Object.entries(run.skipped ?? {}).filter(([reason]) => reason !== "units_truncated"),
  );
  return (
    [skippedText(rest), cut > 0 ? `${formatNumber(cut)} cut at the row cap` : null]
      .filter(Boolean)
      .join("; ") || null
  );
}

function ChangeCell({ run, history }: { run: EvidenceRunSummary; history: RunHistory }) {
  const change = history.changes.get(run.run_id);
  if (!change) return null;
  const mark = changeMark(change);
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5">
      {changeText(change, run.unit)}
      {mark ? <EvidenceWordTag ink={mark === "slower"}>{mark}</EvidenceWordTag> : null}
    </span>
  );
}

/** The workload's totals over its stored runs, on its newest run's row; the words are its text. */
function TrendCell({ run, history }: { run: EvidenceRunSummary; history: RunHistory }) {
  const values = history.trends.get(run.run_id);
  if (!values) return null;
  const say = (v: number) => {
    const seconds = runSeconds({ total_value: v, unit: run.unit });
    return seconds != null ? secondsText(seconds) : `${formatNumber(Math.round(v))} ${run.unit ?? ""}`.trim();
  };
  return (
    <span className="inline-flex items-center text-[var(--color-text-tertiary)]">
      <Sparkline values={values} width={64} height={16} />
      <span className="sr-only">
        {`${values.length} runs, oldest ${say(values[0]!)}, newest ${say(values[values.length - 1]!)}`}
      </span>
    </span>
  );
}

const TH =
  "whitespace-nowrap px-2.5 pb-2 pt-2.5 text-left font-mono text-[10px] font-normal uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]";
const TD = "px-2.5 py-2.5 align-top text-[var(--color-text-secondary)]";
const RUN_COLUMNS = [
  "Workload",
  "Kind",
  "Class",
  "Tool",
  "Commit",
  "Mapped",
  "Result",
  "Change",
  "Trend",
  "Added",
];

/** Every stored run: what it measured, against which commit, how it mapped and how it moved. */
function RunsTable({ runs, reference }: { runs: EvidenceRunSummary[]; reference: string | null }) {
  const history = runHistory(runs);
  return (
    <div className="overflow-x-auto border-t border-[var(--color-border-default)]">
      <table className="w-full min-w-[960px] border-collapse text-xs">
        <thead>
          <tr className="border-b border-[var(--color-border-default)]">
            {RUN_COLUMNS.map((h) => (
              <th key={h} scope="col" className={TH}>
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-[var(--color-border-default)]">
          {runs.map((run) => {
            const tag = POSITION_TAG[commitPosition(run, runs, reference)];
            const unmapped = runUnmapped(run);
            return (
              <tr key={run.run_id}>
                <td className={`${TD} font-mono text-[var(--color-text-primary)] [overflow-wrap:anywhere]`}>
                  {run.workload}
                  <WindowClaim claim={run.window?.claim} className="mt-0.5" />
                </td>
                <td className={TD}>{humanizeToken(run.kind).toLowerCase()}</td>
                <td className={TD}>{workloadClassLabel(run.class)}</td>
                <td className={`${TD} font-mono`}>
                  {[run.tool, run.tool_version].filter(Boolean).join(" ") || "—"}
                </td>
                <td className={`${TD} whitespace-nowrap font-mono`}>
                  {sha7(run.commit_sha) ?? "—"}
                  {tag ? (
                    <span className="ml-1.5">
                      <EvidenceWordTag>{tag}</EvidenceWordTag>
                    </span>
                  ) : null}
                </td>
                <td className={`${TD} font-mono tabular-nums`}>
                  <span className="whitespace-nowrap">{runMapped(run)}</span>
                  {run.mapping_partial ? (
                    <span className="ml-1.5">
                      <EvidenceWordTag>partial</EvidenceWordTag>
                    </span>
                  ) : null}
                  {unmapped ? (
                    <span className="mt-0.5 block font-sans text-[11px] text-[var(--color-text-tertiary)]">
                      {unmapped}
                    </span>
                  ) : null}
                </td>
                <td className={`${TD} font-mono tabular-nums`}>{runResult(run)}</td>
                <td className={`${TD} whitespace-nowrap font-mono tabular-nums`}>
                  <ChangeCell run={run} history={history} />
                </td>
                <td className={TD}>
                  <TrendCell run={run} history={history} />
                </td>
                <td className={`${TD} whitespace-nowrap`}>{formatRelativeTimeOrNull(run.ingested_at)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** A disclosure's title, with its details on a caption line that wraps at any width. */
const disclosureTitle = (title: string, caption?: string) => (
  <>
    <span className="text-[15px] font-semibold text-[var(--color-text-primary)]">{title}</span>
    {caption ? (
      <span className="block text-xs font-normal text-[var(--color-text-tertiary)] [overflow-wrap:anywhere]">
        {caption}
      </span>
    ) : null}
  </>
);

type CauseOpener = ((opportunityId: string) => void) | undefined;

/** The run's total in seconds from its header, when the header is read and its unit is a time. */
function secondsOf(view: RuntimeEvidenceView, runId: string): number | null {
  const summary = view.runs?.find((r) => r.run_id === runId);
  return summary ? runSeconds(summary) : null;
}

/** The picked workload: its strip with the lens and its header, then its ranked functions. */
function LeadRun({
  view,
  adapter,
  onOpenCause,
  onPrompt,
  lowSignalPrompt,
}: {
  view: RuntimeEvidenceView;
  adapter: PerformanceViewAdapter;
  onOpenCause: CauseOpener;
  onPrompt: (request: AiPromptRequest) => void;
  lowSignalPrompt: LowSignalPromptBuilder | undefined;
}) {
  const { run, leads, pick, runs } = view;
  if (!run) return null;
  const summary = overviewRun(runs, run, view.referenceCommit);
  return (
    <>
      <div>
        <div className="mb-2.5 flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
          <p className={MICRO}>Runtime evidence</p>
          {leads.length > 1 ? (
            <Segmented
              label="Workload"
              value={run.run_id}
              options={leads.map((r) => ({
                value: r.run_id,
                label: r.workload_name,
                count: workloadClassLabel(r.workload_class),
              }))}
              onChange={pick}
            />
          ) : null}
        </div>
        <StatRibbon stats={stripStats(run, runs)} />
        <WindowClaim claim={run.window?.claim} className="mt-2" />
        <CoveringLine run={run} />
        {summary && runs ? (
          <div className="mt-4">
            <RunOverview
              summary={summary}
              measured={run}
              runs={runs}
              reference={view.referenceCommit}
              lowSignalPrompt={lowSignalPrompt}
            />
          </div>
        ) : null}
      </div>
      <MeasuredRows
        key={run.run_id}
        adapter={adapter}
        run={run}
        seconds={secondsOf(view, run.run_id)}
        heading={`Measured cost in ${run.workload_name}`}
        description="Production functions ranked by self time including libraries, then by time spent waiting. Shares are of the whole run. Total includes callees. A function with no row has no evidence, which is not the same as cheap."
        onOpenCause={onOpenCause}
        onPrompt={onPrompt}
      />
    </>
  );
}

/** The newest unit-test run, closed: ordered within the test run only. */
function TestRunGroup({
  view,
  adapter,
  onOpenCause,
  onPrompt,
}: {
  view: RuntimeEvidenceView;
  adapter: PerformanceViewAdapter;
  onOpenCause: CauseOpener;
  onPrompt: (request: AiPromptRequest) => void;
}) {
  const { testRun, testsTotal } = view;
  if (!testRun) return null;
  const caption = [
    testRun.workload_name,
    "unit test",
    testRun.samples != null ? plural(testRun.samples, "sample") : null,
    testsTotal > 0 ? plural(testsTotal, "ranked function") : null,
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <CollapsibleSection title={disclosureTitle("Measured in tests", caption)}>
      <div className="pb-4">
        <MeasuredRows
          key={testRun.run_id}
          adapter={adapter}
          run={testRun}
          seconds={secondsOf(view, testRun.run_id)}
          heading={null}
          description="Order within the test run only. A unit-test run never leads the queue: test fixtures decide what is costly there."
          onOpenCause={onOpenCause}
          onPrompt={onPrompt}
        />
      </div>
    </CollapsibleSection>
  );
}

function RunsGroup({
  runs,
  reference,
}: {
  runs: EvidenceRunSummary[] | undefined;
  reference: string | null;
}) {
  if (!runs || runs.length === 0) return null;
  return (
    <CollapsibleSection
      title={disclosureTitle("Runs", "Newest first, each with its change from the run before")}
      hint={`${formatNumber(runs.length)} stored`}
    >
      <div className="pb-3">
        <RunsTable runs={runs} reference={reference} />
      </div>
    </CollapsibleSection>
  );
}

/** Whether *view* holds no run, test time, window or error run to show. */
function nothingStored(view: RuntimeEvidenceView): boolean {
  return (
    !view.run &&
    !view.testRun &&
    !view.tests &&
    view.benchmarkRuns.length === 0 &&
    view.statementRuns.length === 0 &&
    view.routeRuns.length === 0 &&
    !view.errors
  );
}

/**
 * The runtime evidence block between the lede and the queue: why stored runs
 * rank nothing when they do not, the strip with the workload lens and the
 * run's header, the measured table, each production statement and route window's functions,
 * the production error groups, each benchmark's results, then the unit-test run, the test time and
 * every stored run, closed. With no ranked workload the newest profile's
 * header still shows: its total, its split, and whether it carries enough
 * signal to rank. Renders nothing when there is nothing to say.
 */
export function RuntimeEvidenceSection({
  view,
  adapter,
  onOpenCause: openCause,
  canOpenCause = true,
  onPrompt,
  connectPrompt,
  lowSignalPrompt,
  errorsCopy,
  errorsTracker,
  stepAsks,
}: {
  view: RuntimeEvidenceView;
  adapter: PerformanceViewAdapter;
  onOpenCause?: CauseOpener;
  /** False when the host cannot open a cause by id, so a findings tag stays a word. */
  canOpenCause?: boolean;
  onPrompt: (request: AiPromptRequest) => void;
  /** The host's connect-evidence prompt, for a notice that asks for more evidence. */
  connectPrompt?: (() => string) | undefined;
  /** The host's prompt for collecting a profile that ranks; omitted, the built-in one. */
  lowSignalPrompt?: LowSignalPromptBuilder | undefined;
  /** The Production errors section's words; omitted, English. */
  errorsCopy?: ErrorsCopy | undefined;
  /** The error tracker the code reports to while no error run is stored; omitted, silent. */
  errorsTracker?: string | null | undefined;
  /** Steps the host asks for itself, so no notice says them again. */
  stepAsks?: StepAsks | undefined;
}) {
  const onOpenCause = canOpenCause ? openCause : undefined;
  const notices = noticesFor(view, stepAsks);
  const unranked = view.run ? null : overviewRun(view.runs, null, view.referenceCommit);
  // The tracker line only once the read says none is stored: never while loading or failed.
  const tracker = view.noErrorRuns ? (errorsTracker ?? null) : null;
  if (!unranked && notices.length === 0 && !tracker && nothingStored(view)) return null;
  const rows = { view, adapter, onOpenCause, onPrompt };
  return (
    <section aria-label="Runtime evidence" className="space-y-10">
      <RuntimeEvidenceNotices
        notices={notices}
        connectPrompt={connectPrompt}
        askedByHost={stepAsks?.connect}
      />
      {unranked && view.runs ? (
        <RunOverview
          heading
          summary={unranked}
          measured={null}
          runs={view.runs}
          reference={view.referenceCommit}
          lowSignalPrompt={lowSignalPrompt}
        />
      ) : null}
      <LeadRun {...rows} lowSignalPrompt={lowSignalPrompt} />
      <WindowGroup runs={view.statementRuns} kind="statements" adapter={adapter} />
      <WindowGroup runs={view.routeRuns} kind="routes" adapter={adapter} />
      <ErrorsGroup
        errors={view.errors}
        adapter={adapter}
        onPrompt={onPrompt}
        copy={errorsCopy}
        tracker={tracker}
        connectPrompt={connectPrompt}
      />
      <BenchmarksGroup view={view} adapter={adapter} />
      <div className="border-b border-[var(--color-border-default)]">
        <TestRunGroup {...rows} />
        <TestsGroup tests={view.tests} fileHref={adapter.fileHref} onPrompt={onPrompt} />
        <RunsGroup runs={view.runs} reference={view.referenceCommit} />
      </div>
    </section>
  );
}
