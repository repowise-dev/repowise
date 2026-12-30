"use client";

import { useState } from "react";
import { InfoTip } from "../shared/info-tip";
import { FilePath } from "../shared/file-path";
import { ACTION_LINK } from "../shared/link-styles";
import { formatScore } from "@repowise-dev/types/health";
import {
  biomarkerInfo,
  biomarkerLabel,
  HISTORY_EXPLAINER,
  HISTORY_LABEL,
  isWatchOnlyBiomarker,
} from "./biomarker-glossary";
import type { BiomarkerDetailsRecord } from "./biomarker-details";
import { MICRO, type Severity } from "./tokens";
import { EFFORT_LABEL } from "./labels";
import { ImpactFigure } from "./impact-figure";
import { FindingOpportunityLink } from "./file-opportunity";
import type { RefactoringOpportunity } from "@repowise-dev/types/refactoring";
import { AskAboutThis } from "../chat/ask-about-this";
import { SeverityMark } from "./severity-mark";
import { VerificationTag } from "./verification-tag";
import { LowerPriorityTag } from "./lower-priority-tag";
import { PreviewBadge } from "./preview-badge";
import { AiPromptButton } from "./ai-prompt-button";
import { AGENT_PROMPT_LABEL } from "./ai-prompt-action";
import { cn } from "../lib/cn";
import { withInlineCode } from "../shared/inline-code";

export type EffortBucket = "S" | "M" | "L" | "XL";

export interface HealthWorkItemFinding {
  id: string;
  biomarker_type: string;
  severity: Severity;
  function_name: string | null;
  line_start?: number | null;
  line_end?: number | null;
  health_impact: number;
  reason: string;
  status?: string;
  details?: BiomarkerDetailsRecord | null;
  /** `"unverified"` for a provisional finding type. */
  verification?: string | null;
  lower_priority?: string | null;
  /** The measurement note when the row's language cell is served as a preview;
   *  null or absent for a validated cell. */
  preview?: string | null;
}

export interface HealthWorkItem {
  file_path: string;
  score: number;
  nloc: number;
  module?: string | null;
  /** A test file; labelled on the row. */
  is_test?: boolean;
  primary_biomarker: string;
  primary_severity: Severity;
  primary_reason: string;
  primary_function: string | null;
  primary_line_start: number | null;
  primary_line_end: number | null;
  primary_suggestion?: string;
  primary_finding_id?: string;
  total_impact: number;
  finding_count: number;
  open_finding_count?: number;
  biomarkers: string[];
  effort_bucket: EffortBucket;
  impact_per_effort: number;
  all_findings?: HealthWorkItemFinding[];
  /** The measurement note when the row's language cell is served as a preview;
   *  null or absent for a validated cell. */
  preview?: string | null;
}

export type FindingStatus = "open" | "acknowledged" | "resolved" | "false_positive";

export interface HealthWorkItemCardProps {
  target: HealthWorkItem;
  onSelect?: ((target: HealthWorkItem) => void) | undefined;
  onStatusChange?: ((findingId: string, status: FindingStatus) => void) | undefined;
  onGeneratePrompt?: ((target: HealthWorkItem) => void) | undefined;
  /** This file's composed refactoring opportunity, if the host already has one. */
  opportunity?: RefactoringOpportunity | null | undefined;
  /**
   * Resolve this file's opportunity on first expand, alongside the findings.
   * Lazy for the same reason they are: collapsed rows should not each fetch a
   * plan.
   */
  onLoadOpportunity?:
    | ((filePath: string) => Promise<RefactoringOpportunity | null>)
    | undefined;
  refactoringOpportunityHref?: ((opportunityId: string) => string) | undefined;
  /**
   * Fetch this file's findings, called on first expand: the list response omits
   * them for size. Without it the row expands from `target.all_findings`.
   */
  onLoadFindings?:
    | ((filePath: string) => Promise<HealthWorkItemFinding[]>)
    | undefined;
  expandable?: boolean;
  /** Mark the row the page just scrolled to (a point picked on the graph). */
  highlighted?: boolean;
  /** Bulk triage: whether this row is in the selection. */
  selected?: boolean;
  /**
   * Toggle this row in the bulk selection. The row stands for the finding it
   * names (`primary_finding_id`), so a row without one offers no checkbox.
   */
  onToggleSelect?: ((target: HealthWorkItem) => void) | undefined;
}

