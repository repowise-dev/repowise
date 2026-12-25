import type { ElementType } from "react";
import { ArrowRight, GitPullRequestArrow } from "lucide-react";
import type { ChangeCandidate, ChangeCandidatesResponse } from "@repowise-dev/types/blast-radius";
import { cn } from "../lib/cn";
import { changeLinkParam } from "./change-links";

/**
 * The change worth a review right now: uncommitted work, else the checked-out
 * branch when it is ahead of the default branch. Nothing else counts as
 * "your change"; an older branch or a merged commit is history.
 */
export function currentChange(data: ChangeCandidatesResponse | null | undefined): ChangeCandidate | null {
  if (!data) return null;
  return (
    data.changes.find((c) => c.kind === "working_tree") ??
    data.changes.find((c) => c.kind === "branch" && c.is_current) ??
    null
  );
}

/** The line's words. English by default. */
export interface ReviewNudgeCopy {
  /** The working tree's lead: "5 uncommitted files". */
  uncommitted: (files: number | null) => string;
  workingTree: string;
  currentBranch: string;
  files: (count: number) => string;
  review: string;
  /** The link's accessible name, naming the change. */
  reviewLabel: (name: string) => string;
}

export const REVIEW_NUDGE_COPY: ReviewNudgeCopy = {
  uncommitted: (files) =>
    files == null ? "Uncommitted changes" : `${files} uncommitted ${files === 1 ? "file" : "files"}`,
  workingTree: "Working tree",
  currentBranch: "Current branch",
  files: (count) => `${count} ${count === 1 ? "file" : "files"}`,
  review: "Review changes",
  // Starts with the visible "Review changes", so the name contains the label.
  reviewLabel: (name) => `Review changes: ${name}`,
};

/**
 * One direct row for the change in progress: what it is ("5 uncommitted
 * files", or the branch name), where it lives (working tree or current
 * branch, never "your change": an agent or a teammate may have made it), and
 * a link into Review. Renders nothing when there is nothing in progress.
 * Reads only the candidate list, never runs the analysis.
 */
export function ReviewNudge({
  data,
  href,
  LinkComponent = "a",
  copy,
}: {
  data: ChangeCandidatesResponse | null | undefined;
  /** Where Review opens for a change link value (`wip`, a branch name, or `branch:<name>` for one named like those). */
  href: (change: string) => string;
  LinkComponent?: ElementType;
  copy?: Partial<ReviewNudgeCopy> | undefined;
}) {
  const c = { ...REVIEW_NUDGE_COPY, ...copy };
  const change = currentChange(data);
  if (!change) return null;
  const Link = LinkComponent;
  const files = change.files_changed;
  const tree = change.kind === "working_tree";
  const name = tree ? c.uncommitted(files) : change.label;
  return (
    <p className="m-0 flex min-h-10 flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border border-[var(--color-border-default)] px-3 py-2 text-[13px] text-[var(--color-text-secondary)]">
      <GitPullRequestArrow className="size-3.5 shrink-0 text-[var(--color-text-tertiary)]" aria-hidden />
      {/* Branch names wrap rather than truncate, so the full name is always there. */}
      <span
        className={cn(
          "min-w-0 font-semibold text-[var(--color-text-primary)] [overflow-wrap:anywhere]",
          !tree && "font-mono text-[12px]",
        )}
      >
        {name}
      </span>
      <span>· {tree ? c.workingTree : c.currentBranch}</span>
      {!tree && files != null && <span className="tabular-nums">· {c.files(files)}</span>}
      <Link
        href={href(changeLinkParam(change.id))}
        aria-label={c.reviewLabel(name)}
        className="ml-auto inline-flex items-center gap-1 rounded-sm font-medium text-[var(--color-text-secondary)] hover:text-[var(--color-text-primary)] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
      >
        {c.review}
        <ArrowRight aria-hidden className="size-3.5" />
      </Link>
    </p>
  );
}
