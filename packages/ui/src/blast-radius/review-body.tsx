"use client";

/**
 * One change's review, top to bottom: the verdict with its figures and the two
 * prompts, where the change reaches, its tests in one line, who and what to
 * look at, then the evidence folded and what was not checked.
 */

import { useMemo, type ReactNode } from "react";
import type { ChangeCandidate, ChangeHealthCheckResponse, ChangeReview } from "@repowise-dev/types/blast-radius";
import { cn } from "../lib/cn";
import { formatNumber } from "../lib/format";
import { buildBlastRadiusPrompt } from "../health/ai-prompts/blast-radius-prompt";
import { buildChangeTestPrompt } from "../health/ai-prompts/change-test-prompt";
import { AffectedByModule, ChangedFilesList } from "./affected-files";
import type { Reach } from "./blast-map-model";
import { blastPromptInput, missingPartnersTotal, promptChange } from "./blast-prompt-input";
import { filled } from "./change-picker";
import { ChangeSize } from "./change-review";
import { notMeasured, type HealthLane } from "./change-review-model";
import { HealthCheckPanel, type HealthCheckState } from "./health-check-panel";
import type { PromptKind } from "./prompt-panel";
import { ReachSection } from "./reach-section";
import { MoreActions, useReviewPrompts } from "./review-actions";
import { ReviewAsides } from "./review-asides";
import { BODY, DIM, Fold, H2, type Href } from "./review-parts";
import { reviewStatus, type ReviewStatus } from "./review-status";
import { readTests, type ReviewTests } from "./review-tests";
import { TestsSection } from "./tests-section";
import { useWholeReach, type LoadPage, type ReachResult } from "./use-reach";

/** The health check for one change: its state and how to run it. */
export interface ChangeCheck {
  state: HealthCheckState | undefined;
  onRun: () => void;
}

export interface ReviewBodyProps {
  result: ReachResult;
  changedFiles: string[];
  /** Every path the change touches, when more than `changedFiles` were analyzed. */
  changedTotal: number | undefined;
  /** The picked change, for the prompts; undefined for a hand-picked file set. */
  change: ChangeCandidate | undefined;
  /** The change's score and tests: undefined for picked files, null when the server could not build them. */
  review: ChangeReview | null | undefined;
  reviewUnavailable: string | null | undefined;
  /** The score and tests are still being read. */
  reviewPending: boolean;
  check: ChangeCheck | undefined;
  health: HealthLane;
  markdownHref: string | undefined;
  fileHref: Href;
  /** How far the result on screen looks; the prompts and the Markdown are of this depth. */
  depth: number;
  /** The depth picked and still being read, if any. */
  readingDepth: number | null;
  onDepth: (depth: number) => void;
  loadPage: LoadPage | undefined;
  /** A verdict the host already holds for this change; it leads in place of the page's own. */
  lead: ReactNode;
}

const TONE_DOT: Record<ReviewStatus["tone"], string> = {
  calm: "var(--color-success)",
  look: "var(--color-warning)",
};

function Verdict({ status }: { status: ReviewStatus }) {
  return (
    <>
      <h2 className={cn("flex items-center gap-2.5", H2)}>
        <span className="h-[9px] w-[9px] shrink-0 rounded-full" style={{ background: TONE_DOT[status.tone] }} aria-hidden />
        {status.word}
      </h2>
      <p className={cn("mt-1 max-w-[62ch]", BODY)}>{status.reason}</p>
    </>
  );
}

interface Figure {
  label: string;
  value: string;
  note: string;
  color?: string;
}

/** Files the health check found worse: a finding the change introduced or made worse, counted by file. */
function checkFigure(check: ChangeHealthCheckResponse): Figure {
  const worse = check.findings.filter(
    (f) => f.source === "health" && (f.change_kind === "introduced" || f.change_kind === "worsened"),
  );
  const { verdict } = check.gate;
  return {
    label: "Health check",
    value: `${formatNumber(new Set(worse.map((f) => f.file_path)).size)} worse`,
    note: verdict,
    ...(verdict === "fail" ? { color: "var(--color-error)" } : {}),
  };
}

function Figures({ figures }: { figures: Figure[] }) {
  return (
    <dl className="mt-[22px] flex flex-wrap gap-x-14 gap-y-3.5 max-sm:gap-x-7">
      {figures.map((f) => (
        <div key={f.label} className="flex flex-col text-xs leading-[1.6]">
          <dt className="text-[var(--color-text-secondary)]">{f.label}</dt>
          <dd>
            <span
              className="block text-[22px] font-semibold leading-[1.3] tabular-nums text-[var(--color-text-primary)]"
              style={f.color ? { color: f.color } : undefined}
            >
              {f.value}
            </span>
            <span className={DIM}>{f.note}</span>
          </dd>
        </div>
      ))}
    </dl>
  );
}