export function HealthWorkItemCard({
  target,
  onSelect,
  onStatusChange,
  onGeneratePrompt,
  opportunity,
  refactoringOpportunityHref,
  onLoadOpportunity,
  onLoadFindings,
  expandable = true,
  highlighted = false,
  selected = false,
  onToggleSelect,
}: HealthWorkItemCardProps) {
  const [expanded, setExpanded] = useState(false);
  const [loaded, setLoaded] = useState<HealthWorkItemFinding[] | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [loadedOpportunity, setLoadedOpportunity] = useState<
    RefactoringOpportunity | null | undefined
  >(undefined);
  const shownOpportunity = opportunity ?? loadedOpportunity;

  const findings = target.all_findings ?? loaded;
  const hasFindings = target.finding_count > 0;
  // Led by a history marker: context for a reviewer, not something an edit
  // clears, so the row neither rates it as a defect nor offers a fix prompt.
  const watch = isWatchOnlyBiomarker(target.primary_biomarker);

  const toggle = async () => {
    const next = !expanded;
    setExpanded(next);
    if (!next) return;
    if (onLoadOpportunity && opportunity === undefined && loadedOpportunity === undefined) {
      // A failure here stays `undefined` rather than becoming `null`: the row
      // must not claim a file has no plan when the lookup is what failed.
      void onLoadOpportunity(target.file_path)
        .then((result) => setLoadedOpportunity(result ?? null))
        .catch(() => undefined);
    }
    if (findings || !onLoadFindings) return;
    setLoadFailed(false);
    try {
      setLoaded(await onLoadFindings(target.file_path));
    } catch {
      // Keep the row usable: the header already carries the primary finding.
      setLoadFailed(true);
    }
  };
  return (
    <div
      data-health-work-item={target.file_path}
      data-highlighted={highlighted || undefined}
      className={cn("space-y-1.5 px-2 py-4", highlighted && "bg-[var(--color-bg-selected)]")}
    >
      <div className="flex items-center gap-2 flex-wrap">
        {onToggleSelect && target.primary_finding_id ? (
          <input
            type="checkbox"
            checked={selected}
            onChange={() => onToggleSelect(target)}
            aria-label={`Select the ${biomarkerLabel(target.primary_biomarker)} finding in ${target.file_path}`}
            className="h-3.5 w-3.5 rounded border-[var(--color-border-default)] accent-[var(--color-control-selected)]"
          />
        ) : null}
        {watch ? (
          <span className={MICRO}>{HISTORY_LABEL}</span>
        ) : (
          <SeverityMark severity={target.primary_severity} />
        )}
        <span className="inline-flex items-center gap-1 text-xs font-medium text-[var(--color-text-primary)]">
          {biomarkerLabel(target.primary_biomarker)}
          {biomarkerInfo(target.primary_biomarker).description ? (
            <InfoTip
              content={biomarkerInfo(target.primary_biomarker).description}
              label={`About ${biomarkerLabel(target.primary_biomarker)}`}
            />
          ) : null}
        </span>
        {target.is_test ? (
          <span className="text-xs text-[var(--color-text-tertiary)]">test</span>
        ) : null}
        <PreviewBadge note={target.preview} />
        <span className="ml-auto inline-flex items-center gap-2">
          <AskAboutThis
            context={{
              kind: "health",
              label: target.file_path,
              target: target.file_path,
              targetKind: "path",
            }}
            question={
              watch
                ? `What does the ${biomarkerLabel(target.primary_biomarker)} signal say about ${target.file_path}, and what should a reviewer watch for when it changes?`
                : `Explain the ${biomarkerLabel(target.primary_biomarker)} finding in ${target.file_path} and propose a safe way to address it.`
            }
            label={`Ask about the finding in ${target.file_path}`}
            className="-my-1 h-6 w-6"
          />
          {onGeneratePrompt && !watch ? (
            <AiPromptButton
              variant="link"
              label={AGENT_PROMPT_LABEL}
              ariaLabel={`${AGENT_PROMPT_LABEL}: ${target.file_path}`}
              onClick={() => onGeneratePrompt(target)}
            />
          ) : null}
        </span>
      </div>
      <button
        type="button"
        data-work-item-header=""
        onClick={onSelect ? () => onSelect(target) : undefined}
        className="group/file block max-w-full rounded-md text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] disabled:cursor-default"
        disabled={!onSelect}
        title={onSelect ? "Open file health" : undefined}
      >
        <span className="flex min-w-0 flex-wrap items-baseline font-mono text-sm text-[var(--color-text-primary)] group-enabled/file:group-hover/file:underline group-enabled/file:group-hover/file:underline-offset-[3px]">
          <FilePath path={target.file_path} fold className="text-sm" />
          {target.primary_function ? (
            <span className="min-w-0 whitespace-pre-wrap break-words text-[var(--color-text-secondary)]">
              {" :: "}
              {target.primary_function}
            </span>
          ) : null}
        </span>
      </button>
      <p className="max-w-[90ch] text-xs text-[var(--color-text-secondary)] line-clamp-2">
        {withInlineCode(target.primary_reason)}
      </p>
      {/* The action comes from core, per marker; the row never writes one. */}
      {target.primary_suggestion ? (
        <p className="max-w-[90ch] text-xs text-[var(--color-text-secondary)] line-clamp-3">
          {withInlineCode(target.primary_suggestion)}
        </p>
      ) : null}
      {watch ? (
        <p className="max-w-[90ch] text-xs text-[var(--color-text-tertiary)]">{HISTORY_EXPLAINER}</p>
      ) : null}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
        <WorkItemMeta target={target} />
        {expandable && hasFindings ? (
          <button
            type="button"
            onClick={toggle}
            aria-expanded={expanded}
            className={cn(
              "rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]",
              ACTION_LINK,
            )}
          >
            {expanded ? "Hide" : "Show"}{" "}
            {target.finding_count === 1 ? "the finding" : `all ${target.finding_count} findings`}
          </button>
        ) : null}
      </div>
      {expandable && hasFindings && expanded && !findings ? (
        <p role="status" className="text-xs text-[var(--color-text-tertiary)]">
          {loadFailed ? "Could not load findings." : "Loading findings…"}
        </p>
      ) : null}
      {expandable && hasFindings && expanded && findings ? (
        <ul className="ml-1 divide-y divide-[var(--color-border-default)] border-l border-[var(--color-border-default)] pl-4">
          {findings.map((f) => (
            <li key={f.id} className="space-y-1 py-2.5">
              <div className="flex items-center gap-2 flex-wrap">
                <SeverityMark severity={f.severity} />
                <span className="text-xs font-medium text-[var(--color-text-primary)]">
                  {biomarkerLabel(f.biomarker_type)}
                </span>
                <VerificationTag verification={f.verification} />
                <LowerPriorityTag reason={f.lower_priority} />
                <PreviewBadge note={f.preview} />
                {f.function_name ? (
                  <span className="min-w-0 break-words text-xs font-mono text-[var(--color-text-tertiary)]">{f.function_name}</span>
                ) : null}
                <FindingLine lineStart={f.line_start} />
                <ImpactFigure impact={f.health_impact} className="ml-auto text-xs" />
              </div>
              <p className="max-w-[90ch] text-xs text-[var(--color-text-tertiary)] line-clamp-2">{withInlineCode(f.reason)}</p>
              <FindingOpportunityLink
                opportunity={shownOpportunity}
                biomarkerType={f.biomarker_type}
                href={refactoringOpportunityHref}
              />
              {onStatusChange ? (
                <div className="flex flex-wrap gap-x-3 gap-y-1">
                  <StatusButton current={f.status} value="acknowledged" onClick={() => onStatusChange(f.id, "acknowledged")} label="Acknowledge" />
                  <StatusButton current={f.status} value="resolved" onClick={() => onStatusChange(f.id, "resolved")} label="Resolved" />
                  <StatusButton current={f.status} value="false_positive" onClick={() => onStatusChange(f.id, "false_positive")} label="False positive" />
                </div>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

/** @deprecated Health queue compatibility names; these are not structured plans. */
export type RefactoringTarget = HealthWorkItem;
export type RefactoringTargetFinding = HealthWorkItemFinding;
export type RefactoringCardProps = HealthWorkItemCardProps;
export const RefactoringCard = HealthWorkItemCard;

/**
 * The decision facts on one quiet line: score, effort, and how many findings
 * are open when some are not. Impact, leverage and size order the list but do
 * not decide a row, so they sit behind the tip.
 */
function WorkItemMeta({ target }: { target: HealthWorkItem }) {
  const open = target.open_finding_count;
  return (
    <p className="flex flex-wrap items-center gap-x-1.5 tabular-nums text-[var(--color-text-tertiary)]">
      <span>Score {formatScore(target.score)}/10</span>
      <span aria-hidden>·</span>
      <span>{EFFORT_LABEL[target.effort_bucket]} effort</span>
      {open != null && open !== target.finding_count ? (
        <>
          <span aria-hidden>·</span>
          <span>{open} open</span>
        </>
      ) : null}
      <InfoTip
        label="How this file ranks"
        content={`Health impact −${target.total_impact.toFixed(2)} across its findings, over ${target.nloc} lines of code. Leverage ${target.impact_per_effort.toFixed(2)}: impact per unit of effort, which orders this list.`}
      />
    </p>
  );
}

/**
 * Where a finding sits. Not a link: no file view renders a line anchor, so a
 * "line 412" href would land at the top of the page every time. Silent
 * without a line, because a marker describing the whole file has none.
 */
function FindingLine({ lineStart }: { lineStart: number | null | undefined }) {
  if (lineStart == null) return null;
  return (
    <span className="text-xs tabular-nums text-[var(--color-text-tertiary)]">
      line {lineStart}
    </span>
  );
}

function StatusButton({
  current,
  value,
  label,
  onClick,
}: {
  current?: string | undefined;
  value: FindingStatus;
  label: string;
  onClick: () => void;
}) {
  const isActive = current === value;
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={isActive}
      className={cn(
        "rounded text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]",
        isActive ? "font-medium text-[var(--color-text-primary)]" : ACTION_LINK,
      )}
    >
      {label}
    </button>
  );
}
