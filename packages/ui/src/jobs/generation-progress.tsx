"use client";

import { Ban, CheckCircle, XCircle, AlertTriangle, RotateCw, Settings, X } from "lucide-react";
import { Spinner } from "../ui/spinner";
import { Progress } from "../ui/progress";
import { Badge } from "../ui/badge";
import { ActivityDot } from "../ui/activity-dot";
import { Button } from "../ui/button";
import { JobLog, type JobLogEntry } from "./job-log";
import { formatTokens, formatNumber } from "../lib/format";
import { jobOutcome, jobRunKind, providerIssue, type ProviderIssue } from "./job-outcome";

/** Subset of the Job shape this presentational shell renders. */
export interface GenerationProgressJob {
  id: string;
  status: "pending" | "running" | "completed" | "failed" | "cancelled" | string;
  total_pages: number;
  completed_pages: number;
  failed_pages?: number;
  current_level?: number | null;
  started_at?: string | null;
  error_message?: string | null;
  config?: Record<string, unknown> | null;
}

export interface GenerationProgressProps {
  job: GenerationProgressJob | undefined;
  log: JobLogEntry[];
  /** Wall-clock elapsed time in ms. The wrapper owns the interval timer. */
  elapsed: number;
  /** Live cost in USD (null until first SSE progress event with cost). */
  actualCost: number | null;
  /** True when the job has been pending past the stuck-threshold and never started. */
  stuckPending: boolean;
  cancelling: boolean;
  onCancel: () => void;
  /** Live pipeline phase label from the SSE stream ("Parsing files", …).
   * Falls back to the coarse level-derived label when absent. */
  phase?: string | null;
  /** Recovery action for failed/cancelled jobs: start a fresh run. */
  onRetry?: () => void;
  /** Where provider/API-key settings live; offered as a failure recovery path. */
  settingsHref?: string;
  /** Clears a finished panel. Without it a failure would vanish unread. */
  onDismiss?: () => void;
  /** Words a provider issue in the host's language; defaults to its message. */
  formatIssue?: (issue: ProviderIssue) => string;
  labels?: Partial<GenerationProgressLabels>;
}

export interface GenerationProgressLabels {
  /** Heading while the job waits for the worker. */
  queued: string;
  /** Heading for a clean run, by what ran (see `jobRunKind`). */
  indexReady: string;
  docsReady: string;
  /** Heading for a failed run, by what ran. */
  indexFailed: string;
  docsFailed: string;
  /** Heading for a run that completed but lost pages or skipped docs. */
  warningTitle: string;
  /** No page was written; every one fell back to a placeholder. */
  noPagesWritten: string;
  somePagesFailed: (failed: number, total: number) => string;
  docsSkipped: string;
  retry: string;
  startAgain: string;
  providerSettings: string;
  dismiss: string;
}

export const DEFAULT_GENERATION_PROGRESS_LABELS: GenerationProgressLabels = {
  queued: "Queued. Starting soon.",
  indexReady: "Index ready",
  docsReady: "Generation complete",
  indexFailed: "Indexing failed",
  docsFailed: "Generation failed",
  warningTitle: "Finished with problems",
  noPagesWritten: "No documentation pages were written.",
  somePagesFailed: (failed, total) =>
    `${formatNumber(failed)} of ${formatNumber(total)} pages could not be written. Run it again to retry them.`,
  docsSkipped: "Documentation was not updated.",
  retry: "Retry",
  startAgain: "Start again",
  providerSettings: "Provider settings",
  dismiss: "Dismiss",
};

const PHASE_LABELS: Record<number, string> = {
  0: "Indexing",
  1: "Analysing",
  2: "Generating docs",
};