function figuresOf(p: ReviewBodyProps, reach: Reach, tests: ReviewTests | null): Figure[] {
  const analyzed = p.changedFiles.length;
  const total = p.changedTotal ?? analyzed;
  const files = reach.filesTotal;
  return [
    {
      label: "Changed",
      value: formatNumber(total),
      note: total > analyzed ? `first ${formatNumber(analyzed)} analyzed` : total === 1 ? "file" : "files",
    },
    {
      label: "Files that import them",
      value: formatNumber(files),
      note: files > 0 ? `${formatNumber(reach.direct)} directly` : "none in the index",
    },
    { label: "Tests to run", value: tests?.figure ?? "...", note: tests?.figureNote ?? "being selected" },
    ...(p.check?.state?.status === "done" ? [checkFigure(p.check.state.result)] : []),
  ];
}

/** Both prompts, written from the same facts the page shows; null while the tests are read. */
function promptText(p: ReviewBodyProps, result: ReachResult, reach: Reach, status: ReviewStatus, tests: ReviewTests | null, kind: PromptKind) {
  if (!tests) return null;
  const { changedFiles, changedTotal, change, review } = p;
  if (kind === "review") {
    const check = p.check?.state?.status === "done" ? p.check.state.result : undefined;
    return buildBlastRadiusPrompt({
      input: blastPromptInput(result, reach, status, changedFiles, change, tests, changedTotal, check, review),
    });
  }
  return buildChangeTestPrompt({
    change: promptChange(change),
    changedFiles,
    changedTotal: changedTotal ?? changedFiles.length,
    changedTests: reach.changed.filter((c) => c.isTest).length,
    tests,
    reach: { files: reach.filesTotal, direct: reach.direct, maxHop: reach.maxHop },
    newFiles: reach.changed.filter((c) => c.notIndexed).map((c) => c.path),
  });
}

/** "Not checked: test selection (could not narrow the list), code health (not run on this change yet)." */
function NotChecked({ lanes }: { lanes: ReturnType<typeof notMeasured> }) {
  if (lanes.length === 0) return null;
  const said = lanes.map((l) => `${l.name.charAt(0).toLowerCase()}${l.name.slice(1)} (${l.why})`).join(", ");
  return (
    <p className={cn("border-t border-[var(--color-border-default)] pt-[18px] text-xs leading-[1.6]", DIM)}>Not checked: {said}.</p>
  );
}

export function ReviewBody(p: ReviewBodyProps) {
  const { changedFiles, review, reviewPending, fileHref } = p;
  const data = useWholeReach(p.result, changedFiles, p.loadPage);
  const { result, reach } = data;
  const total = p.changedTotal ?? changedFiles.length;
  const tests = useMemo(
    () => (reviewPending ? null : readTests(review, result, changedFiles)),
    [reviewPending, review, result, changedFiles],
  );
  const status = reviewStatus({
    reach,
    total,
    testsTotal: tests?.total ?? 0,
    testsUnit: tests?.unit ?? "test",
    runAll: tests?.state === "all",
    testsPending: reviewPending,
    missingPartners: missingPartnersTotal(result),
    band: result.structural_impact_band,
  });
  const prompts = useReviewPrompts((kind) => promptText(p, result, reach, status, tests, kind));
  const hasLead = filled(p.lead);
  const lanes = notMeasured({
    review,
    reviewUnavailable: p.reviewUnavailable,
    reviewPending,
    health: p.health,
    notIndexed: reach.changed.filter((m) => m.notIndexed).length,
  });
  return (
    <>
      <section aria-label="Verdict" className="border-t border-[var(--color-border-default)] py-7">
        <div className="flex flex-wrap items-start justify-between gap-x-12 gap-y-3">
          <div className="min-w-0 flex-[1_1_420px] max-sm:basis-full">{hasLead ? p.lead : <Verdict status={status} />}</div>
          <div className="flex flex-wrap items-center gap-2 max-sm:w-full max-sm:flex-nowrap max-sm:gap-1.5 max-sm:[&_svg]:hidden">
            {prompts.buttons}
            <MoreActions tests={tests} check={p.check} markdownHref={p.markdownHref} />
          </div>
        </div>
        {/* Under a host's verdict the figures are this page's own reading, so they say so. */}
        {hasLead && <p className={cn("mt-5 font-mono text-[10px] uppercase tracking-[0.1em]", DIM)}>Live reach</p>}
        <Figures figures={figuresOf(p, reach, tests)} />
        {prompts.panel}
      </section>
      <HealthCheckPanel state={p.check?.state} fileHref={fileHref} />
      <ReachSection data={data} fileHref={fileHref} depth={p.depth} readingDepth={p.readingDepth} onDepth={p.onDepth} />
      <TestsSection tests={tests} />
      <ReviewAsides result={result} reach={reach} changed={changedFiles.length} fileHref={fileHref} />
      <Fold title="Changed files" hint={formatNumber(total)}>
        <ChangedFilesList result={result} reach={reach} fileHref={fileHref} />
      </Fold>
      {reach.filesTotal > 0 && (
        <Fold title="Files that import the changed files" hint={formatNumber(reach.filesTotal)}>
          <AffectedByModule reach={reach} fileHref={fileHref} />
          {data.partial && (
            <p className={cn("mt-3 text-xs", DIM)}>
              The nearest {formatNumber(data.partial.read)} of {formatNumber(data.partial.total)} files are read.
            </p>
          )}
        </Fold>
      )}
      {review && <ChangeSize risk={review.risk} />}
      <NotChecked lanes={lanes} />
    </>
  );
}