/** "knowledge_graph.skeleton" → "Knowledge graph skeleton". */
function humanizePhase(phase: string): string {
  const words = phase.replace(/[._]/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export function GenerationProgress({
  job,
  log,
  elapsed,
  actualCost,
  stuckPending,
  cancelling,
  onCancel,
  phase,
  onRetry,
  settingsHref,
  onDismiss,
  formatIssue = (issue) => issue.message,
  labels,
}: GenerationProgressProps) {
  const l = { ...DEFAULT_GENERATION_PROGRESS_LABELS, ...labels };
  const rawProgress = job?.total_pages && job.total_pages > 0
    ? Math.round((job.completed_pages / job.total_pages) * 100)
    : 0;
  const progress = Number.isFinite(rawProgress)
    ? Math.max(0, Math.min(100, rawProgress))
    : 0;

  const elapsedStr = `${Math.floor(elapsed / 60000)}m ${Math.floor((elapsed % 60000) / 1000)}s`;
  const isPending = job?.status === "pending";
  const isRunning = job?.status === "running";
  const isInflight = isPending || isRunning;
  const outcome = jobOutcome(job);
  const isDone = outcome === "completed";
  const isWarning = outcome === "warning";
  const issue = isWarning || job?.status === "failed" ? providerIssue(job) : null;
  const failedPages = job?.failed_pages ?? 0;
  const isFailed = job?.status === "failed";
  const isCancelled = job?.status === "cancelled";
  const wroteDocs = jobRunKind(job) === "docs";
  // A failure may be the provider's; a warning only offers it when it was.
  const showSettings = isFailed || issue !== null;
  // Rerunning only helps a warning that lost pages; skipped docs need setup.
  const showRetry = Boolean(onRetry) && (isFailed || isCancelled || failedPages > 0);
  const phaseLabel = phase
    ? humanizePhase(phase)
    : job?.current_level == null
      ? "Processing"
      : PHASE_LABELS[job.current_level] ?? `Processing phase ${job.current_level}`;

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2">
        {isInflight && <Spinner className="text-[var(--color-model)]" />}
        {isDone && <CheckCircle className="h-4 w-4 text-[var(--color-fresh)] shrink-0" />}
        {isWarning && <AlertTriangle className="h-4 w-4 text-[var(--color-warning)] shrink-0" />}
        {isFailed && <XCircle className="h-4 w-4 text-[var(--color-outdated)] shrink-0" />}
        {isCancelled && <Ban className="h-4 w-4 text-[var(--color-text-tertiary)] shrink-0" />}

        <span role="status" className="text-sm font-medium text-[var(--color-text-primary)]">
          {isPending && l.queued}
          {isRunning && `${phaseLabel}…`}
          {isDone && (wroteDocs ? l.docsReady : l.indexReady)}
          {isWarning && l.warningTitle}
          {isFailed && (wroteDocs ? l.docsFailed : l.indexFailed)}
          {isCancelled && "Cancelled"}
        </span>

        <span className="ml-auto text-xs text-[var(--color-text-tertiary)] tabular-nums">
          {elapsedStr}
        </span>

        {isInflight && (
          <Button
            size="sm"
            variant="ghost"
            onClick={onCancel}
            disabled={cancelling}
            className="h-7 px-2 text-xs max-[560px]:h-11"
            aria-label="Cancel job"
          >
            <X className="h-3.5 w-3.5 mr-1" />
            {cancelling ? "Cancelling…" : "Cancel"}
          </Button>
        )}
      </div>

      {stuckPending && (
        <div className="flex items-start gap-2 rounded-md border border-[var(--color-warning)]/40 bg-[var(--color-warning)]/10 px-3 py-2 text-xs text-[var(--color-text-primary)]">
          <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-[var(--color-warning)]" />
          <div className="flex-1">
            <p className="font-medium">Job hasn&apos;t started after {Math.round(elapsed / 1000)}s.</p>
            <p className="mt-0.5 text-[var(--color-text-secondary)]">
              The server may have crashed before the worker could pick it up. Cancel
              this job and try again — if it keeps happening, check the server logs.
            </p>
          </div>
        </div>
      )}

      <div className="space-y-1">
        <Progress
          value={progress}
          {...(isFailed ? { indicatorClassName: "bg-[var(--color-outdated)]" } : {})}
          {...(isCancelled ? { indicatorClassName: "bg-[var(--color-text-tertiary)]" } : {})}
          {...(isWarning ? { indicatorClassName: "bg-[var(--color-warning)]" } : {})}
        />
        <div className="flex justify-between text-xs text-[var(--color-text-tertiary)]">
          <span>
            {formatNumber(job?.completed_pages ?? 0)} /{" "}
            {formatNumber(job?.total_pages ?? 0)} pages
          </span>
          {(job?.failed_pages ?? 0) > 0 && (
            <Badge variant="stale" className="text-xs py-0">
              {job!.failed_pages} failed
            </Badge>
          )}
          <span>{progress}%</span>
        </div>
      </div>

      {actualCost != null && (
        <div className="flex items-center gap-1.5 text-xs text-[var(--color-text-tertiary)]">
          <span>Cost: ${actualCost.toFixed(4)}</span>
          {isRunning && (
            <span className="inline-flex items-center gap-0.5 rounded bg-[var(--color-model)]/15 px-1 py-px text-[10px] font-medium text-[var(--color-model)]">
              <ActivityDot className="h-1.5 w-1.5 bg-current" />
              live
            </span>
          )}
        </div>
      )}

      {isWarning && job && (
        <div
          role="status"
          className="flex items-start gap-2 rounded-md border border-[var(--color-warning)]/40 bg-[var(--color-warning)]/10 px-3 py-2 text-xs text-[var(--color-text-primary)]"
        >
          <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-[var(--color-warning)]" />
          <div className="flex-1 space-y-0.5">
            <p className="font-medium">
              {failedPages > 0
                ? job.completed_pages > 0
                  ? l.somePagesFailed(failedPages, job.total_pages)
                  : l.noPagesWritten
                : l.docsSkipped}
            </p>
            {issue && (
              <p className="text-[var(--color-text-secondary)] break-words">{formatIssue(issue)}</p>
            )}
          </div>
        </div>
      )}

      {(isDone || isWarning) && job && (
        <div className="grid grid-cols-3 gap-2">
          {(wroteDocs
            ? [
                [formatNumber(job.completed_pages), "pages"],
                [formatTokens((job.config?.total_input_tokens as number) ?? 0), "tokens in"],
              ]
            : [
                // No model ran: what the index holds, not a zero token count.
                [formatNumber(Number(job.config?.file_count ?? job.completed_pages)), "files"],
                [formatNumber(Number(job.config?.symbol_count ?? 0)), "symbols"],
              ]
          ).map(([value, label]) => (
            <div key={label} className="rounded border border-[var(--color-border-default)] p-2 text-center">
              <p className="text-lg font-semibold text-[var(--color-text-primary)]">{value}</p>
              <p className="text-xs text-[var(--color-text-tertiary)]">{label}</p>
            </div>
          ))}
          <div className="rounded border border-[var(--color-border-default)] p-2 text-center">
            <p className="text-lg font-semibold text-[var(--color-text-primary)]">
              {elapsedStr}
            </p>
            <p className="text-xs text-[var(--color-text-tertiary)]">elapsed</p>
          </div>
        </div>
      )}

      {isFailed && (issue || job?.error_message) && (
        <p className="text-sm text-[var(--color-outdated)] break-words">
          {issue ? formatIssue(issue) : job?.error_message}
        </p>
      )}

      {isCancelled && (
        <p className="text-sm text-[var(--color-text-secondary)]">
          Stopped before completion; nothing more will be generated. Start a new
          run whenever you&apos;re ready.
        </p>
      )}

      {(isFailed || isCancelled || isWarning) &&
        (showRetry || onDismiss || (showSettings && settingsHref)) && (
        <div className="flex flex-wrap gap-2">
          {showRetry && (
            <Button size="sm" variant="outline" onClick={onRetry} className="h-7 px-2 text-xs max-[560px]:h-11">
              <RotateCw className="h-3.5 w-3.5 mr-1" />
              {isCancelled ? l.startAgain : l.retry}
            </Button>
          )}
          {showSettings && settingsHref && (
            <Button size="sm" variant="ghost" asChild className="h-7 px-2 text-xs max-[560px]:h-11">
              <a href={settingsHref}>
                <Settings className="h-3.5 w-3.5 mr-1" />
                {l.providerSettings}
              </a>
            </Button>
          )}
          {onDismiss && (
            <Button size="sm" variant="ghost" onClick={onDismiss} className="h-7 px-2 text-xs max-[560px]:h-11">
              <X className="h-3.5 w-3.5 mr-1" />
              {l.dismiss}
            </Button>
          )}
        </div>
      )}

      {log.length > 0 && <JobLog entries={log} />}
    </div>
  );
}
